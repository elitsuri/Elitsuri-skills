"""Pure domain helpers for SalonDesk Pro.

Money is always integer cents. Percentages (VAT, commission) are always
integer basis points, where 10000 bp == 100%. The default VAT rate is
1800 bp (18%).

Time model: all stored datetimes are *local naive* wall-clock times for
the salon (``YYYY-MM-DDTHH:MM:SS``). Inputs carrying a UTC offset (or
``Z``) are converted to the machine's local time and then stored naive,
so a booking made for 12:00+02:00 in a UTC+2 salon is stored as 12:00,
never silently shifted to UTC. ``created_at`` defaults likewise use
local time, so "today" reports agree with the salon's calendar day.
"""

from __future__ import annotations

import re
from datetime import date, datetime, time, timedelta

from .errors import ValidationError

DEFAULT_VAT_BP = 1800
MAX_CENTS = 10**12
MAX_QUANTITY = 10**6
MAX_BP = 10000
MAX_NAME_LENGTH = 200
MAX_TEXT_LENGTH = 2000
MAX_EMAIL_LENGTH = 254

_EMAIL_RE = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")


def today_iso() -> str:
    """Return today's local date as an ISO ``YYYY-MM-DD`` string."""
    return date.today().isoformat()


def now_local_iso() -> str:
    """Return the current local time in storage format (naive, seconds)."""
    return format_datetime(datetime.now())


def parse_date(value) -> date:
    """Parse a date from a ``date``/``datetime`` or an ISO string.

    Accepts ``YYYY-MM-DD`` and full ISO datetimes (the date part is used).
    Raises :class:`ValidationError` for anything else.
    """
    if isinstance(value, datetime):
        return parse_datetime(value).date()
    if isinstance(value, date):
        return value
    if isinstance(value, str):
        text = value.strip()
        if text:
            try:
                return date.fromisoformat(text)
            except ValueError:
                pass
            try:
                return parse_datetime(text).date()
            except ValidationError:
                pass
    raise ValidationError(f"Invalid date: {value!r}. Expected YYYY-MM-DD.")


def parse_datetime(value) -> datetime:
    """Parse a datetime from a ``datetime``/``date`` or an ISO string.

    Accepts ``YYYY-MM-DD``, ``YYYY-MM-DD HH:MM[:SS]`` and ISO-8601 forms
    with a ``T`` separator. A value with a UTC offset (or ``Z``) is
    converted to local wall-clock time; a value without an offset is
    already local. Raises :class:`ValidationError` for anything else,
    including values whose local conversion would overflow the
    representable date range.
    """
    if isinstance(value, datetime):
        result = value
    elif isinstance(value, date):
        result = datetime.combine(value, time.min)
    elif isinstance(value, str):
        text = value.strip()
        if not text:
            raise ValidationError("Invalid datetime: empty value.")
        candidate = text[:-1] + "+00:00" if text.endswith(("Z", "z")) else text
        try:
            result = datetime.fromisoformat(candidate)
        except ValueError:
            try:
                result = datetime.combine(date.fromisoformat(text), time.min)
            except ValueError:
                raise ValidationError(
                    f"Invalid datetime: {value!r}. "
                    "Expected YYYY-MM-DD HH:MM or ISO-8601."
                ) from None
    else:
        raise ValidationError(f"Invalid datetime: {value!r}.")
    if result.tzinfo is not None:
        try:
            result = result.astimezone().replace(tzinfo=None)
        except (OverflowError, OSError, ValueError):
            raise ValidationError(
                f"Invalid datetime: {value!r} is out of range in local time."
            ) from None
    return result


def format_datetime(value: datetime) -> str:
    """Format a datetime for storage (seconds precision, sortable)."""
    return value.replace(microsecond=0).isoformat(timespec="seconds")


