"""Pure domain rules for LaundryDesk Pro: constants and validation.

No I/O here. Money is always integer cents (never floats); weights are
integer grams; percentages that need fractional precision are basis
points (bps, 10000 = 100%). Dates are ISO ``YYYY-MM-DD``; timestamps
are timezone-aware ISO 8601 stored in UTC. A naive timestamp passed to
:func:`parse_timestamp` is interpreted in the timezone the caller
supplies (the service layer passes the shop timezone, so promised
ready wall times stay wall times); with no timezone supplied it is
interpreted as UTC.
"""
from __future__ import annotations

import re
from datetime import date, datetime, timedelta, timezone

from .errors import ValidationError

# --- Order pipeline -------------------------------------------------------
ORDER_STATUSES = ("intake", "sorting", "cleaning", "pressing",
                  "quality-check", "ready", "picked-up", "delivered",
                  "cancelled", "disposed")
# Strict forward pipeline. No stage may be skipped. The only backward
# edge is the free-rewash loop quality-check -> cleaning, which is
# taken through record_qc(fail), never through a bare advance.
# Cancellation is only possible before cleaning starts (garments not
# yet processed). picked-up/delivered/disposed/cancelled are terminal.
ORDER_TRANSITIONS = {
    "intake": ("sorting", "cancelled"),
    "sorting": ("cleaning", "cancelled"),
    "cleaning": ("pressing",),
    "pressing": ("quality-check",),
    "quality-check": ("ready", "cleaning"),
    "ready": ("picked-up", "delivered", "disposed"),
    "picked-up": (),
    "delivered": (),
    "cancelled": (),
    "disposed": (),
}
ACTIVE_ORDER_STATUSES = ("intake", "sorting", "cleaning", "pressing",
                         "quality-check", "ready")
TERMINAL_ORDER_STATUSES = ("picked-up", "delivered", "cancelled",
                           "disposed")
# Stages in which garments may be batched into a machine load.
LOADABLE_ORDER_STATUSES = ("sorting", "cleaning", "pressing")

RUSH_LEVELS = ("standard", "express", "same-day")
# Surcharge in bps of the garment subtotal, per rush level.
RUSH_SURCHARGE_BPS = {"standard": 0, "express": 5000, "same-day": 10000}
# Default promised turnaround in hours, per rush level.
RUSH_TURNAROUND_HOURS = {"standard": 48, "express": 24, "same-day": 8}

SERVICE_TYPES = ("wash-fold", "wash", "dry-clean", "pressing",
                 "alterations", "leather-special", "shoe-care",
                 "household")
# Which machine kinds may process which service. Services absent here
# (alterations, leather-special, shoe-care, household) are bench work
# and can never be put in a machine load.
SERVICE_MACHINE_KINDS = {
    "wash-fold": ("washer", "dryer"),
    "wash": ("washer", "dryer"),
    "dry-clean": ("dry-clean",),
    "pressing": ("press",),
}
PRICE_UNITS = ("item", "kg")

GARMENT_TYPES = ("shirt", "blouse", "trousers", "jeans", "dress",
                 "suit-jacket", "suit-trousers", "coat", "sweater",
                 "skirt", "tie", "uniform", "bedding", "curtain",
                 "rug", "leather-jacket", "shoes", "bag", "other")
# Default garment weight estimate (grams) when intake did not weigh
# the piece; used only for machine-load capacity planning.
GARMENT_WEIGHT_GRAMS = {
    "shirt": 200, "blouse": 150, "trousers": 400, "jeans": 600,
    "dress": 400, "suit-jacket": 700, "suit-trousers": 400,
    "coat": 1200, "sweater": 500, "skirt": 300, "tie": 50,
    "uniform": 500, "bedding": 1500, "curtain": 1000, "rug": 3000,
    "leather-jacket": 1500, "shoes": 800, "bag": 600, "other": 400,
}
COLOR_GROUPS = ("whites", "lights", "darks", "colors", "mixed")
FABRICS = ("cotton", "wool", "silk", "linen", "polyester", "denim",
           "leather", "suede", "cashmere", "synthetic", "mixed",
           "other")
# Fabrics that must never share a load with anything else.
DELICATE_FABRICS = ("silk", "cashmere", "leather", "suede")
GARMENT_STATUSES = ("received", "in-process", "ready", "picked-up",
                    "delivered", "lost", "damaged", "disposed",
                    "returned")

