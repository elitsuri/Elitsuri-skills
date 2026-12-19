"""Pure domain helpers for GarageDesk Pro.

Money is always integer cents internally.  Inputs arrive in major
units (for example ``"120.50"``) and are converted by
:func:`parse_money`; display strings come from :func:`format_money`.
Dates are ISO ``YYYY-MM-DD`` strings and datetimes are
``YYYY-MM-DD HH:MM`` strings, both of which sort lexicographically.

All validators raise :class:`~garagedesk.errors.ValidationError` with a
message that names the offending field.
"""

from __future__ import annotations

import math
import re
from datetime import date, datetime, timedelta
from decimal import Decimal, InvalidOperation

from .errors import ValidationError

__all__ = [
    "parse_money",
    "format_money",
    "parse_date",
    "parse_datetime",
    "add_days",
    "days_between",
    "validate_text",
    "validate_email",
    "validate_phone",
    "validate_plate",
    "validate_int",
    "validate_choice",
    "tax_cents",
    "CUSTOMER_KINDS",
    "MECHANIC_ROLES",
    "BAY_KINDS",
    "APPOINTMENT_STATUSES",
    "WORK_ORDER_STATUSES",
    "ESTIMATE_STATUSES",
    "LINE_KINDS",
    "CHARGE_KINDS",
    "CHARGE_STATUSES",
    "PAYMENT_METHODS",
    "WARRANTY_STATUSES",
    "SERVICE_KINDS",
    "WORK_ORDER_TRANSITIONS",
    "APPOINTMENT_TRANSITIONS",
    "ESTIMATE_TRANSITIONS",
]

# ---------------------------------------------------------------------------
# Enumerations
# ---------------------------------------------------------------------------

CUSTOMER_KINDS = ("private", "business", "fleet")
MECHANIC_ROLES = ("mechanic", "senior", "electrician", "diagnostician", "apprentice")
BAY_KINDS = ("lift", "pit", "flat", "alignment", "diagnostics")
APPOINTMENT_STATUSES = ("booked", "checked_in", "cancelled", "no_show", "completed")
WORK_ORDER_STATUSES = (
    "open",
    "diagnosing",
    "awaiting_approval",
    "approved",
    "in_progress",
    "quality_check",
    "ready",
    "delivered",
    "cancelled",
)
ESTIMATE_STATUSES = ("draft", "sent", "approved", "rejected", "expired")
LINE_KINDS = ("labor", "part", "service", "other")
CHARGE_KINDS = ("work_order", "service", "other")
CHARGE_STATUSES = ("unpaid", "partial", "paid", "void")
PAYMENT_METHODS = ("cash", "card", "transfer", "check", "other")
WARRANTY_STATUSES = ("active", "claimed", "expired", "void")
SERVICE_KINDS = (
    "oil",
    "brakes",
    "tires",
    "battery",
    "inspection",
    "timing",
    "coolant",
    "other",
)

# ---------------------------------------------------------------------------
# State transitions
# ---------------------------------------------------------------------------

WORK_ORDER_TRANSITIONS: dict[str, tuple[str, ...]] = {
    "open": ("diagnosing", "awaiting_approval", "approved", "cancelled"),
    "diagnosing": ("awaiting_approval", "approved", "in_progress", "cancelled"),
    "awaiting_approval": ("approved", "diagnosing", "cancelled"),
    "approved": ("in_progress", "awaiting_approval", "cancelled"),
    "in_progress": ("quality_check", "awaiting_approval", "cancelled"),
    "quality_check": ("ready", "in_progress", "cancelled"),
    "ready": ("delivered", "quality_check"),
    "delivered": (),
    "cancelled": (),
}

APPOINTMENT_TRANSITIONS: dict[str, tuple[str, ...]] = {
    "booked": ("checked_in", "cancelled", "no_show"),
    "checked_in": ("completed", "cancelled"),
    "cancelled": (),
    "no_show": (),
    "completed": (),
}

