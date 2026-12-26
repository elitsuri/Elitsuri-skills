"""Domain constants and validators for DiveDesk Pro.

Money is always integer cents. No float ever touches money:
validators reject booleans posing as integers, floats (including
NaN/Infinity) and numeric strings where an integer is required, so a
malformed caller or a tampered backup fails closed instead of being
silently coerced. Gas percentages are integer tenths of a percent
(320 == 32.0% O2), depths are integer metres, pressures integer bar.
All datetimes are stored as UTC ISO-8601 strings; naive inputs are
treated as UTC.
"""
from __future__ import annotations

import math
import re
from datetime import date, datetime, timezone

from .errors import ValidationError

EQUIPMENT_TYPES = ("bcd", "regulator", "wetsuit", "fins", "mask",
                   "dive_computer", "weights", "tank", "other")
EQUIPMENT_STATUSES = ("available", "rented", "maintenance",
                      "retired", "lost")
CONDITIONS = ("excellent", "good", "fair", "poor", "damaged")
# Life-support gear may only go out standalone to a certified diver.
LIFE_SUPPORT_TYPES = ("bcd", "regulator", "tank", "dive_computer")
# Gear whose annual service date gates rental checkout.
SERVICE_GATED_TYPES = ("bcd", "regulator", "dive_computer")

CERT_LEVELS = ("none", "discover", "open_water",
               "advanced_open_water", "rescue", "divemaster",
               "instructor")
CERT_RANK = {level: rank for rank, level in enumerate(CERT_LEVELS)}
# Recreational depth limit per certification level, metres.
CERT_DEPTH_LIMIT_M = {
    "none": 0,
    "discover": 12,
    "open_water": 18,
    "advanced_open_water": 30,
    "rescue": 40,
    "divemaster": 40,
    "instructor": 40,
}

STAFF_ROLES = ("instructor", "divemaster", "technician",
               "senior_technician", "captain", "sales", "manager")
GUIDE_ROLES = ("instructor", "divemaster")
TECHNICIAN_ROLES = ("technician", "senior_technician")

RATE_PLANS = ("half_day", "day", "weekend", "week")
PLAN_HOURS = {"half_day": 12, "day": 24, "weekend": 48, "week": 168}
RENTAL_STATUSES = ("reserved", "checked_out", "returned", "cancelled")
JOB_STATUSES = ("received", "in_progress", "quality_check", "ready",
                "picked_up", "cancelled")
JOB_TRANSITIONS = {
    "received": ("in_progress", "cancelled"),
    "in_progress": ("quality_check", "cancelled"),
    "quality_check": ("ready", "in_progress"),
    "ready": ("picked_up",),
    "picked_up": (),
    "cancelled": (),
}
OPEN_JOB_STATUSES = ("received", "in_progress", "quality_check",
                     "ready")
PAYMENT_METHODS = ("cash", "card", "bank", "gift_card", "other")
PAYMENT_KINDS = ("charge", "deposit")
SALE_STATUSES = ("completed", "partially_returned", "returned",
                 "cancelled")
INVOICE_STATUSES = ("issued", "void")
REF_TYPES = ("rental", "job", "sale", "enrollment", "trip_booking",
             "fill")

GAS_TYPES = ("air", "nitrox", "trimix")
# O2 content bounds in tenths of a percent, per gas.
GAS_O2_RANGE_X10 = {
    "air": (200, 220),        # 20.0-22.0%
    "nitrox": (221, 400),     # enriched air, max recreational 40%
    "trimix": (100, 210),     # hypoxic-to-normoxic mixes
}
AIR_O2_X10 = 209

COURSE_LEVELS = ("open_water", "advanced_open_water", "rescue",
                 "divemaster", "nitrox")
# level -> (required cert level, minimum logged dives, minimum age)
COURSE_PREREQS = {
    "open_water": ("none", 0, 10),
    "advanced_open_water": ("open_water", 0, 12),
    "rescue": ("advanced_open_water", 0, 12),
    "divemaster": ("rescue", 40, 18),
    "nitrox": ("open_water", 0, 12),
}
# Certification granted on completion (nitrox grants the flag only).
COURSE_GRANTS = {
    "open_water": "open_water",
    "advanced_open_water": "advanced_open_water",
    "rescue": "rescue",
    "divemaster": "divemaster",
    "nitrox": None,
}
ENROLLMENT_STATUSES = ("enrolled", "completed", "cancelled",
                       "dropped")
