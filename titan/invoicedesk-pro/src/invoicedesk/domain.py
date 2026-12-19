"""Domain model and validation for InvoiceDesk Pro.

All domain objects are frozen dataclasses that validate and normalize
their fields in ``__post_init__``, raising :class:`ValidationError`
with an English message on any problem.  Money is integer cents,
rates are integer basis points (10000 = 100%), and quantities are
integer units.  Dates are ISO ``YYYY-MM-DD`` strings; timestamps are
ISO-8601 UTC strings.

Conventions enforced here (see docs/SPEC.md section 1):

- ``bool`` is never accepted where ``int`` is required, and numbers
  are never coerced from strings.
- Text fields reject control characters and bidi/format characters
  (U+202A-U+202E, U+2066-U+2069, U+200E, U+200F, U+FEFF) and are
  stripped and length-bounded.
- Names/titles/descriptions: 1-200 chars after strip.  Notes: 0-2000.
- Email is optional; when present it must have a simple
  ``local@domain.tld`` shape and be at most 254 chars.
- Currency codes are exactly three uppercase ASCII letters.
"""

from __future__ import annotations

import calendar
import re
from dataclasses import dataclass
from datetime import date, datetime, timedelta

from .errors import ValidationError

__all__ = [
    "Client",
    "CatalogItem",
    "LineInput",
    "DocumentLine",
    "Document",
    "Payment",
    "RecurringTemplate",
    "RecurringLine",
    "validate_text",
    "validate_int",
    "validate_date",
    "validate_currency",
    "validate_email",
    "compute_line",
    "add_period",
    "DOCUMENT_KINDS",
    "DOCUMENT_STATUSES",
    "PAYMENT_METHODS",
    "FREQUENCIES",
    "NUMBER_PREFIXES",
]

DOCUMENT_KINDS = frozenset({"quote", "invoice", "credit_note"})
DOCUMENT_STATUSES = frozenset(
    {"draft", "sent", "accepted", "rejected", "expired", "issued", "void"}
)
PAYMENT_METHODS = frozenset({"cash", "card", "bank_transfer", "check", "other"})
FREQUENCIES = frozenset({"weekly", "monthly"})
NUMBER_PREFIXES = {"quote": "QTE", "invoice": "INV", "credit_note": "CRN"}

MAX_CENTS = 10**12
MAX_QUANTITY = 1_000_000
MAX_BPS = 10_000
_MAX_ID = 2**63 - 1

# Bidi control / format characters that must never appear in text
# fields: they can visually reorder rendered text (spoofing risk).
_FORBIDDEN_FORMAT_CHARS = frozenset(
    chr(code)
    for code in (
        list(range(0x202A, 0x202F))  # U+202A..U+202E
        + list(range(0x2066, 0x206A))  # U+2066..U+2069
        + [0x200E, 0x200F, 0xFEFF]
    )
)

_DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
_TIMESTAMP_RE = re.compile(
    r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(\.\d{1,6})?(Z|\+00:00)$"
)
_CURRENCY_RE = re.compile(r"^[A-Z]{3}$")
_SKU_RE = re.compile(r"^[A-Za-z0-9._-]+$")
_NUMBER_RE = re.compile(r"^(INV|QTE|CRN)-(\d{4})-(\d{4,})$")
_EMAIL_RE = re.compile(
    r"^[A-Za-z0-9.!#$%&'*+/=?^_`{|}~-]+"
    r"@[A-Za-z0-9](?:[A-Za-z0-9-]*[A-Za-z0-9])?"
    r"(?:\.[A-Za-z0-9](?:[A-Za-z0-9-]*[A-Za-z0-9])?)*"
    r"\.[A-Za-z]{2,}$"
)


# ---------------------------------------------------------------------------
# Validation helpers
# ---------------------------------------------------------------------------


