"""Pure domain rules for TailorDesk Pro: constants and validation.

No I/O here. Money is always integer cents (never floats);
percentages that need fractional precision are basis points
(bps, 10000 = 100%). Body measurements are integer millimetres.
Fabric/notion quantities are integer milli-units (1000 = 1 unit,
e.g. 1500 = 1.5 metres) so consumption never needs floats.
Dates are ISO ``YYYY-MM-DD``; timestamps are timezone-aware ISO 8601.
A naive timestamp passed to :func:`parse_timestamp` is interpreted
in the timezone the caller supplies (the service layer passes the
studio timezone); with no timezone supplied it is read as UTC.
Stored timestamps carry +00:00.
"""
from __future__ import annotations

import re
from datetime import date, datetime, timezone

from .errors import ValidationError

# Alteration job pipeline. Forward-only through the workroom stages,
# with fitting<->adjustments and qc->adjustments rework loops.
JOB_STATUSES = ("intake", "measured", "cutting", "sewing", "fitting",
                "adjustments", "qc", "ready", "picked-up",
                "unclaimed", "disposed", "cancelled")
STATUS_TRANSITIONS = {
    "intake": ("measured", "cancelled"),
    "measured": ("cutting", "intake", "cancelled"),
    "cutting": ("sewing", "cancelled"),
    "sewing": ("fitting", "qc", "cancelled"),
    "fitting": ("adjustments", "qc", "cancelled"),
    "adjustments": ("fitting", "qc", "cancelled"),
    "qc": ("ready", "adjustments", "cancelled"),
    "ready": ("picked-up", "unclaimed"),
    "unclaimed": ("picked-up", "disposed"),
    "picked-up": (),
    "disposed": (),
    "cancelled": (),
}
# Statuses where work is still owed to the client.
OPEN_JOB_STATUSES = ("intake", "measured", "cutting", "sewing",
                     "fitting", "adjustments", "qc")
TERMINAL_JOB_STATUSES = ("picked-up", "disposed", "cancelled")
GARMENT_TYPES = ("suit", "jacket", "trousers", "dress", "gown",
                 "skirt", "shirt", "blouse", "coat", "jeans",
                 "uniform", "bridal", "other")
GARMENT_CONDITIONS = ("new", "good", "worn", "damaged", "stained",
                      "fragile")
ALTERATION_TYPES = ("hem", "take-in", "let-out", "taper", "shorten",
                    "lengthen", "zipper", "button", "lining",
                    "shoulder", "waist", "sleeve", "repair",
                    "resize", "custom", "other")
RUSH_TIERS = ("none", "rush", "express")
# Default rush surcharge percent per tier (snapshot onto the job).
RUSH_PERCENTS = {"none": 0, "rush": 25, "express": 50}
FITTING_STATUSES = ("scheduled", "completed", "no-show", "cancelled")
FITTING_KINDS = ("first", "second", "final", "measurement", "pickup",
                 "consultation")
PAYMENT_LABELS = ("deposit", "balance", "payment", "refund",
                  "storage-fee", "damage-settlement", "other")
PAYMENT_METHODS = ("cash", "card", "bank-transfer", "check", "other")
INVOICE_STATUSES = ("open", "paid", "void")
TAILOR_ROLES = ("master-tailor", "tailor", "seamstress", "cutter",
                "fitter", "apprentice", "other")
ASSIGNMENT_STATUSES = ("assigned", "in-progress", "done", "cancelled")
INVENTORY_CATEGORIES = ("fabric", "lining", "thread", "buttons",
                        "zippers", "notions", "interfacing", "elastic",
                        "other")
INVENTORY_UNITS = ("metre", "yard", "piece", "spool", "pack", "gram")
MOVE_KINDS = ("restock", "consumption", "waste", "adjustment",
              "return")
EXPENSE_CATEGORIES = ("rent", "utilities", "supplies", "equipment",
                      "maintenance", "marketing", "payroll",
                      "insurance", "other")
CLAIM_TYPES = ("damage", "loss", "stain", "tear", "shrinkage",
               "other")
CLAIM_STATUSES = ("open", "under-review", "approved", "settled",
                  "rejected")
CLIENT_SOURCES = ("walk-in", "referral", "website", "instagram",
                  "google", "repeat", "other")
CURRENCIES = ("USD", "EUR", "GBP", "ILS", "AUD", "CAD", "CHF", "JPY",
              "NZD", "ZAR", "INR", "AED")
ZERO_DECIMAL_CURRENCIES = ("JPY",)
MAX_MONEY_CENTS = 10 ** 12
MAX_QTY_MILLI = 10 ** 12

# Versioned measurement profile fields, integer millimetres.
MEASUREMENT_FIELDS = ("neck_mm", "shoulder_mm", "chest_mm",
                      "waist_mm", "hips_mm", "sleeve_mm",
                      "inseam_mm", "outseam_mm", "thigh_mm",
                      "bicep_mm", "wrist_mm", "back_length_mm",
                      "front_length_mm", "skirt_length_mm")
# Plausible human range per field (mm); 0 means "not taken".
MEASUREMENT_RANGES = {
    "neck_mm": (200, 700), "shoulder_mm": (250, 800),
    "chest_mm": (500, 2500), "waist_mm": (400, 2500),
    "hips_mm": (500, 2500), "sleeve_mm": (300, 1000),
    "inseam_mm": (300, 1200), "outseam_mm": (500, 1500),
    "thigh_mm": (300, 1200), "bicep_mm": (150, 800),
    "wrist_mm": (100, 400), "back_length_mm": (300, 1000),
    "front_length_mm": (300, 1000), "skirt_length_mm": (200, 1500),
}

