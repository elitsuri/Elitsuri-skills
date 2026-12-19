"""Pure domain rules for VetDesk Pro (no I/O).

Everything in this module is deterministic and side-effect free: constants,
input validation, calendar arithmetic, interval overlap checks, money
parsing/formatting (integer cents only), and CSV formula-injection guarding.

Conventions shared by the whole product:

* Dates are ``"YYYY-MM-DD"`` strings; datetimes are ``"YYYY-MM-DDTHH:MM"``
  strings (minute precision, local clinic time, no timezone).
* Money is always an integer number of cents; floats never represent money.
* Every validator raises :class:`~vetdesk.errors.ValidationError` with a
  human-readable message naming the offending field.
"""

import calendar
import math
import re
from datetime import date, datetime

from vetdesk.errors import ValidationError

# --------------------------------------------------------------------------
# Constants
# --------------------------------------------------------------------------

SPECIES = ("dog", "cat", "bird", "rabbit", "reptile", "other")
SEXES = ("male", "female", "unknown")

APPOINTMENT_STATUSES = (
    "scheduled",
    "checked_in",
    "in_progress",
    "completed",
    "cancelled",
    "no_show",
)

# Allowed next statuses for each appointment status. Terminal statuses
# (completed, cancelled, no_show) map to an empty set.
APPOINTMENT_TRANSITIONS = {
    "scheduled": frozenset({"checked_in", "cancelled", "no_show"}),
    "checked_in": frozenset({"in_progress", "cancelled", "no_show"}),
    "in_progress": frozenset({"completed", "cancelled"}),
    "completed": frozenset(),
    "cancelled": frozenset(),
    "no_show": frozenset(),
}

# Statuses that still occupy a veterinarian's time slot.
ACTIVE_APPOINTMENT_STATUSES = ("scheduled", "checked_in", "in_progress")

ROLES = ("vet", "nurse", "receptionist")
PAYMENT_METHODS = ("cash", "card", "transfer", "other")

VACCINE_TYPES = (
    "rabies",
    "distemper",
    "parvo",
    "feline_leukemia",
    "bordetella",
    "other",
)

# Default booster interval per vaccine type, in months. Used to compute a
# vaccination due date when the caller does not supply one explicitly.
DEFAULT_VACCINE_VALIDITY_MONTHS = {
    "rabies": 36,
    "distemper": 36,
    "parvo": 36,
    "feline_leukemia": 12,
    "bordetella": 6,
    "other": 12,
}

# Hard bounds that keep bad input from poisoning the database.
MAX_CENTS = 10**12
MAX_TEXT = 500
MAX_NOTES = 5000

_DATE_RE = re.compile(r"^(\d{4})-(\d{2})-(\d{2})$")
_DATETIME_RE = re.compile(
    r"^(\d{4})-(\d{2})-(\d{2})[T ](\d{2}):(\d{2})(?::(\d{2}))?$"
)
_MONEY_RE = re.compile(r"^(\d+)(?:\.(\d{1,2}))?$")


# --------------------------------------------------------------------------
# Validators
# --------------------------------------------------------------------------

def validate_text(value, field, required=True, max_len=MAX_TEXT):
    """Validate and normalize a text field, returning the stripped string.

    ``None`` is treated as empty. When ``required`` is false, empty input
    returns ``""`` instead of raising. Non-string input always raises.
    """
    if value is None:
        value = ""
    if not isinstance(value, str):
        raise ValidationError(f"{field} must be text.")
    cleaned = value.strip()
    # Reject C0/C1 control characters (terminal-escape / log injection).
    # Long notes fields (max_len > MAX_TEXT) may contain newline and tab;
    # every other field rejects all controls, including newline/tab.
    allow_newline_tab = max_len > MAX_TEXT
    for char in cleaned:
        code = ord(char)
        if code < 32 or 127 <= code <= 159:
            if allow_newline_tab and char in ("\n", "\t"):
                continue
            raise ValidationError(
                f"{field} must not contain control characters."
            )
    if required and not cleaned:
        raise ValidationError(f"{field} is required.")
    if len(cleaned) > max_len:
        raise ValidationError(
            f"{field} must be at most {max_len} characters."
        )
    return cleaned


def validate_choice(value, field, choices):
    """Return ``value`` if it is one of ``choices``, else raise."""
    if value not in choices:
        allowed = ", ".join(str(choice) for choice in choices)
        raise ValidationError(f"{field} must be one of: {allowed}.")
    return value


