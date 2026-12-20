"""Pure domain helpers for OptiDesk Pro.

Money is always integer agorot (1 shekel = 100 agorot). Catalog
prices are quoted *gross* (VAT included), as Israeli optical-shop
price lists quote them, but an order may also be priced net
(VAT-exclusive); both directions use exact integer math at 18%:

    gross -> net = round_half_up(gross / 1.18), vat = gross - net
    net   -> vat = round_half_up(net * 0.18),   gross = net + vat

so ``net + vat == gross`` always holds, with no floating point.

Optical powers (SPH / CYL / ADD) are stored as integer quarter-diopter
units: -2.50 D is stored as ``-10``. Inputs are accepted as strings
(``"-2.50"``), ints, floats or Decimals and must land exactly on a
0.25 D step. Pupillary distance (PD) is stored as integer tenths of a
millimetre (63.5 mm -> ``635``) and must land on a 0.5 mm step.

Time model: all stored datetimes are *local naive* wall-clock times
for the shop (``YYYY-MM-DDTHH:MM:SS``). Inputs carrying a UTC offset
(or ``Z``) are converted to the machine's local time and stored naive.
"""

from __future__ import annotations

import calendar
import json
import re
from datetime import date, datetime, time, timedelta
from decimal import Decimal, InvalidOperation

from .errors import ValidationError

VAT_PERCENT = 18
MAX_AGOROT = 10**12
MAX_QUANTITY = 10**6
MAX_NAME_LENGTH = 200
MAX_TEXT_LENGTH = 4000

# Optical power bounds, in quarter-diopter units.
SPH_MIN_Q, SPH_MAX_Q = -120, 120    # -30.00 .. +30.00 D
CYL_MIN_Q, CYL_MAX_Q = -48, 48      # -12.00 .. +12.00 D
ADD_MIN_Q, ADD_MAX_Q = 0, 20        #   0.00 ..  +5.00 D
AXIS_MIN, AXIS_MAX = 0, 180
PD_MIN_TENTHS, PD_MAX_TENTHS = 400, 800   # 40.0 .. 80.0 mm

# Default Israeli shop week: Sunday-Thursday 09:00-19:00,
# Friday 09:00-13:00, Saturday closed. Keys are Python weekday()
# numbers (Monday=0 ... Sunday=6); values are "HH:MM-HH:MM".
DEFAULT_WORKING_HOURS = {
    "6": "09:00-19:00",  # Sunday
    "0": "09:00-19:00",  # Monday
    "1": "09:00-19:00",  # Tuesday
    "2": "09:00-19:00",  # Wednesday
    "3": "09:00-19:00",  # Thursday
    "4": "09:00-13:00",  # Friday
}

_HOURS_RE = re.compile(r"^([01]\d|2[0-3]):([0-5]\d)-([01]\d|2[0-3]):([0-5]\d)$")
_PHONE_RE = re.compile(r"^[+0-9][0-9 \-()]{4,24}$")
_EMAIL_RE = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")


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


def add_months(day: date, months: int) -> date:
    """Return ``day`` shifted by whole calendar months (clamped day)."""
    if isinstance(months, bool) or not isinstance(months, int):
        raise ValidationError("months must be an integer.")
    total = (day.year * 12 + (day.month - 1)) + months
    year, month_zero = divmod(total, 12)
    month = month_zero + 1
    if not 1 <= year <= 9999:
        raise ValidationError("The resulting date is out of range.")
    last_day = calendar.monthrange(year, month)[1]
    return date(year, month, min(day.day, last_day))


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


def validate_email(value, field: str = "email") -> str:
    """Validate an optional email address (simple shape check)."""
    email = validate_optional_text(value, field, max_length=254)
    if email and not _EMAIL_RE.match(email):
        raise ValidationError(f"{field} must be a valid email address.")
    return email


_REFRACTIVE_INDEX_RE = re.compile(r"^\d+(?:\.\d+)?$")


