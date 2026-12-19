"""Validators and pure helpers for CleaningDesk Pro.

This module has no I/O and no database access.  All money is handled
as integer cents; parsing converts user input (whole currency units)
into cents exactly once, at the boundary, so the rest of the system
never touches floats for money.
"""

from __future__ import annotations

import math
import re
from datetime import date, datetime, time
from decimal import Decimal, InvalidOperation

from .errors import ValidationError

__all__ = [
    "JOB_STATUSES",
    "CHARGE_STATUSES",
    "PAYMENT_METHODS",
    "ISSUE_SEVERITIES",
    "ISSUE_STATUSES",
    "DEFAULT_TAX_RATE_BP",
    "parse_money",
    "format_money",
    "parse_date",
    "parse_time",
    "time_to_minutes",
    "minutes_to_time",
    "require_text",
    "optional_text",
    "validate_email",
    "validate_phone",
    "require_int",
    "overlaps",
    "vat_cents",
    "MAX_MONEY_CENTS",
    "MAX_ABS_INT",
    "MAX_ID",
]

JOB_STATUSES = ("scheduled", "in_progress", "completed", "cancelled", "no_access")
CHARGE_STATUSES = ("open", "partial", "paid", "void")
PAYMENT_METHODS = ("cash", "card", "transfer", "check", "other")
ISSUE_SEVERITIES = ("low", "medium", "high")
ISSUE_STATUSES = ("open", "resolved")

# Default VAT rate in basis points (1800 bp = 18.00%).
DEFAULT_TAX_RATE_BP = 1800

# Hard magnitude caps.  Money and generic quantities are capped far
# below the SQLite int64 range so sums, VAT and totals can never
# overflow storage; row ids may use the full positive int64 range.
MAX_MONEY_CENTS = 10 ** 15
MAX_ABS_INT = 10 ** 15
MAX_ID = 2 ** 63 - 1

# Plain decimal money: ASCII digits, optionally one dot and 1-2
# decimals.  This deliberately rejects thousands separators,
# scientific notation, signs, currency symbols, underscores, ".5",
# "12." and non-ASCII (e.g. Arabic-Indic) digits: [0-9], never \d.
_MONEY_RE = re.compile(r"^[0-9]+(?:\.[0-9]{1,2})?$")
_DATE_RE = re.compile(r"^[0-9]{4}-[0-9]{2}-[0-9]{2}$")
_TIME_RE = re.compile(r"^[0-9]{2}:[0-9]{2}$")
_PLAIN_INT_RE = re.compile(r"^-?[0-9]+$")
_EMAIL_RE = re.compile(
    r"^[A-Za-z0-9.!#$%&'*+/=?^_`{|}~-]+"
    r"@[A-Za-z0-9](?:[A-Za-z0-9-]*[A-Za-z0-9])?"
    r"(?:\.[A-Za-z0-9](?:[A-Za-z0-9-]*[A-Za-z0-9])?)+$"
)
_PHONE_CHARS_RE = re.compile(r"^[0-9+\- ()]+$")


def parse_money(value) -> int:
    """Parse a money amount into integer cents.

    Accepted inputs, all interpreted as whole currency units:

    - ``int``: whole units, e.g. ``12`` -> ``1200`` cents.
    - ``float`` / ``Decimal``: converted via ``Decimal(str(value))``
      so binary float noise never leaks in; at most 2 decimal places.
    - ``str``: ``"12"``, ``"12.3"`` or ``"12.34"`` (surrounding
      whitespace is ignored).

    Booleans, negatives, more than 2 decimal places, thousands
    separators, scientific notation, empty/non-numeric strings, and
    amounts over ``MAX_MONEY_CENTS`` cents raise
    :class:`ValidationError`.
    """
    if isinstance(value, bool):
        raise ValidationError("money amount must be a number, not a boolean")
    if isinstance(value, int):
        if value < 0:
            raise ValidationError("money amount must not be negative")
        if value > MAX_MONEY_CENTS // 100:
            raise ValidationError("money amount is out of range")
        return value * 100
    if isinstance(value, float):
        if not math.isfinite(value):
            raise ValidationError("money amount must be a finite number")
        return _decimal_to_cents(Decimal(str(value)))
    if isinstance(value, Decimal):
        return _decimal_to_cents(value)
    if isinstance(value, str):
        text = value.strip()
        if not _MONEY_RE.match(text):
            raise ValidationError(
                "money amount must look like '12', '12.3' or '12.34'"
            )
        return _decimal_to_cents(Decimal(text))
    raise ValidationError(
        f"money amount must be a number or string, not {type(value).__name__}"
    )