def validate_cents(value, field, allow_zero=False, allow_negative=False):
    """Validate an integer-cents amount and return it unchanged.

    Booleans are rejected even though ``bool`` subclasses ``int`` in Python,
    and floats/strings are never coerced: money must arrive as exact cents.
    """
    if isinstance(value, bool) or not isinstance(value, int):
        raise ValidationError(f"{field} must be an integer number of cents.")
    if abs(value) > MAX_CENTS:
        raise ValidationError(f"{field} is out of the allowed range.")
    if value < 0 and not allow_negative:
        raise ValidationError(f"{field} must not be negative.")
    if value == 0 and not allow_zero:
        raise ValidationError(f"{field} must be greater than zero.")
    return value


def validate_positive_int(value, field, max_value=10**9):
    """Validate a strictly positive integer (rejecting bool/non-int)."""
    if isinstance(value, bool) or not isinstance(value, int):
        raise ValidationError(f"{field} must be a whole number.")
    if value <= 0:
        raise ValidationError(f"{field} must be greater than zero.")
    if value > max_value:
        raise ValidationError(f"{field} must be at most {max_value}.")
    return value


def validate_weight_kg(value, field="weight_kg"):
    """Validate a body weight in kilograms, returning it as a float.

    Accepts ints and floats in the half-open range (0, 500]; rejects bool,
    NaN, infinity, strings, and non-positive or implausibly large values.
    """
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ValidationError(f"{field} must be a number of kilograms.")
    weight = float(value)
    if math.isnan(weight) or math.isinf(weight):
        raise ValidationError(f"{field} must be a finite number.")
    if weight <= 0 or weight > 500:
        raise ValidationError(f"{field} must be greater than 0 and at most 500.")
    return weight


def validate_date(value, field):
    """Validate a calendar date, returning a ``"YYYY-MM-DD"`` string.

    Accepts a ``datetime.date`` or a strict ``YYYY-MM-DD`` string. Impossible
    dates (for example February 30) are rejected.
    """
    if isinstance(value, datetime):
        # datetime is a date subclass; keep only its calendar date part.
        value = value.date()
    if isinstance(value, date):
        return f"{value.year:04d}-{value.month:02d}-{value.day:02d}"
    if not isinstance(value, str):
        raise ValidationError(f"{field} must be a date (YYYY-MM-DD).")
    text = value.strip()
    match = _DATE_RE.match(text)
    if not match:
        raise ValidationError(f"{field} must be a date (YYYY-MM-DD).")
    year, month, day = (int(part) for part in match.groups())
    try:
        parsed = date(year, month, day)
    except ValueError:
        raise ValidationError(f"{field} is not a real calendar date.") from None
    return f"{parsed.year:04d}-{parsed.month:02d}-{parsed.day:02d}"


def validate_datetime(value, field):
    """Validate a minute-precision datetime, returning ``"YYYY-MM-DDTHH:MM"``.

    Accepts a ``datetime.datetime`` (seconds/microseconds must be zero) or a
    string using ``T`` or a space as the separator. Seconds may be present
    only when they are exactly ``:00``; nonzero seconds are rejected rather
    than silently truncated, so appointments never shift by accident.
    """
    if isinstance(value, datetime):
        if value.second or value.microsecond:
            raise ValidationError(f"{field} must be exact to the minute.")
        return (f"{value.year:04d}-{value.month:02d}-{value.day:02d}"
                f"T{value.hour:02d}:{value.minute:02d}")
    if not isinstance(value, str):
        raise ValidationError(f"{field} must be a datetime (YYYY-MM-DDTHH:MM).")
    text = value.strip()
    match = _DATETIME_RE.match(text)
    if not match:
        raise ValidationError(f"{field} must be a datetime (YYYY-MM-DDTHH:MM).")
    year, month, day, hour, minute, second = match.groups()
    if second is not None and int(second) != 0:
        raise ValidationError(f"{field} must be exact to the minute.")
    try:
        parsed = datetime(
            int(year), int(month), int(day), int(hour), int(minute)
        )
    except ValueError:
        raise ValidationError(f"{field} is not a real date and time.") from None
    return (f"{parsed.year:04d}-{parsed.month:02d}-{parsed.day:02d}"
            f"T{parsed.hour:02d}:{parsed.minute:02d}")


# --------------------------------------------------------------------------
# Calendar arithmetic
# --------------------------------------------------------------------------

def add_months(date_str, months):
    """Return ``date_str`` shifted by ``months`` months (may be negative).

    The day is clamped to the last day of the target month, so
    ``add_months("2026-01-31", 1)`` returns ``"2026-02-28"`` (or
    ``"2028-02-29"`` in a leap year) instead of overflowing into March.
    """
    normalized = validate_date(date_str, "date")
    if isinstance(months, bool) or not isinstance(months, int):
        raise ValidationError("months must be a whole number.")
    year, month, day = (int(part) for part in normalized.split("-"))
    total = (year * 12 + (month - 1)) + months
    new_year, month_index = divmod(total, 12)
    new_month = month_index + 1
    if new_year < 1 or new_year > 9999:
        raise ValidationError("resulting date is out of range.")
    last_day = calendar.monthrange(new_year, new_month)[1]
    result = date(new_year, new_month, min(day, last_day))
    return f"{result.year:04d}-{result.month:02d}-{result.day:02d}"


