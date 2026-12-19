"""Pure domain validation helpers for PharmacyDesk Pro.

Money is integer cents everywhere. Dates are ISO ``YYYY-MM-DD`` strings.
This module has no database or I/O dependencies.
"""

import re
from datetime import date, timedelta

from .errors import ValidationError

MAX_CENTS = 10 ** 12
MIN_YEAR = 2000
MAX_YEAR = 2100

BATCH_STATUSES = ("active", "quarantined", "recalled")
PRESCRIPTION_STATUSES = (
    "active",
    "partially_dispensed",
    "dispensed",
    "expired",
    "cancelled",
)
SALE_STATUSES = ("completed", "voided")
PO_STATUSES = ("draft", "ordered", "partially_received", "received", "cancelled")
PAYMENT_METHODS = ("cash", "card", "transfer", "insurance", "other")
MOVEMENT_TYPES = (
    "receive",
    "sale",
    "dispense",
    "adjustment",
    "return",
    "recall",
    "quarantine",
    "count",
)
RECALL_STATUSES = ("open", "closed")
COUNT_STATUSES = ("draft", "completed")
CATEGORIES = (
    "otc",
    "prescription",
    "controlled",
    "vitamin",
    "personal_care",
    "device",
    "other",
)

# ASCII digits only: \d also matches non-ASCII decimal digits (for example
# Arabic-Indic digits), which int() would silently accept and which would
# then be stored / compared inconsistently as text.
_MONEY_RE = re.compile(r"^-?[0-9]+(?:\.[0-9]{1,2})?$")
_DATE_RE = re.compile(r"^[0-9]{4}-[0-9]{2}-[0-9]{2}$")
_INT_RE = re.compile(r"^-?[0-9]+$")
# Bidirectional formatting controls (embedding/override/isolate marks).
# They can visually reorder names and amounts, so text fields reject them.
_BIDI_CONTROLS = frozenset(
    chr(code)
    for code in (
        0x061C, 0x200E, 0x200F,
        *range(0x202A, 0x202F),
        *range(0x2066, 0x206A),
    )
)
_EMAIL_RE = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")


def parse_money_to_cents(value, *, allow_negative=False):
    """Parse a decimal money string into integer cents.

    Only strings are accepted, with at most two decimal places. Thousands
    separators, exponents, floats and booleans are rejected. The absolute
    value is capped at ``MAX_CENTS``.
    """
    if isinstance(value, bool) or not isinstance(value, str):
        raise ValidationError("money must be a decimal string")
    text = value.strip()
    if not text or not _MONEY_RE.match(text):
        raise ValidationError("invalid money amount: %r" % (value,))
    negative = text.startswith("-")
    if negative and not allow_negative:
        raise ValidationError("money amount must not be negative")
    body = text[1:] if negative else text
    if "." in body:
        whole, fraction = body.split(".")
        fraction = fraction.ljust(2, "0")
    else:
        whole, fraction = body, "00"
    # Guard against absurdly long digit strings before int conversion.
    if len(whole) > 15:
        raise ValidationError("money amount is too large")
    cents = int(whole) * 100 + int(fraction)
    if cents > MAX_CENTS:
        raise ValidationError("money amount exceeds the maximum")
    return -cents if negative else cents


def format_cents(cents):
    """Format integer cents as a plain decimal string, e.g. ``-1.23``."""
    if isinstance(cents, bool) or not isinstance(cents, int):
        raise ValidationError("cents must be an integer")
    sign = "-" if cents < 0 else ""
    whole, fraction = divmod(abs(cents), 100)
    return "%s%d.%02d" % (sign, whole, fraction)


def validate_date(value, field="date"):
    """Validate a strict ISO date string and return it unchanged."""
    if not isinstance(value, str) or not _DATE_RE.match(value):
        raise ValidationError("%s must be a date in YYYY-MM-DD format" % field)
    try:
        parsed = date(int(value[0:4]), int(value[5:7]), int(value[8:10]))
    except ValueError:
        raise ValidationError("%s is not a real calendar date" % field)
    if not MIN_YEAR <= parsed.year <= MAX_YEAR:
        raise ValidationError(
            "%s year must be between %d and %d" % (field, MIN_YEAR, MAX_YEAR)
        )
    return value


def _parse_date(value, field="date"):
    validate_date(value, field)
    return date(int(value[0:4]), int(value[5:7]), int(value[8:10]))


def validate_text(value, field, *, required=True, max_len=200):
    """Strip and validate a text field, rejecting control characters."""
    if value is None:
        if required:
            raise ValidationError("%s is required" % field)
        return ""
    if not isinstance(value, str):
        raise ValidationError("%s must be text" % field)
    for char in value:
        code = ord(char)
        # C0 controls, DEL and the C1 range (128-159), plus bidi controls.
        if code < 32 or 127 <= code <= 159 or char in _BIDI_CONTROLS:
            raise ValidationError("%s must not contain control characters" % field)
    text = value.strip()
    if required and not text:
        raise ValidationError("%s is required" % field)
    if len(text) > max_len:
        raise ValidationError("%s must be at most %d characters" % (field, max_len))
    return text


