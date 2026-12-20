"""Pure domain rules for WeddingDesk Pro: constants and validation.

No I/O here. Money is always integer cents (never floats); percentages
that need fractional precision are basis points (bps, 10000 = 100%).
Dates are ISO ``YYYY-MM-DD``; timestamps are timezone-aware ISO 8601.
A naive timestamp passed to :func:`parse_timestamp` is interpreted in
the timezone the caller supplies (the service layer passes the studio
timezone, so run-sheet wall times stay wall times); with no timezone
supplied it is interpreted as UTC. Stored timestamps carry +00:00.
"""
from __future__ import annotations

import re
from datetime import date, datetime, timedelta, timezone

from .errors import ValidationError

WEDDING_STATUSES = ("lead", "consultation", "booked", "planning",
                    "final-week", "completed", "cancelled")
# Allowed forward transitions; cancelled reachable from any live state,
# completed only from final-week/planning/booked.
STATUS_TRANSITIONS = {
    "lead": ("consultation", "booked", "cancelled"),
    "consultation": ("booked", "lead", "cancelled"),
    "booked": ("planning", "final-week", "completed", "cancelled"),
    "planning": ("final-week", "completed", "cancelled"),
    "final-week": ("completed", "cancelled"),
    "completed": (),
    "cancelled": ("lead",),
}
ACTIVE_WEDDING_STATUSES = ("booked", "planning", "final-week")
PACKAGE_TIERS = ("day-of", "partial", "full", "luxury", "custom")
LEAD_SOURCES = ("referral", "instagram", "website", "venue", "fair",
                "google", "repeat", "other")
VENDOR_CATEGORIES = ("venue", "catering", "photo", "video", "music",
                     "florist", "cake", "makeup", "officiant", "transport",
                     "rentals", "stationery", "attire", "other")
CONTRACT_STATUSES = ("inquiry", "quoted", "contracted", "paid-in-full",
                     "cancelled")
BUDGET_CATEGORIES = ("venue", "catering", "photo", "video", "music",
                     "flowers", "cake", "attire", "beauty", "stationery",
                     "transport", "rentals", "officiant", "rings",
                     "honeymoon", "planner", "misc")
RSVP_STATUSES = ("invited", "confirmed", "declined", "maybe", "no-reply")
MEAL_CHOICES = ("beef", "chicken", "fish", "vegetarian", "vegan",
                "kids", "none", "")
GUEST_SIDES = ("partner1", "partner2", "both", "family", "other")
TASK_STATUSES = ("open", "in-progress", "done", "skipped")
PAYMENT_KINDS = ("client", "vendor")
PAYMENT_LABELS = ("deposit", "installment", "final", "balance", "refund",
                  "other")
PAYMENT_METHODS = ("cash", "card", "bank-transfer", "check", "other")
INVOICE_STATUSES = ("open", "paid", "void")
STAFF_ROLES = ("lead-planner", "planner", "coordinator", "assistant",
               "designer", "other")
INVENTORY_CATEGORIES = ("decor", "linen", "lighting", "signage",
                        "ceremony", "reception", "other")
TIMELINE_KINDS = ("vendor-arrival", "ceremony", "reception", "photos",
                  "meal", "speech", "dance", "cake", "transport",
                  "setup", "teardown", "other")
CURRENCIES = ("USD", "EUR", "GBP", "ILS", "AUD", "CAD", "CHF", "JPY",
              "NZD", "ZAR", "INR", "AED")
# Currencies with no minor unit: amounts are stored as whole units
# (yen), never as "cents", and render without a decimal part.
ZERO_DECIMAL_CURRENCIES = ("JPY",)
# Contract statuses that actually reserve the vendor's date.
BLOCKING_CONTRACT_STATUSES = ("contracted", "paid-in-full")
RESERVATION_STATUSES = ("reserved", "partially-returned", "returned",
                        "cancelled")
MAX_MONEY_CENTS = 10 ** 12