ESTIMATE_TRANSITIONS: dict[str, tuple[str, ...]] = {
    "draft": ("sent", "approved", "rejected"),
    "sent": ("approved", "rejected", "expired"),
    "approved": (),
    "rejected": (),
    "expired": (),
}

# ---------------------------------------------------------------------------
# Money
# ---------------------------------------------------------------------------

_MAX_CENTS = 10**12

# Optional sign, digits with an optional 1-2 digit fraction, or a bare
# fraction such as ".50".  No thousands separators, currency symbols, or
# scientific notation: money input must be unambiguous.
_MONEY_RE = re.compile(r"^[+-]?(?:\d+(?:\.\d{1,2})?|\.\d{1,2})$")


def parse_money(value, field: str = "amount") -> int:
    """Parse a major-unit amount into integer cents.

    Accepts ``str`` (``"120.50"``), ``int`` (``120`` meaning 120.00),
    and ``float`` (``120.5``) values.  Negative amounts are allowed
    here; callers enforce the sign they need.  Rejects booleans,
    NaN/infinity, more than two decimal places, non-numeric strings,
    and absurd magnitudes (more than 10**12 cents).
    """
    if isinstance(value, bool) or value is None:
        raise ValidationError(f"{field} must be a valid amount")
    if isinstance(value, int):
        cents = value * 100
    elif isinstance(value, float):
        if not math.isfinite(value):
            raise ValidationError(f"{field} must be a valid amount")
        # str(float) gives the shortest round-trip decimal, so 120.5 is
        # exact while 1.005 keeps its three decimal places and is
        # rejected below instead of being silently rounded.
        cents = _decimal_to_cents(Decimal(str(value)), field)
    elif isinstance(value, Decimal):
        if not value.is_finite():
            raise ValidationError(f"{field} must be a valid amount")
        cents = _decimal_to_cents(value, field)
    elif isinstance(value, str):
        text = value.strip()
        if not _MONEY_RE.match(text):
            raise ValidationError(f"{field} must be a valid amount")
        try:
            cents = _decimal_to_cents(Decimal(text), field)
        except InvalidOperation:
            raise ValidationError(f"{field} must be a valid amount") from None
    else:
        raise ValidationError(f"{field} must be a valid amount")
    if abs(cents) > _MAX_CENTS:
        raise ValidationError(f"{field} is too large")
    return cents


def _decimal_to_cents(amount: Decimal, field: str) -> int:
    # Reject absurd magnitudes before scaling, so a Decimal with a huge
    # exponent cannot force an enormous integer conversion.
    if amount.copy_abs() > Decimal(10) ** 10:
        raise ValidationError(f"{field} is too large")
    scaled = amount * 100
    if scaled != scaled.to_integral_value():
        raise ValidationError(f"{field} must have at most two decimal places")
    return int(scaled)


def format_money(cents) -> str:
    """Format integer cents as a major-unit string, e.g. ``"120.50"``."""
    if isinstance(cents, bool) or not isinstance(cents, int):
        raise ValidationError("amount must be integer cents")
    sign = "-" if cents < 0 else ""
    whole, fraction = divmod(abs(cents), 100)
    return f"{sign}{whole}.{fraction:02d}"


def tax_cents(taxable_cents, tax_rate_bps) -> int:
    """Tax on ``taxable_cents`` at ``tax_rate_bps`` basis points.

    Uses integer math with round-half-up (a half cent rounds toward
    positive infinity), so results are exact and reproducible.
    """
    taxable = validate_int(taxable_cents, "taxable_cents")
    rate = validate_int(tax_rate_bps, "tax_rate_bps", minimum=0, maximum=10000)
    return (taxable * rate + 5000) // 10000


# ---------------------------------------------------------------------------
# Dates and datetimes
# ---------------------------------------------------------------------------

_DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
_DATETIME_RE = re.compile(r"^(\d{4}-\d{2}-\d{2})[ T](\d{2}):(\d{2})$")


