"""Domain constants and validators for SkiDesk Pro.

Money is always integer cents.  No float ever touches money: validators
reject booleans posing as integers, floats (including NaN/Infinity) and
numeric strings where an integer is required, so a malformed caller or
a tampered backup fails closed instead of being silently coerced.
All datetimes are stored as UTC ISO-8601 strings; naive inputs are
treated as UTC.
"""
from __future__ import annotations

import math
import re
from datetime import date, datetime, timedelta, timezone

from .errors import ValidationError

EQUIPMENT_TYPES = ("skis", "snowboard", "boots", "poles", "helmet",
                   "other")
EQUIPMENT_STATUSES = ("available", "rented", "maintenance",
                      "retired", "lost")
CONDITIONS = ("excellent", "good", "fair", "poor", "damaged")
ABILITY_LEVELS = ("beginner", "intermediate", "advanced", "expert",
                  "unknown")
STAFF_ROLES = ("technician", "senior_technician", "rental_agent",
               "sales", "manager")
RATE_PLANS = ("half_day", "day", "weekend", "week")
# Hours covered by one billing unit of each rate plan.
PLAN_HOURS = {"half_day": 12, "day": 24, "weekend": 48, "week": 168}
RENTAL_STATUSES = ("reserved", "checked_out", "returned", "cancelled")
# 'overdue' is a derived display status: a checked_out rental whose
# end time has passed and which still has unreturned items.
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
REF_TYPES = ("rental", "job", "sale")

DEFAULT_SETTINGS = {
    "shop_name": "SkiDesk Pro Shop",
    "currency": "USD",
    "currency_symbol": "$",
    "tax_bps": "0",                    # 100 bps = 1%
    "late_fee_per_hour_cents": "500",
    "late_fee_cap_cents": "20000",     # 0 = uncapped
    "deposit_required": "1",           # collect deposit pre-checkout
    "max_discount_bps": "5000",        # discounts capped at 50%
    "maintenance_after_rentals": "10",  # fleet service interval
    "gift_card_expiry_days": "365",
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
    "shop_open_hour": (0, 23),
    "shop_close_hour": (1, 24),
}
MAX_CENTS = 10 ** 15
MAX_QTY = 10 ** 9
_EMAIL_RE = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")
# A currency symbol is printed next to every amount (dashboard,
# invoices), so it must be short and free of markup, whitespace,
# digits and control characters -- never a script or forged lines.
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
    if value in (0, 1):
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
    """amount * bps/10000 rounded half-up, integer math only."""
    require_int(amount_cents, "amount_cents")
    require_int(bps, "bps", minimum=0, maximum=100000)
    sign = -1 if amount_cents < 0 else 1
    return sign * ((abs(amount_cents) * bps + 5000) // 10000)


def format_money(cents, symbol="$"):
    require_int(cents, "cents")
    sign = "-" if cents < 0 else ""
    whole, frac = divmod(abs(cents), 100)
    return f"{sign}{symbol}{whole:,}.{frac:02d}"


def normalize_code(value, field="code"):
    text = require_text(value, field, max_len=64).upper()
    if not re.fullmatch(r"[A-Z0-9][A-Z0-9\-_]*", text):
        raise ValidationError(
            f"{field} may contain only letters, digits, '-' and '_'")
    return text


def din_in_range(din_x10, din_min_x10, din_max_x10):
    """Binding DIN values are stored x10 (e.g. 75 == DIN 7.5)."""
    return din_min_x10 <= din_x10 <= din_max_x10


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
