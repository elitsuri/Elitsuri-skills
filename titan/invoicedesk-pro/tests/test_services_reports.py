"""Tests for invoicedesk.services and invoicedesk.reports.

Money expectations are hand-checked in the comments.  All dates are
fixed so the suite is deterministic.
"""

from __future__ import annotations

import tempfile
import unittest
from dataclasses import replace
from pathlib import Path

from invoicedesk import reports
from invoicedesk.domain import Client, LineInput
from invoicedesk.errors import (
    InvalidTransitionError,
    NotFoundError,
    ValidationError,
)
from invoicedesk.reports import escape_markdown, format_money
from invoicedesk.services import InvoiceService
from invoicedesk.store import Store

TODAY = "2026-06-15"


def line(description="Work", quantity=1, unit_price_cents=10000,
         discount_bps=0, tax_bps=0):
    return LineInput(
        description=description,
        quantity=quantity,
        unit_price_cents=unit_price_cents,
        discount_bps=discount_bps,
        tax_bps=tax_bps,
    )


class ServiceTestCase(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.store = Store.open(str(Path(self._tmp.name) / "test.db"))
        self.addCleanup(self.store.close)
        self.service = InvoiceService(self.store)

    def make_client(self, name="Acme Example", terms=30, **kwargs):
        return self.store.add_client(
            Client(
                id=None,
                name=name,
                payment_terms_days=terms,
                **kwargs,
            )
        )

    def make_invoice(self, client, cents=10000, *, currency="USD",
                     issue_date="2026-06-01", due_date="2026-07-01",
                     tax_bps=0, issue=True):
        document = self.service.create_document(
            "invoice",
            client.id,
            [line(unit_price_cents=cents, tax_bps=tax_bps)],
            currency=currency,
            issue_date=issue_date,
            due_date=due_date,
        )
        if issue:
            document = self.service.issue_invoice(
                document.id, issue_date, due_date=due_date
            )
        return document

    def make_quote(self, client, *, send=False, valid_until=""):
        document = self.service.create_document(
            "quote",
            client.id,
            [line(quantity=2, unit_price_cents=10000,
                  discount_bps=1000, tax_bps=2000)],
            valid_until=valid_until,
        )
        if send:
            document = self.service.send_quote(document.id, TODAY)
        return document


class TestCreateAndDrafts(ServiceTestCase):
    def test_create_draft_defaults(self):
        client = self.make_client()
        document = self.service.create_document(
            "invoice", client.id, [line()]
        )
        self.assertEqual(document.status, "draft")
        self.assertEqual(document.number, "")
        self.assertEqual(document.currency, "USD")
        self.assertIsNone(document.source_document_id)

    def test_create_requires_at_least_one_line(self):
        client = self.make_client()
        with self.assertRaises(ValidationError):
            self.service.create_document("invoice", client.id, [])

    def test_create_unknown_client(self):
        with self.assertRaises(NotFoundError):
            self.service.create_document("invoice", 9999, [line()])

    def test_create_unknown_kind(self):
        client = self.make_client()
        with self.assertRaises(ValidationError):
            self.service.create_document("receipt", client.id, [line()])

    def test_create_invoice_with_source_rejected(self):
        client = self.make_client()
        invoice = self.make_invoice(client)
        with self.assertRaises(ValidationError):
            self.service.create_document(
                "invoice", client.id, [line()],
                source_document_id=invoice.id,
            )

    def test_credit_note_requires_source(self):
        client = self.make_client()
        with self.assertRaises(ValidationError):
            self.service.create_document(
                "credit_note", client.id, [line()]
            )

    def test_credit_note_source_must_be_issued(self):
        client = self.make_client()
        draft = self.make_invoice(client, issue=False)
        with self.assertRaises(ValidationError):
            self.service.create_document(
                "credit_note", client.id, [line()],
                source_document_id=draft.id,
            )

    def test_credit_note_other_client_rejected(self):
        client = self.make_client()
        other = self.make_client("Other Example")
        invoice = self.make_invoice(client)
        with self.assertRaises(ValidationError):
            self.service.create_document(
                "credit_note", other.id, [line()],
                source_document_id=invoice.id,
            )

    def test_credit_note_other_currency_rejected(self):
        client = self.make_client()
        invoice = self.make_invoice(client, currency="USD")
        with self.assertRaises(ValidationError):
            self.service.create_document(
                "credit_note", client.id, [line()], currency="EUR",
                source_document_id=invoice.id,
            )

    def test_update_draft_lines_and_notes(self):
        client = self.make_client()
        document = self.service.create_document(
            "invoice", client.id, [line(unit_price_cents=10000)]
        )
        updated = self.service.update_draft(
            document.id,
            lines=[line(quantity=3, unit_price_cents=10000)],
            notes="Updated note",
        )
        self.assertEqual(updated.notes, "Updated note")
        summary = self.service.summary(document.id, TODAY)
        self.assertEqual(summary.gross_cents, 30000)

    def test_update_non_draft_rejected(self):
        client = self.make_client()
        invoice = self.make_invoice(client)
        with self.assertRaises(InvalidTransitionError):
            self.service.update_draft(invoice.id, notes="Nope")

    def test_update_draft_credit_currency_mismatch_rejected(self):
        client = self.make_client()
        invoice = self.make_invoice(client)
        credit = self.service.create_document(
            "credit_note", client.id, [line()],
            source_document_id=invoice.id,
        )
        with self.assertRaises(ValidationError):
            self.service.update_draft(credit.id, currency="EUR")

    def test_delete_draft(self):
        client = self.make_client()
        document = self.service.create_document(
            "invoice", client.id, [line()]
        )
        self.service.delete_draft(document.id)
        with self.assertRaises(NotFoundError):
            self.store.get_document(document.id)

    def test_delete_non_draft_rejected(self):
        client = self.make_client()
        invoice = self.make_invoice(client)
        with self.assertRaises(InvalidTransitionError):
            self.service.delete_draft(invoice.id)


class TestQuoteLifecycle(ServiceTestCase):
    def test_send_quote_allocates_number_and_issue_date(self):
        client = self.make_client()
        quote = self.make_quote(client)
        sent = self.service.send_quote(quote.id, TODAY)
        self.assertEqual(sent.status, "sent")
        self.assertEqual(sent.number, "QTE-2026-0001")
        self.assertEqual(sent.issue_date, TODAY)

    def test_send_invoice_rejected(self):
        client = self.make_client()
        invoice = self.make_invoice(client, issue=False)
        with self.assertRaises(InvalidTransitionError):
            self.service.send_quote(invoice.id, TODAY)

    def test_accept_requires_sent(self):
        client = self.make_client()
        quote = self.make_quote(client)
        with self.assertRaises(InvalidTransitionError):
            self.service.accept_quote(quote.id)
        self.service.send_quote(quote.id, TODAY)
        accepted = self.service.accept_quote(quote.id)
        self.assertEqual(accepted.status, "accepted")

    def test_reject_sent_quote(self):
        client = self.make_client()
        quote = self.make_quote(client, send=True)
        rejected = self.service.reject_quote(quote.id)
        self.assertEqual(rejected.status, "rejected")
        with self.assertRaises(InvalidTransitionError):
            self.service.accept_quote(quote.id)

    def test_expire_quotes(self):
        client = self.make_client()
        past = self.make_quote(client, send=True,
                               valid_until="2026-06-14")
        same_day = self.make_quote(client, send=True,
                                   valid_until=TODAY)
        no_date = self.make_quote(client, send=True)
        count = self.service.expire_quotes(TODAY)
        self.assertEqual(count, 1)
        self.assertEqual(
            self.store.get_document(past.id).status, "expired"
        )
        self.assertEqual(
            self.store.get_document(same_day.id).status, "sent"
        )
        self.assertEqual(
            self.store.get_document(no_date.id).status, "sent"
        )
        # Idempotent: a second run expires nothing new.
        self.assertEqual(self.service.expire_quotes(TODAY), 0)

    def test_convert_quote_copies_and_links(self):
        client = self.make_client()
        quote = self.make_quote(client, send=True)
        self.service.accept_quote(quote.id)
        invoice = self.service.convert_quote(quote.id, TODAY)
        self.assertEqual(invoice.kind, "invoice")
        self.assertEqual(invoice.status, "draft")
        self.assertEqual(invoice.source_document_id, quote.id)
        self.assertEqual(invoice.client_id, client.id)
        # Hand check: 2 x 10000 = 20000; 10% discount = 2000;
        # net 18000; 20% tax = 3600; gross 21600.
        summary = self.service.summary(invoice.id, TODAY)
        self.assertEqual(summary.net_cents, 18000)
        self.assertEqual(summary.tax_cents, 3600)
        self.assertEqual(summary.gross_cents, 21600)
        # Quote status is unchanged by conversion.
        self.assertEqual(
            self.store.get_document(quote.id).status, "accepted"
        )

    def test_convert_draft_quote_rejected(self):
        client = self.make_client()
        quote = self.make_quote(client)
        with self.assertRaises(InvalidTransitionError):
            self.service.convert_quote(quote.id, TODAY)

    def test_convert_twice_creates_two_drafts(self):
        client = self.make_client()
        quote = self.make_quote(client, send=True)
        first = self.service.convert_quote(quote.id, TODAY)
        second = self.service.convert_quote(quote.id, TODAY)
        self.assertNotEqual(first.id, second.id)
        self.assertEqual(first.status, "draft")
        self.assertEqual(second.status, "draft")


class TestInvoiceLifecycleAndMoney(ServiceTestCase):
    def test_full_flow_quote_invoice_payment_credit_paid(self):
        client = self.make_client()
        quote = self.make_quote(client, send=True)
        self.service.accept_quote(quote.id)
        invoice = self.service.convert_quote(quote.id, TODAY)
        invoice = self.service.issue_invoice(invoice.id, TODAY)
        self.assertEqual(invoice.number, "INV-2026-0001")
        # Gross 21600 (see conversion hand check).
        summary = self.service.summary(invoice.id, TODAY)
        self.assertEqual(summary.balance_cents, 21600)
        self.assertEqual(summary.derived_status, "issued")

        self.service.record_payment(
            invoice.id, 10000, "card", "2026-06-16"
        )
        summary = self.service.summary(invoice.id, TODAY)
        self.assertEqual(summary.paid_cents, 10000)
        self.assertEqual(summary.balance_cents, 11600)
        self.assertEqual(summary.derived_status, "partially_paid")

        # Credit: 1 x 5000, 20% tax -> net 5000, tax 1000, gross 6000.
        credit = self.service.create_document(
            "credit_note", client.id,
            [line(unit_price_cents=5000, tax_bps=2000)],
            source_document_id=invoice.id,
        )
        credit = self.service.issue_credit_note(credit.id, TODAY)
        self.assertEqual(credit.number, "CRN-2026-0001")
        summary = self.service.summary(invoice.id, TODAY)
        self.assertEqual(summary.credited_cents, 6000)
        self.assertEqual(summary.balance_cents, 5600)
        self.assertEqual(summary.derived_status, "partially_paid")

        self.service.record_payment(
            invoice.id, 5600, "bank_transfer", "2026-06-20"
        )
        summary = self.service.summary(invoice.id, TODAY)
        self.assertEqual(summary.balance_cents, 0)
        self.assertEqual(summary.derived_status, "paid")
        self.assertFalse(summary.overdue)

    def test_issue_due_date_from_payment_terms(self):
        client = self.make_client(terms=14)
        document = self.service.create_document(
            "invoice", client.id, [line()]
        )
        issued = self.service.issue_invoice(document.id, "2026-06-01")
        self.assertEqual(issued.issue_date, "2026-06-01")
        self.assertEqual(issued.due_date, "2026-06-15")

    def test_issue_due_date_explicit_argument_wins(self):
        client = self.make_client(terms=14)
        document = self.service.create_document(
            "invoice", client.id, [line()], due_date="2026-07-01"
        )
        issued = self.service.issue_invoice(
            document.id, "2026-06-01", due_date="2026-08-01"
        )
        self.assertEqual(issued.due_date, "2026-08-01")

    def test_issue_keeps_existing_due_date(self):
        client = self.make_client()
        document = self.service.create_document(
            "invoice", client.id, [line()],
            issue_date="2026-06-01", due_date="2026-07-10",
        )
        issued = self.service.issue_invoice(document.id, TODAY)
        self.assertEqual(issued.issue_date, "2026-06-01")
        self.assertEqual(issued.due_date, "2026-07-10")

    def test_invoice_numbers_are_sequential(self):
        client = self.make_client()
        first = self.make_invoice(client)
        second = self.make_invoice(client)
        self.assertEqual(first.number, "INV-2026-0001")
        self.assertEqual(second.number, "INV-2026-0002")

    def test_number_year_follows_issue_date(self):
        client = self.make_client()
        document = self.service.create_document(
            "invoice", client.id, [line()],
            issue_date="2025-12-20", due_date="2026-01-19",
        )
        issued = self.service.issue_invoice(document.id, TODAY)
        self.assertEqual(issued.number, "INV-2025-0001")

    def test_issue_non_draft_rejected(self):
        client = self.make_client()
        invoice = self.make_invoice(client)
        with self.assertRaises(InvalidTransitionError):
            self.service.issue_invoice(invoice.id, TODAY)

    def test_overpayment_rejected_and_balance_unchanged(self):
        client = self.make_client()
        invoice = self.make_invoice(client, cents=10000)
        self.service.record_payment(invoice.id, 4000, "cash", TODAY)
        with self.assertRaises(ValidationError):
            self.service.record_payment(invoice.id, 6001, "cash", TODAY)
        summary = self.service.summary(invoice.id, TODAY)
        self.assertEqual(summary.paid_cents, 4000)
        self.assertEqual(summary.balance_cents, 6000)

    def test_payment_after_credit_capped_by_balance(self):
        client = self.make_client()
        invoice = self.make_invoice(client, cents=10000)
        credit = self.service.create_document(
            "credit_note", client.id,
            [line(unit_price_cents=7000)],
            source_document_id=invoice.id,
        )
        self.service.issue_credit_note(credit.id, TODAY)
        with self.assertRaises(ValidationError):
            self.service.record_payment(invoice.id, 3001, "cash", TODAY)
        self.service.record_payment(invoice.id, 3000, "cash", TODAY)
        summary = self.service.summary(invoice.id, TODAY)
        self.assertEqual(summary.derived_status, "paid")

    def test_payment_on_draft_rejected(self):
        client = self.make_client()
        draft = self.make_invoice(client, issue=False)
        with self.assertRaises(InvalidTransitionError):
            self.service.record_payment(draft.id, 100, "cash", TODAY)

    def test_payment_on_quote_rejected(self):
        client = self.make_client()
        quote = self.make_quote(client, send=True)
        with self.assertRaises(InvalidTransitionError):
            self.service.record_payment(quote.id, 100, "cash", TODAY)

    def test_payment_bool_and_zero_amount_rejected(self):
        client = self.make_client()
        invoice = self.make_invoice(client)
        with self.assertRaises(ValidationError):
            self.service.record_payment(invoice.id, True, "cash", TODAY)
        with self.assertRaises(ValidationError):
            self.service.record_payment(invoice.id, 0, "cash", TODAY)

    def test_payment_invalid_method_rejected(self):
        client = self.make_client()
        invoice = self.make_invoice(client)
        with self.assertRaises(ValidationError):
            self.service.record_payment(invoice.id, 100, "barter", TODAY)

    def test_credit_exceeding_invoice_rejected_at_issue(self):
        client = self.make_client()
        invoice = self.make_invoice(client, cents=10000)
        credit = self.service.create_document(
            "credit_note", client.id,
            [line(unit_price_cents=10001)],
            source_document_id=invoice.id,
        )
        with self.assertRaises(ValidationError):
            self.service.issue_credit_note(credit.id, TODAY)
        # The failed issue leaves the credit as a draft.
        self.assertEqual(
            self.store.get_document(credit.id).status, "draft"
        )

    def test_cumulative_credits_capped(self):
        client = self.make_client()
        invoice = self.make_invoice(client, cents=10000)
        first = self.service.create_document(
            "credit_note", client.id,
            [line(unit_price_cents=6000)],
            source_document_id=invoice.id,
        )
        self.service.issue_credit_note(first.id, TODAY)
        second = self.service.create_document(
            "credit_note", client.id,
            [line(unit_price_cents=4001)],
            source_document_id=invoice.id,
        )
        with self.assertRaises(ValidationError):
            self.service.issue_credit_note(second.id, TODAY)
        exact = self.service.create_document(
            "credit_note", client.id,
            [line(unit_price_cents=4000)],
            source_document_id=invoice.id,
        )
        self.service.issue_credit_note(exact.id, TODAY)
        summary = self.service.summary(invoice.id, TODAY)
        self.assertEqual(summary.balance_cents, 0)
        self.assertEqual(summary.derived_status, "paid")

    def test_void_credit_note_frees_balance(self):
        client = self.make_client()
        invoice = self.make_invoice(client, cents=10000)
        credit = self.service.create_document(
            "credit_note", client.id,
            [line(unit_price_cents=10000)],
            source_document_id=invoice.id,
        )
        self.service.issue_credit_note(credit.id, TODAY)
        self.assertEqual(
            self.service.summary(invoice.id, TODAY).balance_cents, 0
        )
        self.service.void_document(credit.id)
        summary = self.service.summary(invoice.id, TODAY)
        self.assertEqual(summary.credited_cents, 0)
        self.assertEqual(summary.balance_cents, 10000)

    def test_void_issued_invoice_without_payments(self):
        client = self.make_client()
        invoice = self.make_invoice(client)
        voided = self.service.void_document(invoice.id)
        self.assertEqual(voided.status, "void")

    def test_void_invoice_with_payment_rejected(self):
        client = self.make_client()
        invoice = self.make_invoice(client)
        self.service.record_payment(invoice.id, 100, "cash", TODAY)
        with self.assertRaises(InvalidTransitionError):
            self.service.void_document(invoice.id)

    def test_void_invoice_with_issued_credit_rejected(self):
        client = self.make_client()
        invoice = self.make_invoice(client)
        credit = self.service.create_document(
            "credit_note", client.id, [line(unit_price_cents=100)],
            source_document_id=invoice.id,
        )
        self.service.issue_credit_note(credit.id, TODAY)
        with self.assertRaises(InvalidTransitionError):
            self.service.void_document(invoice.id)

    def test_void_sent_quote(self):
        client = self.make_client()
        quote = self.make_quote(client, send=True)
        self.assertEqual(
            self.service.void_document(quote.id).status, "void"
        )

    def test_void_draft_and_accepted_quote_rejected(self):
        client = self.make_client()
        draft = self.make_invoice(client, issue=False)
        with self.assertRaises(InvalidTransitionError):
            self.service.void_document(draft.id)
        quote = self.make_quote(client, send=True)
        self.service.accept_quote(quote.id)
        with self.assertRaises(InvalidTransitionError):
            self.service.void_document(quote.id)

    def test_delete_payment_restores_balance(self):
        client = self.make_client()
        invoice = self.make_invoice(client, cents=10000)
        payment = self.service.record_payment(
            invoice.id, 10000, "cash", TODAY
        )
        self.assertEqual(
            self.service.summary(invoice.id, TODAY).derived_status,
            "paid",
        )
        self.service.delete_payment(payment.id)
        summary = self.service.summary(invoice.id, TODAY)
        self.assertEqual(summary.paid_cents, 0)
        self.assertEqual(summary.balance_cents, 10000)

    def test_delete_unknown_payment(self):
        with self.assertRaises(NotFoundError):
            self.service.delete_payment(9999)

    def test_derived_overdue_unpaid(self):
        client = self.make_client()
        invoice = self.make_invoice(
            client, issue_date="2026-05-01", due_date="2026-05-31"
        )
        summary = self.service.summary(invoice.id, TODAY)
        self.assertEqual(summary.derived_status, "overdue")
        self.assertTrue(summary.overdue)

    def test_derived_partially_paid_and_overdue_flag(self):
        client = self.make_client()
        invoice = self.make_invoice(
            client, issue_date="2026-05-01", due_date="2026-05-31"
        )
        self.service.record_payment(invoice.id, 100, "cash", TODAY)
        summary = self.service.summary(invoice.id, TODAY)
        self.assertEqual(summary.derived_status, "partially_paid")
        self.assertTrue(summary.overdue)

    def test_due_today_is_not_overdue(self):
        client = self.make_client()
        invoice = self.make_invoice(
            client, issue_date="2026-05-16", due_date=TODAY
        )
        summary = self.service.summary(invoice.id, TODAY)
        self.assertEqual(summary.derived_status, "issued")
        self.assertFalse(summary.overdue)

    def test_summary_quote_has_no_payments_or_credits(self):
        client = self.make_client()
        quote = self.make_quote(client, send=True)
        summary = self.service.summary(quote.id, TODAY)
        self.assertEqual(summary.paid_cents, 0)
        self.assertEqual(summary.credited_cents, 0)
        self.assertEqual(summary.gross_cents, 21600)
        self.assertEqual(summary.derived_status, "sent")


class TestRecurring(ServiceTestCase):
    def make_template(self, client, frequency="monthly",
                      next_run="2026-01-31", cents=4900):
        return self.service.create_template(
            client.id,
            "Monthly plan",
            frequency,
            next_run,
            [line(description="Plan", unit_price_cents=cents,
                  tax_bps=1000)],
            payment_terms_days=14,
        )

    def test_monthly_generation_across_months(self):
        client = self.make_client()
        template = self.make_template(client)
        generated = self.service.generate_due("2026-04-15")
        # Jan 31 -> Feb 28 (clamped) -> Mar 28 -> Apr 28 (future).
        self.assertEqual(
            [doc.period_start for doc in generated],
            ["2026-01-31", "2026-02-28", "2026-03-28"],
        )
        for document in generated:
            self.assertEqual(document.status, "draft")
            self.assertEqual(document.kind, "invoice")
            self.assertEqual(
                document.recurring_template_id, template.id
            )
            # 4900 + 10% tax = 5390.
            summary = self.service.summary(document.id, TODAY)
            self.assertEqual(summary.gross_cents, 5390)
        refreshed = self.store.get_template(template.id)
        self.assertEqual(refreshed.next_run, "2026-04-28")

    def test_weekly_generation(self):
        client = self.make_client()
        self.make_template(client, frequency="weekly",
                           next_run="2026-06-01")
        generated = self.service.generate_due("2026-06-15")
        self.assertEqual(
            [doc.period_start for doc in generated],
            ["2026-06-01", "2026-06-08", "2026-06-15"],
        )

    def test_generation_capped_at_24_periods(self):
        client = self.make_client()
        template = self.make_template(
            client, frequency="weekly", next_run="2025-01-06"
        )
        generated = self.service.generate_due(TODAY)
        self.assertEqual(len(generated), 24)
        # next_run advanced by exactly the capped 24 weeks.
        refreshed = self.store.get_template(template.id)
        self.assertEqual(refreshed.next_run, "2025-06-23")
        # A later call continues from where the cap stopped.
        more = self.service.generate_due(TODAY)
        self.assertEqual(len(more), 24)
        self.assertEqual(more[0].period_start, "2025-06-23")

    def test_generation_idempotent_rerun(self):
        client = self.make_client()
        self.make_template(client, next_run="2026-05-01")
        first = self.service.generate_due(TODAY)
        self.assertEqual(len(first), 2)  # May 1 and Jun 1
        second = self.service.generate_due(TODAY)
        self.assertEqual(second, [])
        invoices = self.store.list_documents(kind="invoice")
        self.assertEqual(len(invoices), 2)

    def test_future_template_generates_nothing(self):
        client = self.make_client()
        self.make_template(client, next_run="2026-07-01")
        self.assertEqual(self.service.generate_due(TODAY), [])

    def test_inactive_template_generates_nothing(self):
        client = self.make_client()
        template = self.make_template(client, next_run="2026-06-01")
        self.store.update_template(replace(template, active=False))
        self.assertEqual(self.service.generate_due(TODAY), [])


class TestSeedAndDashboard(ServiceTestCase):
    def test_seed_demo_creates_labelled_fictional_data(self):
        result = self.service.seed_demo(TODAY)
        self.assertTrue(result["seeded"])
        clients = self.store.list_clients()
        self.assertEqual(len(clients), 2)
        self.assertTrue(
            any(c.tax_id == "DEMO-0001" for c in clients)
        )
        self.assertTrue(
            all("fictional" in c.name for c in clients)
        )
        data = self.service.dashboard(TODAY)
        self.assertEqual(data["clients"], 2)
        self.assertEqual(data["items"], 2)
        self.assertEqual(data["open_quotes"], 1)
        self.assertEqual(data["issued_invoices"], 2)
        self.assertEqual(data["active_templates"], 1)
        self.assertEqual(data["overdue_count"], 1)
        # Invoice: 10 x 15000 x 1.10 = 165000, paid 50000 -> 115000.
        # Overdue: 2 x 4900 x 1.10 = 10780. Total 125780.
        self.assertEqual(
            data["outstanding_by_currency"], {"USD": 125780}
        )
        self.assertEqual(
            data["overdue_by_currency"], {"USD": 10780}
        )
        self.assertEqual(
            data["paid_this_month_by_currency"], {"USD": 50000}
        )

    def test_seed_demo_idempotent(self):
        first = self.service.seed_demo(TODAY)
        self.assertTrue(first["seeded"])
        counts_before = (
            len(self.store.list_clients()),
            len(self.store.list_items()),
            len(self.store.list_documents()),
            len(self.store.list_templates()),
        )
        second = self.service.seed_demo(TODAY)
        self.assertFalse(second["seeded"])
        self.assertTrue(second["already_seeded"])
        counts_after = (
            len(self.store.list_clients()),
            len(self.store.list_items()),
            len(self.store.list_documents()),
            len(self.store.list_templates()),
        )
        self.assertEqual(counts_before, counts_after)

    def test_dashboard_exact_keys(self):
        data = self.service.dashboard(TODAY)
        self.assertEqual(
            set(data),
            {
                "clients",
                "items",
                "open_quotes",
                "issued_invoices",
                "outstanding_by_currency",
                "overdue_count",
                "overdue_by_currency",
                "paid_this_month_by_currency",
                "draft_count",
                "active_templates",
            },
        )

    def test_dashboard_never_sums_across_currencies(self):
        client = self.make_client()
        self.make_invoice(client, cents=10000, currency="USD")
        self.make_invoice(client, cents=10000, currency="EUR")
        data = self.service.dashboard(TODAY)
        self.assertEqual(
            data["outstanding_by_currency"],
            {"USD": 10000, "EUR": 10000},
        )

    def test_dashboard_paid_this_month_only(self):
        client = self.make_client()
        invoice = self.make_invoice(
            client, cents=100000,
            issue_date="2026-04-01", due_date="2026-12-01",
        )
        self.service.record_payment(
            invoice.id, 10000, "cash", "2026-05-31"
        )
        self.service.record_payment(
            invoice.id, 20000, "cash", "2026-06-01"
        )
        data = self.service.dashboard(TODAY)
        self.assertEqual(
            data["paid_this_month_by_currency"], {"USD": 20000}
        )


class TestFormatAndEscape(unittest.TestCase):
    def test_format_money(self):
        self.assertEqual(format_money(123456, "USD"), "USD 1,234.56")
        self.assertEqual(format_money(-123456, "USD"), "-USD 1,234.56")
        self.assertEqual(format_money(0, "EUR"), "EUR 0.00")
        self.assertEqual(format_money(5, "EUR"), "EUR 0.05")
        self.assertEqual(format_money(100000000, "ILS"), "ILS 1,000,000.00")

    def test_format_money_rejects_bad_input(self):
        with self.assertRaises(ValidationError):
            format_money(True, "USD")
        with self.assertRaises(ValidationError):
            format_money(100, "usd")
        with self.assertRaises(ValidationError):
            format_money(100, "US")

    def test_escape_markdown_injection(self):
        raw = "[click](https://example.invalid) <script> | pipe"
        escaped = escape_markdown(raw)
        self.assertIn("\\[click\\]", escaped)
        self.assertIn("\\<script\\>", escaped)
        self.assertIn("\\|", escaped)
        self.assertNotIn("[click](", escaped)
        self.assertNotIn("<script>", escaped)

    def test_escape_markdown_flattens_newlines(self):
        self.assertEqual(
            escape_markdown("first\n# heading\r\nsecond"),
            "first \\# heading second",
        )


class TestReports(ServiceTestCase):
    def test_aging_buckets_at_boundaries(self):
        client = self.make_client()
        # Today is 2026-06-15. Due dates chosen for exact day counts:
        # 2026-06-15 -> 0 (current), 2026-05-16 -> 30,
        # 2026-05-15 -> 31, 2026-04-16 -> 60, 2026-04-15 -> 61,
        # 2026-03-17 -> 90, 2026-03-16 -> 91.
        cases = [
            ("2026-06-15", 10000),
            ("2026-05-16", 20000),
            ("2026-05-15", 40000),
            ("2026-04-16", 80000),
            ("2026-04-15", 160000),
            ("2026-03-17", 320000),
            ("2026-03-16", 640000),
        ]
        for due, cents in cases:
            self.make_invoice(
                client, cents=cents,
                issue_date="2026-01-01", due_date=due,
            )
        text = reports.aging_report(self.service, TODAY)
        # current 100.00; 1-30: 200.00; 31-60: 400+800=1,200.00;
        # 61-90: 1,600+3,200=4,800.00; 91+: 6,400.00; total 12,700.00.
        self.assertIn(
            "| USD | USD 100.00 | USD 200.00 | USD 1,200.00 | "
            "USD 4,800.00 | USD 6,400.00 | USD 12,700.00 |",
            text,
        )

    def test_aging_never_sums_across_currencies(self):
        client = self.make_client()
        self.make_invoice(client, cents=10000, currency="USD",
                          issue_date="2026-01-01",
                          due_date="2026-06-15")
        self.make_invoice(client, cents=10000, currency="EUR",
                          issue_date="2026-01-01",
                          due_date="2026-06-15")
        text = reports.aging_report(self.service, TODAY)
        self.assertIn("| USD | USD 100.00 |", text)
        self.assertIn("| EUR | EUR 100.00 |", text)
        self.assertNotIn("USD 200.00", text)
        self.assertNotIn("EUR 200.00", text)

    def test_dunning_stages_at_boundaries(self):
        client = self.make_client()
        # Days overdue relative to 2026-06-15.
        cases = [
            ("2026-06-08", "gentle reminder"),   # 7 days
            ("2026-06-07", "firm reminder"),     # 8 days
            ("2026-05-16", "firm reminder"),     # 30 days
            ("2026-05-15", "final notice"),      # 31 days
        ]
        numbers = {}
        for due, stage in cases:
            invoice = self.make_invoice(
                client, cents=10000,
                issue_date="2026-01-01", due_date=due,
            )
            numbers[invoice.number] = stage
        text = reports.dunning_report(self.service, TODAY)
        for row in text.splitlines():
            for number, stage in numbers.items():
                if number in row:
                    self.assertIn(stage, row)

    def test_dunning_excludes_current_and_paid(self):
        client = self.make_client()
        current = self.make_invoice(client, due_date="2026-07-01")
        paid = self.make_invoice(
            client, issue_date="2026-05-01", due_date="2026-05-31"
        )
        self.service.record_payment(paid.id, 10000, "cash", TODAY)
        text = reports.dunning_report(self.service, TODAY)
        self.assertIn("No overdue invoices.", text)
        self.assertNotIn(current.number, text)
        self.assertNotIn(paid.number, text)

    def test_revenue_report_with_credits_and_payments(self):
        client = self.make_client()
        january = self.make_invoice(
            client, cents=100000,
            issue_date="2026-01-10", due_date="2026-02-09",
        )
        credit = self.service.create_document(
            "credit_note", client.id,
            [line(unit_price_cents=20000)],
            issue_date="2026-01-20",
            source_document_id=january.id,
        )
        self.service.issue_credit_note(credit.id, "2026-01-20")
        self.make_invoice(
            client, cents=50000,
            issue_date="2026-02-05", due_date="2026-03-07",
        )
        self.service.record_payment(
            january.id, 30000, "cash", "2026-01-25"
        )
        self.service.record_payment(
            january.id, 10000, "cash", "2026-02-10"
        )
        text = reports.revenue_report(self.service, 2026)
        # January invoiced net of credit: 1000.00 - 200.00 = 800.00.
        self.assertIn(
            "| 2026-01 | USD | USD 800.00 | USD 300.00 |", text
        )
        self.assertIn(
            "| 2026-02 | USD | USD 500.00 | USD 100.00 |", text
        )

    def test_revenue_report_multi_currency(self):
        client = self.make_client()
        self.make_invoice(client, cents=10000, currency="USD",
                          issue_date="2026-03-01",
                          due_date="2026-03-31")
        self.make_invoice(client, cents=10000, currency="EUR",
                          issue_date="2026-03-01",
                          due_date="2026-03-31")
        text = reports.revenue_report(self.service, 2026)
        self.assertIn("| 2026-03 | EUR | EUR 100.00 |", text)
        self.assertIn("| 2026-03 | USD | USD 100.00 |", text)
        self.assertNotIn("200.00", text)

    def test_tax_report_with_credits(self):
        client = self.make_client()
        # Net 100000, 10% tax = 10000, gross 110000.
        invoice = self.make_invoice(
            client, cents=100000, tax_bps=1000,
            issue_date="2026-01-10", due_date="2026-02-09",
        )
        # Credit net 20000, tax 2000, gross 22000.
        credit = self.service.create_document(
            "credit_note", client.id,
            [line(unit_price_cents=20000, tax_bps=1000)],
            issue_date="2026-01-20",
            source_document_id=invoice.id,
        )
        self.service.issue_credit_note(credit.id, "2026-01-20")
        text = reports.tax_report(self.service, 2026)
        # Net 800.00, tax 80.00, gross 880.00.
        self.assertIn(
            "| 2026-01 | USD | USD 800.00 | USD 80.00 | USD 880.00 |",
            text,
        )

    def test_client_statement(self):
        client = self.make_client()
        other = self.make_client("Other Example")
        invoice = self.make_invoice(client, cents=10000)
        self.make_invoice(other, cents=77700)
        self.service.record_payment(
            invoice.id, 2500, "card", TODAY, reference="REF-1"
        )
        text = reports.client_statement(self.service, client.id, TODAY)
        self.assertIn("Acme Example", text)
        self.assertIn(invoice.number, text)
        self.assertIn("USD 75.00", text)  # outstanding balance
        self.assertNotIn("777.00", text)

    def test_client_statement_unknown_client(self):
        with self.assertRaises(NotFoundError):
            reports.client_statement(self.service, 9999, TODAY)

    def test_document_report_lines_and_totals(self):
        client = self.make_client()
        invoice = self.make_invoice(
            client, cents=100000, tax_bps=1000
        )
        text = reports.document_report(self.service, invoice.id, TODAY)
        self.assertIn(f"# Invoice {invoice.number}", text)
        self.assertIn("Net: USD 1,000.00", text)
        self.assertIn("Tax: USD 100.00", text)
        self.assertIn("Gross: USD 1,100.00", text)
        self.assertIn("Balance: USD 1,100.00", text)

    def test_document_report_unknown_document(self):
        with self.assertRaises(NotFoundError):
            reports.document_report(self.service, 9999, TODAY)

    def test_dashboard_report(self):
        client = self.make_client()
        self.make_invoice(client, cents=10000)
        text = reports.dashboard_report(self.service, TODAY)
        self.assertIn("# Dashboard", text)
        self.assertIn("| Clients | 1 |", text)
        self.assertIn("USD 100.00", text)

    def test_markdown_injection_in_client_name_escaped(self):
        evil = self.make_client(
            "[click](https://example.invalid) <b>bold</b> | x"
        )
        invoice = self.make_invoice(
            evil, issue_date="2026-05-01", due_date="2026-05-31"
        )
        for text in (
            reports.aging_report(self.service, TODAY),
            reports.dunning_report(self.service, TODAY),
            reports.client_statement(self.service, evil.id, TODAY),
            reports.document_report(self.service, invoice.id, TODAY),
        ):
            self.assertIn("\\[click\\]", text)
            self.assertIn("\\<b\\>", text)
            self.assertNotIn("[click](", text)
            self.assertNotIn("<b>bold</b>", text)

    def test_empty_reports(self):
        self.assertIn(
            "No outstanding invoices.",
            reports.aging_report(self.service, TODAY),
        )
        self.assertIn(
            "No overdue invoices.",
            reports.dunning_report(self.service, TODAY),
        )
        self.assertIn(
            "No revenue activity",
            reports.revenue_report(self.service, 2026),
        )
        self.assertIn(
            "No taxable activity",
            reports.tax_report(self.service, 2026),
        )


if __name__ == "__main__":
    unittest.main()
