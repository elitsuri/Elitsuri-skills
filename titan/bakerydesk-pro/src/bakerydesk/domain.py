"""Pure domain helpers for BakeryDesk Pro.

Money is always integer cents (agorot; 100 = 1 NIS). Shelf prices,
cake-order prices, sale lines and wholesale invoice lines are quoted
*gross* (VAT included), the way a bakery price tag reads. Every gross
amount is split into net + VAT at exactly 18% with integer math:

    gross -> net = round_half_up(gross / 1.18), vat = gross - net
    net   -> vat = round_half_up(net * 0.18),   gross = net + vat

so ``net + vat == gross`` always holds, with no floating point.

Ingredient quantities are stored as integer milli-units (1000 = 1.0
unit), so 0.35 kg of flour per batch is ``350`` and scaling a recipe
by a batch count stays exact integer arithmetic.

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
MAX_ID = 2**63 - 1  # largest integer SQLite can bind/store
MAX_QUANTITY = 10**6
MAX_NAME_LENGTH = 200
MAX_TEXT_LENGTH = 4000

DEFAULT_DEPOSIT_PERCENT = 50
DEFAULT_TARGET_FOOD_COST_PERCENT = 30

# Wholesale discount tiers: tier name -> percent off gross shelf price.
WHOLESALE_TIERS = {
    "standard": 10,
    "silver": 15,
    "gold": 20,
    "platinum": 25,
}
CUSTOMER_KINDS = ("retail", "wholesale")

# Cake-order cancellation fee tiers: (minimum whole days before the
# pickup/delivery time, fee percent of the order gross). Evaluated
# top-down; the last tier catches everything closer than one day
# (including a cancellation after the pickup time). A custom cake is
# perishable and made to order, so the late tiers are steep.
CANCELLATION_TIERS = (
    (7, 0),
    (3, 25),
    (1, 50),
    (0, 100),
)

INGREDIENT_UNITS = ("kg", "g", "l", "ml", "pcs", "pack", "box", "tray")
PRODUCT_CATEGORIES = (
    "bread", "roll", "croissant", "pastry", "cake", "cookie",
    "pie", "tart", "sandwich", "drink", "other",
)
STATION_KINDS = ("oven", "proofer", "mixer", "bench", "fridge", "other")
PRODUCTION_STATUSES = ("planned", "in_production", "done", "cancelled")
PRODUCTION_TRANSITIONS = {
    "planned": ("in_production", "cancelled"),
    "in_production": ("done", "cancelled"),
    "done": (),
    "cancelled": (),
}
CAKE_STATUSES = (
    "inquiry", "confirmed", "in_production", "ready", "delivered",
    "cancelled",
)
CAKE_TRANSITIONS = {
    "inquiry": ("confirmed", "cancelled"),
    "confirmed": ("in_production", "cancelled"),
    "in_production": ("ready", "cancelled"),
    "ready": ("delivered", "cancelled"),
    "delivered": (),
    "cancelled": (),
}
FULFILLMENT_KINDS = ("pickup", "delivery")
CAKE_SIZES = ("small", "medium", "large", "xl", "custom")
SALE_STATUSES = ("completed", "void")
INVOICE_STATUSES = ("open", "paid", "void")
STAFF_ROLES = (
    "head_baker", "baker", "pastry_chef", "assistant", "cashier",
    "driver", "cleaner", "manager", "other",
)
SHIFT_STATUSES = ("assigned", "completed", "cancelled")
PAYMENT_KINDS = ("deposit", "payment", "refund", "cancellation_fee")
PAYMENT_METHODS = (
    "cash", "bank_transfer", "credit_card", "check", "bit", "paybox",
    "other",
)
MOVEMENT_KINDS = (
    "receipt", "production", "adjustment", "waste", "expiry",
    "return", "count",
)
WASTE_KINDS = ("unsold", "expired", "damaged", "production_loss")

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


def add_hours(value: datetime, hours: int) -> datetime:
    """Return ``value`` shifted by ``hours`` (ValidationError on overflow)."""
    return add_minutes(value, hours * 60)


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
    intersect. Back-to-back windows (one ends exactly when the next
    starts) do not overlap. Accepts datetimes or storage strings."""
    return a_start < b_end and b_start < a_end


