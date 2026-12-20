"""Pure domain helpers for CateringDesk Pro.

Money is always integer cents (agorot; 100 = 1 NIS). Catalog prices
(menu items, packages, extras, rentals) are quoted *net* of VAT, as
catering quotes in Israel are normally presented ("+ VAT"), and a
quote adds exactly 18% VAT with integer math:

    net   -> vat = round_half_up(net * 0.18),   gross = net + vat
    gross -> net = round_half_up(gross / 1.18), vat = gross - net

so ``net + vat == gross`` always holds, with no floating point.

Quantities that can be fractional (recipe amounts per guest, portions
per guest) are stored as integer milli-units: 1000 = 1.0 unit, so
0.25 kg of chicken per guest is ``250`` and scaling by a guest count
stays exact integer arithmetic (rounded up, never under-ordered).

Time model: all stored datetimes are *local naive* wall-clock times
(``YYYY-MM-DDTHH:MM:SS``). Inputs carrying a UTC offset (or ``Z``)
are converted to the machine's local time and stored naive.
"""

from __future__ import annotations

import calendar
import re
from datetime import date, datetime, time, timedelta
from decimal import Decimal, InvalidOperation

from .errors import ValidationError

VAT_PERCENT = 18
MAX_CENTS = 10**12
MAX_QUANTITY = 10**6
MAX_GUESTS = 100_000
MAX_NAME_LENGTH = 200
MAX_TEXT_LENGTH = 4000

DEFAULT_DEPOSIT_PERCENT = 30

# Cancellation fee tiers: (minimum whole days before the event, fee
# percent of the accepted quote gross). Evaluated top-down; the last
# tier catches everything closer than three days (including a
# cancellation after the event start).
CANCELLATION_TIERS = (
    (31, 0),
    (15, 10),
    (7, 25),
    (3, 50),
    (0, 75),
)

EVENT_TYPES = (
    "wedding", "bar_mitzvah", "bat_mitzvah", "brit", "birthday",
    "corporate", "conference", "private_party", "holiday_meal",
    "funeral_meal", "other",
)
EVENT_STATUSES = (
    "inquiry", "quoted", "confirmed", "in_production",
    "completed", "cancelled",
)
# Guarded lifecycle. Cancellation is handled by cancel_event (it also
# computes the fee and releases staff/equipment), so it is not a plain
# transition target here except from inquiry/quoted via that method.
EVENT_TRANSITIONS = {
    "inquiry": ("quoted", "cancelled"),
    "quoted": ("confirmed", "cancelled"),
    "confirmed": ("in_production", "cancelled"),
    "in_production": ("completed", "cancelled"),
    "completed": (),
    "cancelled": (),
}
QUOTE_STATUSES = ("draft", "sent", "accepted", "rejected", "expired")
EXTRA_KINDS = ("staff", "rental", "transport", "bar", "dessert", "other")
MENU_CATEGORIES = (
    "starter", "salad", "main", "side", "dessert", "drink",
    "bread", "soup", "station", "other",
)
STAFF_ROLES = (
    "chef", "sous_chef", "cook", "waiter", "bartender", "host",
    "driver", "setup_crew", "cleaner", "manager", "other",
)
ASSIGNMENT_STATUSES = ("assigned", "confirmed", "completed", "cancelled")
RESERVATION_STATUSES = (
    "reserved", "checked_out", "returned", "damaged", "lost",
    "repaired", "cancelled",
)
PREP_STATUSES = ("pending", "done", "skipped")
PAYMENT_KINDS = ("deposit", "payment", "refund", "cancellation_fee")
PAYMENT_METHODS = (
    "cash", "bank_transfer", "credit_card", "check", "bit", "paybox",
    "other",
)
# Statuses that hold a venue / staff / equipment commitment.
COMMITTED_EVENT_STATUSES = ("confirmed", "in_production", "completed")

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


def overlaps(a_start, a_end, b_start, b_end) -> bool:
    """True when half-open intervals [a_start, a_end) and [b_start, b_end)
    intersect. Back-to-back events (one ends exactly when the next
    starts) do not overlap. Accepts datetimes or storage strings."""
    return a_start < b_end and b_start < a_end


def validate_int(value, field: str, *, minimum=None, maximum=None) -> int:
    """Validate that ``value`` is a true int within optional bounds."""
    if isinstance(value, bool) or not isinstance(value, int):
        raise ValidationError(f"{field} must be an integer, got {value!r}.")
    if minimum is not None and value < minimum:
        raise ValidationError(f"{field} must be at least {minimum}, got {value}.")
    if maximum is not None and value > maximum:
        raise ValidationError(f"{field} must be at most {maximum}, got {value}.")
    return value


