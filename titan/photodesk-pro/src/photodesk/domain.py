"""Pure domain rules for PhotoDesk Pro: constants and validation.

No I/O here. Money is always integer cents (never floats); percentages
that need fractional precision are basis points (bps, 10000 = 100%).
Dates are ISO ``YYYY-MM-DD``; timestamps are timezone-aware ISO 8601.
A naive timestamp passed to :func:`parse_timestamp` is interpreted in
the timezone the caller supplies (the service layer passes the studio
timezone); with no timezone supplied it is interpreted as UTC. Stored
timestamps carry +00:00. Booking start times are minutes since local
midnight (``start_min``) so conflict math never depends on DST folds.
"""
from __future__ import annotations

import re
from datetime import date, datetime, timedelta, timezone

from .errors import ValidationError

CLIENT_TYPES = ("family", "corporate", "wedding", "newborn", "maternity",
                "portrait", "event", "commercial", "other")
CLIENT_SOURCES = ("referral", "instagram", "website", "google", "repeat",
                  "fair", "partner", "other")
MODEL_RELEASE_STATUSES = ("pending", "signed", "declined", "not-required")
LEAD_STATUSES = ("lead", "contacted", "consultation", "quoted", "booked",
                 "client", "lost")
# Guarded lead pipeline on the client record; a lost lead can revive.
LEAD_TRANSITIONS = {
    "lead": ("contacted", "consultation", "lost"),
    "contacted": ("consultation", "quoted", "lost"),
    "consultation": ("quoted", "booked", "lost"),
    "quoted": ("booked", "lost"),
    "booked": ("client", "lost"),
    "client": ("booked",),
    "lost": ("lead",),
}
STAFF_ROLES = ("second-shooter", "assistant", "editor", "videographer",
               "makeup", "stylist", "other")
ASSIGNMENT_STATUSES = ("assigned", "confirmed", "completed", "paid",
                       "cancelled")
EXPENSE_CATEGORIES = ("lab", "gear", "travel", "studio-rent", "props",
                      "software", "marketing", "insurance", "second-shooter",
                      "album", "other")
SESSION_TYPES = ("family", "corporate", "wedding", "newborn", "maternity",
                 "portrait", "event", "commercial", "mini", "other")
BOOKING_STATUSES = ("inquiry", "booked", "shot", "culling", "editing",
                    "proofing", "delivered", "archived", "cancelled",
                    "no-show")
# Guarded shoot pipeline. Cancelled/no-show are reachable only before
# the shoot happens; a cancelled booking revives to inquiry (conflicts
# are re-checked at booking time), a no-show can be re-booked.
STATUS_TRANSITIONS = {
    "inquiry": ("booked", "cancelled"),
    "booked": ("shot", "cancelled", "no-show"),
    "shot": ("culling",),
    "culling": ("editing",),
    "editing": ("proofing",),
    "proofing": ("delivered",),
    "delivered": ("archived",),
    "archived": (),
    "cancelled": ("inquiry",),
    "no-show": ("booked", "cancelled"),
}
# Statuses that reserve the photographer / space / gear slot.
BLOCKING_STATUSES = ("booked", "shot", "culling", "editing", "proofing",
                     "delivered", "archived")
# Statuses still owing post-production work (SLA / overdue pipeline).
PIPELINE_STATUSES = ("shot", "culling", "editing", "proofing")
LOCATION_TYPES = ("studio", "on-location", "outdoor")
SPACE_TYPES = ("studio-room", "backdrop-bay", "outdoor-area", "other")
GEAR_CATEGORIES = ("camera", "lens", "lighting", "backdrop", "prop",
                   "audio", "other")
GEAR_STATUSES = ("available", "maintenance", "calibration", "damaged",
                 "lost", "retired")
GEAR_BLOCKING_STATUSES = ("maintenance", "calibration", "damaged",
                          "lost", "retired")
BOOKING_GEAR_STATUSES = ("reserved", "checked-out", "returned",
                         "damaged", "lost", "cancelled")
WAITLIST_STATUSES = ("waiting", "offered", "converted", "expired",
                     "cancelled")
PRODUCT_TYPES = ("print", "album", "wall-art", "digital", "other")
ORDER_STATUSES = ("pending", "ordered", "in-production", "shipped",
                  "delivered", "cancelled")
PAYMENT_KINDS = ("deposit", "installment", "final", "order", "tip",
                 "gift-card", "pack", "fee", "refund", "other")
PAYMENT_METHODS = ("cash", "card", "bank-transfer", "check", "gift-card",
                   "pack-credit", "other")
PAYMENT_STATUSES = ("due", "paid", "void")
INVOICE_STATUSES = ("open", "paid", "void")
CONTRACT_KINDS = ("contract", "model-release", "minor-consent",
                  "print-release")