def validate_refractive_index(value, field: str = "refractive_index") -> str:
    """Validate a lens refractive index; return its canonical form.

    Accepts a plain decimal (``"1.6"``, ``"1.60"``, ``"1.600"`` or a
    number) strictly between 1.0 and 2.5 with at most two significant
    decimal places, and returns the two-decimal spelling used by lens
    catalogs (``"1.50"``, ``"1.60"``, ``"1.67"``, ``"1.74"``), so the
    same index is never stored under two different spellings.
    """
    if isinstance(value, bool) or value is None:
        raise ValidationError(f"{field} must be a number like '1.60'.")
    if isinstance(value, (int, float, Decimal)):
        text = str(value)
    elif isinstance(value, str):
        text = value.strip()
    else:
        raise ValidationError(f"{field} must be a number like '1.60'.")
    if not _REFRACTIVE_INDEX_RE.match(text):
        raise ValidationError(f"{field} must be a number like '1.60'.")
    try:
        number = Decimal(text)
    except InvalidOperation:
        raise ValidationError(
            f"{field} must be a number like '1.60'.") from None
    if not Decimal("1.0") < number < Decimal("2.5"):
        raise ValidationError(f"{field} must be between 1.0 and 2.5.")
    hundredths = number * 100
    if hundredths != hundredths.to_integral_value():
        raise ValidationError(
            f"{field} must have at most two decimal places, "
            "like '1.50', '1.60', '1.67' or '1.74'.")
    return f"{number:.2f}"


def _check_agorot_range(value, field):
    if isinstance(value, bool) or not isinstance(value, int):
        raise ValidationError(f"{field} must be an integer.")
    if abs(value) > MAX_AGOROT:
        raise ValidationError(f"{field} is out of range.")
    return value


def vat_split(gross_agorot: int) -> tuple:
    """Split a gross (VAT-inclusive) amount into ``(net, vat)`` agorot.

    Exact at 18%: ``net = round_half_up(gross * 100 / 118)`` computed
    in integers, ``vat = gross - net``. Negative gross (a refund of a
    gross amount) splits symmetrically.
    """
    _check_agorot_range(gross_agorot, "gross_agorot")
    sign = -1 if gross_agorot < 0 else 1
    gross = abs(gross_agorot)
    net = (gross * 100 * 2 + 118) // (2 * 118)  # round half-up
    return sign * net, sign * (gross - net)


def vat_add(net_agorot: int) -> tuple:
    """Add VAT to a net (VAT-exclusive) amount: return ``(gross, vat)``.

    Exact at 18%: ``vat = round_half_up(net * 18 / 100)`` computed in
    integers, ``gross = net + vat``. Negative net splits symmetrically.
    """
    _check_agorot_range(net_agorot, "net_agorot")
    sign = -1 if net_agorot < 0 else 1
    net = abs(net_agorot)
    vat = (net * VAT_PERCENT * 2 + 100) // (2 * 100)  # round half-up
    return sign * (net + vat), sign * vat


def order_totals(line_total_agorot: int, discount_agorot: int,
                 vat_inclusive: bool) -> tuple:
    """Return ``(gross, net, vat)`` for an order's priced lines.

    ``line_total_agorot`` is the sum of frame + lenses + extras as
    priced; the discount is subtracted first, then the remainder is
    interpreted gross (VAT included) or net (VAT added) according to
    ``vat_inclusive``. The discount may not exceed the line total.
    """
    validate_agorot(line_total_agorot, "line_total_agorot")
    validate_agorot(discount_agorot, "discount_agorot")
    if discount_agorot > line_total_agorot:
        raise ValidationError(
            "discount_agorot must not exceed the order line total.")
    base = line_total_agorot - discount_agorot
    if vat_inclusive:
        net, vat = vat_split(base)
        return base, net, vat
    gross, vat = vat_add(base)
    return gross, base, vat


# -- optical powers ----------------------------------------------------

def _to_decimal(value, field: str) -> Decimal:
    if isinstance(value, bool):
        raise ValidationError(f"{field} must be a number.")
    if isinstance(value, Decimal):
        result = value
    elif isinstance(value, int):
        result = Decimal(value)
    elif isinstance(value, float):
        # str() round-trips the shortest repr, so -2.25 stays exact
        # while values like 0.1+0.2 are rejected as off-step below.
        result = Decimal(str(value))
    elif isinstance(value, str):
        text = value.strip()
        if not text:
            raise ValidationError(f"{field} must be a number.")
        try:
            result = Decimal(text)
        except InvalidOperation:
            raise ValidationError(f"{field} must be a number.") from None
    else:
        raise ValidationError(f"{field} must be a number.")
    if not result.is_finite():
        raise ValidationError(f"{field} must be a finite number.")
    return result


def parse_power(value, field: str, minimum_q: int, maximum_q: int) -> int:
    """Parse an optical power into integer quarter-diopter units.

    The value must be an exact multiple of 0.25 D within
    ``[minimum_q, maximum_q]`` quarter units.
    """
    quarters = _to_decimal(value, field) * 4
    if quarters != quarters.to_integral_value():
        raise ValidationError(
            f"{field} must be in 0.25 diopter steps (got {value!r}).")
    result = int(quarters)
    if not minimum_q <= result <= maximum_q:
        raise ValidationError(
            f"{field} must be between {format_power(minimum_q)} and "
            f"{format_power(maximum_q)} diopters.")
    return result


