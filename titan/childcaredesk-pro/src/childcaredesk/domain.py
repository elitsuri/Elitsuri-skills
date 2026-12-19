"""Pure domain validation and arithmetic for ChildcareDesk Pro.

This module has no database or I/O dependencies. Money is always integer
cents; floats are never accepted for money. Dates are ISO ``YYYY-MM-DD``,
times are 24-hour ``HH:MM``, and billing periods are ``YYYY-MM``.

Every validator raises :class:`~childcaredesk.errors.ValidationError`
with a message naming the offending field.
"""

from __future__ import annotations

import calendar
import re
from datetime import date, timedelta

from .errors import ValidationError

MAX_CENTS = 10**12
MIN_YEAR = 2000
MAX_YEAR = 2100

CHILD_STATUSES = ("waitlist", "enrolled", "withdrawn", "graduated")
STAFF_ROLES = ("lead", "assistant", "cook", "admin", "other")
ATTENDANCE_STATUSES = ("present", "checked_out", "absent", "sick", "vacation")
CHARGE_KINDS = ("tuition", "registration", "late_fee", "meal", "activity", "other")
CHARGE_STATUSES = ("open", "partially_paid", "paid", "voided")
PAYMENT_METHODS = ("cash", "card", "transfer", "check", "other")
WAITLIST_STATUSES = ("waiting", "offered", "accepted", "declined", "expired", "withdrawn")
INCIDENT_TYPES = ("injury", "illness", "behavior", "other")
SEVERITIES = ("low", "medium", "high")
DOCUMENT_TYPES = ("immunization", "medical_form", "consent", "other")
MEAL_QUALITIES = ("none", "little", "half", "most", "all", "")
MOODS = ("happy", "calm", "tired", "upset", "")

# ASCII digits only: str.isdigit()/\d would also accept non-ASCII digits
# (for example Arabic-Indic digits), which int() would then parse.
_MONEY_RE = re.compile(r"^(-?)([0-9]+)(?:\.([0-9]{1,2}))?$")
_DATE_RE = re.compile(r"^([0-9]{4})-([0-9]{2})-([0-9]{2})$")
_PERIOD_RE = re.compile(r"^([0-9]{4})-([0-9]{2})$")
_TIME_RE = re.compile(r"^([0-9]{2}):([0-9]{2})$")
_INT_RE = re.compile(r"^-?[0-9]+$")
_MAX_DIGITS = 18  # reject longer digit strings before int() (DoS guard)
_EMAIL_RE = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")


def _require_str(value, field):
    """Return ``value`` stripped, or raise if it is not a string."""
    if isinstance(value, bool) or not isinstance(value, str):
        raise ValidationError(f"{field} must be a string")
    return value.strip()


def _require_int(value, field):
    """Return ``value`` if it is a true int (bool is rejected)."""
    if isinstance(value, bool) or not isinstance(value, int):
        raise ValidationError(f"{field} must be an integer")
    return value


# --------------------------------------------------------------------------
# Money
# --------------------------------------------------------------------------

def parse_money_to_cents(value, *, allow_negative=False) -> int:
    """Parse a money string such as ``"12"``, ``"12.3"`` or ``"12.34"``.

    Only strings are accepted. Thousands separators, exponent notation,
    a leading ``+``, more than two decimal places, and bare decimal
    points (``".5"`` / ``"5."``) are rejected. The absolute result is
    capped at :data:`MAX_CENTS`.
    """
    text = _require_str(value, "amount")
    match = _MONEY_RE.match(text)
    if match is None:
        raise ValidationError(f"amount is not a valid money value: {value!r}")
    sign, whole, fraction = match.groups()
    if len(whole) > _MAX_DIGITS:
        raise ValidationError("amount exceeds the maximum allowed value")
    if sign and not allow_negative:
        raise ValidationError("amount must not be negative")
    cents = int(whole) * 100
    if fraction is not None:
        cents += int(fraction.ljust(2, "0"))
    if sign:
        cents = -cents
    if abs(cents) > MAX_CENTS:
        raise ValidationError("amount exceeds the maximum allowed value")
    return cents


def format_cents(cents) -> str:
    """Format integer cents as a plain decimal string, e.g. ``"12.34"``.

    No currency symbol or thousands separators are added, so the result
    round-trips through :func:`parse_money_to_cents` (with
    ``allow_negative=True`` for negative values).
    """
    _require_int(cents, "cents")
    sign = "-" if cents < 0 else ""
    whole, fraction = divmod(abs(cents), 100)
    return f"{sign}{whole}.{fraction:02d}"


def percent_of_cents(cents, bp) -> int:
    """Return ``bp`` basis points of ``cents``, rounded half up.

    ``cents`` must be non-negative and ``bp`` must be within
    ``0..10000`` (10000 bp = 100%).
    """
    _require_int(cents, "cents")
    _require_int(bp, "bp")
    if cents < 0:
        raise ValidationError("cents must not be negative")
    if not 0 <= bp <= 10000:
        raise ValidationError("bp must be between 0 and 10000")
    # Adding half the denominator before floor division rounds half up
    # for the non-negative values allowed here.
    return (cents * bp + 5000) // 10000