def validate_text(value, field, *, min_len, max_len) -> str:
    """Validate and return ``value`` stripped of surrounding whitespace.

    Raises :class:`ValidationError` if ``value`` is not a string,
    contains control or bidi/format characters, or its stripped
    length is outside ``[min_len, max_len]``.
    """
    if not isinstance(value, str):
        raise ValidationError(f"{field} must be text.")
    for char in value:
        code = ord(char)
        # C0 and C1 control characters (including tab/newline/CR and
        # DEL) are rejected outright; so are bidi/format characters.
        if code < 0x20 or 0x7F <= code <= 0x9F or char in _FORBIDDEN_FORMAT_CHARS:
            raise ValidationError(
                f"{field} must not contain control or formatting characters."
            )
    stripped = value.strip()
    if len(stripped) < min_len:
        raise ValidationError(f"{field} must be at least {min_len} characters.")
    if len(stripped) > max_len:
        raise ValidationError(f"{field} must be at most {max_len} characters.")
    return stripped


def validate_int(value, field, *, min_value, max_value) -> int:
    """Validate that ``value`` is an int within bounds and return it.

    ``bool`` is rejected even though it is a subclass of ``int``, and
    strings/floats are never coerced.
    """
    if isinstance(value, bool) or not isinstance(value, int):
        raise ValidationError(f"{field} must be a whole number.")
    if value < min_value or value > max_value:
        raise ValidationError(
            f"{field} must be between {min_value} and {max_value}."
        )
    return value


def validate_date(value, field, *, allow_empty=False) -> str:
    """Validate an ISO ``YYYY-MM-DD`` date string and return it.

    With ``allow_empty=True`` the empty string is accepted and
    returned unchanged (used for dates that are not applicable).
    Impossible dates such as ``2026-02-30`` are rejected.
    """
    if not isinstance(value, str):
        raise ValidationError(f"{field} must be a date in YYYY-MM-DD format.")
    if value == "":
        if allow_empty:
            return ""
        raise ValidationError(f"{field} is required (YYYY-MM-DD).")
    if not _DATE_RE.match(value):
        raise ValidationError(f"{field} must be a date in YYYY-MM-DD format.")
    try:
        date(int(value[0:4]), int(value[5:7]), int(value[8:10]))
    except ValueError:
        raise ValidationError(f"{field} is not a real calendar date.") from None
    return value


def validate_currency(value, field="currency") -> str:
    """Validate a three-letter uppercase ASCII currency code."""
    if not isinstance(value, str) or not _CURRENCY_RE.match(value):
        raise ValidationError(
            f"{field} must be exactly three uppercase letters, for example USD."
        )
    return value


def validate_email(value, field="email") -> str:
    """Validate an optional email address; empty string means none."""
    cleaned = validate_text(value, field, min_len=0, max_len=254)
    if cleaned == "":
        return ""
    if ".." in cleaned or not _EMAIL_RE.match(cleaned):
        raise ValidationError(f"{field} must look like name@example.com.")
    return cleaned


def _validate_id(value, field, *, allow_none):
    """Validate a record id: None (unsaved) or a positive integer."""
    if value is None:
        if allow_none:
            return None
        raise ValidationError(f"{field} is required.")
    return validate_int(value, field, min_value=1, max_value=_MAX_ID)


def _validate_bool(value, field) -> bool:
    if not isinstance(value, bool):
        raise ValidationError(f"{field} must be true or false.")
    return value


def _validate_choice(value, field, choices) -> str:
    if not isinstance(value, str) or value not in choices:
        options = ", ".join(sorted(choices))
        raise ValidationError(f"{field} must be one of: {options}.")
    return value


def _validate_timestamp(value, field) -> str:
    """Validate an optional ISO-8601 UTC timestamp (empty allowed)."""
    if not isinstance(value, str):
        raise ValidationError(f"{field} must be an ISO-8601 UTC timestamp.")
    if value == "":
        return ""
    if not _TIMESTAMP_RE.match(value):
        raise ValidationError(f"{field} must be an ISO-8601 UTC timestamp.")
    try:
        datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        raise ValidationError(f"{field} is not a real timestamp.") from None
    return value


def _set(obj, field, value) -> None:
    """Assign to a frozen dataclass field during __post_init__."""
    object.__setattr__(obj, field, value)


