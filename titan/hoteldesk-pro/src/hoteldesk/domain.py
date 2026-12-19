"""Pure domain logic for HotelDesk Pro: validation and money/date math.

This module has no database or I/O dependencies. Money is always integer
cents; floats are rejected wherever money or counts are expected. Dates
are strict ISO ``YYYY-MM-DD`` strings. All validators raise
:class:`~hoteldesk.errors.ValidationError` on bad input.
"""

from __future__ import annotations

import re
from datetime import date, timedelta

from .errors import ValidationError

MAX_CENTS = 10**12
MIN_YEAR = 2000
MAX_YEAR = 2100

RESERVATION_STATUSES = ("reserved", "checked_in", "checked_out", "cancelled", "no_show")
ROOM_STATUSES = ("clean", "dirty", "cleaning", "out_of_order")
HOUSEKEEPING_STATUSES = ("pending", "in_progress", "done")
MAINTENANCE_STATUSES = ("open", "in_progress", "resolved")
MAINTENANCE_PRIORITIES = ("low", "normal", "high", "urgent")
CHARGE_KINDS = (
    "room",
    "breakfast",
    "minibar",
    "laundry",
    "parking",
    "other",
    "cancellation_fee",
    "tax",
)
PAYMENT_METHODS = ("cash", "card", "transfer", "other")
CHANNELS = ("direct", "phone", "walk_in", "ota", "other")

# Digits with an optional fraction of one or two digits. No sign (handled
# separately), no thousands separators, no exponent, no bare decimal point.
_MONEY_RE = re.compile(r"^([0-9]+)(?:\.([0-9]{1,2}))?$")
_DATE_RE = re.compile(r"^([0-9]{4})-([0-9]{2})-([0-9]{2})$")
_INT_RE = re.compile(r"^-?[0-9]+$")
_EMAIL_LOCAL_RE = re.compile(r"^[A-Za-z0-9.!#$%&'*+/=?^_`{|}~-]+$")
_EMAIL_LABEL_RE = re.compile(r"^[A-Za-z0-9](?:[A-Za-z0-9-]*[A-Za-z0-9])?$")

_MAX_PERCENT_BP = 1_000_000  # 10,000% -- generous ceiling, catches typos.


def parse_money_to_cents(value, *, allow_negative=False) -> int:
    """Parse a money string such as ``"12"``, ``"12.3"`` or ``"12.34"``.

    Only strings are accepted: booleans, floats, ints and other types are
    rejected so money never sneaks in through binary floating point.
    Thousands separators, currency symbols, exponents and more than two
    decimal places are rejected. The absolute result is capped at
    :data:`MAX_CENTS`. A leading ``-`` is accepted only when
    ``allow_negative`` is true.
    """
    if isinstance(value, bool) or not isinstance(value, str):
        raise ValidationError("amount must be a string such as '12.34'")
    text = value.strip()
    negative = False
    if text.startswith("-"):
        if not allow_negative:
            raise ValidationError("amount must not be negative")
        negative = True
        text = text[1:]
    elif text.startswith("+"):
        raise ValidationError("amount must not have a leading '+' sign")
    match = _MONEY_RE.match(text)
    if match is None:
        raise ValidationError(f"invalid amount: {value!r}")
    whole, fraction = match.groups()
    # Guard against absurdly long digit strings before converting.
    if len(whole) > 15:
        raise ValidationError("amount is too large")
    cents = int(whole) * 100
    if fraction is not None:
        cents += int(fraction.ljust(2, "0"))
    if cents > MAX_CENTS:
        raise ValidationError("amount is too large")
    return -cents if negative else cents


def format_cents(cents) -> str:
    """Format integer cents as a plain decimal string, e.g. ``"12.34"``.

    Only real ints are accepted (booleans are rejected). No thousands
    separators and no currency symbol are added, so the result round-trips
    through :func:`parse_money_to_cents` (with ``allow_negative=True`` for
    negative values).
    """
    if isinstance(cents, bool) or not isinstance(cents, int):
        raise ValidationError("cents must be an integer")
    sign = "-" if cents < 0 else ""
    absolute = abs(cents)
    return f"{sign}{absolute // 100}.{absolute % 100:02d}"