# --------------------------------------------------------------------------
# Dates, periods, and times
# --------------------------------------------------------------------------

def _parse_date(value, field) -> date:
    text = _require_str(value, field)
    match = _DATE_RE.match(text)
    if match is None:
        raise ValidationError(f"{field} must be a date in YYYY-MM-DD format")
    year, month, day = (int(part) for part in match.groups())
    if not MIN_YEAR <= year <= MAX_YEAR:
        raise ValidationError(f"{field} year must be between {MIN_YEAR} and {MAX_YEAR}")
    try:
        return date(year, month, day)
    except ValueError:
        raise ValidationError(f"{field} is not a real calendar date") from None


def validate_date(value, field="date") -> str:
    """Validate a strict ISO ``YYYY-MM-DD`` real date; return it unchanged."""
    parsed = _parse_date(value, field)
    return parsed.isoformat()


def validate_period(value, field="period") -> str:
    """Validate a strict billing period ``YYYY-MM`` with month 01-12."""
    text = _require_str(value, field)
    match = _PERIOD_RE.match(text)
    if match is None:
        raise ValidationError(f"{field} must be a period in YYYY-MM format")
    year, month = (int(part) for part in match.groups())
    if not MIN_YEAR <= year <= MAX_YEAR:
        raise ValidationError(f"{field} year must be between {MIN_YEAR} and {MAX_YEAR}")
    if not 1 <= month <= 12:
        raise ValidationError(f"{field} month must be between 01 and 12")
    return text


def validate_time(value, field="time", *, allow_empty=False) -> str:
    """Validate a strict 24-hour ``HH:MM`` time (00:00-23:59).

    An empty string is accepted (and returned as ``""``) only when the
    caller passes ``allow_empty=True``.
    """
    text = _require_str(value, field)
    if text == "":
        if allow_empty:
            return ""
        raise ValidationError(f"{field} must be a time in HH:MM format")
    match = _TIME_RE.match(text)
    if match is None:
        raise ValidationError(f"{field} must be a time in HH:MM format")
    hour, minute = (int(part) for part in match.groups())
    if hour > 23 or minute > 59:
        raise ValidationError(f"{field} must be between 00:00 and 23:59")
    return text


def time_to_minutes(value) -> int:
    """Convert a strict ``HH:MM`` time to minutes since midnight."""
    text = validate_time(value)
    hour, minute = (int(part) for part in text.split(":"))
    return hour * 60 + minute


def minutes_between(start, end) -> int:
    """Return signed ``end - start`` in minutes for two ``HH:MM`` times."""
    return time_to_minutes(end) - time_to_minutes(start)


def days_between(a, b) -> int:
    """Return signed ``b - a`` in whole days for two ISO dates."""
    return (_parse_date(b, "date") - _parse_date(a, "date")).days


def add_days(date, days) -> str:
    """Return the ISO date ``days`` days after ``date``.

    ``days`` may be negative. A result outside the supported year range
    is a validation error.
    """
    _require_int(days, "days")
    parsed = _parse_date(date, "date")
    try:
        result = parsed + timedelta(days=days)
    except OverflowError:
        raise ValidationError("resulting date is out of range") from None
    if not MIN_YEAR <= result.year <= MAX_YEAR:
        raise ValidationError(
            f"resulting date year must be between {MIN_YEAR} and {MAX_YEAR}"
        )
    return result.isoformat()


def today_iso() -> str:
    """Return today's local date as an ISO ``YYYY-MM-DD`` string."""
    return date.today().isoformat()


def age_months(date_of_birth, on_date) -> int:
    """Return completed months of age on ``on_date``.

    A month completes on the same day-of-month as the birth date, so a
    child born on 2023-01-15 is 12 months old on 2024-01-15 and still
    11 months old on 2024-01-14. ``on_date`` before birth is rejected.
    """
    born = _parse_date(date_of_birth, "date_of_birth")
    on = _parse_date(on_date, "on_date")
    if on < born:
        raise ValidationError("on_date must not be before date_of_birth")
    months = (on.year - born.year) * 12 + (on.month - born.month)
    if on.day < born.day:
        months -= 1
    return months


def period_bounds(period) -> tuple[str, str]:
    """Return ``(first_day, last_day)`` ISO dates for a ``YYYY-MM`` period."""
    text = validate_period(period)
    year, month = (int(part) for part in text.split("-"))
    last_day = calendar.monthrange(year, month)[1]
    return (f"{year:04d}-{month:02d}-01", f"{year:04d}-{month:02d}-{last_day:02d}")