CONTRACT_STATUSES = ("pending", "signed", "declined", "expired")
GIFT_CARD_STATUSES = ("active", "redeemed", "expired", "void")
PACK_STATUSES = ("active", "exhausted", "expired", "void")
CURRENCIES = ("USD", "EUR", "GBP", "ILS", "AUD", "CAD", "CHF", "JPY",
              "NZD", "ZAR", "INR", "AED")
ZERO_DECIMAL_CURRENCIES = ("JPY",)
MAX_MONEY_CENTS = 10 ** 12

DEFAULT_SETTINGS = {
    "business_name": "PhotoDesk Studio",
    "currency": "USD",
    # IANA timezone name for "today" (overdue/SLA/refund boundaries);
    # empty means the computer's local timezone.
    "timezone": "",
    "vat_bps": "0",
    "deposit_percent": "30",
    "invoice_due_days": "14",
    "insurance_warn_days": "30",
    "buffer_min": "15",
    "travel_min": "30",
    "no_show_fee_percent": "50",
    "extra_image_cents": "2500",
    "travel_fee_per_km_cents": "0",
    "free_travel_km": "0",
    "demo_seeded": "0",
    # Highest invoice number ever issued; internal, only moves
    # forward (including across backup restores) so invoice numbers
    # are never reused.
    "invoice_counter": "0",
}
SETTING_INT_RANGES = {
    "vat_bps": (0, 10000),
    "deposit_percent": (0, 100),
    "invoice_due_days": (0, 365),
    "insurance_warn_days": (0, 365),
    "buffer_min": (0, 480),
    "travel_min": (0, 720),
    "no_show_fee_percent": (0, 100),
    "extra_image_cents": (0, MAX_MONEY_CENTS),
    "travel_fee_per_km_cents": (0, MAX_MONEY_CENTS),
    "free_travel_km": (0, 100000),
}
SETTING_TEXT_KEYS = ("business_name", "currency", "timezone")
INTERNAL_SETTING_KEYS = ("demo_seeded", "invoice_counter")

# Cancellation deposit-forfeiture tiers: (min whole days of notice,
# percent of the deposit forfeited). Evaluated top-down. Cancelling
# with 14+ days notice forfeits nothing; under 2 days forfeits all.
FORFEIT_TIERS = ((14, 0), (7, 25), (3, 50), (2, 75))
# Refund-of-money-paid tiers used when a booking is cancelled: the
# client is refunded everything paid minus the forfeited deposit.
# Stage SLA: fraction of turnaround days allotted per pipeline stage
# (cumulative). shot->culling 25%, editing 60%, proofing 85%,
# delivered 100% of turnaround_days after the shoot date.
STAGE_SLA_FRACTIONS = {"culling": 25, "editing": 60, "proofing": 85,
                       "delivered": 100}

_EMAIL_RE = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")
_TIME_RE = re.compile(r"^([01]\d|2[0-3]):[0-5]\d$")
_CURRENCY_RE = re.compile(r"^[A-Z]{3}$")


def require_text(value, field, max_len=500):
    if not isinstance(value, str) or not value.strip():
        raise ValidationError(f"{field} is required", "REQUIRED")
    value = value.strip()
    if len(value) > max_len:
        raise ValidationError(f"{field} is too long (max {max_len})",
                              "TOO_LONG")
    return value


def optional_text(value, field, max_len=2000):
    if value is None:
        return ""
    if not isinstance(value, str):
        raise ValidationError(f"{field} must be text", "TYPE")
    value = value.strip()
    if len(value) > max_len:
        raise ValidationError(f"{field} is too long (max {max_len})",
                              "TOO_LONG")
    return value


def require_int(value, field, minimum=None, maximum=None):
    if isinstance(value, bool) or not isinstance(value, int):
        raise ValidationError(f"{field} must be an integer", "TYPE")
    if minimum is not None and value < minimum:
        raise ValidationError(f"{field} must be >= {minimum}", "RANGE")
    if maximum is not None and value > maximum:
        raise ValidationError(f"{field} must be <= {maximum}", "RANGE")
    return value


def optional_int(value, field, minimum=None, maximum=None):
    if value is None:
        return None
    return require_int(value, field, minimum, maximum)


def require_money(value, field, minimum=0):
    return require_int(value, field, minimum, MAX_MONEY_CENTS)


def require_bool(value, field):
    if isinstance(value, bool):
        return 1 if value else 0
    if value in (0, 1):
        return int(value)
    raise ValidationError(f"{field} must be true or false", "TYPE")


def require_choice(value, field, choices):
    if value not in choices:
        raise ValidationError(
            f"{field} must be one of: {', '.join(c for c in choices if c)}",
            "CHOICE")
    return value