# ---------------------------------------------------------------------------
# Domain objects
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class Client:
    """A customer that documents are issued to."""

    id: int | None = None
    name: str = ""
    email: str = ""
    phone: str = ""
    address: str = ""
    tax_id: str = ""
    payment_terms_days: int = 30
    notes: str = ""

    def __post_init__(self) -> None:
        _set(self, "id", _validate_id(self.id, "client id", allow_none=True))
        _set(self, "name", validate_text(self.name, "name", min_len=1, max_len=200))
        _set(self, "email", validate_email(self.email))
        _set(self, "phone", validate_text(self.phone, "phone", min_len=0, max_len=40))
        _set(
            self,
            "address",
            validate_text(self.address, "address", min_len=0, max_len=500),
        )
        _set(self, "tax_id", validate_text(self.tax_id, "tax_id", min_len=0, max_len=40))
        _set(
            self,
            "payment_terms_days",
            validate_int(
                self.payment_terms_days,
                "payment_terms_days",
                min_value=0,
                max_value=365,
            ),
        )
        _set(self, "notes", validate_text(self.notes, "notes", min_len=0, max_len=2000))


@dataclass(frozen=True)
class CatalogItem:
    """A reusable priced item that can be added to documents."""

    id: int | None = None
    sku: str = ""
    name: str = ""
    unit_price_cents: int = 0
    tax_bps: int = 0
    active: bool = True

    def __post_init__(self) -> None:
        _set(self, "id", _validate_id(self.id, "item id", allow_none=True))
        sku = validate_text(self.sku, "sku", min_len=1, max_len=64)
        if not _SKU_RE.match(sku):
            raise ValidationError(
                "sku may only contain letters, digits, dots, underscores, and hyphens."
            )
        _set(self, "sku", sku)
        _set(self, "name", validate_text(self.name, "name", min_len=1, max_len=200))
        _set(
            self,
            "unit_price_cents",
            validate_int(
                self.unit_price_cents,
                "unit_price_cents",
                min_value=0,
                max_value=MAX_CENTS,
            ),
        )
        _set(
            self,
            "tax_bps",
            validate_int(self.tax_bps, "tax_bps", min_value=0, max_value=MAX_BPS),
        )
        _set(self, "active", _validate_bool(self.active, "active"))


@dataclass(frozen=True)
class LineInput:
    """One line as supplied by a caller, before amounts are computed."""

    description: str = ""
    quantity: int = 1
    unit_price_cents: int = 0
    discount_bps: int = 0
    tax_bps: int = 0

    def __post_init__(self) -> None:
        _set(
            self,
            "description",
            validate_text(self.description, "description", min_len=1, max_len=200),
        )
        _set(
            self,
            "quantity",
            validate_int(
                self.quantity, "quantity", min_value=1, max_value=MAX_QUANTITY
            ),
        )
        _set(
            self,
            "unit_price_cents",
            validate_int(
                self.unit_price_cents,
                "unit_price_cents",
                min_value=0,
                max_value=MAX_CENTS,
            ),
        )
        _set(
            self,
            "discount_bps",
            validate_int(
                self.discount_bps, "discount_bps", min_value=0, max_value=MAX_BPS
            ),
        )
        _set(
            self,
            "tax_bps",
            validate_int(self.tax_bps, "tax_bps", min_value=0, max_value=MAX_BPS),
        )


@dataclass(frozen=True)
class DocumentLine:
    """A stored document line with computed net/tax/gross amounts."""

    id: int | None = None
    document_id: int | None = None
    position: int = 0
    description: str = ""
    quantity: int = 1
    unit_price_cents: int = 0
    discount_bps: int = 0
    tax_bps: int = 0
    net_cents: int = 0
    tax_cents: int = 0
    gross_cents: int = 0

    def __post_init__(self) -> None:
        _set(self, "id", _validate_id(self.id, "line id", allow_none=True))
        _set(
            self,
            "document_id",
            _validate_id(self.document_id, "document_id", allow_none=True),
        )
        _set(
            self,
            "position",
            validate_int(self.position, "position", min_value=0, max_value=_MAX_ID),
        )
        # Reuse LineInput validation for the shared fields.
        line = LineInput(
            description=self.description,
            quantity=self.quantity,
            unit_price_cents=self.unit_price_cents,
            discount_bps=self.discount_bps,
            tax_bps=self.tax_bps,
        )
        _set(self, "description", line.description)
        for field in ("net_cents", "tax_cents", "gross_cents"):
            _set(
                self,
                field,
                validate_int(
                    getattr(self, field), field, min_value=0, max_value=_MAX_ID
                ),
            )
        if self.gross_cents != self.net_cents + self.tax_cents:
            raise ValidationError("gross_cents must equal net_cents + tax_cents.")