def parse_date(value, field: str) -> str:
    """Validate an ISO ``YYYY-MM-DD`` date and return it unchanged.

    ``datetime.date`` instances are also accepted and converted.
    """
    if isinstance(value, datetime):
        raise ValidationError(f"{field} must be a date in YYYY-MM-DD format")
    if isinstance(value, date):
        return value.isoformat()
    if not isinstance(value, str) or not _DATE_RE.match(value.strip()):
        raise ValidationError(f"{field} must be a date in YYYY-MM-DD format")
    text = value.strip()
    try:
        parsed = date.fromisoformat(text)
    except ValueError:
        raise ValidationError(f"{field} must be a valid calendar date") from None
    return parsed.isoformat()


def parse_datetime(value, field: str) -> str:
    """Validate ``YYYY-MM-DD HH:MM`` and return it normalized.

    A ``T`` separator is accepted and normalized to a space.
    ``datetime.datetime`` instances (without seconds/microseconds
    significance beyond truncation is *not* applied: they must have
    zero seconds) are also accepted.
    """
    if isinstance(value, datetime):
        if value.second or value.microsecond:
            raise ValidationError(f"{field} must be a datetime in YYYY-MM-DD HH:MM format")
        return value.strftime("%Y-%m-%d %H:%M")
    if not isinstance(value, str):
        raise ValidationError(f"{field} must be a datetime in YYYY-MM-DD HH:MM format")
    match = _DATETIME_RE.match(value.strip())
    if not match:
        raise ValidationError(f"{field} must be a datetime in YYYY-MM-DD HH:MM format")
    date_part, hour, minute = match.group(1), int(match.group(2)), int(match.group(3))
    # Reuse calendar validation for the date part.
    parse_date(date_part, field)
    if hour > 23 or minute > 59:
        raise ValidationError(f"{field} must be a valid time of day")
    return f"{date_part} {hour:02d}:{minute:02d}"


def add_days(iso_date, days) -> str:
    """Return ``iso_date`` shifted by ``days`` (may be negative)."""
    base = date.fromisoformat(parse_date(iso_date, "date"))
    count = validate_int(days, "days", minimum=-3650000, maximum=3650000)
    try:
        return (base + timedelta(days=count)).isoformat()
    except OverflowError:
        raise ValidationError("days moves the date out of range") from None


def days_between(a, b) -> int:
    """Whole days from date ``a`` to date ``b`` (negative if b < a)."""
    start = date.fromisoformat(parse_date(a, "start date"))
    end = date.fromisoformat(parse_date(b, "end date"))
    return (end - start).days


# ---------------------------------------------------------------------------
# Text validators
# ---------------------------------------------------------------------------


def validate_text(value, field: str, required: bool = True, max_len: int = 200) -> str:
    """Strip and validate a text field.

    Rejects non-strings and any control characters (including tab and
    newline).  When ``required`` is true the stripped value must be
    non-empty; the stripped length must not exceed ``max_len``.
    """
    if not isinstance(value, str):
        raise ValidationError(f"{field} must be text")
    text = value.strip()
    for char in text:
        code = ord(char)
        if code < 32 or code == 127:
            raise ValidationError(f"{field} must not contain control characters")
    if required and not text:
        raise ValidationError(f"{field} is required")
    if len(text) > max_len:
        raise ValidationError(f"{field} must be at most {max_len} characters")
    return text


_EMAIL_RE = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")


def validate_email(value, field: str = "email") -> str:
    """Validate an email address; empty (or ``None``) becomes ``""``."""
    if value is None:
        return ""
    if not isinstance(value, str):
        raise ValidationError(f"{field} must be a valid email address")
    text = value.strip()
    if not text:
        return ""
    if len(text) > 254 or not _EMAIL_RE.match(text):
        raise ValidationError(f"{field} must be a valid email address")
    local, _, domain = text.partition("@")
    if (
        not local
        or local.startswith(".")
        or local.endswith(".")
        or ".." in text
        or domain.startswith((".", "-"))
        or domain.endswith((".", "-"))
    ):
        raise ValidationError(f"{field} must be a valid email address")
    return text


_PHONE_CHARS_RE = re.compile(r"^[0-9 +()\-]+$")