DEFAULT_SETTINGS = {
    "business_name": "TailorDesk Studio",
    "currency": "USD",
    # IANA timezone for "today" (overdue/storage boundaries);
    # empty means the computer's local timezone.
    "timezone": "",
    "vat_bps": "0",
    "invoice_due_days": "14",
    "deposit_percent": "50",
    "rush_percent": "25",
    "express_percent": "50",
    # Unclaimed-item policy.
    "storage_grace_days": "14",
    "storage_fee_cents_per_day": "100",
    "unclaimed_days": "90",
    "demo_seeded": "0",
    # Internal high-water marks / identity tombstones. These survive
    # deletes and restores so invoice numbers, garment tags, price
    # codes, SKUs and measurement versions are never reused.
    "invoice_high_water": "0",
    "retired_tags": "[]",
    "retired_price_codes": "[]",
    "retired_skus": "[]",
    "measurement_version_high_water": "{}",
}
SETTING_INT_RANGES = {
    "vat_bps": (0, 10000),
    "invoice_due_days": (0, 365),
    "deposit_percent": (0, 100),
    "rush_percent": (0, 500),
    "express_percent": (0, 500),
    "storage_grace_days": (0, 365),
    "storage_fee_cents_per_day": (0, 100000),
    "unclaimed_days": (1, 3650),
}
SETTING_TEXT_KEYS = ("business_name", "currency", "timezone")
INTERNAL_SETTING_KEYS = (
    "demo_seeded", "invoice_high_water", "retired_tags",
    "retired_price_codes", "retired_skus",
    "measurement_version_high_water")

_EMAIL_RE = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")
_CURRENCY_RE = re.compile(r"^[A-Z]{3}$")
_TAG_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9\-_]*$")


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


def validate_tag(value, field="tag"):
    """Garment intake tag: short, printable, barcode-friendly."""
    value = require_text(value, field, 40)
    if not _TAG_RE.match(value):
        raise ValidationError(
            f"{field} may contain letters, digits, '-' and '_' and "
            f"must start with a letter or digit: {value!r}", "TAG")
    return value


def validate_measurements(values):
    """Validate a measurement dict; returns all fields (0 = not taken)."""
    unknown = set(values) - set(MEASUREMENT_FIELDS)
    if unknown:
        raise ValidationError(
            f"unknown measurement fields: {', '.join(sorted(unknown))}",
            "FIELD")
    cleaned = {}
    for field in MEASUREMENT_FIELDS:
        value = values.get(field, 0)
        if value is None:
            value = 0
        require_int(value, field, 0, 5000)
        if value:
            low, high = MEASUREMENT_RANGES[field]
            if not low <= value <= high:
                raise ValidationError(
                    f"{field}={value}mm is outside the plausible "
                    f"range {low}-{high}mm (0 = not taken)", "RANGE")
        cleaned[field] = value
    if not any(cleaned.values()):
        raise ValidationError(
            "a measurement profile needs at least one measurement",
            "REQUIRED")
    return cleaned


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
    if vat_bps == 0:
        return gross_cents, 0
    net = (gross_cents * 10000 + (10000 + vat_bps) // 2) // (10000 + vat_bps)
    return net, gross_cents - net


def add_vat(net_cents, vat_bps):
    vat = bps_of(net_cents, vat_bps)
    return net_cents + vat, vat


def parse_money(text, field="amount", currency=None):
    """Parse '1234', '1234.5', '1,234.56', '+5', '.5', '5.' into cents.

    Thousands separators must group by three, so '12,34' is rejected
    instead of silently becoming 1,234.00. An int is already cents.
    Zero-decimal currencies (JPY) reject a fractional part.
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


def parse_quantity(text, field="quantity"):
    """Parse a decimal quantity ('1.5', '2', '0.250') into milli-units."""
    if isinstance(text, bool):
        raise ValidationError(f"{field} must be a quantity", "QTY")
    if isinstance(text, int):
        if abs(text) > MAX_QTY_MILLI:
            raise ValidationError(f"{field} is too large", "QTY")
        return text
    if not isinstance(text, str) or not text.strip():
        raise ValidationError(f"{field} must be a quantity", "QTY")
    match = re.fullmatch(r"([+-]?)(\d+)?(?:\.(\d{0,3}))?",
                         text.strip())
    if not match or (match.group(2) is None and not match.group(3)):
        raise ValidationError(
            f"{field} must look like 1.5 (max 3 decimals): {text!r}",
            "QTY")
    sign, whole, frac = match.groups()
    milli = int(whole or "0") * 1000 + int((frac or "0").ljust(3, "0"))
    if milli > MAX_QTY_MILLI:
        raise ValidationError(f"{field} is too large", "QTY")
    return -milli if sign == "-" else milli


def format_quantity(milli):
    require_int(milli, "milli")
    sign = "-" if milli < 0 else ""
    whole, frac = divmod(abs(milli), 1000)
    if not frac:
        return f"{sign}{whole}"
    return f"{sign}{whole}.{frac:03d}".rstrip("0")


def storage_fee_cents(ready_on, as_of, grace_days, fee_per_day_cents):
    """Accrued storage fee: free for grace_days after ready_on."""
    ready = parse_date(ready_on, "ready_on")
    asof = parse_date(as_of, "as_of")
    require_int(grace_days, "grace_days", 0, 3650)
    require_money(fee_per_day_cents, "fee_per_day_cents")
    billable = (asof - ready).days - grace_days
    return max(0, billable) * fee_per_day_cents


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
