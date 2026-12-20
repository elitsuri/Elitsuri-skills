"""Pure domain helpers for FloristDesk Pro.

Money is always integer cents (agorot; 100 = 1 NIS). Shelf prices,
arrangement prices, order lines, sale lines and invoice lines are
quoted *gross* (VAT included), the way a shop price tag reads. Every
gross amount is split into net + VAT at exactly 18% with integer math
and round-half-up:

    gross -> net = round_half_up(gross * 100 / 118), vat = gross - net
    net   -> vat = round_half_up(net * 18 / 100),    gross = net + vat

so ``net + vat == gross`` always holds, with no floating point.

Flower quantities are whole stems (integers). A batch received on
date R with shelf life S days has ``expires_on = R + S days`` and is
usable through that date inclusive; it is expired the day after.

Time model: stored datetimes are local naive wall-clock times
(``YYYY-MM-DDTHH:MM:SS``). Inputs carrying a UTC offset (or ``Z``)
are converted to the machine's local time and stored naive.
"""

from __future__ import annotations

import calendar
import re
from datetime import date, datetime, time, timedelta

from .errors import ValidationError

VAT_PERCENT = 18
MAX_CENTS = 10**12
MAX_ID = 2**63 - 1
MAX_QUANTITY = 10**6
MAX_NAME_LENGTH = 200
MAX_TEXT_LENGTH = 4000

DEFAULT_EVENT_DEPOSIT_PERCENT = 30
DEFAULT_QUOTE_DEPOSIT_PERCENT = 30

CUSTOMER_KINDS = ("retail", "corporate")
ARRANGEMENT_CATEGORIES = (
    "bouquet", "vase_arrangement", "basket", "wreath", "corsage",
    "centerpiece", "plant", "wedding", "funeral", "other",
)
ADDON_KINDS = ("vase", "card", "chocolates", "balloon", "ribbon",
               "teddy", "wine", "other")
OCCASION_KINDS = ("birthday", "anniversary", "memorial", "holiday",
                  "other")
SUBSCRIPTION_FREQUENCIES = ("weekly", "biweekly", "monthly")
ORDER_KINDS = ("standard", "event", "wedding", "subscription")
ORDER_STATUSES = (
    "draft", "confirmed", "in_production", "ready",
    "out_for_delivery", "delivered", "picked_up", "cancelled",
)
# Lifecycle. Delivery orders go ready -> out_for_delivery -> delivered;
# pickup orders go ready -> picked_up. The service enforces which of
# the two branches applies for the order's fulfillment kind.
ORDER_TRANSITIONS = {
    "draft": ("confirmed", "cancelled"),
    "confirmed": ("in_production", "cancelled"),
    "in_production": ("ready", "cancelled"),
    "ready": ("out_for_delivery", "picked_up", "cancelled"),
    "out_for_delivery": ("delivered",),
    "delivered": (),
    "picked_up": (),
    "cancelled": (),
}
FULFILLMENT_KINDS = ("pickup", "delivery")
QUOTE_STATUSES = ("draft", "sent", "accepted", "converted",
                  "cancelled", "expired")
QUOTE_TRANSITIONS = {
    "draft": ("sent", "accepted", "cancelled", "expired"),
    "sent": ("accepted", "cancelled", "expired"),
    "accepted": ("converted", "cancelled"),
    "converted": (),
    "cancelled": (),
    "expired": (),
}
PO_STATUSES = ("draft", "ordered", "partially_received", "received",
               "cancelled")
SALE_STATUSES = ("completed", "void")
INVOICE_STATUSES = ("open", "paid", "void")
STAFF_ROLES = ("florist", "driver", "manager", "cashier", "assistant",
               "other")
SHIFT_STATUSES = ("assigned", "completed", "cancelled")
PAYMENT_KINDS = ("deposit", "payment", "refund", "cancellation_fee")
PAYMENT_METHODS = ("cash", "bank_transfer", "credit_card", "check",
                   "bit", "paybox", "other")