DEFAULT_SETTINGS = {
    "business_name": "WeddingDesk Studio",
    "currency": "USD",
    # IANA timezone name for "today" (overdue/refund boundaries);
    # empty means the computer's local timezone.
    "timezone": "",
    "vat_bps": "0",
    "contingency_percent": "10",
    "invoice_due_days": "14",
    "deposit_percent": "30",
    "insurance_warn_days": "30",
    "demo_seeded": "0",
}
SETTING_INT_RANGES = {
    "vat_bps": (0, 10000),
    "contingency_percent": (0, 100),
    "invoice_due_days": (0, 365),
    "deposit_percent": (0, 100),
    "insurance_warn_days": (0, 365),
}
SETTING_TEXT_KEYS = ("business_name", "currency", "timezone")
# Keys stored in the settings table that users may not set directly.
INTERNAL_SETTING_KEYS = ("demo_seeded",)

# Cancellation refund tiers: (min days before event, refund percent of
# client money paid). Evaluated top-down; below the last tier, 0%.
REFUND_TIERS = ((180, 100), (90, 75), (60, 50), (30, 25), (14, 10))

# Planning checklist template: (months_before, title, owner_role).
CHECKLIST_TEMPLATE = (
    (12, "Book venue and set date", "lead-planner"),
    (12, "Set overall budget and guest-count estimate", "lead-planner"),
    (11, "Book photographer and videographer", "planner"),
    (10, "Book caterer and plan tasting", "planner"),
    (10, "Book band or DJ", "planner"),
    (9, "Order wedding attire", "coordinator"),
    (9, "Book florist", "planner"),
    (8, "Book officiant", "coordinator"),
    (8, "Reserve hotel room block", "coordinator"),
    (7, "Order cake", "planner"),
    (6, "Send save-the-dates", "coordinator"),
    (6, "Book hair and makeup trials", "coordinator"),
    (5, "Book transport", "coordinator"),
    (4, "Order rings", "coordinator"),
    (3, "Send invitations", "coordinator"),
    (3, "Finalize ceremony script and music list", "lead-planner"),
    (2, "Collect RSVPs and meal choices", "coordinator"),
    (2, "Confirm vendor contracts and balances", "planner"),
    (1, "Final headcount to caterer and venue", "lead-planner"),
    (1, "Build seating chart", "planner"),
    (1, "Draft day-of run sheet", "lead-planner"),
    (0, "Final vendor confirmations and arrival times", "lead-planner"),
    (0, "Rehearsal and emergency kit check", "coordinator"),
)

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
    """Return a date or None; accepts date objects and ISO strings."""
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
    """Empty (system local) or a valid IANA timezone name."""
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


def div_round_half_up(numerator, denominator):
    """Integer division rounded half-up (denominator must be > 0)."""
    require_int(numerator, "numerator")
    require_int(denominator, "denominator", 1)
    sign = -1 if numerator < 0 else 1
    return sign * ((2 * abs(numerator) + denominator)
                   // (2 * denominator))


def percent_of(cents, percent):
    """Half-up percent of integer cents, integer math only."""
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
    """Return (gross, vat) for a net amount."""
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
    if not match or (match.group(2) is None
                     and not match.group(3)):
        raise ValidationError(
            f"{field} must look like 1234.56: {text!r}", "MONEY")
    sign, whole, frac = match.groups()
    whole = (whole or "0").replace(",", "")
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
    """Exact decimal string for CSV: integer math, never floats."""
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


def refund_percent(days_before):
    """Cancellation refund percent for cancelling N days before."""
    require_int(days_before, "days_before")
    for threshold, percent in REFUND_TIERS:
        if days_before >= threshold:
            return percent
    return 0


def months_before(d, months):
    """Date `months` calendar months before d (clamped day)."""
    total = (d.year * 12 + (d.month - 1)) - months
    year, month = divmod(total, 12)
    month += 1
    # Clamp to last day of month.
    if month == 12:
        last = date(year, 12, 31).day
    else:
        last = (date(year, month + 1, 1) - timedelta(days=1)).day
    return date(year, month, min(d.day, last))


def validate_settings(values):
    """Validate a settings dict; returns cleaned {key: str}."""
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