def age_years(birth_date_str, on_date_str):
    """Return age in years on a given date, rounded to one decimal.

    Raises :class:`ValidationError` when the reference date precedes the
    birth date, since a negative age always indicates bad input here.
    """
    birth = date.fromisoformat(validate_date(birth_date_str, "birth_date"))
    on = date.fromisoformat(validate_date(on_date_str, "on_date"))
    days = (on - birth).days
    if days < 0:
        raise ValidationError("on_date must not be before birth_date.")
    return round(days / 365.25, 1)


# --------------------------------------------------------------------------
# Appointments
# --------------------------------------------------------------------------

def can_transition(current, target):
    """Return True when an appointment may move ``current`` -> ``target``.

    Unknown statuses simply return False; callers validate status values
    separately with :func:`validate_choice`.
    """
    return target in APPOINTMENT_TRANSITIONS.get(current, frozenset())


def overlaps(start_a, end_a, start_b, end_b):
    """Return True when two half-open intervals [start, end) overlap.

    Arguments are normalized ``"YYYY-MM-DDTHH:MM"`` strings, which compare
    correctly as plain strings. Touching endpoints (one interval ending
    exactly when the other starts) do NOT overlap, so back-to-back
    appointments for the same veterinarian are allowed.
    """
    return start_a < end_b and start_b < end_a


# --------------------------------------------------------------------------
# Money (integer cents)
# --------------------------------------------------------------------------

def parse_money_to_cents(text):
    """Parse a money string like ``"49.90"``, ``"49"`` or ``"49.9"`` to cents.

    Rejects negatives, more than two decimal places, thousands separators,
    currency symbols, empty strings, and any other junk. Surrounding
    whitespace is ignored. The result is bounded by :data:`MAX_CENTS`.
    """
    if not isinstance(text, str):
        raise ValidationError("amount must be text like 49.90.")
    cleaned = text.strip()
    match = _MONEY_RE.match(cleaned)
    if not match:
        raise ValidationError("amount must look like 49.90 (no sign or symbols).")
    whole, fraction = match.groups()
    # Cap digit count before int() so absurdly long input cannot trigger
    # Python's int-conversion limit (a crash) instead of ValidationError.
    if len(whole) > 15:
        raise ValidationError("amount is out of the allowed range.")
    cents = int(whole) * 100
    if fraction is not None:
        # One decimal digit means tenths: "49.9" is 4990 cents.
        cents += int(fraction.ljust(2, "0"))
    if cents > MAX_CENTS:
        raise ValidationError("amount is out of the allowed range.")
    return cents


def format_cents(cents):
    """Format integer cents as a plain decimal string, e.g. ``"49.90"``.

    Negative amounts (account credit) get a leading minus: ``"-1.05"``.
    Booleans and non-integers are rejected, mirroring :func:`validate_cents`.
    """
    if isinstance(cents, bool) or not isinstance(cents, int):
        raise ValidationError("cents must be an integer number of cents.")
    sign = "-" if cents < 0 else ""
    whole, fraction = divmod(abs(cents), 100)
    return f"{sign}{whole}.{fraction:02d}"


# --------------------------------------------------------------------------
# CSV safety
# --------------------------------------------------------------------------

def csv_safe_cell(value):
    """Return ``value`` as a CSV cell safe from spreadsheet formula injection.

    Cells whose first character is one of ``= + - @`` (or a tab/carriage
    return, which some spreadsheets strip before evaluating) are prefixed
    with a single quote so they render as text instead of executing.
    Cells that already look like a guarded formula (``'=``, ``'+``,
    ``'-``, ``'@`` ...) are prefixed too, so stripping one guard quote
    on import round-trips the original text losslessly.
    ``None`` becomes an empty string; other values are stringified.
    """
    if value is None:
        return ""
    text = value if isinstance(value, str) else str(value)
    if text[:1] in ("=", "+", "-", "@", "\t", "\r"):
        return "'" + text
    # Already-guarded-looking text ('=, ''=, '+, ...): prefix once more
    # so import stripping exactly one guard quote is lossless.
    if text[:1] == "'" and text.lstrip("'")[:1] in (
            "=", "+", "-", "@", "\t", "\r"):
        return "'" + text
    return text
