"""Pure domain helpers for PetDesk Pro.

Money is integer cents; shelf/service prices are gross (VAT included).
Gross splits to net + exactly 18% VAT with round-half-up integer math,
so net + vat == gross always. Pet weight is stored as integer grams.
Stored datetimes are local naive wall-clock ISO strings; offset-aware
inputs are converted to local time.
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
MAX_WEIGHT_GRAMS = 200_000

SPECIES = ("dog", "cat", "rabbit", "bird", "rodent", "reptile", "fish", "other")
SIZE_CLASSES = ("S", "M", "L", "XL")
# Upper weight bound (grams, exclusive) per size class; XL is unbounded.
SIZE_LIMITS_GRAMS = {"S": 10_000, "M": 25_000, "L": 40_000, "XL": None}
TEMPERAMENTS = ("calm", "friendly", "shy", "anxious", "reactive",
                "aggressive", "senior_fragile", "unknown")
VACCINE_KINDS = ("rabies", "distemper", "parvo", "bordetella", "lepto",
                 "feline_triple", "felv", "other")
PRODUCT_CATEGORIES = ("dry_food", "wet_food", "treats", "litter", "toys",
                      "leashes_collars", "health", "grooming_supplies",
                      "aquarium", "small_pet", "other")
SERVICE_CATEGORIES = ("bath", "haircut", "nails", "deshed", "teeth",
                      "ears", "full_groom", "puppy_intro", "medicated",
                      "other")
SKILLS = ("bathing", "clipping", "scissoring", "deshedding", "nails",
          "cats", "large_dogs", "puppies", "senior_pets", "medicated",
          "teeth", "creative")
STAFF_ROLES = ("groomer", "bather", "manager", "cashier", "kennel", "other")
# Only these roles may be booked to groom a pet (a cashier, manager or
# kennel hand cannot be assigned as the groomer of an appointment).
GROOMING_ROLES = ("groomer", "bather")
PET_SEXES = ("male", "female", "neutered_male", "spayed_female")
APPT_STATUSES = ("pending_deposit", "booked", "checked_in", "in_progress",
                 "done", "checked_out", "cancelled", "no_show")
APPT_TRANSITIONS = {
    "pending_deposit": ("booked", "cancelled"),
    "booked": ("checked_in", "cancelled", "no_show"),
    "checked_in": ("in_progress", "cancelled"),
    "in_progress": ("done",),
    "done": ("checked_out",),
    "checked_out": (), "cancelled": (), "no_show": (),
}
# Statuses that occupy groomer/station/pet time. "done" still occupies
# the slot: the pet is on the premises until checkout.
APPT_ACTIVE = ("pending_deposit", "booked", "checked_in", "in_progress",
               "done")
PO_STATUSES = ("draft", "ordered", "partially_received", "received", "cancelled")
INVOICE_KINDS = ("retail", "grooming", "boarding", "mixed")
INVOICE_STATUSES = ("open", "paid", "void")
PAYMENT_KINDS = ("deposit", "payment", "refund", "cancellation_fee")
PAYMENT_METHODS = ("cash", "bank_transfer", "credit_card", "check", "bit",
                   "paybox", "other")
MOVEMENT_KINDS = ("receipt", "sale", "waste", "expiry", "adjustment",
                  "return", "count")
WASTE_REASONS = ("expired", "damaged", "spoiled", "recalled", "shrinkage",
                 "other")
STAY_STATUSES = ("booked", "checked_in", "checked_out", "cancelled", "no_show")
STAY_TRANSITIONS = {
    "booked": ("checked_in", "cancelled", "no_show"),
    "checked_in": ("checked_out",),
    "checked_out": (), "cancelled": (), "no_show": (),
}
RABIES_POLICIES = ("block", "warn")

# (minimum whole hours before start, fee percent of gross)
CANCELLATION_TIERS = ((48, 0), (24, 25), (4, 50), (0, 100))
DEFAULT_DEPOSIT_THRESHOLD_CENTS = 30_000
DEFAULT_DEPOSIT_PERCENT = 30
NO_SHOW_DEPOSIT_THRESHOLD = 2
LOYALTY_CENTS_PER_POINT_EARN = 1_000   # 1 point per full 10.00 paid
LOYALTY_POINT_VALUE_CENTS = 100        # 1 point redeems for 1.00
LOYALTY_REDEEM_CAP_PERCENT = 20

_PHONE_RE = re.compile(r"^[+0-9][0-9 \-()]{4,24}$")
_EMAIL_RE = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")
_TIME_RE = re.compile(r"^([01]\d|2[0-3]):[0-5]\d$")
_SKU_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._\-]{0,63}$")


def today_iso():
    return date.today().isoformat()


def now_local_iso():
    return format_datetime(datetime.now())


def parse_date(value):
    if isinstance(value, datetime):
        return parse_datetime(value).date()
    if isinstance(value, date):
        return value
    if isinstance(value, str) and value.strip():
        try:
            return date.fromisoformat(value.strip())
        except ValueError:
            try:
                return parse_datetime(value).date()
            except ValidationError:
                pass
    raise ValidationError(f"Invalid date: {value!r}. Expected YYYY-MM-DD.")


def parse_datetime(value):
    if isinstance(value, datetime):
        result = value
    elif isinstance(value, date):
        result = datetime.combine(value, time.min)
    elif isinstance(value, str) and value.strip():
        text = value.strip()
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
                f"Invalid datetime: {value!r} is out of range.") from None
    return result


def format_datetime(value):
    return value.replace(microsecond=0).isoformat(timespec="seconds")


def parse_time_of_day(value, field="time"):
    text = validate_text(value, field, required=True, max_length=5)
    if not _TIME_RE.match(text):
        raise ValidationError(f"{field} must be HH:MM (24h), got {value!r}.")
    return text


def time_to_minutes(text):
    h, m = parse_time_of_day(text).split(":")
    return int(h) * 60 + int(m)


def add_days(day, days):
    try:
        return day + timedelta(days=days)
    except OverflowError:
        raise ValidationError("The resulting date is out of range.") from None


def overlaps(a_start, a_end, b_start, b_end):
    """Half-open overlap; back-to-back windows do not overlap."""
    return a_start < b_end and b_start < a_end


def validate_int(value, field, *, minimum=None, maximum=None):
    if isinstance(value, bool) or not isinstance(value, int):
        raise ValidationError(f"{field} must be an integer, got {value!r}.")
    if minimum is not None and value < minimum:
        raise ValidationError(f"{field} must be at least {minimum}, got {value}.")
    if maximum is not None and value > maximum:
        raise ValidationError(f"{field} must be at most {maximum}, got {value}.")
    return value


def validate_id(value, field="id"):
    return validate_int(value, field, minimum=1, maximum=MAX_ID)


def validate_cents(value, field="amount", *, allow_zero=True):
    return validate_int(value, field, minimum=0 if allow_zero else 1,
                        maximum=MAX_CENTS)


def validate_text(value, field, *, required=False, max_length=MAX_TEXT_LENGTH):
    if value is None:
        value = ""
    if not isinstance(value, str):
        raise ValidationError(f"{field} must be text, got {value!r}.")
    text = value.strip()
    if required and not text:
        raise ValidationError(f"{field} is required.")
    if len(text) > max_length:
        raise ValidationError(f"{field} is too long (max {max_length}).")
    for ch in text:
        if (ord(ch) < 32 and ch not in "\n\t") or ord(ch) == 127:
            raise ValidationError(f"{field} contains control characters.")
    return text


def validate_name(value, field="name"):
    return validate_text(value, field, required=True,
                         max_length=MAX_NAME_LENGTH)


def validate_phone(value):
    text = validate_text(value, "phone", max_length=40)
    if text and not _PHONE_RE.match(text):
        raise ValidationError(f"Invalid phone number: {value!r}.")
    return text


def normalize_phone(value):
    return re.sub(r"\D", "", value or "")


def validate_email(value):
    text = validate_text(value, "email", max_length=200)
    if text and not _EMAIL_RE.match(text):
        raise ValidationError(f"Invalid email address: {value!r}.")
    return text


def validate_choice(value, field, choices):
    text = validate_text(value, field, required=True, max_length=60)
    if text not in choices:
        raise ValidationError(
            f"{field} must be one of {', '.join(choices)}, got {value!r}.")
    return text


def validate_sku(value):
    text = validate_text(value, "sku", max_length=64)
    if text and not _SKU_RE.match(text):
        raise ValidationError(f"Invalid SKU: {value!r}.")
    return text


def validate_bool(value, field):
    if isinstance(value, bool):
        return value
    if value in (0, 1):
        return bool(value)
    raise ValidationError(f"{field} must be true or false, got {value!r}.")


def validate_skills(value):
    """Accept list/tuple or comma string; return normalized list."""
    if value is None or value == "":
        return []
    if isinstance(value, str):
        items = [p.strip() for p in value.split(",") if p.strip()]
    elif isinstance(value, (list, tuple)):
        items = [validate_text(v, "skill", required=True, max_length=60)
                 for v in value]
    else:
        raise ValidationError(f"skills must be a list, got {value!r}.")
    out = []
    for item in items:
        validate_choice(item, "skill", SKILLS)
        if item not in out:
            out.append(item)
    return out


def size_class_for_weight(weight_grams):
    validate_int(weight_grams, "weight_grams", minimum=1,
                 maximum=MAX_WEIGHT_GRAMS)
    for cls in SIZE_CLASSES:
        limit = SIZE_LIMITS_GRAMS[cls]
        if limit is None or weight_grams < limit:
            return cls
    return "XL"


def size_index(size_class):
    return SIZE_CLASSES.index(validate_choice(size_class, "size_class",
                                              SIZE_CLASSES))


def pet_age(birthdate, on=None):
    """Return dict with age_days, age_years (whole), age_months (whole)."""
    born = parse_date(birthdate)
    on = parse_date(on) if on is not None else date.today()
    if born > on:
        raise ValidationError("birthdate is in the future.")
    days = (on - born).days
    years = on.year - born.year - ((on.month, on.day) < (born.month, born.day))
    months = (on.year - born.year) * 12 + on.month - born.month - \
        (1 if on.day < born.day else 0)
    return {"age_days": days, "age_years": years, "age_months": months}


def round_half_up_div(numerator, denominator):
    if denominator <= 0:
        raise ValidationError("Denominator must be positive.")
    if numerator >= 0:
        return (2 * numerator + denominator) // (2 * denominator)
    return -round_half_up_div(-numerator, denominator)


def ceil_div(n, d):
    return -(-n // d)


def vat_add(net_cents):
    validate_int(net_cents, "net_cents", minimum=0, maximum=MAX_CENTS)
    vat = round_half_up_div(net_cents * VAT_PERCENT, 100)
    return net_cents, vat, net_cents + vat


def vat_split(gross_cents):
    validate_int(gross_cents, "gross_cents", minimum=0, maximum=MAX_CENTS)
    net = round_half_up_div(gross_cents * 100, 100 + VAT_PERCENT)
    return net, gross_cents - net, gross_cents


def percent_of(amount_cents, percent):
    validate_cents(amount_cents, "amount_cents")
    validate_int(percent, "percent", minimum=0, maximum=100)
    return round_half_up_div(amount_cents * percent, 100)


def discount_gross(gross_cents, discount_percent):
    validate_cents(gross_cents, "gross_cents")
    validate_int(discount_percent, "discount_percent", minimum=0, maximum=100)
    return round_half_up_div(gross_cents * (100 - discount_percent), 100)


def line_gross_cents(qty, unit_price_cents, discount_percent=0):
    validate_int(qty, "qty", minimum=1, maximum=MAX_QUANTITY)
    validate_cents(unit_price_cents, "unit_price_cents")
    total = qty * unit_price_cents
    if total > MAX_CENTS:
        raise ValidationError("Line total is unreasonably large.")
    return discount_gross(total, discount_percent)


def totals_from_lines(lines, *, extras_cents=0, deposit_percent=0):
    validate_cents(extras_cents, "extras_cents")
    validate_int(deposit_percent, "deposit_percent", minimum=0, maximum=100)
    subtotal = discounted = 0
    for qty, unit, disc in lines:
        subtotal += line_gross_cents(qty, unit, 0)
        discounted += line_gross_cents(qty, unit, disc)
    gross = discounted + extras_cents
    if gross > MAX_CENTS:
        raise ValidationError("Document total is unreasonably large.")
    net, vat, gross = vat_split(gross)
    return {"subtotal_cents": subtotal,
            "discount_cents": subtotal - discounted,
            "extras_cents": extras_cents, "net_cents": net,
            "vat_cents": vat, "gross_cents": gross,
            "deposit_required_cents": percent_of(gross, deposit_percent)}


def cancellation_fee(gross_cents, starts_at, cancelled_at=None):
    """Return (fee_cents, fee_percent, hours_before_floor)."""
    validate_cents(gross_cents, "gross_cents")
    start = parse_datetime(starts_at)
    when = parse_datetime(cancelled_at) if cancelled_at is not None \
        else datetime.now()
    seconds = (start - when).total_seconds()
    hours = int(seconds // 3600) if seconds >= 0 else -1
    for min_hours, pct in CANCELLATION_TIERS:
        if hours >= min_hours:
            return percent_of(gross_cents, pct), pct, hours
    return gross_cents, 100, hours


def service_duration_minutes(base_minutes, extra_per_size_minutes, size_class):
    validate_int(base_minutes, "base_minutes", minimum=5, maximum=720)
    validate_int(extra_per_size_minutes, "extra_per_size_minutes",
                 minimum=0, maximum=240)
    return base_minutes + extra_per_size_minutes * size_index(size_class)


def loyalty_points_earned(paid_cents):
    validate_cents(paid_cents, "paid_cents")
    return paid_cents // LOYALTY_CENTS_PER_POINT_EARN


def loyalty_max_redeem_points(balance_points, gross_cents):
    validate_int(balance_points, "balance_points", minimum=0,
                 maximum=MAX_QUANTITY)
    cap_cents = percent_of(gross_cents, LOYALTY_REDEEM_CAP_PERCENT)
    return min(balance_points, cap_cents // LOYALTY_POINT_VALUE_CENTS)


def margin_percent_x100(cost_cents, price_cents):
    validate_cents(cost_cents, "cost_cents")
    validate_cents(price_cents, "price_cents")
    if price_cents == 0:
        return 0
    return round_half_up_div((price_cents - cost_cents) * 10000, price_cents)


def suggested_gross_price_cents(cost_cents, margin_percent):
    validate_cents(cost_cents, "cost_cents")
    validate_int(margin_percent, "margin_percent", minimum=0, maximum=95)
    if cost_cents == 0:
        return 0
    return ceil_div(cost_cents * 100, 100 - margin_percent)


def format_cents(cents):
    validate_int(cents, "cents", minimum=-MAX_CENTS, maximum=MAX_CENTS)
    sign = "-" if cents < 0 else ""
    cents = abs(cents)
    return f"{sign}{cents // 100}.{cents % 100:02d}"


def add_months(day, months):
    validate_int(months, "months")
    total = day.year * 12 + day.month - 1 + months
    year, month0 = divmod(total, 12)
    if not 1 <= year <= 9999:
        raise ValidationError("The resulting date is out of range.")
    month = month0 + 1
    return date(year, month, min(day.day, calendar.monthrange(year, month)[1]))