def validate_cents(value, field: str = "amount", *, allow_zero=True) -> int:
    """Validate an integer-cents money amount (never a float)."""
    minimum = 0 if allow_zero else 1
    return validate_int(value, field, minimum=minimum, maximum=MAX_CENTS)


def validate_text(value, field: str, *, required=False,
                  max_length=MAX_TEXT_LENGTH) -> str:
    """Validate and strip a text field; reject control characters."""
    if value is None:
        value = ""
    if not isinstance(value, str):
        raise ValidationError(f"{field} must be text, got {value!r}.")
    text = value.strip()
    if required and not text:
        raise ValidationError(f"{field} is required.")
    if len(text) > max_length:
        raise ValidationError(f"{field} is too long (max {max_length} characters).")
    for char in text:
        if ord(char) < 32 and char not in "\n\t":
            raise ValidationError(f"{field} contains control characters.")
    return text


def validate_name(value, field: str = "name") -> str:
    return validate_text(value, field, required=True,
                         max_length=MAX_NAME_LENGTH)


def validate_phone(value) -> str:
    text = validate_text(value, "phone", max_length=40)
    if text and not _PHONE_RE.match(text):
        raise ValidationError(f"Invalid phone number: {value!r}.")
    return text


def normalize_phone(value: str) -> str:
    """Digits-only form used for duplicate detection (050-123 = 050123)."""
    return re.sub(r"\D", "", value or "")


def validate_email(value) -> str:
    text = validate_text(value, "email", max_length=200)
    if text and not _EMAIL_RE.match(text):
        raise ValidationError(f"Invalid email address: {value!r}.")
    return text


def validate_choice(value, field: str, choices) -> str:
    text = validate_text(value, field, required=True, max_length=60)
    if text not in choices:
        raise ValidationError(
            f"{field} must be one of {', '.join(choices)}, got {value!r}.")
    return text


def parse_milli(value, field: str = "quantity") -> int:
    """Parse a decimal quantity into integer milli-units (1000 = 1.0).

    Accepts int, float, str or Decimal with at most three decimal
    places, so ``0.25`` -> ``250`` exactly and ``0.0001`` is rejected
    instead of being silently rounded.
    """
    if isinstance(value, bool):
        raise ValidationError(f"{field} must be a number, got {value!r}.")
    try:
        dec = Decimal(str(value).strip()) if isinstance(value, (str, float)) else Decimal(value)
    except (InvalidOperation, ValueError, AttributeError):
        raise ValidationError(f"{field} must be a number, got {value!r}.") from None
    if not dec.is_finite():
        raise ValidationError(f"{field} must be a finite number.")
    milli = dec * 1000
    if milli != milli.to_integral_value():
        raise ValidationError(
            f"{field} supports at most three decimal places, got {value!r}.")
    result = int(milli)
    if result < 0 or result > MAX_QUANTITY * 1000:
        raise ValidationError(f"{field} is out of range: {value!r}.")
    return result


def format_milli(milli: int) -> str:
    """Format milli-units as a trimmed decimal string (250 -> '0.25')."""
    sign = "-" if milli < 0 else ""
    whole, frac = divmod(abs(milli), 1000)
    if frac == 0:
        return f"{sign}{whole}"
    return f"{sign}{whole}.{frac:03d}".rstrip("0")


