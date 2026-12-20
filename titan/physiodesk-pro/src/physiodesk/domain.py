"""Pure domain helpers for PhysioDesk Pro.

Money is always integer agorot (1 shekel = 100 agorot), stored
*gross* (VAT included), as Israeli clinic price lists quote gross
prices. The VAT split is exact integer math at 18%:

    net = round_half_up(gross / 1.18)
    vat = gross - net

so ``net + vat == gross`` always holds, with no floating point.

Time model: all stored datetimes are *local naive* wall-clock times
for the clinic (``YYYY-MM-DDTHH:MM:SS``). Inputs carrying a UTC offset
(or ``Z``) are converted to the machine's local time and stored naive.
"""

from __future__ import annotations

import json
import re
from datetime import date, datetime, time, timedelta

from .errors import ValidationError

VAT_PERCENT = 18
MAX_AGOROT = 10**12
MAX_QUANTITY = 10**6
MAX_NAME_LENGTH = 200
MAX_TEXT_LENGTH = 4000

# Default Israeli clinic week: Sunday-Thursday 08:00-18:00,
# Friday 08:00-13:00, Saturday closed. Keys are Python weekday()
# numbers (Monday=0 ... Sunday=6); values are "HH:MM-HH:MM".
DEFAULT_WORKING_HOURS = {
    "6": "08:00-18:00",  # Sunday
    "0": "08:00-18:00",  # Monday
    "1": "08:00-18:00",  # Tuesday
    "2": "08:00-18:00",  # Wednesday
    "3": "08:00-18:00",  # Thursday
    "4": "08:00-13:00",  # Friday
}

_HOURS_RE = re.compile(r"^([01]\d|2[0-3]):([0-5]\d)-([01]\d|2[0-3]):([0-5]\d)$")
_PHONE_RE = re.compile(r"^[+0-9][0-9 \-()]{4,24}$")


def today_iso() -> str:
    """Return today's local date as an ISO ``YYYY-MM-DD`` string."""
    return date.today().isoformat()


def now_local_iso() -> str:
    """Return the current local time in storage format (naive, seconds)."""
    return format_datetime(datetime.now())


def parse_date(value) -> date:
    """Parse a date from a ``date``/``datetime`` or an ISO string."""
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

    Accepts ``YYYY-MM-DD``, ``YYYY-MM-DD HH:MM[:SS]`` and ISO-8601
    forms. A value with a UTC offset (or ``Z``) is converted to local
    wall-clock time; a value without an offset is already local.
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


def add_minutes(value: datetime, minutes: int) -> datetime:
    """Return ``value`` shifted by ``minutes`` (ValidationError on overflow)."""
    try:
        return value + timedelta(minutes=minutes)
    except OverflowError:
        raise ValidationError("The resulting date/time is out of range.") from None


def validate_int(value, field: str, *, minimum=None, maximum=None) -> int:
    """Validate that ``value`` is a true int within optional bounds."""
    if isinstance(value, bool) or not isinstance(value, int):
        raise ValidationError(f"{field} must be an integer.")
    if minimum is not None and value < minimum:
        raise ValidationError(f"{field} must be at least {minimum}.")
    if maximum is not None and value > maximum:
        raise ValidationError(f"{field} must be at most {maximum}.")
    return value


def validate_agorot(value, field: str = "amount_agorot", *,
                    allow_zero: bool = True) -> int:
    """Validate an integer-agorot money amount, bounded against huge ints."""
    minimum = 0 if allow_zero else 1
    return validate_int(value, field, minimum=minimum, maximum=MAX_AGOROT)


def _check_text(value: str, field: str, max_length: int, *,
                allow_newlines: bool) -> str:
    if len(value) > max_length:
        raise ValidationError(f"{field} must be at most {max_length} characters.")
    for char in value:
        code = ord(char)
        if code == 127 or (code < 32 and not (allow_newlines and char in "\t\n\r")):
            raise ValidationError(f"{field} must not contain control characters.")
    return value


def validate_name(value, field: str = "name", *,
                  max_length: int = MAX_NAME_LENGTH) -> str:
    """Validate and strip a required non-empty text field."""
    if not isinstance(value, str) or not value.strip():
        raise ValidationError(f"{field} must be a non-empty string.")
    return _check_text(value.strip(), field, max_length, allow_newlines=False)


def validate_optional_text(value, field: str, *,
                           max_length: int = MAX_TEXT_LENGTH) -> str:
    """Validate an optional text field, returning it stripped."""
    if value is None:
        return ""
    if not isinstance(value, str):
        raise ValidationError(f"{field} must be a string.")
    return _check_text(value.strip(), field, max_length, allow_newlines=True)


def validate_phone(value, field: str = "phone") -> str:
    """Validate an optional phone number (digits, +, spaces, dashes)."""
    phone = validate_optional_text(value, field, max_length=32)
    if phone and not _PHONE_RE.match(phone):
        raise ValidationError(f"{field} must be a valid phone number.")
    return phone


def validate_pain(value, field: str = "pain_score"):
    """Validate an optional pain score: integer 0..10, or None."""
    if value is None:
        return None
    return validate_int(value, field, minimum=0, maximum=10)


