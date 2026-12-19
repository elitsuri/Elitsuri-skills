"""Domain constants and validation helpers for RepairDesk Pro.

Pure functions only: no I/O, no database access. Money is integer cents
everywhere; dates are ISO ``YYYY-MM-DD`` strings; timestamps are ISO
seconds in UTC.

Bounds come from ``docs/SPEC.md``:

- money amounts: 0..100,000,000 cents per amount
- quantities: 1..100,000
- ``max_open_tickets``: 1..200 (default 20)
- ``warranty_days``: 0..3650 (default 90)
- text fields are length-capped and may not contain NUL/control chars
"""

from __future__ import annotations

import re
import unicodedata
from datetime import date, datetime, timedelta, timezone

from .errors import ValidationError

# --------------------------------------------------------------------------
# Bounds
# --------------------------------------------------------------------------

MAX_MONEY_CENTS = 100_000_000
MIN_QTY = 1
MAX_QTY = 100_000
MAX_STOCK_QTY = 100_000_000
MIN_MAX_OPEN_TICKETS = 1
MAX_MAX_OPEN_TICKETS = 200
DEFAULT_MAX_OPEN_TICKETS = 20
MIN_WARRANTY_DAYS = 0
MAX_WARRANTY_DAYS = 3650
DEFAULT_WARRANTY_DAYS = 90

MAX_ID = 9_223_372_036_854_775_807  # SQLite INTEGER (int64) maximum
MAX_FORMAT_CENTS = 10**30

MAX_NAME_LENGTH = 200
MAX_EMAIL_LENGTH = 254
MAX_PHONE_LENGTH = 50
MAX_SKU_LENGTH = 64
MAX_SERIAL_LENGTH = 128
MAX_KIND_LENGTH = 100
MAX_ISSUE_LENGTH = 2000
MAX_NOTE_LENGTH = 2000
MAX_DETAIL_LENGTH = 2000
MAX_TEXT_LENGTH = 2000

# --------------------------------------------------------------------------
# Enumerations and workflow
# --------------------------------------------------------------------------

PRIORITIES = ("low", "normal", "high", "urgent")
DEFAULT_PRIORITY = "normal"

STATUSES = (
    "received",
    "diagnosing",
    "awaiting_approval",
    "in_repair",
    "quality_check",
    "ready",
    "delivered",
    "cancelled",
)
TERMINAL_STATUSES = frozenset({"delivered", "cancelled"})
OPEN_STATUSES = tuple(s for s in STATUSES if s not in TERMINAL_STATUSES)

# Allowed ticket status transitions (see SPEC). Note that
# awaiting_approval -> in_repair additionally requires estimate approval;
# that precondition is enforced by the service layer, not here.
ALLOWED_TRANSITIONS: dict[str, frozenset[str]] = {
    "received": frozenset({"diagnosing", "cancelled"}),
    "diagnosing": frozenset({"awaiting_approval", "in_repair", "cancelled"}),
    "awaiting_approval": frozenset({"in_repair", "cancelled"}),
    "in_repair": frozenset({"quality_check", "awaiting_approval", "cancelled"}),
    "quality_check": frozenset({"ready", "in_repair", "cancelled"}),
    "ready": frozenset({"delivered", "in_repair"}),
    "delivered": frozenset(),
    "cancelled": frozenset(),
}

# Default due date offset in days from received_on, by priority.
DUE_DAYS_BY_PRIORITY = {
    "urgent": 1,
    "high": 3,
    "normal": 7,
    "low": 14,
}

PAYMENT_METHODS = ("cash", "card", "transfer", "other")

_EMAIL_RE = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")
_MONEY_RE = re.compile(r"^(\d+)(?:\.(\d{1,2}))?$")
_DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
_PHONE_RE = re.compile(r"^[+()\-.\s\d]+$")


# --------------------------------------------------------------------------
# Text
# --------------------------------------------------------------------------

def clean_text(
    value: object,
    field: str = "text",
    *,
    required: bool = False,
    max_length: int = MAX_TEXT_LENGTH,
) -> str:
    """Return ``value`` stripped, or raise :class:`ValidationError`.

    ``None`` is treated as empty for optional fields. Control characters
    (including NUL, tab, and newline) are rejected: all text fields in
    RepairDesk are single-line.
    """
    if value is None:
        if required:
            raise ValidationError(f"{field} is required", field=field)
        return ""
    if not isinstance(value, str):
        raise ValidationError(f"{field} must be text", field=field)
    cleaned = value.strip()
    if required and not cleaned:
        raise ValidationError(f"{field} is required", field=field)
    if len(cleaned) > max_length:
        raise ValidationError(
            f"{field} must be at most {max_length} characters", field=field
        )
    for char in cleaned:
        code = ord(char)
        if (
            unicodedata.category(char) in ("Cc", "Cs")
            or 0x202A <= code <= 0x202E  # bidi embedding/override controls
            or 0x2066 <= code <= 0x2069  # bidi isolate controls
            or code in (0x200E, 0x200F, 0xFEFF)  # LRM/RLM, BOM/ZWNBSP
        ):
            raise ValidationError(
                f"{field} must not contain control or "
                "bidirectional-format characters",
                field=field,
            )
    return cleaned