SESSION_KINDS = ("classroom", "pool", "open_water")
TRIP_STATUSES = ("scheduled", "completed", "cancelled_weather",
                 "cancelled")
BOOKING_STATUSES = ("booked", "checked_in", "no_show", "cancelled")

DEFAULT_SETTINGS = {
    "shop_name": "DiveDesk Pro Shop",
    "currency": "USD",
    "currency_symbol": "$",
    "tax_bps": "0",                    # 100 bps = 1%
    "late_fee_per_hour_cents": "500",
    "late_fee_cap_cents": "20000",     # 0 = uncapped
    "deposit_required": "1",           # collect deposit pre-checkout
    "max_discount_bps": "5000",        # discounts capped at 50%
    "maintenance_after_rentals": "25",  # fleet service interval
    "gift_card_expiry_days": "365",
    "service_interval_days": "365",    # annual regulator/BCD service
    "vip_interval_days": "365",        # tank visual inspection
    "hydro_interval_days": "1825",     # tank hydrostatic test (5y)
    "fill_price_air_cents": "800",
    "fill_price_nitrox_cents": "1400",
    "fill_price_trimix_cents": "4500",
    "shop_open_hour": "8",
    "shop_close_hour": "18",
}
INT_SETTINGS = {
    "tax_bps": (0, 10000),
    "late_fee_per_hour_cents": (0, 10_000_000),
    "late_fee_cap_cents": (0, 100_000_000),
    "deposit_required": (0, 1),
    "max_discount_bps": (0, 10000),
    "maintenance_after_rentals": (1, 100000),
    "gift_card_expiry_days": (0, 36500),
    "service_interval_days": (1, 36500),
    "vip_interval_days": (1, 36500),
    "hydro_interval_days": (1, 36500),
    "fill_price_air_cents": (0, 10_000_000),
    "fill_price_nitrox_cents": (0, 10_000_000),
    "fill_price_trimix_cents": (0, 10_000_000),
    "shop_open_hour": (0, 23),
    "shop_close_hour": (1, 24),
}
MAX_CENTS = 10 ** 15
MAX_QTY = 10 ** 9
_EMAIL_RE = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")
_CURRENCY_SYMBOL_RE = re.compile(r"^[^\s<>&\"'0-9\x00-\x1f\x7f]{1,8}$")
_CURRENCY_CODE_RE = re.compile(r"^[A-Za-z]{2,8}$")
TEXT_SETTINGS = ("shop_name", "currency", "currency_symbol")


def validate_text_setting(key, value):
    """Validate (and normalize) a text setting; return the text."""
    if key == "currency_symbol":
        text = require_text(value, key, max_len=8)
        if not _CURRENCY_SYMBOL_RE.match(text):
            raise ValidationError(
                "currency_symbol must be 1-8 printable characters "
                "with no spaces, digits or markup")
        return text
    if key == "currency":
        text = require_text(value, key, max_len=8)
        if not _CURRENCY_CODE_RE.match(text):
            raise ValidationError(
                "currency must be a 2-8 letter code such as USD")
        return text.upper()
    text = require_text(value, key, max_len=80)
    if any(ord(ch) < 32 or ord(ch) == 127 for ch in text):
        raise ValidationError(f"{key} must not contain line breaks "
                              "or control characters")
    return text


def require_int(value, field, minimum=None, maximum=None):
    if isinstance(value, bool) or not isinstance(value, int):
        raise ValidationError(f"{field} must be an integer")
    if maximum is None:
        maximum = MAX_CENTS
    if value > maximum or value < -maximum:
        raise ValidationError(f"{field} is out of range")
    if minimum is not None and value < minimum:
        raise ValidationError(f"{field} must be at least {minimum}")
    return value


def require_cents(value, field, minimum=0):
    return require_int(value, field, minimum=minimum)


def require_text(value, field, max_len=500, allow_empty=False):
    if not isinstance(value, str):
        raise ValidationError(f"{field} must be text")
    value = value.strip()
    if not value and not allow_empty:
        raise ValidationError(f"{field} must not be empty")
    if len(value) > max_len:
        raise ValidationError(f"{field} is too long")
    return value


def optional_text(value, field, max_len=2000):
    if value is None:
        return ""
    return require_text(value, field, max_len=max_len, allow_empty=True)


def require_choice(value, field, choices):
    if value not in choices:
        raise ValidationError(
            f"{field} must be one of: {', '.join(choices)}")
    return value