def optional_email(value, field="email"):
    value = optional_text(value, field, 254)
    if value and not _EMAIL_RE.match(value):
        raise ValidationError(f"{field} is not a valid email address",
                              "EMAIL")
    return value


def optional_phone(value, field="phone"):
    value = optional_text(value, field, 40)
    if value and len(re.sub(r"\D", "", value)) < 5:
        raise ValidationError(f"{field} looks too short", "PHONE")
    return value


def parse_date(value, field="date", required=True):
    if value is None or value == "":
        if required:
            raise ValidationError(f"{field} is required", "REQUIRED")
        return None
    if isinstance(value, datetime):
        return value.date()
    if isinstance(value, date):
        return value
    if not isinstance(value, str):
        raise ValidationError(f"{field} must be an ISO date", "DATE")
    try:
        return date.fromisoformat(value.strip())
    except ValueError:
        raise ValidationError(
            f"{field} must be an ISO date (YYYY-MM-DD): {value!r}",
            "DATE") from None


def date_str(value, field="date", required=True):
    parsed = parse_date(value, field, required)
    return parsed.isoformat() if parsed else ""


def parse_timestamp(value, field="timestamp", tz=None):
    if isinstance(value, datetime):
        parsed = value
    elif isinstance(value, str) and value.strip():
        try:
            parsed = datetime.fromisoformat(
                value.strip().replace("Z", "+00:00"))
        except ValueError:
            raise ValidationError(
                f"{field} must be ISO 8601: {value!r}", "DATE") from None
    else:
        raise ValidationError(f"{field} is required", "REQUIRED")
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=tz or timezone.utc)
    return parsed.astimezone(timezone.utc)


def parse_time_of_day(value, field="time"):
    """Validate HH:MM, return minutes since midnight."""
    if not isinstance(value, str) or not _TIME_RE.match(value.strip()):
        raise ValidationError(f"{field} must be HH:MM (24h)", "TIME")
    hours, minutes = value.strip().split(":")
    return int(hours) * 60 + int(minutes)


def format_time_of_day(minutes):
    minutes = int(minutes) % (24 * 60)
    return f"{minutes // 60:02d}:{minutes % 60:02d}"


def validate_currency(value, field="currency"):
    value = require_text(value, field, 3).upper()
    if not _CURRENCY_RE.match(value) or value not in CURRENCIES:
        raise ValidationError(
            f"{field} must be one of: {', '.join(CURRENCIES)}",
            "CURRENCY")
    return value


def validate_timezone(value, field="timezone"):
    if value is None:
        return ""
    value = optional_text(value, field, 100)
    if not value:
        return ""
    from zoneinfo import ZoneInfo, ZoneInfoNotFoundError
    try:
        ZoneInfo(value)
    except (ZoneInfoNotFoundError, ValueError):
        raise ValidationError(
            f"{field} must be an IANA timezone name like "
            f"Europe/London: {value!r}", "TIMEZONE") from None
    return value


def validate_work_days(value, field="work_days"):
    """Comma list of weekday numbers, Monday=0 .. Sunday=6."""
    if value is None or value == "":
        return "0,1,2,3,4"
    if isinstance(value, (list, tuple)):
        days = list(value)
    elif isinstance(value, str):
        try:
            days = [int(p) for p in value.split(",") if p.strip() != ""]
        except ValueError:
            raise ValidationError(
                f"{field} must be weekday numbers 0-6, comma separated",
                "CHOICE") from None
    else:
        raise ValidationError(f"{field} must be weekday numbers 0-6",
                              "TYPE")
    if not days or any(isinstance(x, bool) or not isinstance(x, int)
                       or x < 0 or x > 6 for x in days):
        raise ValidationError(f"{field} must be weekday numbers 0-6",
                              "CHOICE")
    return ",".join(str(x) for x in sorted(set(days)))