# Aliases: callers may reasonably reach for either name.
validate_text = clean_text
require_text = lambda value, field="text", max_length=MAX_TEXT_LENGTH: clean_text(  # noqa: E731
    value, field, required=True, max_length=max_length
)


def clean_email(value: object, field: str = "email", *, required: bool = False) -> str:
    """Validate an email address; empty is allowed unless ``required``.

    The address is returned as typed (case preserved); uniqueness checks
    are case-insensitive at the database level.
    """
    cleaned = clean_text(value, field, required=required, max_length=MAX_EMAIL_LENGTH)
    if not cleaned:
        return ""
    if not _EMAIL_RE.match(cleaned):
        raise ValidationError(f"{field} is not a valid email address", field=field)
    return cleaned


validate_email = clean_email


def clean_phone(value: object, field: str = "phone", *, required: bool = False) -> str:
    """Validate a phone number loosely: digits and ``+()-. `` only."""
    cleaned = clean_text(value, field, required=required, max_length=MAX_PHONE_LENGTH)
    if cleaned and not _PHONE_RE.match(cleaned):
        raise ValidationError(f"{field} is not a valid phone number", field=field)
    return cleaned


validate_phone = clean_phone


# --------------------------------------------------------------------------
# Integers, quantities, booleans
# --------------------------------------------------------------------------

def validate_int(
    value: object,
    field: str = "value",
    *,
    min_value: int | None = None,
    max_value: int | None = None,
) -> int:
    """Return ``value`` as an int within bounds, else ValidationError.

    Booleans are rejected even though ``bool`` subclasses ``int``.
    Digit strings (as received from CLI/forms) are accepted.
    """
    if isinstance(value, bool):
        raise ValidationError(f"{field} must be a whole number", field=field)
    if isinstance(value, str):
        text = value.strip()
        if not re.fullmatch(r"[+-]?\d+", text):
            raise ValidationError(f"{field} must be a whole number", field=field)
        # Bound digit count before int() so absurd inputs (thousands of
        # digits) fail cleanly instead of hitting Python's int limit.
        digits = text.lstrip("+-").lstrip("0") or "0"
        if len(digits) > 19:
            raise ValidationError(f"{field} is too large", field=field)
        value = int(text)
    if not isinstance(value, int):
        raise ValidationError(f"{field} must be a whole number", field=field)
    if min_value is not None and value < min_value:
        raise ValidationError(f"{field} must be at least {min_value}", field=field)
    if max_value is not None and value > max_value:
        raise ValidationError(f"{field} must be at most {max_value}", field=field)
    return value


def validate_qty(value: object, field: str = "qty") -> int:
    """Validate a quantity in 1..100,000."""
    return validate_int(value, field, min_value=MIN_QTY, max_value=MAX_QTY)


def validate_bool(value: object, field: str = "value") -> int:
    """Coerce a boolean-ish value to the 0/1 integer stored in SQLite."""
    if isinstance(value, bool):
        return 1 if value else 0
    if isinstance(value, int) and value in (0, 1):
        return value
    if isinstance(value, str) and value.strip().lower() in ("0", "1", "true", "false"):
        return 1 if value.strip().lower() in ("1", "true") else 0
    raise ValidationError(f"{field} must be true or false", field=field)


# --------------------------------------------------------------------------
# Money (integer cents)
# --------------------------------------------------------------------------

def validate_money_cents(
    value: object,
    field: str = "amount_cents",
    *,
    allow_zero: bool = True,
) -> int:
    """Validate an integer-cent amount within 0..100,000,000."""
    cents = validate_int(
        value, field, min_value=0, max_value=MAX_MONEY_CENTS
    )
    if not allow_zero and cents == 0:
        raise ValidationError(f"{field} must be greater than zero", field=field)
    return cents


validate_cents = validate_money_cents


