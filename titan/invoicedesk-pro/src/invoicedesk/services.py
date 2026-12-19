"""Business services for InvoiceDesk Pro.

This module implements section 5 of ``docs/SPEC.md``.  It contains all
document lifecycle rules, payment and credit-note caps, recurring
invoice generation, demo seeding, and dashboard aggregation.

Design notes
------------
* Every multi-step operation runs inside one ``store.transaction()`` so
  a cap check and the write that depends on it are atomic with respect
  to other writers using the same store.
* "Today" is always a parameter, never read from the clock, so tests
  are deterministic.  The only clock use is ``created_at`` /
  ``updated_at`` timestamps on documents.
* Ambiguities in the frozen contract were resolved as follows (also
  reported to the team lead):

  - ``open_quotes`` in the dashboard counts quotes in ``sent`` or
    ``accepted`` status (both are still open opportunities).
  - A converted quote produces a draft invoice with empty
    ``issue_date`` / ``due_date``; both are computed when the invoice
    is issued, not anchored at conversion time.
  - A generated recurring draft has ``issue_date`` = period start and
    ``due_date`` = period start plus the template's payment terms.
  - Document numbers use the year of the effective issue date.
  - Credit-note and overpayment cap violations raise
    ``ValidationError``; lifecycle violations raise
    ``InvalidTransitionError``.
  - ``issue_invoice(..., due_date="")`` explicitly means "no due
    date", while ``due_date=None`` means "use the fallback chain".
  - There is no ``get_payment`` in the store contract, so
    ``delete_payment`` locates the payment by scanning invoices.
  - ``create_template`` takes ``list[LineInput]`` for its lines,
    mirroring ``add_document``.
"""

from __future__ import annotations

from dataclasses import dataclass, replace
from datetime import date, datetime, timedelta, timezone
from typing import TYPE_CHECKING

from .domain import (
    Client,
    CatalogItem,
    Document,
    DocumentLine,
    LineInput,
    Payment,
    RecurringTemplate,
    add_period,
    validate_date,
)
from .errors import InvalidTransitionError, NotFoundError, ValidationError

if TYPE_CHECKING:  # pragma: no cover - typing only
    from .store import Store

__all__ = [
    "DocumentSummary",
    "InvoiceService",
    "DEMO_MARKER_TAX_ID",
    "MAX_LINES_PER_DOCUMENT",
]

#: Tax-id marker identifying the fictional demo data set.
DEMO_MARKER_TAX_ID = "DEMO-0001"

_KINDS = ("quote", "invoice", "credit_note")

#: Maximum recurring periods generated per template per call.
_MAX_RECURRING_PERIODS = 24

#: Maximum lines on one document or recurring template.
MAX_LINES_PER_DOCUMENT = 500


@dataclass(frozen=True)
class DocumentSummary:
    """Derived, read-only view of one document (SPEC section 5).

    ``paid`` / ``credited`` / ``overdue`` are only meaningful for
    invoices; for quotes and credit notes they are zero / ``False``.
    ``derived_status`` equals the stored status except for issued
    invoices, where it may be ``paid``, ``partially_paid``, or
    ``overdue``.  A partially paid invoice that is also past due
    reports ``partially_paid`` with ``overdue=True``.
    """

    document: Document
    lines: tuple[DocumentLine, ...]
    net_cents: int
    tax_cents: int
    gross_cents: int
    paid_cents: int
    credited_cents: int
    balance_cents: int
    derived_status: str
    overdue: bool

    @property
    def is_overdue(self) -> bool:
        """Alias for :attr:`overdue`."""
        return self.overdue

    @property
    def total_cents(self) -> int:
        """Alias for :attr:`gross_cents`."""
        return self.gross_cents


def _now_iso() -> str:
    """Current UTC timestamp in ISO-8601 form."""
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _parse_date(value: str) -> date:
    """Parse an already-validated ISO date string."""
    return date.fromisoformat(value)


def _add_days(value: str, days: int) -> str:
    """Return ``value`` shifted by ``days`` days, as an ISO date."""
    return (_parse_date(value) + timedelta(days=days)).isoformat()