def expiry_state(expiry_date, on_date, warn_days=30) -> str:
    """Classify an expiry date relative to ``on_date``.

    Returns ``"expired"`` when expiry is before ``on_date``,
    ``"expiring"`` when ``on_date <= expiry <= on_date + warn_days``,
    and ``"ok"`` otherwise. An empty expiry date means no expiry is
    tracked and returns ``"ok"``.
    """
    _require_int(warn_days, "warn_days")
    if not 0 <= warn_days <= 3650:
        raise ValidationError("warn_days must be between 0 and 3650")
    on = _parse_date(on_date, "on_date")
    if expiry_date is None:
        return "ok"
    text = _require_str(expiry_date, "expiry_date")
    if text == "":
        return "ok"
    expiry = _parse_date(text, "expiry_date")
    if expiry < on:
        return "expired"
    if expiry <= on + timedelta(days=warn_days):
        return "expiring"
    return "ok"


# --------------------------------------------------------------------------
# Text, email, integers, booleans, choices
# --------------------------------------------------------------------------

def validate_text(value, field, *, required=True, max_len=200) -> str:
    """Validate and strip a text field.

    Control characters (including tab and newline) are rejected. When
    ``required`` is false, an empty value returns ``""``.
    """
    _require_int(max_len, "max_len")
    if max_len < 0:
        raise ValidationError("max_len must not be negative")
    if isinstance(value, bool) or not isinstance(value, str):
        raise ValidationError(f"{field} must be a string")
    # Check for control characters before stripping, so a value made
    # only of tabs/newlines is rejected rather than treated as empty.
    for char in value:
        code = ord(char)
        if code < 32 or code == 127:
            raise ValidationError(f"{field} must not contain control characters")
    text = value.strip()
    if text == "":
        if required:
            raise ValidationError(f"{field} is required")
        return ""
    if len(text) > max_len:
        raise ValidationError(f"{field} must be at most {max_len} characters")
    return text


def validate_email(value, field="email") -> str:
    """Validate an email address; empty is allowed and returns ``""``.

    This is a simple shape check (one ``@``, a dotted domain, no
    spaces), not a deliverability check.
    """
    text = _require_str(value, field)
    if text == "":
        return ""
    if len(text) > 254 or _EMAIL_RE.match(text) is None:
        raise ValidationError(f"{field} is not a valid email address")
    local, _, domain = text.partition("@")
    if local.startswith(".") or local.endswith(".") or ".." in text:
        raise ValidationError(f"{field} is not a valid email address")
    if domain.startswith(".") or domain.endswith(".") or domain.startswith("-"):
        raise ValidationError(f"{field} is not a valid email address")
    return text


def validate_int(value, field, *, minimum, maximum) -> int:
    """Validate an integer within ``minimum..maximum`` inclusive.

    Accepts a true ``int`` or a digit string. A leading ``-`` in a
    string is accepted only when ``minimum`` is negative. Booleans,
    floats, a leading ``+``, and decimal points are rejected.
    """
    _require_int(minimum, "minimum")
    _require_int(maximum, "maximum")
    if minimum > maximum:
        raise ValidationError("minimum must not exceed maximum")
    if isinstance(value, bool):
        raise ValidationError(f"{field} must be an integer")
    if isinstance(value, int):
        number = value
    elif isinstance(value, str):
        text = value.strip()
        if _INT_RE.match(text) is None:
            raise ValidationError(f"{field} must be an integer")
        if text.startswith("-") and minimum >= 0:
            raise ValidationError(f"{field} must be at least {minimum}")
        if len(text.lstrip("-")) > _MAX_DIGITS:
            raise ValidationError(f"{field} must be between {minimum} and {maximum}")
        number = int(text)
    else:
        raise ValidationError(f"{field} must be an integer")
    if number < minimum or number > maximum:
        raise ValidationError(f"{field} must be between {minimum} and {maximum}")
    return number


_TRUE_WORDS = ("1", "true", "yes")
_FALSE_WORDS = ("0", "false", "no")


def validate_bool(value, field) -> int:
    """Validate a boolean-ish value and return ``1`` or ``0``.

    Accepts ``True``/``False``, the integers ``0``/``1``, and the
    strings ``"0"``, ``"1"``, ``"true"``, ``"false"``, ``"yes"``,
    ``"no"`` (case-insensitive).
    """
    if isinstance(value, bool):
        return 1 if value else 0
    if isinstance(value, int):
        if value in (0, 1):
            return value
        raise ValidationError(f"{field} must be a boolean")
    if isinstance(value, str):
        text = value.strip().lower()
        if text in _TRUE_WORDS:
            return 1
        if text in _FALSE_WORDS:
            return 0
    raise ValidationError(f"{field} must be a boolean")


def validate_choice(value, choices, field) -> str:
    """Validate that ``value`` is one of ``choices``; return it stripped."""
    text = _require_str(value, field)
    if text not in choices:
        allowed = ", ".join(repr(choice) for choice in choices)
        raise ValidationError(f"{field} must be one of: {allowed}")
    return text