def div_round_half_up(numerator, denominator):
    require_int(numerator, "numerator")
    require_int(denominator, "denominator", 1)
    sign = -1 if numerator < 0 else 1
    return sign * ((2 * abs(numerator) + denominator)
                   // (2 * denominator))


def percent_of(cents, percent):
    require_int(cents, "cents")
    require_int(percent, "percent", 0, 1000)
    sign = -1 if cents < 0 else 1
    return sign * ((abs(cents) * percent + 50) // 100)


def bps_of(cents, bps):
    require_int(cents, "cents")
    require_int(bps, "bps", 0, 100000)
    sign = -1 if cents < 0 else 1
    return sign * ((abs(cents) * bps + 5000) // 10000)


def vat_split(gross_cents, vat_bps):
    """Split a VAT-inclusive amount into (net, vat), half-up."""
    if vat_bps == 0:
        return gross_cents, 0
    net = (gross_cents * 10000 + (10000 + vat_bps) // 2) // (10000 + vat_bps)
    return net, gross_cents - net


def add_vat(net_cents, vat_bps):
    vat = bps_of(net_cents, vat_bps)
    return net_cents + vat, vat


def parse_money(text, field="amount", currency=None):
    """Parse '1234', '1234.5', '1,234.56', '+5', '.5', '5.' into cents.

    Thousands separators must group by three, so the European decimal
    form '12,34' is rejected instead of silently becoming 1,234.00.
    An int is already cents and passes through (capped). For
    zero-decimal currencies (JPY) the result is whole units and a
    fractional part is rejected.
    """
    if isinstance(text, bool):
        raise ValidationError(f"{field} must be an amount", "MONEY")
    if isinstance(text, int):
        if abs(text) > MAX_MONEY_CENTS:
            raise ValidationError(f"{field} is too large", "MONEY")
        return text
    if not isinstance(text, str) or not text.strip():
        raise ValidationError(f"{field} must be an amount", "MONEY")
    cleaned = text.strip()
    match = re.fullmatch(
        r"([+-]?)(\d{1,3}(?:,\d{3})+|\d+)?(?:\.(\d{0,2}))?",
        cleaned)
    if not match or (match.group(2) is None and not match.group(3)):
        raise ValidationError(
            f"{field} must look like 1234.56: {text!r}", "MONEY")
    sign, whole, frac = match.groups()
    whole = (whole or "0").replace(",", "")
    # Cap the digit count before int(): an absurdly long digit string
    # (e.g. a 5000-digit CSV cell) must be a clean ValidationError,
    # not Python's int-conversion-limit ValueError. 15 digits is far
    # beyond MAX_MONEY_CENTS (10**12) in either unit.
    if len(whole) > 15:
        raise ValidationError(f"{field} is too large", "MONEY")
    if currency in ZERO_DECIMAL_CURRENCIES:
        if frac:
            raise ValidationError(
                f"{field}: {currency} has no minor unit; "
                f"use whole amounts", "MONEY")
        cents = int(whole)
    else:
        cents = int(whole) * 100 + int((frac or "0").ljust(2, "0"))
    if cents > MAX_MONEY_CENTS:
        raise ValidationError(f"{field} is too large", "MONEY")
    return -cents if sign == "-" else cents


def format_decimal(cents, currency=None):
    require_int(cents, "cents")
    sign = "-" if cents < 0 else ""
    if currency in ZERO_DECIMAL_CURRENCIES:
        return f"{sign}{abs(cents)}"
    whole, frac = divmod(abs(cents), 100)
    return f"{sign}{whole}.{frac:02d}"


def format_money(cents, currency="USD"):
    require_int(cents, "cents")
    sign = "-" if cents < 0 else ""
    if currency in ZERO_DECIMAL_CURRENCIES:
        return f"{sign}{currency} {abs(cents):,}"
    whole, frac = divmod(abs(cents), 100)
    return f"{sign}{currency} {whole:,}.{frac:02d}"


def forfeit_percent(days_notice):
    """Deposit-forfeiture percent when cancelling N days before."""
    require_int(days_notice, "days_notice")
    for threshold, percent in FORFEIT_TIERS:
        if days_notice >= threshold:
            return percent
    return 100


def stage_due_date(shoot_date, turnaround_days, stage):
    """Due date for a pipeline stage, cumulative fraction of SLA."""
    shoot = parse_date(shoot_date, "shoot_date")
    require_int(turnaround_days, "turnaround_days", 0, 3650)
    fraction = STAGE_SLA_FRACTIONS.get(stage, 100)
    days = (turnaround_days * fraction + 99) // 100 if fraction else 0
    return shoot + timedelta(days=max(days, 0))


def travel_fee_cents(distance_km, per_km_cents, free_km):
    """Round-trip distance fee: kilometres beyond the free allowance."""
    require_int(distance_km, "travel_km", 0, 100000)
    require_money(per_km_cents, "travel_fee_per_km_cents")
    require_int(free_km, "free_travel_km", 0, 100000)
    return max(0, distance_km - free_km) * per_km_cents


def validate_settings(values):
    cleaned = {}
    for key, value in values.items():
        if key in SETTING_TEXT_KEYS:
            if key == "timezone":
                cleaned[key] = validate_timezone(value)
                continue
            text = require_text(str(value), key, 120)
            cleaned[key] = (validate_currency(text)
                            if key == "currency" else text)
        elif key in SETTING_INT_RANGES:
            low, high = SETTING_INT_RANGES[key]
            try:
                number = int(str(value).strip())
            except (TypeError, ValueError):
                raise ValidationError(f"{key} must be an integer",
                                      "TYPE") from None
            require_int(number, key, low, high)
            cleaned[key] = str(number)
        else:
            raise ValidationError(f"unknown setting: {key}", "SETTING")
    return cleaned