class InvoiceService:
    """Lifecycle and aggregation service over a :class:`Store`."""

    def __init__(self, store: "Store") -> None:
        self.store = store

    # ------------------------------------------------------------------
    # Internal helpers
    # ------------------------------------------------------------------

    @staticmethod
    def _validate_today(today: str) -> str:
        return validate_date(today, "today")

    @staticmethod
    def _validate_lines(lines: object) -> list[LineInput]:
        if isinstance(lines, (str, bytes)) or not isinstance(
            lines, (list, tuple)
        ):
            raise ValidationError("lines must be a list of LineInput values")
        result = list(lines)
        if not result:
            raise ValidationError("at least one line is required")
        if len(result) > MAX_LINES_PER_DOCUMENT:
            raise ValidationError(
                f"at most {MAX_LINES_PER_DOCUMENT} lines are allowed "
                "per document or template"
            )
        for line in result:
            if not isinstance(line, LineInput):
                raise ValidationError("each line must be a LineInput value")
        return result

    def _get_document(self, document_id: int) -> Document:
        return self.store.get_document(document_id)

    @staticmethod
    def _require(document: Document, kind: str, statuses: tuple[str, ...],
                 action: str) -> None:
        if document.kind != kind or document.status not in statuses:
            raise InvalidTransitionError(
                f"cannot {action} a {document.kind} in "
                f"{document.status} status"
            )

    def _lines_total(self, document_id: int) -> tuple[int, int, int]:
        lines = self.store.get_lines(document_id)
        return (
            sum(line.net_cents for line in lines),
            sum(line.tax_cents for line in lines),
            sum(line.gross_cents for line in lines),
        )

    def _issued_credit_gross(self, invoice_id: int) -> int:
        # Targeted store query filtered by source_document_id; never
        # scans unrelated credit notes.
        return self.store.issued_credit_gross_cents(invoice_id)

    def _has_issued_credit(self, invoice_id: int) -> bool:
        # Existence, not amount: even a zero-gross issued credit note
        # blocks voiding its source invoice.
        return bool(
            self.store.credit_notes_for_source(
                invoice_id, status="issued"
            )
        )

    def _require_lines(self, document_id: int, action: str) -> None:
        if not self.store.get_lines(document_id):
            raise InvalidTransitionError(
                f"cannot {action} a document with no lines"
            )

    def _paid_total(self, invoice_id: int) -> int:
        return sum(
            payment.amount_cents
            for payment in self.store.list_payments(invoice_id)
        )

    def _update(self, document: Document, **changes: object) -> Document:
        updated = replace(document, updated_at=_now_iso(), **changes)
        self.store.update_document(updated)
        return self.store.get_document(document.id)

    # ------------------------------------------------------------------
    # Derived view
    # ------------------------------------------------------------------

    def summary(self, document_id: int, today: str) -> DocumentSummary:
        """Return the derived summary for one document."""
        today = self._validate_today(today)
        document = self._get_document(document_id)
        lines = tuple(
            sorted(
                self.store.get_lines(document_id),
                key=lambda line: line.position,
            )
        )
        net = sum(line.net_cents for line in lines)
        tax = sum(line.tax_cents for line in lines)
        gross = sum(line.gross_cents for line in lines)

        paid = 0
        credited = 0
        if document.kind == "invoice":
            paid = self._paid_total(document_id)
            credited = self._issued_credit_gross(document_id)
        balance = gross - paid - credited

        overdue = bool(
            document.kind == "invoice"
            and document.status == "issued"
            and balance > 0
            and document.due_date
            and document.due_date < today
        )

        derived = document.status
        if document.kind == "invoice" and document.status == "issued":
            if balance <= 0:
                derived = "paid"
            elif paid + credited > 0:
                derived = "partially_paid"
            elif overdue:
                derived = "overdue"

        return DocumentSummary(
            document=document,
            lines=lines,
            net_cents=net,
            tax_cents=tax,
            gross_cents=gross,
            paid_cents=paid,
            credited_cents=credited,
            balance_cents=balance,
            derived_status=derived,
            overdue=overdue,
        )

    # ------------------------------------------------------------------
    # Document creation and draft editing
    # ------------------------------------------------------------------

    def create_document(
        self,
        kind: str,
        client_id: int,
        lines: list[LineInput],
        *,
        currency: str = "USD",
        issue_date: str = "",
        due_date: str = "",
        valid_until: str = "",
        notes: str = "",
        source_document_id: int | None = None,
    ) -> Document:
        """Create a draft document with at least one line.

        A credit note requires ``source_document_id`` pointing at an
        issued invoice for the same client and currency.  Quotes and
        invoices must not set a source through this public path; the
        invoice-from-quote link is created only by
        :meth:`convert_quote`.
        """
        return self._create_document(
            kind,
            client_id,
            lines,
            currency=currency,
            issue_date=issue_date,
            due_date=due_date,
            valid_until=valid_until,
            notes=notes,
            source_document_id=source_document_id,
            recurring_template_id=None,
            period_start="",
            allow_source=False,
        )

    def _create_document(
        self,
        kind: str,
        client_id: int,
        lines: list[LineInput],
        *,
        currency: str,
        issue_date: str,
        due_date: str,
        valid_until: str,
        notes: str,
        source_document_id: int | None,
        recurring_template_id: int | None,
        period_start: str,
        allow_source: bool,
    ) -> Document:
        if not isinstance(kind, str) or kind not in _KINDS:
            raise ValidationError(f"unknown document kind: {kind!r}")
        checked_lines = self._validate_lines(lines)
        with self.store.transaction():
            # Raises NotFoundError for an unknown client.
            self.store.get_client(client_id)
            if kind == "credit_note":
                self._validate_credit_source(
                    source_document_id, client_id, currency
                )
            elif source_document_id is not None and not allow_source:
                raise ValidationError(
                    "only a credit note may set source_document_id"
                )
            now = _now_iso()
            document = Document(
                id=None,
                kind=kind,
                status="draft",
                client_id=client_id,
                number="",
                currency=currency,
                issue_date=issue_date,
                due_date=due_date,
                valid_until=valid_until,
                notes=notes,
                source_document_id=source_document_id,
                recurring_template_id=recurring_template_id,
                period_start=period_start,
                created_at=now,
                updated_at=now,
            )
            return self.store.add_document(document, checked_lines)

    def _validate_credit_source(
        self,
        source_document_id: int | None,
        client_id: int,
        currency: str,
    ) -> Document:
        if source_document_id is None:
            raise ValidationError(
                "a credit note requires source_document_id"
            )
        source = self.store.get_document(source_document_id)
        if source.kind != "invoice" or source.status != "issued":
            raise ValidationError(
                "a credit note source must be an issued invoice"
            )
        if source.client_id != client_id:
            raise ValidationError(
                "a credit note must belong to the invoice client"
            )
        if source.currency != currency:
            raise ValidationError(
                "a credit note must use the invoice currency"
            )
        return source

    def update_draft(
        self,
        document_id: int,
        *,
        lines: list[LineInput] | None = None,
        currency: str | None = None,
        due_date: str | None = None,
        valid_until: str | None = None,
        notes: str | None = None,
    ) -> Document:
        """Edit a draft document; ``None`` means "leave unchanged"."""
        checked_lines = (
            self._validate_lines(lines) if lines is not None else None
        )
        with self.store.transaction():
            document = self._get_document(document_id)
            if document.status != "draft":
                raise InvalidTransitionError(
                    f"cannot edit a {document.kind} in "
                    f"{document.status} status; only drafts are editable"
                )
            changes: dict[str, object] = {}
            if currency is not None:
                changes["currency"] = currency
            if due_date is not None:
                changes["due_date"] = due_date
            if valid_until is not None:
                changes["valid_until"] = valid_until
            if notes is not None:
                changes["notes"] = notes
            if (
                document.kind == "credit_note"
                and currency is not None
                and currency != document.currency
            ):
                # A credit note must keep matching its source invoice.
                self._validate_credit_source(
                    document.source_document_id,
                    document.client_id,
                    currency,
                )
            if changes:
                document = self._update(document, **changes)
            if checked_lines is not None:
                self.store.replace_lines(document_id, checked_lines)
            return self.store.get_document(document_id)

    def delete_draft(self, document_id: int) -> None:
        """Delete a draft document; anything else is rejected."""
        with self.store.transaction():
            document = self._get_document(document_id)
            if document.status != "draft":
                raise InvalidTransitionError(
                    f"cannot delete a {document.kind} in "
                    f"{document.status} status; only drafts can be "
                    "deleted"
                )
            self.store.delete_document(document_id)

    # ------------------------------------------------------------------
    # Quote lifecycle
    # ------------------------------------------------------------------

    def send_quote(self, document_id: int, today: str) -> Document:
        """Move a draft quote to ``sent``, allocating its number."""
        today = self._validate_today(today)
        with self.store.transaction():
            document = self._get_document(document_id)
            self._require(document, "quote", ("draft",), "send")
            self._require_lines(document_id, "send")
            issue_date = document.issue_date or today
            number = document.number or self.store.allocate_number(
                "quote", int(issue_date[:4])
            )
            return self._update(
                document,
                status="sent",
                number=number,
                issue_date=issue_date,
            )

    def accept_quote(self, document_id: int) -> Document:
        """Accept a sent quote."""
        with self.store.transaction():
            document = self._get_document(document_id)
            self._require(document, "quote", ("sent",), "accept")
            return self._update(document, status="accepted")

    def reject_quote(self, document_id: int) -> Document:
        """Reject a sent quote."""
        with self.store.transaction():
            document = self._get_document(document_id)
            self._require(document, "quote", ("sent",), "reject")
            return self._update(document, status="rejected")

    def expire_quotes(self, today: str) -> int:
        """Expire sent quotes whose ``valid_until`` is before today.

        Returns the number of quotes expired.  Quotes without a
        ``valid_until`` date never expire automatically.
        """
        today = self._validate_today(today)
        count = 0
        with self.store.transaction():
            for quote in self.store.list_documents(
                kind="quote", status="sent"
            ):
                if quote.valid_until and quote.valid_until < today:
                    self._update(quote, status="expired")
                    count += 1
        return count

    def convert_quote(self, document_id: int, today: str) -> Document:
        """Create a draft invoice from a sent or accepted quote.

        Client, currency, lines, and notes are copied and the new
        invoice links back via ``source_document_id``.  The quote
        status is unchanged, so converting twice intentionally
        creates two separate draft invoices.  The draft's
        ``issue_date`` and ``due_date`` are left empty; they are
        computed by :meth:`issue_invoice` at issue time, so a draft
        converted long before it is issued is not born overdue.
        """
        today = self._validate_today(today)
        with self.store.transaction():
            quote = self._get_document(document_id)
            self._require(
                quote, "quote", ("sent", "accepted"), "convert"
            )
            lines = [
                LineInput(
                    description=line.description,
                    quantity=line.quantity,
                    unit_price_cents=line.unit_price_cents,
                    discount_bps=line.discount_bps,
                    tax_bps=line.tax_bps,
                )
                for line in sorted(
                    self.store.get_lines(document_id),
                    key=lambda line: line.position,
                )
            ]
            return self._create_document(
                "invoice",
                quote.client_id,
                lines,
                currency=quote.currency,
                issue_date="",
                due_date="",
                valid_until="",
                notes=quote.notes,
                source_document_id=quote.id,
                recurring_template_id=None,
                period_start="",
                allow_source=True,
            )

    # ------------------------------------------------------------------
    # Invoice and credit-note lifecycle
    # ------------------------------------------------------------------

    def issue_invoice(
        self,
        document_id: int,
        today: str,
        *,
        due_date: str | None = None,
    ) -> Document:
        """Issue a draft invoice, allocating its number.

        Due-date resolution: explicit ``due_date`` argument (``""``
        means deliberately no due date), else the draft's existing
        due date, else issue date plus the client's payment terms.
        """
        today = self._validate_today(today)
        with self.store.transaction():
            document = self._get_document(document_id)
            self._require(document, "invoice", ("draft",), "issue")
            self._require_lines(document_id, "issue")
            issue_date = document.issue_date or today
            if due_date is not None:
                effective_due = due_date
            elif document.due_date:
                effective_due = document.due_date
            else:
                client = self.store.get_client(document.client_id)
                effective_due = _add_days(
                    issue_date, client.payment_terms_days
                )
            number = document.number or self.store.allocate_number(
                "invoice", int(issue_date[:4])
            )
            return self._update(
                document,
                status="issued",
                number=number,
                issue_date=issue_date,
                due_date=effective_due,
            )

    def issue_credit_note(self, document_id: int, today: str) -> Document:
        """Issue a draft credit note against its source invoice.

        The credit gross must not exceed the source invoice's current
        balance: gross minus payments minus already-issued credits.
        (Capping at gross alone would let a mostly-paid invoice be
        credited into a negative balance.)  The source invoice must
        still be issued at this moment.  The check and the issue run
        in one transaction.
        """
        today = self._validate_today(today)
        with self.store.transaction():
            document = self._get_document(document_id)
            self._require(
                document, "credit_note", ("draft",), "issue"
            )
            self._require_lines(document_id, "issue")
            source = self._validate_credit_source_for_issue(document)
            credit_gross = self._lines_total(document_id)[2]
            balance = (
                self._lines_total(source.id)[2]
                - self._paid_total(source.id)
                - self._issued_credit_gross(source.id)
            )
            if credit_gross > balance:
                raise ValidationError(
                    "credit note exceeds the current balance of the "
                    "source invoice (gross minus payments minus "
                    "already-issued credits)"
                )
            issue_date = document.issue_date or today
            number = document.number or self.store.allocate_number(
                "credit_note", int(issue_date[:4])
            )
            return self._update(
                document,
                status="issued",
                number=number,
                issue_date=issue_date,
            )

    def _validate_credit_source_for_issue(
        self, credit: Document
    ) -> Document:
        if credit.source_document_id is None:
            raise ValidationError(
                "a credit note requires source_document_id"
            )
        source = self.store.get_document(credit.source_document_id)
        if source.kind != "invoice" or source.status != "issued":
            raise InvalidTransitionError(
                "the source invoice is no longer issued"
            )
        if source.client_id != credit.client_id:
            raise ValidationError(
                "a credit note must belong to the invoice client"
            )
        if source.currency != credit.currency:
            raise ValidationError(
                "a credit note must use the invoice currency"
            )
        return source

    def void_document(self, document_id: int) -> Document:
        """Void an issued invoice/credit note or a sent quote.

        An issued invoice can only be voided when it has no payments
        and no issued credit notes.  Voiding an issued credit note
        frees its amount back to the source invoice balance.
        """
        with self.store.transaction():
            document = self._get_document(document_id)
            if document.kind == "invoice" and document.status == "issued":
                if self.store.list_payments(document_id):
                    raise InvalidTransitionError(
                        "cannot void an invoice that has payments"
                    )
                if self._has_issued_credit(document_id):
                    raise InvalidTransitionError(
                        "cannot void an invoice that has issued "
                        "credit notes"
                    )
            elif document.kind == "credit_note" and (
                document.status == "issued"
            ):
                pass
            elif document.kind == "quote" and document.status == "sent":
                pass
            else:
                raise InvalidTransitionError(
                    f"cannot void a {document.kind} in "
                    f"{document.status} status"
                )
            return self._update(document, status="void")

    # ------------------------------------------------------------------
    # Payments
    # ------------------------------------------------------------------

    def record_payment(
        self,
        document_id: int,
        amount_cents: int,
        method: str,
        paid_on: str,
        reference: str = "",
    ) -> Payment:
        """Record a payment against an issued invoice.

        The amount must not exceed the current balance; the balance
        check and the insert happen in one transaction.
        """
        with self.store.transaction():
            document = self._get_document(document_id)
            self._require(
                document, "invoice", ("issued",), "record a payment on"
            )
            payment = Payment(
                id=None,
                document_id=document_id,
                amount_cents=amount_cents,
                method=method,
                paid_on=paid_on,
                reference=reference,
            )
            balance = (
                self._lines_total(document_id)[2]
                - self._paid_total(document_id)
                - self._issued_credit_gross(document_id)
            )
            if payment.amount_cents > balance:
                raise ValidationError(
                    "payment exceeds the outstanding balance"
                )
            return self.store.add_payment(payment)

    def delete_payment(self, payment_id: int) -> None:
        """Delete a payment whose invoice is still issued.

        The store contract has no ``get_payment``, so the owning
        invoice is located by scanning invoices inside the
        transaction.
        """
        with self.store.transaction():
            owner: Document | None = None
            for invoice in self.store.list_documents(kind="invoice"):
                for payment in self.store.list_payments(invoice.id):
                    if payment.id == payment_id:
                        owner = invoice
                        break
                if owner is not None:
                    break
            if owner is None:
                raise NotFoundError(f"payment {payment_id} not found")
            if owner.status != "issued":
                raise InvalidTransitionError(
                    "payments can only be deleted while the invoice "
                    "is issued"
                )
            self.store.delete_payment(payment_id)

    # ------------------------------------------------------------------
    # Recurring templates
    # ------------------------------------------------------------------

    def create_template(
        self,
        client_id: int,
        name: str,
        frequency: str,
        next_run: str,
        lines: list[LineInput],
        *,
        currency: str = "USD",
        payment_terms_days: int = 30,
        notes: str = "",
    ) -> RecurringTemplate:
        """Create an active recurring-invoice template."""
        if not isinstance(frequency, str) or frequency not in (
            "weekly",
            "monthly",
        ):
            raise ValidationError(
                "frequency must be 'weekly' or 'monthly'"
            )
        checked_lines = self._validate_lines(lines)
        with self.store.transaction():
            self.store.get_client(client_id)
            template = RecurringTemplate(
                id=None,
                client_id=client_id,
                name=name,
                frequency=frequency,
                next_run=next_run,
                currency=currency,
                payment_terms_days=payment_terms_days,
                active=True,
                notes=notes,
            )
            return self.store.add_template(template, checked_lines)

    def generate_due(self, today: str) -> list[Document]:
        """Generate draft invoices for all due recurring templates.

        One draft is created per missed period up to and including
        today, capped at 24 periods per template per call.  Drafts are
        never auto-issued.  Re-runs are idempotent: an existing
        document for the same template and period is skipped (the
        store also enforces this with a unique partial index), and
        ``next_run`` advances past today or by the capped periods.
        """
        today = self._validate_today(today)
        generated: list[Document] = []
        with self.store.transaction():
            existing = {
                (doc.recurring_template_id, doc.period_start)
                for doc in self.store.list_documents(kind="invoice")
                if doc.recurring_template_id is not None
            }
            for template in self.store.list_templates(active_only=True):
                if template.next_run > today:
                    continue
                template_lines = sorted(
                    self.store.get_template_lines(template.id),
                    key=lambda line: line.position,
                )
                if not template_lines:
                    # A template without lines cannot produce a valid
                    # invoice; leave next_run untouched for review.
                    continue
                lines = [
                    LineInput(
                        description=line.description,
                        quantity=line.quantity,
                        unit_price_cents=line.unit_price_cents,
                        discount_bps=line.discount_bps,
                        tax_bps=line.tax_bps,
                    )
                    for line in template_lines
                ]
                period = template.next_run
                periods_done = 0
                while period <= today and periods_done < (
                    _MAX_RECURRING_PERIODS
                ):
                    if (template.id, period) not in existing:
                        document = self._create_document(
                            "invoice",
                            template.client_id,
                            lines,
                            currency=template.currency,
                            issue_date=period,
                            due_date=_add_days(
                                period, template.payment_terms_days
                            ),
                            valid_until="",
                            notes=template.notes,
                            source_document_id=None,
                            recurring_template_id=template.id,
                            period_start=period,
                            allow_source=False,
                        )
                        generated.append(document)
                        existing.add((template.id, period))
                    period = add_period(period, template.frequency)
                    periods_done += 1
                if period != template.next_run:
                    self.store.update_template(
                        replace(template, next_run=period)
                    )
        return generated

    # ------------------------------------------------------------------
    # Demo data
    # ------------------------------------------------------------------

    def seed_demo(self, today: str) -> dict:
        """Seed fictional, labelled demo data exactly once.

        Idempotency is detected through a demo client whose tax id is
        the marker ``DEMO-0001``; a second call changes nothing.
        """
        today = self._validate_today(today)
        with self.store.transaction():
            demo_clients = [
                client
                for client in self.store.list_clients()
                if client.tax_id == DEMO_MARKER_TAX_ID
            ]
            if demo_clients:
                return {
                    "seeded": False,
                    "already_seeded": True,
                    "client_ids": [c.id for c in demo_clients],
                    "item_ids": [],
                    "quote_id": None,
                    "invoice_id": None,
                    "overdue_invoice_id": None,
                    "template_id": None,
                }

            alpha = self.store.add_client(
                Client(
                    id=None,
                    name="Demo Client Alpha (fictional)",
                    email="alpha@example.invalid",
                    phone="",
                    address="1 Example Street (fictional)",
                    tax_id=DEMO_MARKER_TAX_ID,
                    payment_terms_days=30,
                    notes="Fictional demo data - not a real client.",
                )
            )
            beta = self.store.add_client(
                Client(
                    id=None,
                    name="Demo Client Beta (fictional)",
                    email="beta@example.invalid",
                    phone="",
                    address="2 Example Avenue (fictional)",
                    tax_id="DEMO-0002",
                    payment_terms_days=14,
                    notes="Fictional demo data - not a real client.",
                )
            )
            consulting = self.store.add_item(
                CatalogItem(
                    id=None,
                    sku="DEMO-CONSULT",
                    name="Demo consulting hour (fictional)",
                    unit_price_cents=15000,
                    tax_bps=1000,
                    active=True,
                )
            )
            support = self.store.add_item(
                CatalogItem(
                    id=None,
                    sku="DEMO-SUPPORT",
                    name="Demo support plan (fictional)",
                    unit_price_cents=4900,
                    tax_bps=1000,
                    active=True,
                )
            )

            quote = self.create_document(
                "quote",
                alpha.id,
                [
                    LineInput(
                        "Demo consulting (fictional)",
                        4,
                        consulting.unit_price_cents,
                        tax_bps=consulting.tax_bps,
                    )
                ],
                issue_date=today,
                valid_until=_add_days(today, 14),
                notes="Fictional demo quote.",
            )
            quote = self.send_quote(quote.id, today)

            invoice = self.create_document(
                "invoice",
                alpha.id,
                [
                    LineInput(
                        "Demo consulting (fictional)",
                        10,
                        consulting.unit_price_cents,
                        tax_bps=consulting.tax_bps,
                    )
                ],
                issue_date=_add_days(today, -10),
                notes="Fictional demo invoice with a partial payment.",
            )
            invoice = self.issue_invoice(invoice.id, _add_days(today, -10))
            # Gross is 10 * 15000 * 1.10 = 165000 cents; pay part.
            self.record_payment(
                invoice.id,
                50000,
                "bank_transfer",
                _add_days(today, -5),
                reference="DEMO-PAYMENT-1",
            )

            overdue = self.create_document(
                "invoice",
                beta.id,
                [
                    LineInput(
                        "Demo support plan (fictional)",
                        2,
                        support.unit_price_cents,
                        tax_bps=support.tax_bps,
                    )
                ],
                issue_date=_add_days(today, -60),
                due_date=_add_days(today, -30),
                notes="Fictional demo overdue invoice.",
            )
            overdue = self.issue_invoice(
                overdue.id,
                _add_days(today, -60),
                due_date=_add_days(today, -30),
            )

            template = self.create_template(
                beta.id,
                "Demo monthly support (fictional)",
                "monthly",
                today,
                [
                    LineInput(
                        "Demo support plan (fictional)",
                        1,
                        support.unit_price_cents,
                        tax_bps=support.tax_bps,
                    )
                ],
                payment_terms_days=14,
                notes="Fictional demo recurring template.",
            )

            return {
                "seeded": True,
                "already_seeded": False,
                "client_ids": [alpha.id, beta.id],
                "item_ids": [consulting.id, support.id],
                "quote_id": quote.id,
                "invoice_id": invoice.id,
                "overdue_invoice_id": overdue.id,
                "template_id": template.id,
            }

    # ------------------------------------------------------------------
    # Dashboard
    # ------------------------------------------------------------------

    def dashboard(self, today: str) -> dict:
        """Aggregate headline numbers; money is grouped by currency."""
        today = self._validate_today(today)
        outstanding: dict[str, int] = {}
        overdue_by_currency: dict[str, int] = {}
        overdue_count = 0
        issued = self.store.list_documents(
            kind="invoice", status="issued"
        )
        for invoice in issued:
            view = self.summary(invoice.id, today)
            if view.balance_cents > 0:
                outstanding[invoice.currency] = (
                    outstanding.get(invoice.currency, 0)
                    + view.balance_cents
                )
                if view.overdue:
                    overdue_count += 1
                    overdue_by_currency[invoice.currency] = (
                        overdue_by_currency.get(invoice.currency, 0)
                        + view.balance_cents
                    )

        month_prefix = today[:7]
        paid_this_month: dict[str, int] = {}
        for invoice in self.store.list_documents(kind="invoice"):
            for payment in self.store.list_payments(invoice.id):
                if payment.paid_on[:7] == month_prefix:
                    paid_this_month[invoice.currency] = (
                        paid_this_month.get(invoice.currency, 0)
                        + payment.amount_cents
                    )

        open_quotes = sum(
            1
            for quote in self.store.list_documents(kind="quote")
            if quote.status in ("sent", "accepted")
        )

        return {
            "clients": len(self.store.list_clients()),
            "items": len(self.store.list_items()),
            "open_quotes": open_quotes,
            "issued_invoices": len(issued),
            "outstanding_by_currency": outstanding,
            "overdue_count": overdue_count,
            "overdue_by_currency": overdue_by_currency,
            "paid_this_month_by_currency": paid_this_month,
            "draft_count": len(
                self.store.list_documents(status="draft")
            ),
            "active_templates": len(
                self.store.list_templates(active_only=True)
            ),
        }