def validate_int(value, field: str, *, minimum=None, maximum=None) -> int:
    """Validate that ``value`` is a true int within optional bounds."""
    if isinstance(value, bool) or not isinstance(value, int):
        raise ValidationError(f"{field} must be an integer.")
    if minimum is not None and value < minimum:
        raise ValidationError(f"{field} must be at least {minimum}.")
    if maximum is not None and value > maximum:
        raise ValidationError(f"{field} must be at most {maximum}.")
    return value


def validate_cents(value, field: str = "amount_cents", *, allow_zero: bool = True) -> int:
    """Validate an integer-cent money amount, bounded against huge ints."""
    minimum = 0 if allow_zero else 1
    return validate_int(value, field, minimum=minimum, maximum=MAX_CENTS)


def validate_bp(value, field: str) -> int:
    """Validate a basis-points value in the range 0..10000."""
    return validate_int(value, field, minimum=0, maximum=MAX_BP)


def _check_text(value: str, field: str, max_length: int, *, allow_newlines: bool) -> str:
    if len(value) > max_length:
        raise ValidationError(f"{field} must be at most {max_length} characters.")
    for char in value:
        code = ord(char)
        if code == 127 or (code < 32 and not (allow_newlines and char in "\t\n\r")):
            raise ValidationError(f"{field} must not contain control characters.")
    return value


def validate_name(value, field: str = "name", *,
                  max_length: int = MAX_NAME_LENGTH) -> str:
    """Validate and strip a required non-empty text field.

    Capped at ``max_length`` characters (200 by default) and free of
    control characters (including ANSI escape sequences), so names are
    safe to print in a terminal, a CSV cell, or a web page.
    """
    if not isinstance(value, str) or not value.strip():
        raise ValidationError(f"{field} must be a non-empty string.")
    return _check_text(value.strip(), field, max_length, allow_newlines=False)


def validate_optional_text(value, field: str, *,
                           max_length: int = MAX_TEXT_LENGTH) -> str:
    """Validate an optional text field, returning it stripped.

    Capped at ``max_length`` characters (2000 by default). Tabs and
    newlines are allowed (multi-line notes); other control characters,
    including ANSI escapes, are rejected.
    """
    if value is None:
        return ""
    if not isinstance(value, str):
        raise ValidationError(f"{field} must be a string.")
    return _check_text(value.strip(), field, max_length, allow_newlines=True)


def validate_email(value, field: str = "email") -> str:
    """Validate an optional email address; empty means "not recorded"."""
    email = validate_optional_text(value, field, max_length=MAX_EMAIL_LENGTH)
    if email and not _EMAIL_RE.match(email):
        raise ValidationError(f"{field} must be a valid email address.")
    return email


def vat_amount(subtotal_after_discount: int, vat_bp: int = DEFAULT_VAT_BP) -> int:
    """Return VAT in cents on a discounted subtotal, rounded half-up."""
    validate_cents(subtotal_after_discount, "subtotal_after_discount")
    validate_bp(vat_bp, "vat_bp")
    return (subtotal_after_discount * vat_bp + 5000) // 10000


def overlaps(a_start, a_end, b_start, b_end) -> bool:
    """Return True when half-open intervals [a_start, a_end) and
    [b_start, b_end) overlap. Touching endpoints do not overlap, so
    back-to-back appointments are allowed."""
    a_start = parse_datetime(a_start)
    a_end = parse_datetime(a_end)
    b_start = parse_datetime(b_start)
    b_end = parse_datetime(b_end)
    return a_start < b_end and b_start < a_end


def add_minutes(value: datetime, minutes: int) -> datetime:
    """Return ``value`` shifted by ``minutes`` minutes.

    Raises :class:`ValidationError` instead of ``OverflowError`` when
    the result falls outside the representable date range (for example
    booking late on 9999-12-31).
    """
    try:
        return value + timedelta(minutes=minutes)
    except OverflowError:
        raise ValidationError("The resulting date/time is out of range.") from None