def validate_phone(value, field: str = "phone") -> str:
    """Validate a phone number; empty (or ``None``) becomes ``""``.

    Allowed characters are digits, spaces, ``+``, ``-``, and
    parentheses.  The value must be 5-25 characters long and contain
    at least five digits.
    """
    if value is None:
        return ""
    if not isinstance(value, str):
        raise ValidationError(f"{field} must be a valid phone number")
    text = value.strip()
    if not text:
        return ""
    if not (5 <= len(text) <= 25) or not _PHONE_CHARS_RE.match(text):
        raise ValidationError(f"{field} must be a valid phone number")
    if sum(char.isdigit() for char in text) < 5:
        raise ValidationError(f"{field} must be a valid phone number")
    if "+" in text[1:]:
        raise ValidationError(f"{field} must be a valid phone number")
    return text


_PLATE_RE = re.compile(r"^[A-Z0-9][A-Z0-9\-]*[A-Z0-9]$|^[A-Z0-9]{2}$")


def validate_plate(value) -> str:
    """Normalize and validate a vehicle plate.

    Spaces are removed and the result is uppercased.  After removing
    spaces the plate must be 2-15 characters of alphanumerics and
    hyphens, starting and ending with an alphanumeric.
    """
    if not isinstance(value, str):
        raise ValidationError("plate must be text")
    plate = value.replace(" ", "").strip().upper()
    # Tabs/newlines are not spaces; anything outside the allowed set
    # (including other whitespace) fails the pattern below.
    if not (2 <= len(plate) <= 15) or not _PLATE_RE.match(plate):
        raise ValidationError(
            "plate must be 2-15 characters of letters, digits, and hyphens"
        )
    return plate


# Default absolute bound for validate_int: no field in this application
# legitimately exceeds a trillion, and unbounded values would otherwise
# overflow SQLite's 64-bit integers (or Python's int-string limits).
_MAX_INT = 10**12


def validate_int(value, field: str, minimum=None, maximum=None) -> int:
    """Validate an integer value.

    Accepts ints, integral floats, and digit strings (with an optional
    sign).  Rejects booleans, floats with a fraction, and non-numeric
    strings.  ``minimum``/``maximum`` bounds are inclusive; when omitted
    they default to -10**12 / 10**12 so absurd magnitudes are rejected
    instead of overflowing storage.
    """
    if minimum is None:
        minimum = -_MAX_INT
    if maximum is None:
        maximum = _MAX_INT
    if isinstance(value, bool) or value is None:
        raise ValidationError(f"{field} must be an integer")
    if isinstance(value, int):
        result = value
    elif isinstance(value, float):
        if not math.isfinite(value) or value != int(value):
            raise ValidationError(f"{field} must be an integer")
        if value < minimum or value > maximum:
            raise ValidationError(
                f"{field} must be between {minimum} and {maximum}")
        result = int(value)
    elif isinstance(value, Decimal):
        if not value.is_finite() or value != value.to_integral_value():
            raise ValidationError(f"{field} must be an integer")
        if value < minimum or value > maximum:
            raise ValidationError(
                f"{field} must be between {minimum} and {maximum}")
        result = int(value)
    elif isinstance(value, str):
        text = value.strip()
        if not re.fullmatch(r"[+-]?\d+", text):
            raise ValidationError(f"{field} must be an integer")
        # Guard the digit count before int(): very long digit strings
        # hit Python's conversion limit and raise a bare ValueError.
        if len(text.lstrip("+-").lstrip("0")) > 19:
            raise ValidationError(f"{field} is too large")
        result = int(text)
    else:
        raise ValidationError(f"{field} must be an integer")
    if result < minimum:
        raise ValidationError(f"{field} must be at least {minimum}")
    if result > maximum:
        raise ValidationError(f"{field} must be at most {maximum}")
    return result


def validate_choice(value, choices, field: str) -> str:
    """Return ``value`` if it is one of ``choices``, else raise."""
    if not isinstance(value, str) or value.strip() not in choices:
        allowed = ", ".join(choices)
        raise ValidationError(f"{field} must be one of: {allowed}")
    return value.strip()