def peak_load(orders, start=None, end=None) -> int:
    """Maximum instantaneous booked quantity (sweep line).

    ``orders`` are mappings with ``start_at``/``end_at``/
    ``qty_planned`` in canonical storage format. When a window is
    given, orders are clipped to it. Back-to-back windows never
    stack, and sequential bookings inside a wide window count only
    at their true simultaneous peak - not as a window sum.
    """
    events = []
    for order in orders:
        o_start, o_end = order["start_at"], order["end_at"]
        if start is not None:
            if not overlaps(start, end, o_start, o_end):
                continue
            o_start, o_end = max(start, o_start), min(end, o_end)
        events.append((o_start, order["qty_planned"]))
        events.append((o_end, -order["qty_planned"]))
    # Ends (negative delta) sort before starts at the same instant.
    events.sort(key=lambda event: (event[0], event[1]))
    load = peak = 0
    for _moment, delta in events:
        load += delta
        peak = max(peak, load)
    return peak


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
        if (ord(char) < 32 and char not in "\n\t") or ord(char) == 127:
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
    places, so ``0.35`` -> ``350`` exactly and ``0.0001`` is rejected
    instead of being silently rounded.
    """
    if isinstance(value, bool):
        raise ValidationError(f"{field} must be a number, got {value!r}.")
    if isinstance(value, str) and not re.fullmatch(
            r"[+-]?(\d+(\.\d*)?|\.\d+)", value.strip()):
        # Reject scientific notation, underscores and other forms
        # Decimal would otherwise silently accept ("1e3", "1_0").
        raise ValidationError(f"{field} must be a number, got {value!r}.")
    if isinstance(value, Decimal) and value.as_tuple().exponent > 0:
        raise ValidationError(
            f"{field} must not use scientific notation, got {value!r}.")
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
    """Format milli-units as a trimmed decimal string (350 -> '0.35')."""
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


def discount_gross(gross_cents: int, discount_percent: int) -> int:
    """Gross after a percent discount, rounded half up to whole cents."""
    validate_cents(gross_cents, "gross_cents")
    validate_int(discount_percent, "discount_percent", minimum=0, maximum=100)
    return round_half_up_div(gross_cents * (100 - discount_percent), 100)


def line_gross_cents(qty: int, unit_price_cents: int,
                     discount_percent: int = 0) -> int:
    """One sale/invoice line: qty x gross unit price, less discount."""
    validate_int(qty, "qty", minimum=1, maximum=MAX_QUANTITY)
    validate_cents(unit_price_cents, "unit_price_cents")
    total = qty * unit_price_cents
    if total > MAX_CENTS:
        raise ValidationError("Line total is unreasonably large.")
    return discount_gross(total, discount_percent)


def order_totals(*, qty: int, unit_price_cents: int,
                 discount_percent: int = 0, extras_cents: int = 0,
                 deposit_percent: int = DEFAULT_DEPOSIT_PERCENT) -> dict:
    """Exact custom-cake order arithmetic (all gross, VAT included).

    The discount applies to the cake subtotal; extras (delivery,
    decoration, candles) are added after the discount. The deposit is
    a percent of the gross total, rounded half up.
    """
    validate_cents(extras_cents, "extras_cents")
    validate_int(deposit_percent, "deposit_percent", minimum=0, maximum=100)
    subtotal = line_gross_cents(qty, unit_price_cents, 0)
    discounted = discount_gross(subtotal, discount_percent)
    gross = discounted + extras_cents
    if gross > MAX_CENTS:
        raise ValidationError("Order total is unreasonably large.")
    net, vat, gross = vat_split(gross)
    return {
        "subtotal_cents": subtotal,
        "discount_cents": subtotal - discounted,
        "extras_cents": extras_cents,
        "net_cents": net,
        "vat_cents": vat,
        "gross_cents": gross,
        "deposit_required_cents": percent_of(gross, deposit_percent),
    }


def batch_cost_cents(recipe_lines) -> int:
    """Ingredient cost of one batch, in cents.

    ``recipe_lines`` is an iterable of ``(qty_milli, cost_per_unit_cents)``.
    The exact rational sum is rounded half up once, at the end, so a
    recipe of many small lines does not accumulate rounding error.
    """
    numerator = 0
    for qty_milli, cost_per_unit in recipe_lines:
        validate_int(qty_milli, "qty_milli", minimum=0,
                     maximum=MAX_QUANTITY * 1000)
        validate_cents(cost_per_unit, "cost_per_unit_cents")
        numerator += qty_milli * cost_per_unit
    return round_half_up_div(numerator, 1000)


def unit_cost_cents(batch_cost: int, yield_qty: int) -> int:
    """Ingredient cost per finished unit (batch cost / yield, half up)."""
    validate_cents(batch_cost, "batch_cost_cents")
    validate_int(yield_qty, "yield_qty", minimum=1, maximum=MAX_QUANTITY)
    return round_half_up_div(batch_cost, yield_qty)


def food_cost_percent_x100(unit_cost: int, gross_price_cents: int) -> int:
    """Food-cost percent x100 (e.g. 2875 means 28.75%).

    Measured against the *net* (ex-VAT) sale price, the way bakery
    food-cost targets are normally set. Returns 0 when the price is 0
    (no meaningful ratio) instead of dividing by zero.
    """
    validate_cents(unit_cost, "unit_cost_cents")
    net, _vat, _gross = vat_split(gross_price_cents)
    if net == 0:
        return 0
    return round_half_up_div(unit_cost * 10000, net)


def margin_cents(unit_cost: int, gross_price_cents: int) -> int:
    """Net sale price minus unit ingredient cost (may be negative)."""
    validate_cents(unit_cost, "unit_cost_cents")
    net, _vat, _gross = vat_split(gross_price_cents)
    return net - unit_cost


def suggested_gross_price_cents(unit_cost: int,
                                target_food_cost_percent: int) -> int:
    """Gross shelf price that hits a target food-cost percent.

    Net price needed = ceil(unit_cost * 100 / target) so the achieved
    food cost never exceeds the target; VAT is then added exactly.
    """
    validate_cents(unit_cost, "unit_cost_cents")
    validate_int(target_food_cost_percent, "target_food_cost_percent",
                 minimum=1, maximum=100)
    if unit_cost == 0:
        return 0
    net_needed = ceil_div(unit_cost * 100, target_food_cost_percent)
    return vat_add(net_needed)[2]


def scaled_requirement_milli(qty_per_batch_milli: int, batches: int) -> int:
    """Ingredient requirement for ``batches`` batches (exact)."""
    validate_int(qty_per_batch_milli, "qty_per_batch_milli", minimum=0,
                 maximum=MAX_QUANTITY * 1000)
    validate_int(batches, "batches", minimum=1, maximum=MAX_QUANTITY)
    result = qty_per_batch_milli * batches
    if result > MAX_QUANTITY * 1000 * 1000:
        raise ValidationError("Scaled requirement is unreasonably large.")
    return result


def waste_percent_x100(wasted_qty: int, produced_qty: int) -> int:
    """Waste percent x100 of produced quantity (0 when nothing made)."""
    validate_int(wasted_qty, "wasted_qty", minimum=0, maximum=MAX_QUANTITY)
    validate_int(produced_qty, "produced_qty", minimum=0,
                 maximum=MAX_QUANTITY)
    if produced_qty == 0:
        return 0
    return round_half_up_div(wasted_qty * 10000, produced_qty)


def cancellation_fee_percent(days_before: int) -> int:
    """Fee percent for cancelling ``days_before`` whole days ahead."""
    for minimum_days, percent in CANCELLATION_TIERS:
        if days_before >= minimum_days:
            return percent
    return CANCELLATION_TIERS[-1][1]


def cancellation_fee(gross_cents: int, days_before: int) -> tuple[int, int]:
    """Return (percent, fee_cents) for a cake-order cancellation."""
    validate_cents(gross_cents, "gross_cents")
    percent = cancellation_fee_percent(days_before)
    return percent, percent_of(gross_cents, percent)


def labor_cost_cents(start: datetime, end: datetime,
                     hourly_rate_cents: int) -> int:
    """Shift cost: minutes (rounded up) at the hourly rate, half up.

    A sub-minute shift still costs one minute rather than silently
    costing nothing.
    """
    validate_cents(hourly_rate_cents, "hourly_rate_cents")
    seconds = (end - start).total_seconds()
    if seconds <= 0:
        raise ValidationError("Shift must end after it starts.")
    minutes = int(-(-seconds // 60))
    return round_half_up_div(minutes * hourly_rate_cents, 60)


def aging_bucket(days_overdue: int) -> str:
    """Arrears aging bucket label for a due date ``days_overdue`` ago."""
    if days_overdue <= 0:
        return "current"
    if days_overdue <= 30:
        return "1_30"
    if days_overdue <= 60:
        return "31_60"
    if days_overdue <= 90:
        return "61_90"
    return "over_90"