STARCH_LEVELS = ("none", "light", "medium", "heavy")
FRAGRANCE_PREFS = ("scented", "unscented", "hypoallergenic")
ZONES = ("north", "south", "east", "west", "central", "outskirts", "")

MACHINE_KINDS = ("washer", "dryer", "dry-clean", "press")
MACHINE_STATUSES = ("active", "out-of-service", "maintenance")
LOAD_STATUSES = ("planned", "running", "completed", "cancelled")

INVENTORY_CATEGORIES = ("detergent", "solvent", "chemical",
                        "packaging", "hanger", "other")
INVENTORY_UNITS = ("ml", "g", "piece", "roll", "box")

STAFF_ROLES = ("counter", "washer", "presser", "driver", "manager",
               "alterations", "other")
PIECE_WORK_KINDS = ("pressing", "finishing", "folding", "alterations")

PAYMENT_KINDS = ("order", "deposit", "package", "account-settlement")
PAYMENT_METHODS = ("cash", "card", "bank-transfer", "account", "other")
# Refunds return money by the route it arrived: cash/card/bank/other
# for collected money, "account" to reverse an on-account charge.
REFUND_METHODS = ("cash", "card", "bank-transfer", "other", "account")
# Cash-out records that are not order refunds (see payouts collection).
PAYOUT_KINDS = ("package-refund", "claim")
PAYOUT_METHODS = ("cash", "card", "bank-transfer", "other")
INVOICE_STATUSES = ("open", "paid", "void")
PACKAGE_STATUSES = ("active", "exhausted", "expired", "cancelled")
CLAIM_KINDS = ("damage", "loss", "delay", "stain-not-removed", "other")
CLAIM_STATUSES = ("open", "investigating", "approved", "rejected",
                  "paid")
DELIVERY_KINDS = ("pickup", "delivery")
DELIVERY_STATUSES = ("scheduled", "en-route", "completed", "failed",
                     "cancelled")
ROUTE_STATUSES = ("planned", "en-route", "completed", "cancelled")
QC_RESULTS = ("pass", "fail")

CURRENCIES = ("USD", "EUR", "GBP", "ILS", "AUD", "CAD", "CHF", "JPY",
              "NZD", "ZAR", "INR", "AED")
ZERO_DECIMAL_CURRENCIES = ("JPY",)
MAX_MONEY_CENTS = 10 ** 12
MAX_WEIGHT_GRAMS = 10 ** 7

DEFAULT_SETTINGS = {
    "business_name": "LaundryDesk Laundry",
    "currency": "USD",
    # IANA timezone name for "today"; empty = computer local timezone.
    "timezone": "",
    "vat_bps": "0",
    "invoice_due_days": "0",
    # Unclaimed-items policy: free storage days after ready, then a
    # per-day storage fee; disposal allowed after this many days and
    # at least this many recorded warnings.
    "storage_free_days": "7",
    "storage_fee_cents_per_day": "100",
    "disposal_after_days": "90",
    "disposal_min_warnings": "2",
    # Damage/loss liability cap: multiple of the cleaning charge.
    "claim_cap_multiple": "10",
    # Delivery fee, waived at/above the free threshold subtotal.
    "delivery_fee_cents": "700",
    "delivery_free_threshold_cents": "5000",
    # Loyalty: points earned per whole currency unit of order total;
    # each point redeems for this many cents.
    "loyalty_points_per_unit": "1",
    "loyalty_point_value_cents": "1",
    "max_route_stops": "20",
    "demo_seeded": "0",
}
SETTING_INT_RANGES = {
    "vat_bps": (0, 10000),
    "invoice_due_days": (0, 365),
    "storage_free_days": (0, 365),
    "storage_fee_cents_per_day": (0, 100000),
    "disposal_after_days": (1, 3650),
    "disposal_min_warnings": (0, 20),
    "claim_cap_multiple": (1, 100),
    "delivery_fee_cents": (0, 1000000),
    "delivery_free_threshold_cents": (0, 100000000),
    "loyalty_points_per_unit": (0, 100),
    "loyalty_point_value_cents": (0, 10000),
    "max_route_stops": (1, 200),
}
SETTING_TEXT_KEYS = ("business_name", "currency", "timezone")
INTERNAL_SETTING_KEYS = ("demo_seeded",)

_EMAIL_RE = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")
_TIME_RE = re.compile(r"^([01]\d|2[0-3]):[0-5]\d$")
_CURRENCY_RE = re.compile(r"^[A-Z]{3}$")
_TAG_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9\-]{0,39}$")
_CODE_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9\-_]{0,39}$")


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
    if not isinstance(value, bool):
        raise ValidationError(f"{field} must be true or false", "TYPE")
    return value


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