@dataclass(frozen=True)
class Document:
    """A quote, invoice, or credit note.

    ``number`` is empty while the document is a draft; once sent or
    issued it looks like ``INV-2026-0001`` (``QTE-`` for quotes,
    ``CRN-`` for credit notes) with the prefix matching ``kind``.
    Paid/partially-paid/overdue are derived states and are never
    stored in ``status``.
    """

    id: int | None = None
    kind: str = "invoice"
    status: str = "draft"
    client_id: int | None = None
    number: str = ""
    currency: str = "USD"
    issue_date: str = ""
    due_date: str = ""
    valid_until: str = ""
    notes: str = ""
    source_document_id: int | None = None
    recurring_template_id: int | None = None
    period_start: str = ""
    created_at: str = ""
    updated_at: str = ""

    def __post_init__(self) -> None:
        _set(self, "id", _validate_id(self.id, "document id", allow_none=True))
        _set(self, "kind", _validate_choice(self.kind, "kind", DOCUMENT_KINDS))
        _set(self, "status", _validate_choice(self.status, "status", DOCUMENT_STATUSES))
        _set(
            self,
            "client_id",
            _validate_id(self.client_id, "client_id", allow_none=False),
        )
        number = validate_text(self.number, "number", min_len=0, max_len=32)
        if number != "":
            match = _NUMBER_RE.match(number)
            if not match:
                raise ValidationError(
                    "number must be empty or look like INV-2026-0001."
                )
            if match.group(1) != NUMBER_PREFIXES[self.kind]:
                raise ValidationError(
                    "number prefix does not match the document kind."
                )
        _set(self, "number", number)
        _set(self, "currency", validate_currency(self.currency))
        _set(
            self,
            "issue_date",
            validate_date(self.issue_date, "issue_date", allow_empty=True),
        )
        _set(self, "due_date", validate_date(self.due_date, "due_date", allow_empty=True))
        _set(
            self,
            "valid_until",
            validate_date(self.valid_until, "valid_until", allow_empty=True),
        )
        if self.issue_date and self.due_date and self.due_date < self.issue_date:
            raise ValidationError("due_date must not be before issue_date.")
        _set(self, "notes", validate_text(self.notes, "notes", min_len=0, max_len=2000))
        _set(
            self,
            "source_document_id",
            _validate_id(self.source_document_id, "source_document_id", allow_none=True),
        )
        _set(
            self,
            "recurring_template_id",
            _validate_id(
                self.recurring_template_id, "recurring_template_id", allow_none=True
            ),
        )
        _set(
            self,
            "period_start",
            validate_date(self.period_start, "period_start", allow_empty=True),
        )
        _set(self, "created_at", _validate_timestamp(self.created_at, "created_at"))
        _set(self, "updated_at", _validate_timestamp(self.updated_at, "updated_at"))


@dataclass(frozen=True)
class Payment:
    """A payment recorded against an issued invoice."""

    id: int | None = None
    document_id: int | None = None
    amount_cents: int = 0
    method: str = "other"
    paid_on: str = ""
    reference: str = ""

    def __post_init__(self) -> None:
        _set(self, "id", _validate_id(self.id, "payment id", allow_none=True))
        _set(
            self,
            "document_id",
            _validate_id(self.document_id, "document_id", allow_none=False),
        )
        _set(
            self,
            "amount_cents",
            validate_int(
                self.amount_cents, "amount_cents", min_value=1, max_value=MAX_CENTS
            ),
        )
        _set(self, "method", _validate_choice(self.method, "method", PAYMENT_METHODS))
        _set(self, "paid_on", validate_date(self.paid_on, "paid_on"))
        _set(
            self,
            "reference",
            validate_text(self.reference, "reference", min_len=0, max_len=200),
        )