def require_email(value, field="email"):
    value = optional_text(value, field, max_len=254)
    if value and not _EMAIL_RE.match(value):
        raise ValidationError(f"{field} is not a valid email address")
    return value


def require_bool(value, field):
    if isinstance(value, bool):
        return value
    if isinstance(value, int) and value in (0, 1):
        return bool(value)
    raise ValidationError(f"{field} must be true or false")


def parse_datetime(value, field):
    """Accept datetime or ISO string; return aware UTC datetime."""
    if isinstance(value, datetime):
        moment = value
    elif isinstance(value, str) and value.strip():
        text = value.strip().replace("Z", "+00:00")
        try:
            moment = datetime.fromisoformat(text)
        except ValueError:
            raise ValidationError(
                f"{field} is not a valid ISO datetime: {value!r}")
    else:
        raise ValidationError(f"{field} must be an ISO datetime")
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=timezone.utc)
    return moment.astimezone(timezone.utc)


def parse_date(value, field):
    if isinstance(value, datetime):
        return value.date()
    if isinstance(value, date):
        return value
    if isinstance(value, str) and value.strip():
        try:
            return date.fromisoformat(value.strip())
        except ValueError:
            raise ValidationError(
                f"{field} is not a valid ISO date: {value!r}")
    raise ValidationError(f"{field} must be an ISO date")


def iso(moment):
    return moment.astimezone(timezone.utc).isoformat()


def plan_units(plan, start, end):
    """Billing units for a rate plan over [start, end). Min 1."""
    require_choice(plan, "rate_plan", RATE_PLANS)
    seconds = (end - start).total_seconds()
    if seconds <= 0:
        raise ValidationError("end must be after start")
    unit_seconds = PLAN_HOURS[plan] * 3600
    return max(1, math.ceil(seconds / unit_seconds))