def _decimal_to_cents(amount: Decimal) -> int:
    if not amount.is_finite():
        raise ValidationError("money amount must be a finite number")
    if amount < 0:
        raise ValidationError("money amount must not be negative")
    # Decimal exponent < -2 means more than two decimal places were
    # written (e.g. Decimal("12.340") or Decimal("1.005")).
    if amount.as_tuple().exponent < -2:
        raise ValidationError("money amount must have at most 2 decimal places")
    # Reject by magnitude before int() so absurd inputs (a 5000-digit
    # string, Decimal("1e999999")) never materialise a giant integer
    # or trip Python's int-string conversion limit with ValueError.
    if amount.adjusted() > 15:
        raise ValidationError("money amount is out of range")
    try:
        cents = int(amount * 100)
    except (InvalidOperation, OverflowError, ValueError) as exc:
        raise ValidationError("money amount is out of range") from exc
    if cents > MAX_MONEY_CENTS:
        raise ValidationError("money amount is out of range")
    return cents


def format_money(cents: int) -> str:
    """Format integer cents as a plain decimal string.

    ``1234`` -> ``"12.34"``, ``5`` -> ``"0.05"``, ``0`` -> ``"0.00"``.
    Negative values (e.g. a negative profit figure) keep their sign:
    ``-123`` -> ``"-1.23"``.
    """
    if isinstance(cents, bool) or not isinstance(cents, int):
        raise ValidationError("cents must be an integer")
    sign = "-" if cents < 0 else ""
    units, remainder = divmod(abs(cents), 100)
    return f"{sign}{units}.{remainder:02d}"


def parse_date(value) -> str:
    """Validate and normalize a date to ISO ``YYYY-MM-DD``.

    Accepts ``datetime.date`` (and ``datetime.datetime``, whose date
    part is taken) or a strict ``YYYY-MM-DD`` string naming a real
    calendar date.
    """
    if isinstance(value, datetime):
        return value.date().isoformat()
    if isinstance(value, date):
        return value.isoformat()
    if isinstance(value, str):
        text = value.strip()
        if _DATE_RE.match(text):
            try:
                return date.fromisoformat(text).isoformat()
            except ValueError:
                pass
    raise ValidationError("date must be a real calendar date as YYYY-MM-DD")


def parse_time(value) -> str:
    """Validate and normalize a time of day to ``HH:MM`` (00:00-23:59).

    Accepts a strict ``HH:MM`` string or a ``datetime.time`` with zero
    seconds/microseconds.  ``"24:00"`` is not a valid start time; it is
    only produced by :func:`minutes_to_time` for end times.
    """
    if isinstance(value, time):
        if value.second or value.microsecond:
            raise ValidationError("time must be whole minutes as HH:MM")
        return f"{value.hour:02d}:{value.minute:02d}"
    if isinstance(value, str):
        text = value.strip()
        if _TIME_RE.match(text):
            hour, minute = int(text[:2]), int(text[3:])
            if hour <= 23 and minute <= 59:
                return text
    raise ValidationError("time must be HH:MM between 00:00 and 23:59")


def time_to_minutes(value) -> int:
    """Convert ``HH:MM`` to minutes since midnight.

    ``"24:00"`` is accepted (1440) so end times produced by
    :func:`minutes_to_time` round-trip.
    """
    if isinstance(value, str) and value.strip() == "24:00":
        return 1440
    text = parse_time(value)
    return int(text[:2]) * 60 + int(text[3:])


def _require_minutes(value, field: str) -> int:
    """Strict minute count: a real int (not bool/str) within 0..1440."""
    if isinstance(value, bool) or not isinstance(value, int):
        raise ValidationError(f"{field} must be an integer number of minutes")
    if not 0 <= value <= 1440:
        raise ValidationError(f"{field} must be between 0 and 1440")
    return value


def minutes_to_time(minutes: int) -> str:
    """Convert minutes since midnight to ``HH:MM``.

    The range is 0..1440; 1440 renders as ``"24:00"`` (end-of-day end
    times only).  Anything outside raises :class:`ValidationError`.
    """
    value = _require_minutes(minutes, "minutes")
    hour, minute = divmod(value, 60)
    return f"{hour:02d}:{minute:02d}"


def require_text(value, field, max_len: int = 500) -> str:
    """Return ``value`` stripped, requiring non-empty text.

    ``field`` names the field in error messages.  Non-strings, blank
    strings, and strings longer than ``max_len`` (after stripping)
    raise :class:`ValidationError`.
    """
    if not isinstance(value, str):
        raise ValidationError(f"{field} is required and must be text")
    text = value.strip()
    if not text:
        raise ValidationError(f"{field} must not be empty")
    if len(text) > max_len:
        raise ValidationError(f"{field} must be at most {max_len} characters")
    return text


def optional_text(value, max_len: int = 1000) -> str:
    """Return ``value`` stripped; ``None`` becomes ``""``.

    Non-string, non-None values and over-long strings raise
    :class:`ValidationError`.
    """
    if value is None:
        return ""
    if not isinstance(value, str):
        raise ValidationError("text value must be a string")
    text = value.strip()
    if len(text) > max_len:
        raise ValidationError(f"text must be at most {max_len} characters")
    return text