@dataclass(frozen=True)
class RecurringTemplate:
    """A schedule that generates draft invoices periodically."""

    id: int | None = None
    client_id: int | None = None
    name: str = ""
    frequency: str = "monthly"
    next_run: str = ""
    currency: str = "USD"
    payment_terms_days: int = 30
    active: bool = True
    notes: str = ""

    def __post_init__(self) -> None:
        _set(self, "id", _validate_id(self.id, "template id", allow_none=True))
        _set(
            self,
            "client_id",
            _validate_id(self.client_id, "client_id", allow_none=False),
        )
        _set(self, "name", validate_text(self.name, "name", min_len=1, max_len=200))
        _set(
            self,
            "frequency",
            _validate_choice(self.frequency, "frequency", FREQUENCIES),
        )
        _set(self, "next_run", validate_date(self.next_run, "next_run"))
        _set(self, "currency", validate_currency(self.currency))
        _set(
            self,
            "payment_terms_days",
            validate_int(
                self.payment_terms_days,
                "payment_terms_days",
                min_value=0,
                max_value=365,
            ),
        )
        _set(self, "active", _validate_bool(self.active, "active"))
        _set(self, "notes", validate_text(self.notes, "notes", min_len=0, max_len=2000))


@dataclass(frozen=True)
class RecurringLine:
    """One line of a recurring template (amounts computed on use)."""

    id: int | None = None
    template_id: int | None = None
    position: int = 0
    description: str = ""
    quantity: int = 1
    unit_price_cents: int = 0
    discount_bps: int = 0
    tax_bps: int = 0

    def __post_init__(self) -> None:
        _set(self, "id", _validate_id(self.id, "line id", allow_none=True))
        _set(
            self,
            "template_id",
            _validate_id(self.template_id, "template_id", allow_none=True),
        )
        _set(
            self,
            "position",
            validate_int(self.position, "position", min_value=0, max_value=_MAX_ID),
        )
        line = LineInput(
            description=self.description,
            quantity=self.quantity,
            unit_price_cents=self.unit_price_cents,
            discount_bps=self.discount_bps,
            tax_bps=self.tax_bps,
        )
        _set(self, "description", line.description)


# ---------------------------------------------------------------------------
# Money and calendar helpers
# ---------------------------------------------------------------------------


def compute_line(line: LineInput) -> tuple[int, int, int]:
    """Return ``(net_cents, tax_cents, gross_cents)`` for a line.

    Discount is applied first, then tax on the discounted net.  Both
    steps round half-up to whole cents, per line::

        subtotal = quantity * unit_price_cents
        discount = half_up(subtotal * discount_bps / 10000)
        net      = subtotal - discount
        tax      = half_up(net * tax_bps / 10000)
        gross    = net + tax

    All inputs are non-negative, so half-up is ``(a * bps + 5000)
    // 10000`` in exact integer arithmetic (no floats anywhere).
    """
    if not isinstance(line, LineInput):
        raise ValidationError("compute_line requires a LineInput.")
    subtotal = line.quantity * line.unit_price_cents
    discount = (subtotal * line.discount_bps + 5000) // 10000
    net = subtotal - discount
    tax = (net * line.tax_bps + 5000) // 10000
    return net, tax, net + tax


def add_period(date_str: str, frequency: str) -> str:
    """Return the date one period after ``date_str`` (YYYY-MM-DD).

    Weekly adds seven days.  Monthly keeps the same day-of-month in
    the next month, clamped to that month's last day when needed
    (Jan 31 -> Feb 28, or Feb 29 in a leap year).  Clamping is not
    sticky: Feb 28 -> Mar 28, not Mar 31.
    """
    cleaned = validate_date(date_str, "date")
    _validate_choice(frequency, "frequency", FREQUENCIES)
    current = date(int(cleaned[0:4]), int(cleaned[5:7]), int(cleaned[8:10]))
    try:
        if frequency == "weekly":
            result = current + timedelta(days=7)
        else:
            year = current.year + (1 if current.month == 12 else 0)
            month = 1 if current.month == 12 else current.month + 1
            day = min(current.day, calendar.monthrange(year, month)[1])
            result = date(year, month, day)
    except (ValueError, OverflowError):
        raise ValidationError("date is out of the supported range.") from None
    return result.isoformat()