def normalize_phone(value):
    """Digits-only phone key for uniqueness: 555-0100 == 5550100,
    and a leading country-code 1 on an 11-digit number is dropped."""
    digits = re.sub(r"\D", "", value or "")
    if len(digits) == 11 and digits.startswith("1"):
        digits = digits[1:]
    return digits


def validate_tag_code(value, field="tag_code"):
    value = require_text(value, field, 40)
    if not _TAG_RE.match(value):
        raise ValidationError(
            f"{field} must be letters/digits/dashes: {value!r}", "TAG")
    return value


def validate_code(value, field="code"):
    value = require_text(value, field, 40)
    if not _CODE_RE.match(value):
        raise ValidationError(
            f"{field} must be letters/digits/dashes/underscores: "
            f"{value!r}", "CODE")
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


def timestamp_str(value, field="timestamp", tz=None):
    return parse_timestamp(value, field, tz).isoformat()


def parse_time_of_day(value, field="time"):
    """Validate HH:MM, return minutes since midnight."""
    if not isinstance(value, str) or not _TIME_RE.match(value.strip()):
        raise ValidationError(f"{field} must be HH:MM (24h)", "TIME")
    hours, minutes = value.strip().split(":")
    return int(hours) * 60 + int(minutes)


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


def weight_charge_cents(weight_grams, price_per_kg_cents,
                        min_charge_cents=0):
    """Wash & fold by weight: ceil to the cent, with a minimum charge."""
    require_int(weight_grams, "weight_grams", 1, MAX_WEIGHT_GRAMS)
    require_money(price_per_kg_cents, "price_per_kg_cents")
    require_money(min_charge_cents, "min_charge_cents")
    charge = -(-weight_grams * price_per_kg_cents // 1000)
    return max(charge, min_charge_cents)


def loads_compatible(garments):
    """Check colour/fabric separation rules for one machine load.

    ``garments`` is a list of dicts with color_group and fabric.
    Returns (True, "") or (False, reason). Rules: whites never mix
    with darks/colors; delicate fabrics (silk/cashmere/leather/suede)
    run only with the same fabric; a "mixed" colour group bag is
    already mixed by the customer and may not join a sorted load.
    """
    groups = {g.get("color_group", "mixed") for g in garments}
    fabrics = {g.get("fabric", "other") for g in garments}
    if "mixed" in groups and len(garments) > 1:
        return False, "a mixed-colour bag cannot join a sorted load"
    if "whites" in groups and groups & {"darks", "colors"}:
        return False, "whites cannot be loaded with darks or colours"
    delicate = fabrics & set(DELICATE_FABRICS)
    if delicate and len(fabrics) > 1:
        return False, ("delicate fabrics (%s) must run separately"
                       % ", ".join(sorted(delicate)))
    return True, ""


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
        r"([+-]?)(\d{1,3}(?:,\d{3})+|\d+)?(?:\.(\d{0,2}))?", cleaned)
    if not match or (match.group(2) is None and not match.group(3)):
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


def validate_settings(values):
    """Validate a settings dict; returns cleaned {key: str}."""
    if not isinstance(values, dict):
        raise ValidationError("settings must be an object", "TYPE")
    cleaned = {}
    for key, value in values.items():
        if key in INTERNAL_SETTING_KEYS:
            raise ValidationError(f"setting is internal: {key}",
                                  "SETTING")
        if key in SETTING_TEXT_KEYS:
            if key == "timezone":
                cleaned[key] = validate_timezone(value)
                continue
            text = require_text(str(value), key, 120)
            cleaned[key] = (validate_currency(text)
                            if key == "currency" else text)
        elif key in SETTING_INT_RANGES:
            low, high = SETTING_INT_RANGES[key]
            if isinstance(value, bool):
                raise ValidationError(f"{key} must be an integer",
                                      "TYPE")
            try:
                number = int(str(value).strip())
            except (TypeError, ValueError):
                raise ValidationError(f"{key} must be an integer",
                                      "TYPE") from None
            if str(value).strip() not in (str(number), f"+{number}"):
                raise ValidationError(f"{key} must be an integer",
                                      "TYPE")
            require_int(number, key, low, high)
            cleaned[key] = str(number)
        else:
            raise ValidationError(f"unknown setting: {key}", "SETTING")
    return cleaned


def add_days(d, days):
    return d + timedelta(days=days)