def ceil_div(numerator: int, denominator: int) -> int:
    """Ceiling division for non-negative integers."""
    return -(-numerator // denominator)


def round_half_up_div(numerator: int, denominator: int) -> int:
    """round(numerator / denominator) with halves rounding up (ints only)."""
    if denominator <= 0:
        raise ValidationError("Denominator must be positive.")
    if numerator >= 0:
        return (2 * numerator + denominator) // (2 * denominator)
    return -round_half_up_div(-numerator, denominator)


def vat_add(net_cents: int) -> tuple[int, int, int]:
    """Net -> (net, vat, gross) at exactly 18%, net+vat == gross."""
    validate_int(net_cents, "net_cents", minimum=0, maximum=MAX_CENTS)
    vat = round_half_up_div(net_cents * VAT_PERCENT, 100)
    return net_cents, vat, net_cents + vat


def vat_split(gross_cents: int) -> tuple[int, int, int]:
    """Gross -> (net, vat, gross) at exactly 18%, net+vat == gross."""
    validate_int(gross_cents, "gross_cents", minimum=0, maximum=MAX_CENTS)
    net = round_half_up_div(gross_cents * 100, 100 + VAT_PERCENT)
    return net, gross_cents - net, gross_cents


def percent_of(amount_cents: int, percent: int) -> int:
    """``percent``% of an amount, rounded half up to whole cents."""
    validate_int(percent, "percent", minimum=0, maximum=100)
    return round_half_up_div(amount_cents * percent, 100)


def quote_totals(*, per_guest_cents: int, billable_guests: int,
                 extras_cents: int = 0, discount_cents: int = 0,
                 deposit_percent: int = DEFAULT_DEPOSIT_PERCENT) -> dict:
    """Exact quote arithmetic.

    Food is billed per guest for ``billable_guests`` (already the
    guaranteed-minimum-adjusted count). Discount applies to the net
    subtotal before VAT and may not exceed it. The deposit is a
    percent of the gross total, rounded half up.
    """
    validate_cents(per_guest_cents, "per_guest_cents")
    validate_int(billable_guests, "billable_guests",
                 minimum=1, maximum=MAX_GUESTS)
    validate_cents(extras_cents, "extras_cents")
    validate_cents(discount_cents, "discount_cents")
    validate_int(deposit_percent, "deposit_percent", minimum=0, maximum=100)
    food = per_guest_cents * billable_guests
    if food > MAX_CENTS:
        raise ValidationError("Quote food total is unreasonably large.")
    subtotal = food + extras_cents
    if discount_cents > subtotal:
        raise ValidationError(
            "Discount may not exceed the quote subtotal "
            f"({subtotal} cents).")
    net, vat, gross = vat_add(subtotal - discount_cents)
    return {
        "food_cents": food,
        "extras_cents": extras_cents,
        "discount_cents": discount_cents,
        "net_cents": net,
        "vat_cents": vat,
        "gross_cents": gross,
        "deposit_required_cents": percent_of(gross, deposit_percent),
    }


def billable_guests(*, expected: int, guaranteed: int,
                    final: int | None = None) -> int:
    """Guests actually billed: the guaranteed minimum is a floor.

    Before the event the quote bills ``max(expected, guaranteed)``;
    once a final count exists it bills ``max(final, guaranteed)`` -
    a smaller final count never drops below the guaranteed minimum,
    a larger one is billed in full.
    """
    validate_int(expected, "expected_guests", minimum=1, maximum=MAX_GUESTS)
    validate_int(guaranteed, "guaranteed_guests", minimum=0, maximum=MAX_GUESTS)
    if final is not None:
        validate_int(final, "final_guests", minimum=0, maximum=MAX_GUESTS)
        return max(final, guaranteed, 1)
    return max(expected, guaranteed)


def effective_quote_totals(quote: dict, *, expected: int,
                           guaranteed: int,
                           final: int | None = None) -> dict:
    """Quote totals re-priced for the final guest count, both ways.

    Before a final count exists the quoted totals stand. Once a final
    count exists the billable count is ``max(final, guaranteed)``
    (see :func:`billable_guests`), so the total re-prices *down* when
    fewer guests came than expected - never below the guaranteed
    minimum - and up when more came. Extras stay as quoted; the fixed
    discount is capped at the re-priced subtotal so a downward
    re-price can never make the net negative. The returned dict is
    the :func:`quote_totals` shape plus ``billable_guests``.
    """
    if final is None:
        totals = {key: quote[key] for key in (
            "food_cents", "extras_cents", "discount_cents", "net_cents",
            "vat_cents", "gross_cents", "deposit_required_cents")}
        totals["billable_guests"] = quote["billable_guests"]
        return totals
    billable_now = billable_guests(
        expected=expected, guaranteed=guaranteed, final=final)
    food = quote["per_guest_cents"] * billable_now
    discount = min(quote["discount_cents"], food + quote["extras_cents"])
    totals = quote_totals(
        per_guest_cents=quote["per_guest_cents"],
        billable_guests=billable_now,
        extras_cents=quote["extras_cents"],
        discount_cents=discount,
        deposit_percent=quote["deposit_percent"])
    totals["billable_guests"] = billable_now
    return totals


def cancellation_fee_percent(days_before: int) -> int:
    """Fee percent for cancelling ``days_before`` whole days ahead."""
    for minimum_days, percent in CANCELLATION_TIERS:
        if days_before >= minimum_days:
            return percent
    return CANCELLATION_TIERS[-1][1]


def cancellation_fee(gross_cents: int, days_before: int) -> tuple[int, int]:
    """Return (percent, fee_cents) for a cancellation."""
    validate_cents(gross_cents, "gross_cents")
    percent = cancellation_fee_percent(days_before)
    return percent, percent_of(gross_cents, percent)


def labor_cost_cents(start: datetime, end: datetime,
                     hourly_rate_cents: int) -> int:
    """Shift cost: whole minutes at the hourly rate, rounded half up."""
    validate_cents(hourly_rate_cents, "hourly_rate_cents")
    minutes = int((end - start).total_seconds() // 60)
    if minutes <= 0:
        raise ValidationError("Shift must end after it starts.")
    return round_half_up_div(minutes * hourly_rate_cents, 60)