def _parse_date(value, field: str) -> date:
    if isinstance(value, bool) or not isinstance(value, str):
        raise ValidationError(f"{field} must be a date string 'YYYY-MM-DD'")
    match = _DATE_RE.match(value.strip())
    if match is None:
        raise ValidationError(f"{field} must be a date string 'YYYY-MM-DD'")
    year, month, day = (int(part) for part in match.groups())
    if not MIN_YEAR <= year <= MAX_YEAR:
        raise ValidationError(f"{field} year must be between {MIN_YEAR} and {MAX_YEAR}")
    try:
        return date(year, month, day)
    except ValueError:
        raise ValidationError(f"{field} is not a real calendar date") from None


def validate_date(value, field="date") -> str:
    """Validate a strict ISO date string and return it normalized.

    The value must be ``YYYY-MM-DD``, a real calendar date, with the year
    between :data:`MIN_YEAR` and :data:`MAX_YEAR` inclusive.
    """
    return _parse_date(value, field).isoformat()


def validate_text(value, field, *, required=True, max_len=200) -> str:
    """Validate free text: must be a string, returned stripped.

    Control characters (including tab and newline) are rejected anywhere
    in the input. When ``required`` is true the stripped value must be
    non-empty. The stripped length must not exceed ``max_len``.
    """
    if isinstance(max_len, bool) or not isinstance(max_len, int) or max_len < 0:
        raise ValidationError("max_len must be a non-negative integer")
    if isinstance(value, bool) or not isinstance(value, str):
        raise ValidationError(f"{field} must be text")
    for char in value:
        code = ord(char)
        if code < 32 or 127 <= code <= 159:
            raise ValidationError(f"{field} must not contain control characters")
    text = value.strip()
    if required and not text:
        raise ValidationError(f"{field} is required")
    if len(text) > max_len:
        raise ValidationError(f"{field} must be at most {max_len} characters")
    return text


def validate_email(value) -> str:
    """Validate an email address; the empty string is allowed.

    This is a deliberately simple shape check (one ``@``, a dotted domain
    with a plausible final label), not full RFC 5322 validation. The
    stripped address is returned unchanged otherwise.
    """
    if isinstance(value, bool) or not isinstance(value, str):
        raise ValidationError("email must be text")
    email = value.strip()
    if not email:
        return ""
    if len(email) > 254:
        raise ValidationError("email is too long")
    if email.count("@") != 1:
        raise ValidationError("email must contain exactly one '@'")
    local, domain = email.split("@")
    if not local or len(local) > 64 or _EMAIL_LOCAL_RE.match(local) is None:
        raise ValidationError("email has an invalid local part")
    if local.startswith(".") or local.endswith(".") or ".." in local:
        raise ValidationError("email has an invalid local part")
    labels = domain.split(".")
    if len(labels) < 2:
        raise ValidationError("email domain must contain a dot")
    for label in labels:
        if not label or len(label) > 63 or _EMAIL_LABEL_RE.match(label) is None:
            raise ValidationError("email has an invalid domain")
    if len(labels[-1]) < 2 or not labels[-1].isalpha():
        raise ValidationError("email has an invalid domain")
    return email


def validate_int(value, field, *, minimum, maximum) -> int:
    """Validate an integer given as an int or a digit string.

    Booleans and floats are rejected. Digit strings may carry a leading
    ``-`` (useful when ``minimum`` is negative); separators, decimal
    points and exponents are rejected. The result must lie within
    ``[minimum, maximum]``.
    """
    for bound, name in ((minimum, "minimum"), (maximum, "maximum")):
        if isinstance(bound, bool) or not isinstance(bound, int):
            raise ValidationError(f"{name} must be an integer")
    if minimum > maximum:
        raise ValidationError("minimum must not exceed maximum")
    if isinstance(value, bool):
        raise ValidationError(f"{field} must be an integer")
    if isinstance(value, int):
        number = value
    elif isinstance(value, str):
        text = value.strip()
        if _INT_RE.match(text) is None or len(text.lstrip("-")) > 18:
            raise ValidationError(f"{field} must be an integer")
        number = int(text)
    else:
        raise ValidationError(f"{field} must be an integer")
    if number < minimum or number > maximum:
        raise ValidationError(f"{field} must be between {minimum} and {maximum}")
    return number


def validate_choice(value, choices, field) -> str:
    """Validate that ``value`` is exactly one of ``choices``."""
    if isinstance(value, bool) or not isinstance(value, str):
        raise ValidationError(f"{field} must be one of: {', '.join(choices)}")
    text = value.strip()
    if text not in choices:
        raise ValidationError(f"{field} must be one of: {', '.join(choices)}")
    return text