MOVEMENT_KINDS = ("receipt", "production", "sale", "waste", "expiry",
                  "adjustment", "return", "count")
WASTE_REASONS = ("expired", "wilted", "damaged", "unsold",
                 "production_loss", "other")
SUBSCRIPTION_STATUSES = ("active", "paused", "cancelled")

# Cancellation fee tiers by whole hours before the scheduled
# pickup/delivery time: (minimum hours before, fee percent of gross).
# Flowers are ordered and arranged to order, so late tiers are steep.
CANCELLATION_TIERS = (
    (72, 0),
    (48, 25),
    (24, 50),
    (0, 100),
)

_PHONE_RE = re.compile(r"^[+0-9][0-9 \-()]{4,24}$")
_EMAIL_RE = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")
_TIME_RE = re.compile(r"^([01]\d|2[0-3]):[0-5]\d$")


def today_iso() -> str:
    return date.today().isoformat()


def now_local_iso() -> str:
    return format_datetime(datetime.now())


def parse_date(value) -> date:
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
                    "Expected YYYY-MM-DD HH:MM or ISO-8601.") from None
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
    return value.replace(microsecond=0).isoformat(timespec="seconds")


def parse_time_of_day(value, field="time") -> str:
    """Validate an ``HH:MM`` wall-clock time, return it normalized."""
    text = validate_text(value, field, required=True, max_length=5)
    if not _TIME_RE.match(text):
        raise ValidationError(f"{field} must be HH:MM (24h), got {value!r}.")
    return text


def add_days(day: date, days: int) -> date:
    try:
        return day + timedelta(days=days)
    except OverflowError:
        raise ValidationError("The resulting date is out of range.") from None


def add_months(day: date, months: int) -> date:
    """Shift by whole calendar months, clamping the day of month."""
    if isinstance(months, bool) or not isinstance(months, int):
        raise ValidationError("months must be an integer.")
    total = (day.year * 12 + (day.month - 1)) + months
    year, month_zero = divmod(total, 12)
    if not 1 <= year <= 9999:
        raise ValidationError("The resulting date is out of range.")
    month = month_zero + 1
    last_day = calendar.monthrange(year, month)[1]
    return date(year, month, min(day.day, last_day))


def next_subscription_date(day: date, frequency: str,
                           anchor_day: int | None = None) -> date:
    """Next due date after ``day``.

    Monthly subscriptions preserve their anchor day (the start
    date's day of month), clamped to each month's length, so
    Jan 31 -> Feb 28 -> Mar 31 -> Apr 30 instead of drifting to
    the 28th forever. ``anchor_day`` defaults to ``day.day``.
    """
    if frequency == "weekly":
        return add_days(day, 7)
    if frequency == "biweekly":
        return add_days(day, 14)
    if frequency == "monthly":
        anchor = day.day if anchor_day is None else validate_int(
            anchor_day, "anchor_day", minimum=1, maximum=31)
        total = (day.year * 12 + (day.month - 1)) + 1
        year, month_zero = divmod(total, 12)
        if not 1 <= year <= 9999:
            raise ValidationError("The resulting date is out of range.")
        month = month_zero + 1
        last_day = calendar.monthrange(year, month)[1]
        return date(year, month, min(anchor, last_day))
    raise ValidationError(f"Unknown frequency: {frequency!r}.")


def overlaps(a_start, a_end, b_start, b_end) -> bool:
    """Half-open interval overlap; back-to-back windows do not overlap."""
    return a_start < b_end and b_start < a_end


def validate_int(value, field: str, *, minimum=None, maximum=None) -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        raise ValidationError(f"{field} must be an integer, got {value!r}.")
    if minimum is not None and value < minimum:
        raise ValidationError(f"{field} must be at least {minimum}, got {value}.")
    if maximum is not None and value > maximum:
        raise ValidationError(f"{field} must be at most {maximum}, got {value}.")
    return value


def validate_id(value, field: str = "id") -> int:
    return validate_int(value, field, minimum=1, maximum=MAX_ID)