def parse_money(value: object, field: str = "amount", *, allow_zero: bool = True) -> int:
    """Parse a decimal money string like ``"49.90"`` into integer cents.

    Accepts ``"49"``, ``"49.9"``, ``"49.90"`` and plain ints (whole
    units). Rejects negatives, more than two decimal places, thousands
    separators, exponents, currency symbols, and floats (binary floats
    cannot represent decimal money exactly).
    """
    if isinstance(value, bool) or isinstance(value, float):
        raise ValidationError(f"{field} is not a valid amount", field=field)
    if isinstance(value, int):
        cents = value * 100
    elif isinstance(value, str):
        match = _MONEY_RE.match(value.strip())
        if not match:
            raise ValidationError(
                f"{field} must be an amount like 49.90", field=field
            )
        if len(match.group(1).lstrip("0") or "0") > 10:
            raise ValidationError(f"{field} is too large", field=field)
        whole = int(match.group(1))
        fraction = (match.group(2) or "").ljust(2, "0")
        cents = whole * 100 + (int(fraction) if fraction else 0)
    else:
        raise ValidationError(f"{field} is not a valid amount", field=field)
    return validate_money_cents(cents, field, allow_zero=allow_zero)


parse_money_to_cents = parse_money


def format_money(cents: int) -> str:
    """Format integer cents as a decimal string, e.g. ``4990 -> "49.90"``.

    Formatting is not subject to the per-amount input cap: report totals
    summed over many records may legitimately exceed it.
    """
    cents = validate_int(cents, "cents", min_value=-MAX_FORMAT_CENTS,
                         max_value=MAX_FORMAT_CENTS)
    sign = "-" if cents < 0 else ""
    whole, fraction = divmod(abs(cents), 100)
    return f"{sign}{whole}.{fraction:02d}"


format_cents = format_money


# --------------------------------------------------------------------------
# Dates and timestamps
# --------------------------------------------------------------------------

def parse_date(value: object, field: str = "date") -> date:
    """Parse an ISO ``YYYY-MM-DD`` string (or pass through a date)."""
    if isinstance(value, datetime):
        return value.date()
    if isinstance(value, date):
        return value
    if isinstance(value, str) and _DATE_RE.match(value.strip()):
        try:
            return date.fromisoformat(value.strip())
        except ValueError:
            pass
    raise ValidationError(f"{field} must be a date like 2026-01-31", field=field)


def validate_date(value: object, field: str = "date") -> str:
    """Validate a date and return its canonical ISO string."""
    return parse_date(value, field).isoformat()


format_date = validate_date


def today() -> date:
    """Today's date in local time."""
    return date.today()


def today_iso() -> str:
    return today().isoformat()


def now_iso() -> str:
    """Current UTC timestamp, ISO format with second precision."""
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def add_days(iso_date: str, days: int) -> str:
    """Return ``iso_date`` shifted by ``days`` days, as an ISO string."""
    try:
        return (parse_date(iso_date) + timedelta(days=days)).isoformat()
    except OverflowError:
        raise ValidationError(
            "resulting date is out of range", field="date"
        ) from None


# --------------------------------------------------------------------------
# Priorities, statuses, payment methods
# --------------------------------------------------------------------------

def validate_priority(value: object, field: str = "priority") -> str:
    cleaned = clean_text(value, field, required=True, max_length=20).lower()
    if cleaned not in PRIORITIES:
        raise ValidationError(
            f"{field} must be one of: {', '.join(PRIORITIES)}", field=field
        )
    return cleaned


def validate_status(value: object, field: str = "status") -> str:
    cleaned = clean_text(value, field, required=True, max_length=30).lower()
    if cleaned not in STATUSES:
        raise ValidationError(
            f"{field} must be one of: {', '.join(STATUSES)}", field=field
        )
    return cleaned


def validate_payment_method(value: object, field: str = "method") -> str:
    cleaned = clean_text(value, field, required=True, max_length=20).lower()
    if cleaned not in PAYMENT_METHODS:
        raise ValidationError(
            f"{field} must be one of: {', '.join(PAYMENT_METHODS)}", field=field
        )
    return cleaned


def is_terminal(status: str) -> bool:
    return status in TERMINAL_STATUSES


def can_transition(from_status: str, to_status: str) -> bool:
    """True if the workflow allows ``from_status -> to_status``."""
    return to_status in ALLOWED_TRANSITIONS.get(from_status, frozenset())


def default_due_date(received_on: object, priority: object) -> str:
    """Default due date: received_on + offset days for the priority.

    urgent +1, high +3, normal +7, low +14.
    """
    received = parse_date(received_on, "received_on")
    offset = DUE_DAYS_BY_PRIORITY[validate_priority(priority)]
    try:
        return (received + timedelta(days=offset)).isoformat()
    except OverflowError:
        raise ValidationError(
            "due_on would be out of range for this received_on; "
            "give an explicit due_on",
            field="due_on",
        ) from None


# Aliases for the due-date helper.
due_date_default = default_due_date
compute_due_on = default_due_date
default_due_on = default_due_date