def nights_between(check_in, check_out) -> int:
    """Return the number of nights between two dates; must be positive."""
    start = _parse_date(check_in, "check_in")
    end = _parse_date(check_out, "check_out")
    nights = (end - start).days
    if nights <= 0:
        raise ValidationError("check_out must be after check_in")
    return nights


def date_range(check_in, check_out) -> list[str]:
    """Return each night date in the half-open range [check_in, check_out)."""
    start = _parse_date(check_in, "check_in")
    end = _parse_date(check_out, "check_out")
    nights = (end - start).days
    if nights <= 0:
        raise ValidationError("check_out must be after check_in")
    return [(start + timedelta(days=offset)).isoformat() for offset in range(nights)]


def overlaps(a_in, a_out, b_in, b_out) -> bool:
    """Return True when half-open ranges [a_in, a_out) and [b_in, b_out) overlap.

    Back-to-back stays (one guest checks out the day another checks in)
    do not overlap. Each range must itself be non-empty.
    """
    a_start = _parse_date(a_in, "a_in")
    a_end = _parse_date(a_out, "a_out")
    b_start = _parse_date(b_in, "b_in")
    b_end = _parse_date(b_out, "b_out")
    if a_end <= a_start:
        raise ValidationError("a_out must be after a_in")
    if b_end <= b_start:
        raise ValidationError("b_out must be after b_in")
    return a_start < b_end and b_start < a_end


def _validate_cents_amount(value, field: str) -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        raise ValidationError(f"{field} must be an integer number of cents")
    if value < 0:
        raise ValidationError(f"{field} must not be negative")
    if value > MAX_CENTS:
        raise ValidationError(f"{field} is too large")
    return value


def cancellation_fee_cents(total_room_cents, first_night_cents, check_in, cancel_date) -> int:
    """Compute the cancellation fee in cents.

    Policy, by whole days between ``cancel_date`` and ``check_in``:
    7 or more days before check-in: no fee; 2-6 days before: 50% of the
    total room charge, rounded half up; 0-1 days before, on the day, or
    after check-in: the first night's rate.
    """
    total = _validate_cents_amount(total_room_cents, "total_room_cents")
    first_night = _validate_cents_amount(first_night_cents, "first_night_cents")
    start = _parse_date(check_in, "check_in")
    cancelled = _parse_date(cancel_date, "cancel_date")
    days_before = (start - cancelled).days
    if days_before >= 7:
        return 0
    if days_before >= 2:
        return (total + 1) // 2  # 50%, round half up
    return first_night


def percent_of_cents(cents, percent_bp) -> int:
    """Return ``percent_bp`` basis points of ``cents``, rounded half up.

    10,000 basis points is 100%. ``percent_bp`` must be a non-negative
    integer; ``cents`` may be negative (adjustments), in which case
    rounding is half up in the mathematical sense (toward +infinity at
    the exact half).
    """
    if isinstance(cents, bool) or not isinstance(cents, int):
        raise ValidationError("cents must be an integer")
    if abs(cents) > MAX_CENTS:
        raise ValidationError("cents is too large")
    if isinstance(percent_bp, bool) or not isinstance(percent_bp, int):
        raise ValidationError("percent_bp must be an integer")
    if percent_bp < 0 or percent_bp > _MAX_PERCENT_BP:
        raise ValidationError(f"percent_bp must be between 0 and {_MAX_PERCENT_BP}")
    return (cents * percent_bp + 5000) // 10000


def today_iso() -> str:
    """Return today's local date as an ISO ``YYYY-MM-DD`` string."""
    return date.today().isoformat()


__all__ = [
    "MAX_CENTS",
    "MIN_YEAR",
    "MAX_YEAR",
    "RESERVATION_STATUSES",
    "ROOM_STATUSES",
    "HOUSEKEEPING_STATUSES",
    "MAINTENANCE_STATUSES",
    "MAINTENANCE_PRIORITIES",
    "CHARGE_KINDS",
    "PAYMENT_METHODS",
    "CHANNELS",
    "parse_money_to_cents",
    "format_cents",
    "validate_date",
    "validate_text",
    "validate_email",
    "validate_int",
    "validate_choice",
    "nights_between",
    "date_range",
    "overlaps",
    "cancellation_fee_cents",
    "percent_of_cents",
    "today_iso",
]