def validate_cents(value, field: str = "amount", *, allow_zero=True) -> int:
    return validate_int(value, field, minimum=0 if allow_zero else 1,
                        maximum=MAX_CENTS)


def validate_text(value, field: str, *, required=False,
                  max_length=MAX_TEXT_LENGTH) -> str:
    if value is None:
        value = ""
    if not isinstance(value, str):
        raise ValidationError(f"{field} must be text, got {value!r}.")
    text = value.strip()
    if required and not text:
        raise ValidationError(f"{field} is required.")
    if len(text) > max_length:
        raise ValidationError(
            f"{field} is too long (max {max_length} characters).")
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


def ceil_div(numerator: int, denominator: int) -> int:
    return -(-numerator // denominator)


def round_half_up_div(numerator: int, denominator: int) -> int:
    """round(numerator / denominator), halves up, integer math only."""
    if denominator <= 0:
        raise ValidationError("Denominator must be positive.")
    if numerator >= 0:
        return (2 * numerator + denominator) // (2 * denominator)
    return -round_half_up_div(-numerator, denominator)


def vat_add(net_cents: int) -> tuple[int, int, int]:
    """Net -> (net, vat, gross) at exactly 18%, round half up."""
    validate_int(net_cents, "net_cents", minimum=0, maximum=MAX_CENTS)
    vat = round_half_up_div(net_cents * VAT_PERCENT, 100)
    return net_cents, vat, net_cents + vat


def vat_split(gross_cents: int) -> tuple[int, int, int]:
    """Gross -> (net, vat, gross) at exactly 18%, round half up."""
    validate_int(gross_cents, "gross_cents", minimum=0, maximum=MAX_CENTS)
    net = round_half_up_div(gross_cents * 100, 100 + VAT_PERCENT)
    return net, gross_cents - net, gross_cents


def percent_of(amount_cents: int, percent: int) -> int:
    validate_int(percent, "percent", minimum=0, maximum=100)
    return round_half_up_div(amount_cents * percent, 100)


def discount_gross(gross_cents: int, discount_percent: int) -> int:
    validate_cents(gross_cents, "gross_cents")
    validate_int(discount_percent, "discount_percent", minimum=0,
                 maximum=100)
    return round_half_up_div(gross_cents * (100 - discount_percent), 100)


def line_gross_cents(qty: int, unit_price_cents: int,
                     discount_percent: int = 0) -> int:
    validate_int(qty, "qty", minimum=1, maximum=MAX_QUANTITY)
    validate_cents(unit_price_cents, "unit_price_cents")
    total = qty * unit_price_cents
    if total > MAX_CENTS:
        raise ValidationError("Line total is unreasonably large.")
    return discount_gross(total, discount_percent)


def totals_from_lines(lines, *, extras_cents: int = 0,
                      deposit_percent: int = 0) -> dict:
    """Exact document arithmetic from priced lines (all gross).

    ``lines`` is an iterable of (qty, unit_price_cents,
    discount_percent). Discounts apply per line; extras (e.g. a
    delivery fee) are added after discounts. Deposit is a percent of
    the gross total, rounded half up.
    """
    validate_cents(extras_cents, "extras_cents")
    validate_int(deposit_percent, "deposit_percent", minimum=0, maximum=100)
    subtotal = 0
    discounted = 0
    for qty, unit_price, discount in lines:
        subtotal += line_gross_cents(qty, unit_price, 0)
        discounted += line_gross_cents(qty, unit_price, discount)
    gross = discounted + extras_cents
    if gross > MAX_CENTS:
        raise ValidationError("Document total is unreasonably large.")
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


def arrangement_cost_cents(stem_lines, addon_lines) -> int:
    """Computed cost of one arrangement, in cents (exact integers).

    ``stem_lines``: (stems, stem_cost_cents); ``addon_lines``:
    (qty, addon_cost_cents).
    """
    total = 0
    for qty, unit_cost in list(stem_lines) + list(addon_lines):
        validate_int(qty, "qty", minimum=0, maximum=MAX_QUANTITY)
        validate_cents(unit_cost, "unit_cost_cents")
        total += qty * unit_cost
    if total > MAX_CENTS:
        raise ValidationError("Arrangement cost is unreasonably large.")
    return total


def margin_percent_x100(cost_cents: int, gross_price_cents: int) -> int:
    """Gross margin percent x100 against the *net* (ex-VAT) price.

    2875 means 28.75%. Returns 0 when the net price is 0 (no
    meaningful ratio) instead of dividing by zero. Negative when the
    cost exceeds the net price.
    """
    validate_cents(cost_cents, "cost_cents")
    net, _vat, _gross = vat_split(gross_price_cents)
    if net == 0:
        return 0
    return round_half_up_div((net - cost_cents) * 10000, net)


def markup_percent_x100(cost_cents: int, gross_price_cents: int) -> int:
    """Markup on cost, percent x100, against the net price."""
    validate_cents(cost_cents, "cost_cents")
    net, _vat, _gross = vat_split(gross_price_cents)
    if cost_cents == 0:
        return 0
    return round_half_up_div((net - cost_cents) * 10000, cost_cents)


def suggested_gross_price_cents(cost_cents: int,
                                target_margin_percent: int) -> int:
    """Gross price that hits a target margin percent on the net price.

    Net needed = ceil(cost * 100 / (100 - margin)) so the achieved
    margin never falls below target; VAT is then added exactly.
    """
    validate_cents(cost_cents, "cost_cents")
    validate_int(target_margin_percent, "target_margin_percent",
                 minimum=0, maximum=99)
    if cost_cents == 0:
        return 0
    net_needed = ceil_div(cost_cents * 100, 100 - target_margin_percent)
    return vat_add(net_needed)[2]


def expiry_date(received: date, shelf_life_days: int) -> date:
    """Last usable date: received date + shelf-life days (inclusive)."""
    validate_int(shelf_life_days, "shelf_life_days", minimum=0,
                 maximum=3650)
    return add_days(received, shelf_life_days)


def waste_percent_x100(wasted: int, received: int) -> int:
    validate_int(wasted, "wasted", minimum=0, maximum=MAX_QUANTITY * 1000)
    validate_int(received, "received", minimum=0,
                 maximum=MAX_QUANTITY * 1000)
    if received == 0:
        return 0
    return round_half_up_div(wasted * 10000, received)


def cancellation_fee_percent(hours_before: int) -> int:
    for minimum_hours, percent in CANCELLATION_TIERS:
        if hours_before >= minimum_hours:
            return percent
    return CANCELLATION_TIERS[-1][1]


def cancellation_fee(gross_cents: int, hours_before: int) -> tuple[int, int]:
    """Return (percent, fee_cents) for cancelling ``hours_before`` ahead.

    Negative hours (cancelling after the scheduled time) fall into
    the steepest tier.
    """
    validate_cents(gross_cents, "gross_cents")
    percent = cancellation_fee_percent(hours_before)
    return percent, percent_of(gross_cents, percent)


def whole_hours_between(earlier: datetime, later: datetime) -> int:
    """Whole hours from ``earlier`` to ``later`` (floor toward -inf)."""
    seconds = int((later - earlier).total_seconds())
    return seconds // 3600


def labor_cost_cents(start: datetime, end: datetime,
                     hourly_rate_cents: int) -> int:
    validate_cents(hourly_rate_cents, "hourly_rate_cents")
    seconds = (end - start).total_seconds()
    if seconds <= 0:
        raise ValidationError("Shift must end after it starts.")
    minutes = int(-(-seconds // 60))
    return round_half_up_div(minutes * hourly_rate_cents, 60)


def aging_bucket(days_overdue: int) -> str:
    if days_overdue <= 0:
        return "current"
    if days_overdue <= 30:
        return "1_30"
    if days_overdue <= 60:
        return "31_60"
    if days_overdue <= 90:
        return "61_90"
    return "over_90"