def validate_rom(value, field: str = "rom_deg"):
    """Validate an optional range-of-motion value: integer 0..360 degrees."""
    if value is None:
        return None
    return validate_int(value, field, minimum=0, maximum=360)


def validate_percent(value, field: str = "percent"):
    """Validate an optional percentage: integer 0..100, or None."""
    if value is None:
        return None
    return validate_int(value, field, minimum=0, maximum=100)


def vat_split(gross_agorot: int) -> tuple:
    """Split a gross (VAT-inclusive) amount into ``(net, vat)`` agorot.

    Exact at 18%: ``net = round_half_up(gross * 100 / 118)`` computed
    in integers, ``vat = gross - net``. Negative gross (a refund of a
    gross amount) splits symmetrically.
    """
    if isinstance(gross_agorot, bool) or not isinstance(gross_agorot, int):
        raise ValidationError("gross_agorot must be an integer.")
    if abs(gross_agorot) > MAX_AGOROT:
        raise ValidationError("gross_agorot is out of range.")
    sign = -1 if gross_agorot < 0 else 1
    gross = abs(gross_agorot)
    net = (gross * 100 * 2 + 118) // (2 * 118)  # round half-up
    return sign * net, sign * (gross - net)


def overlaps(a_start, a_end, b_start, b_end) -> bool:
    """True when half-open intervals [a_start, a_end) and [b_start, b_end)
    overlap. Touching endpoints do not overlap (back-to-back is fine)."""
    a_start = parse_datetime(a_start)
    a_end = parse_datetime(a_end)
    b_start = parse_datetime(b_start)
    b_end = parse_datetime(b_end)
    return a_start < b_end and b_start < a_end


def validate_working_hours(value) -> dict:
    """Validate a weekly working-hours mapping and return it normalized.

    Accepts a dict or a JSON string: keys are weekday numbers as
    strings ("0"=Monday ... "6"=Sunday), values "HH:MM-HH:MM" with
    start before end. Days absent from the mapping are days off.
    """
    if value is None:
        return dict(DEFAULT_WORKING_HOURS)
    if isinstance(value, str):
        try:
            value = json.loads(value)
        except ValueError:
            raise ValidationError("working_hours must be a JSON object.") from None
    if not isinstance(value, dict):
        raise ValidationError("working_hours must be an object keyed by weekday.")
    result = {}
    for key, span in value.items():
        if str(key) not in {str(d) for d in range(7)}:
            raise ValidationError(f"working_hours key {key!r} is not a weekday 0-6.")
        if not isinstance(span, str) or not _HOURS_RE.match(span.strip()):
            raise ValidationError(
                f"working_hours[{key!r}] must look like '08:00-18:00'.")
        start, end = span.strip().split("-")
        if start >= end:
            raise ValidationError(
                f"working_hours[{key!r}] start must be before end.")
        result[str(key)] = span.strip()
    return result


def working_span(hours: dict, day: date):
    """Return ``(start_time, end_time)`` for ``day`` or None if day off."""
    span = hours.get(str(day.weekday()))
    if not span:
        return None
    start_text, end_text = span.split("-")
    start = time(int(start_text[:2]), int(start_text[3:]))
    end = time(int(end_text[:2]), int(end_text[3:]))
    return start, end


def within_working_hours(hours: dict, start: datetime, end: datetime) -> bool:
    """True when [start, end) fits inside one working day's span."""
    if start.date() != end.date() and not (
            end.time() == time.min and (end - start).days == 0):
        # An appointment may not span midnight (except ending exactly
        # at midnight, which working spans never allow anyway).
        if end.date() != start.date():
            return False
    span = working_span(hours, start.date())
    if span is None:
        return False
    open_time, close_time = span
    return start.time() >= open_time and end.time() <= close_time \
        and end.date() == start.date()


def working_minutes(hours: dict, date_from: date, date_to: date) -> int:
    """Total scheduled working minutes between two dates, inclusive."""
    if date_to < date_from:
        raise ValidationError("date_to must not be before date_from.")
    if (date_to - date_from).days > 3660:
        raise ValidationError("Date range must be at most 3660 days.")
    total = 0
    day = date_from
    while day <= date_to:
        span = working_span(hours, day)
        if span:
            start, end = span
            total += (end.hour * 60 + end.minute) - (start.hour * 60 + start.minute)
        day += timedelta(days=1)
    return total


def progress_percent(intake_pain, goal_pain, latest_pain,
                     intake_rom, goal_rom, latest_rom):
    """Progress toward plan goals, 0..100 (one decimal), or None.

    Averages the pain component (pain falling from intake toward the
    goal) and the ROM component (range of motion rising from intake
    toward the goal) over whichever components have all three values
    and a non-zero span. Clamped to 0..100.
    """
    parts = []
    if None not in (intake_pain, goal_pain, latest_pain) \
            and intake_pain != goal_pain:
        parts.append((intake_pain - latest_pain) / (intake_pain - goal_pain))
    if None not in (intake_rom, goal_rom, latest_rom) \
            and goal_rom != intake_rom:
        parts.append((latest_rom - intake_rom) / (goal_rom - intake_rom))
    if not parts:
        return None
    value = sum(parts) / len(parts) * 100
    return round(max(0.0, min(100.0, value)), 1)