def format_power(quarters) -> str:
    """Format quarter-diopter units as e.g. ``-2.50`` / ``+1.25`` / ``0.00``."""
    if quarters is None:
        return "-"
    sign = "-" if quarters < 0 else ("+" if quarters > 0 else "")
    whole, rem = divmod(abs(quarters), 4)
    return f"{sign}{whole}.{rem * 25:02d}"


def validate_eye(sph, cyl, axis, add, side: str) -> dict:
    """Validate one eye of a prescription; return storage values.

    Rules: SPH/CYL/ADD in 0.25 D steps within sane ranges, ADD >= 0,
    and AXIS (integer 0-180) is required if and only if CYL != 0.
    ``add`` may be None (stored as 0). Returns a dict with keys
    ``sph_q``, ``cyl_q``, ``axis``, ``add_q``.
    """
    sph_q = parse_power(sph, f"{side}_sph", SPH_MIN_Q, SPH_MAX_Q)
    cyl_q = parse_power(cyl, f"{side}_cyl", CYL_MIN_Q, CYL_MAX_Q)
    add_q = 0 if add is None else parse_power(
        add, f"{side}_add", ADD_MIN_Q, ADD_MAX_Q)
    if cyl_q != 0:
        if axis is None:
            raise ValidationError(
                f"{side}_axis is required when {side}_cyl is not zero.")
        axis = validate_int(axis, f"{side}_axis",
                            minimum=AXIS_MIN, maximum=AXIS_MAX)
    else:
        if axis is not None:
            raise ValidationError(
                f"{side}_axis must be omitted when {side}_cyl is zero.")
    return {"sph_q": sph_q, "cyl_q": cyl_q, "axis": axis, "add_q": add_q}


def validate_stored_eye(sph_q, cyl_q, axis, add_q, side: str) -> None:
    """Re-validate already-stored quarter-unit values (import path)."""
    for value, field, low, high in (
            (sph_q, f"{side}_sph_q", SPH_MIN_Q, SPH_MAX_Q),
            (cyl_q, f"{side}_cyl_q", CYL_MIN_Q, CYL_MAX_Q),
            (add_q, f"{side}_add_q", ADD_MIN_Q, ADD_MAX_Q)):
        validate_int(value, field, minimum=low, maximum=high)
    if cyl_q != 0:
        if axis is None:
            raise ValidationError(
                f"{side}_axis is required when {side}_cyl_q is not zero.")
        validate_int(axis, f"{side}_axis", minimum=AXIS_MIN, maximum=AXIS_MAX)
    elif axis is not None:
        raise ValidationError(
            f"{side}_axis must be empty when {side}_cyl_q is zero.")


def parse_pd(value, field: str = "pd_mm") -> int:
    """Parse a pupillary distance in mm into integer tenths of a mm.

    Must be a multiple of 0.5 mm between 40.0 and 80.0 mm.
    """
    tenths = _to_decimal(value, field) * 10
    if tenths != tenths.to_integral_value():
        raise ValidationError(f"{field} must be in 0.5 mm steps.")
    result = int(tenths)
    if result % 5 != 0:
        raise ValidationError(f"{field} must be in 0.5 mm steps.")
    if not PD_MIN_TENTHS <= result <= PD_MAX_TENTHS:
        raise ValidationError(
            f"{field} must be between {PD_MIN_TENTHS / 10:.1f} and "
            f"{PD_MAX_TENTHS / 10:.1f} mm.")
    return result


def format_pd(pd_tenths) -> str:
    """Format stored PD tenths as e.g. ``63.5``."""
    if pd_tenths is None:
        return "-"
    return f"{pd_tenths // 10}.{pd_tenths % 10}"


def spherical_equivalent_q(sph_q: int, cyl_q: int) -> int:
    """Spherical equivalent in eighth-diopter units: SPH + CYL/2.

    Returned in eighths (``2*sph_q + cyl_q``) so the value is always
    an exact integer; divide by 8 for diopters.
    """
    return 2 * sph_q + cyl_q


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
                f"working_hours[{key!r}] must look like '09:00-19:00'.")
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
    if end.date() != start.date():
        return False
    span = working_span(hours, start.date())
    if span is None:
        return False
    open_time, close_time = span
    return start.time() >= open_time and end.time() <= close_time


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