def validate_email(value) -> str:
    """Validate an optional email address; ``""``/``None`` pass as ``""``.

    The check is a basic shape check (one ``@``, dotted domain with a
    final label of at least two letters, no spaces, max 254 chars),
    not a deliverability check.  The address is returned stripped with
    its original case preserved.
    """
    if value is None:
        return ""
    if not isinstance(value, str):
        raise ValidationError("email must be text")
    text = value.strip()
    if not text:
        return ""
    local, _, domain = text.partition("@")
    final_label = domain.rpartition(".")[2]
    if (
        len(text) > 254
        or not _EMAIL_RE.match(text)
        or local.startswith(".")
        or local.endswith(".")
        or ".." in text
        or len(final_label) < 2
        or not final_label.isalpha()
    ):
        raise ValidationError("email address is not valid")
    return text


def validate_phone(value) -> str:
    """Validate an optional phone number; ``""``/``None`` pass as ``""``.

    Allowed characters are digits, ``+``, ``-``, spaces and parentheses.
    The stripped value must be 5..30 characters, contain at least five
    digits, and a ``+`` may only appear once, at the start.
    """
    if value is None:
        return ""
    if not isinstance(value, str):
        raise ValidationError("phone must be text")
    text = value.strip()
    if not text:
        return ""
    digits = sum("0" <= ch <= "9" for ch in text)
    if (
        not 5 <= len(text) <= 30
        or not _PHONE_CHARS_RE.match(text)
        or digits < 5
        or text.count("+") > 1
        or ("+" in text and not text.startswith("+"))
    ):
        raise ValidationError("phone number is not valid")
    return text


def require_int(value, field, minimum=None, maximum=None) -> int:
    """Coerce ``value`` to an int or raise :class:`ValidationError`.

    Accepts ints, integral floats/Decimals (``3.0``), and plain integer
    strings (``"42"``, ``"-7"``).  Rejects booleans, non-integral
    numbers, strings that are not plain ASCII integers (``"3.0"``,
    ``"1e3"``, ``"  "``, non-ASCII digits), and magnitudes beyond
    ``MAX_ABS_INT`` on any side the caller did not bound explicitly.
    ``minimum``/``maximum`` are inclusive bounds.
    """
    result: int
    if isinstance(value, bool):
        raise ValidationError(f"{field} must be an integer")
    if isinstance(value, int):
        result = value
    elif isinstance(value, float):
        if not math.isfinite(value) or not value.is_integer():
            raise ValidationError(f"{field} must be an integer")
        if abs(value) > MAX_ID:
            raise ValidationError(f"{field} is out of range")
        result = int(value)
    elif isinstance(value, Decimal):
        if not value.is_finite() or value != value.to_integral_value():
            raise ValidationError(f"{field} must be an integer")
        # Magnitude check before int(): Decimal("1e999999") must raise
        # ValidationError, not try to build a million-digit integer.
        if value.adjusted() > 18:
            raise ValidationError(f"{field} is out of range")
        result = int(value)
    elif isinstance(value, str):
        text = value.strip()
        if not _PLAIN_INT_RE.match(text):
            raise ValidationError(f"{field} must be an integer")
        # More than 19 digits is out of every supported range; check
        # length first so a 5000-digit string raises ValidationError
        # instead of ValueError from the int-conversion digit limit.
        if len(text.lstrip("-")) > 19:
            raise ValidationError(f"{field} is out of range")
        result = int(text)
    else:
        raise ValidationError(f"{field} must be an integer")
    # Generic magnitude cap; an explicit minimum/maximum from the
    # caller replaces the cap on that side (ids pass maximum=MAX_ID).
    low = -MAX_ABS_INT if minimum is None else minimum
    high = MAX_ABS_INT if maximum is None else maximum
    if result < low:
        raise ValidationError(f"{field} must be at least {low}")
    if result > high:
        raise ValidationError(f"{field} must be at most {high}")
    return result


def overlaps(start_a, dur_a, start_b, dur_b) -> bool:
    """Half-open interval overlap test, all values in minutes.

    Intervals are ``[start, start + duration)``: a job ending at 10:00
    and another starting at 10:00 do not overlap.  A zero-duration
    interval overlaps nothing.  Starts must be within 0..1440 and
    durations within 0..1440.
    """
    a_start = _require_minutes(start_a, "start_a")
    a_dur = _require_minutes(dur_a, "dur_a")
    b_start = _require_minutes(start_b, "start_b")
    b_dur = _require_minutes(dur_b, "dur_b")
    if a_dur == 0 or b_dur == 0:
        return False
    return a_start < b_start + b_dur and b_start < a_start + a_dur


def vat_cents(net_cents, tax_rate_bp) -> int:
    """VAT amount in cents for a net amount, rounded half-up.

    ``tax_rate_bp`` is the rate in basis points (1800 = 18.00%), in
    the range 0..10000.  Pure integer math:
    ``(net * bp + 5000) // 10000``.
    """
    net = require_int(net_cents, "net_cents", minimum=0)
    bp = require_int(tax_rate_bp, "tax_rate_bp", minimum=0, maximum=10000)
    return (net * bp + 5000) // 10000