def validate_email(value):
    """Validate an email address; empty string means "not provided"."""
    if value is None:
        return ""
    if not isinstance(value, str):
        raise ValidationError("email must be text")
    text = value.strip()
    if not text:
        return ""
    if len(text) > 254 or not _EMAIL_RE.match(text):
        raise ValidationError("email is not a valid address")
    local, _, domain = text.partition("@")
    if (
        not local
        or local.startswith(".")
        or local.endswith(".")
        or ".." in text
        or domain.startswith(".")
        or domain.startswith("-")
        or domain.endswith(".")
        or domain.endswith("-")
    ):
        raise ValidationError("email is not a valid address")
    labels = domain.split(".")
    if len(labels) < 2 or len(labels[-1]) < 2 or not labels[-1].isalpha():
        raise ValidationError("email is not a valid address")
    for char in text:
        if ord(char) < 33 or ord(char) == 127:
            raise ValidationError("email is not a valid address")
    return text


def validate_int(value, field, *, minimum=None, maximum=None):
    """Validate an integer given as an int or a plain digit string."""
    if isinstance(value, bool):
        raise ValidationError("%s must be an integer" % field)
    if isinstance(value, int):
        result = value
    elif isinstance(value, str):
        text = value.strip()
        if not _INT_RE.match(text):
            raise ValidationError("%s must be an integer" % field)
        if text.startswith("-") and minimum is not None and minimum >= 0:
            raise ValidationError("%s must be at least %d" % (field, minimum))
        if len(text.lstrip("-")) > 18:
            raise ValidationError("%s is too large" % field)
        result = int(text)
    else:
        raise ValidationError("%s must be an integer" % field)
    if abs(result) > 10 ** 18:
        raise ValidationError("%s is too large" % field)
    if minimum is not None and result < minimum:
        raise ValidationError("%s must be at least %d" % (field, minimum))
    if maximum is not None and result > maximum:
        raise ValidationError("%s must be at most %d" % (field, maximum))
    return result


def validate_bool(value, field):
    """Validate a boolean-ish value and return 0 or 1."""
    if isinstance(value, bool):
        return 1 if value else 0
    if isinstance(value, int) and value in (0, 1):
        return value
    if isinstance(value, str):
        text = value.strip().lower()
        if text in ("1", "true", "yes"):
            return 1
        if text in ("0", "false", "no"):
            return 0
    raise ValidationError("%s must be true or false" % field)


def validate_choice(value, choices, field):
    """Validate that ``value`` is one of ``choices`` and return it."""
    if not isinstance(value, str):
        raise ValidationError("%s must be one of: %s" % (field, ", ".join(choices)))
    text = value.strip()
    if text not in choices:
        raise ValidationError("%s must be one of: %s" % (field, ", ".join(choices)))
    return text


def percent_of_cents(cents, bp):
    """Return ``bp`` basis points of ``cents``, rounded half up."""
    if isinstance(cents, bool) or not isinstance(cents, int):
        raise ValidationError("cents must be an integer")
    if isinstance(bp, bool) or not isinstance(bp, int):
        raise ValidationError("basis points must be an integer")
    if cents < 0:
        raise ValidationError("cents must not be negative")
    if not 0 <= bp <= 10000:
        raise ValidationError("basis points must be between 0 and 10000")
    return (cents * bp + 5000) // 10000


def days_between(a, b):
    """Return the signed number of days from date ``a`` to date ``b``."""
    return (_parse_date(b, "end date") - _parse_date(a, "start date")).days


def add_days(date_value, days):
    """Return the ISO date ``days`` days after ``date_value``."""
    parsed = _parse_date(date_value)
    if isinstance(days, bool) or not isinstance(days, int):
        raise ValidationError("days must be an integer")
    try:
        result = parsed + timedelta(days=days)
    except OverflowError:
        raise ValidationError("resulting date is out of range")
    if not MIN_YEAR <= result.year <= MAX_YEAR:
        raise ValidationError("resulting date is out of range")
    return result.isoformat()


def expiry_state(expiry_date, on_date, warn_days=90):
    """Classify a batch expiry: ``expired``, ``expiring`` or ``ok``.

    A batch expiring on ``on_date`` itself is still sellable that day, so
    it is reported as ``expiring`` rather than ``expired``.
    """
    expiry = _parse_date(expiry_date, "expiry_date")
    on = _parse_date(on_date, "on_date")
    if isinstance(warn_days, bool) or not isinstance(warn_days, int):
        raise ValidationError("warn_days must be an integer")
    if not 0 <= warn_days <= 3650:
        raise ValidationError("warn_days must be between 0 and 3650")
    if expiry < on:
        return "expired"
    if expiry <= on + timedelta(days=warn_days):
        return "expiring"
    return "ok"


def today_iso():
    """Return today's local date as an ISO string."""
    return date.today().isoformat()