def percent_of(amount_cents, bps):
    """amount * bps/10000 rounded half-up, integer math only.

    The amount is an internal computed total (a subtotal may
    legitimately exceed the per-input money cap when quantity x
    price is multiplied out), so only its type is checked here;
    user-supplied money is capped by require_cents at the edge."""
    if isinstance(amount_cents, bool) \
            or not isinstance(amount_cents, int):
        raise ValidationError("amount_cents must be an integer")
    require_int(bps, "bps", minimum=0, maximum=100000)
    sign = -1 if amount_cents < 0 else 1
    return sign * ((abs(amount_cents) * bps + 5000) // 10000)


def format_money(cents, symbol="$"):
    if isinstance(cents, bool) or not isinstance(cents, int):
        raise ValidationError("cents must be an integer")
    sign = "-" if cents < 0 else ""
    whole, frac = divmod(abs(cents), 100)
    return f"{sign}{symbol}{whole:,}.{frac:02d}"


def normalize_code(value, field="code"):
    text = require_text(value, field, max_len=64).upper()
    if not re.fullmatch(r"[A-Z0-9][A-Z0-9\-_]*", text):
        raise ValidationError(
            f"{field} may contain only letters, digits, '-' and '_'")
    return text


def late_fee_cents(end, returned_at, per_hour_cents, cap_cents):
    """Ceil overdue hours * per-hour rate, capped when cap > 0."""
    if returned_at <= end:
        return 0
    hours = math.ceil((returned_at - end).total_seconds() / 3600)
    fee = hours * per_hour_cents
    if cap_cents > 0:
        fee = min(fee, cap_cents)
    return fee


def overlaps(a_start, a_end, b_start, b_end):
    """Half-open interval overlap: back-to-back bookings are fine."""
    return a_start < b_end and b_start < a_end


def cert_at_least(level, required):
    require_choice(level, "cert_level", CERT_LEVELS)
    require_choice(required, "required_cert_level", CERT_LEVELS)
    return CERT_RANK[level] >= CERT_RANK[required]


def depth_limit_m(level):
    require_choice(level, "cert_level", CERT_LEVELS)
    return CERT_DEPTH_LIMIT_M[level]


def max_operating_depth_m(o2_x10):
    """MOD at ppO2 1.4 bar for a mix, integer metres (floor).

    MOD = (1.4 / fO2 - 1) * 10. Integer math on tenths of a percent:
    fO2 = o2_x10/1000, so MOD = (14000/o2_x10 - 10) metres.
    """
    require_int(o2_x10, "o2_percent_x10", minimum=1, maximum=1000)
    return max(0, (14000 - 10 * o2_x10) // o2_x10)


def validate_gas_mix(gas_type, o2_x10, helium_x10, measured_o2_x10):
    """Validate a fill mix; return (o2, helium, measured) normalized.

    Air defaults to 20.9% O2. Nitrox/trimix require an analyzer
    reading within 1.0% of the target mix -- the analysis log is the
    safety record, so an unanalyzed enriched fill cannot be logged.
    """
    require_choice(gas_type, "gas_type", GAS_TYPES)
    if o2_x10 is None:
        if gas_type != "air":
            raise ValidationError(
                f"o2_percent_x10 is required for {gas_type}")
        o2_x10 = AIR_O2_X10
    require_int(o2_x10, "o2_percent_x10", minimum=1, maximum=1000)
    low, high = GAS_O2_RANGE_X10[gas_type]
    if not low <= o2_x10 <= high:
        raise ValidationError(
            f"{gas_type} O2 must be {low / 10:.1f}-{high / 10:.1f}%")
    if helium_x10 is None:
        helium_x10 = 0
    require_int(helium_x10, "helium_percent_x10", minimum=0,
                maximum=1000)
    if gas_type == "trimix":
        if not 50 <= helium_x10 <= 700:
            raise ValidationError(
                "trimix helium must be 5.0-70.0%")
        if o2_x10 + helium_x10 >= 1000:
            raise ValidationError(
                "trimix O2 + helium must leave room for nitrogen")
    elif helium_x10:
        raise ValidationError(
            f"{gas_type} fills contain no helium")
    if measured_o2_x10 is None:
        if gas_type != "air":
            raise ValidationError(
                "measured_o2_x10 (analyzer reading) is required "
                f"for {gas_type}")
        measured_o2_x10 = o2_x10
    require_int(measured_o2_x10, "measured_o2_x10", minimum=1,
                maximum=1000)
    if abs(measured_o2_x10 - o2_x10) > 10:
        raise ValidationError(
            "analyzer reading differs from target mix by more "
            "than 1.0% O2; re-analyze or re-blend")
    return o2_x10, helium_x10, measured_o2_x10


def qc_quarantine_active(jobs):
    """Whether fleet equipment is QC-quarantined, from its whole
    workshop history (jobs for one item, oldest first).

    A job that failed QC (or went back for rework) quarantines the
    equipment. The quarantine is a property of the equipment, not
    of that one job: creating and cancelling later jobs -- in any
    state -- does not clear it. Only a later job that passes QC
    *and is picked up* releases the gear; a fresh QC failure after
    such a release quarantines it again."""
    quarantined = False
    for job in jobs:
        if job.get("qc_quarantine"):
            quarantined = True
        elif job.get("status") == "picked_up" \
                and job.get("qc_passed") == 1:
            quarantined = False
    return quarantined


_GAS_RANK = {"air": 0, "nitrox": 1, "trimix": 2}


def tank_contents(fills):
    """Conservative current contents of a tank from its fill
    history (fills for one tank, oldest first), or None if the
    tank was never filled.

    Cancelling a fill voids its charge, but it cannot prove the
    gas never went into the tank, so a cancelled fill is treated
    as *possibly* the tank's contents. The plausible contents are
    the latest completed fill plus any cancelled fills after it
    (or every fill, if none completed); the reported contents are
    the most restrictive of those -- the highest gas class
    (trimix > nitrox > air) and the shallowest enriched MOD -- so
    rental gates fail safe. Only a later *completed* fill (an air
    fill, say) resets the contents for certain."""
    if not fills:
        return None
    last_completed = -1
    for index, fill in enumerate(fills):
        if fill.get("status") == "completed":
            last_completed = index
    plausible = fills[last_completed:] if last_completed >= 0 \
        else list(fills)
    gas_type = max((f["gas_type"] for f in plausible),
                   key=lambda gas: _GAS_RANK[gas])
    enriched = [f for f in plausible
                if f["gas_type"] in ("nitrox", "trimix")]
    if enriched:
        limiting = min(enriched, key=lambda f: f["mod_m"])
        return {"gas_type": gas_type,
                "o2_percent_x10": limiting["o2_percent_x10"],
                "mod_m": limiting["mod_m"]}
    latest = plausible[-1]
    return {"gas_type": gas_type,
            "o2_percent_x10": latest["o2_percent_x10"],
            "mod_m": latest["mod_m"]}
