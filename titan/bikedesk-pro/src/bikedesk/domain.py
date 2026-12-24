"""Domain constants and validators for BikeDesk Pro.

Money is always integer cents.  No float ever touches money, stock,
scores or dates: validators reject booleans posing as integers,
floats (including NaN/Infinity) and numeric strings where an integer
is required, so a malformed caller or a tampered backup fails closed
instead of being silently coerced.
"""
from __future__ import annotations

import math
import re
from datetime import date, datetime, timedelta, timezone
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from .errors import ValidationError

BIKE_TYPES = ("road", "mountain", "hybrid", "e_bike", "cargo", "kids",
              "bmx", "gravel", "touring", "folding", "track", "other")
JOB_KINDS = ("tune_up", "brake_service", "drivetrain", "wheel_true",
             "wheel_build", "suspension_service", "e_bike_diagnostics",
             "custom_build", "safety_check", "flat_repair",
             "bearing_service", "frame_alignment", "general_repair")
JOB_STATUSES = ("intake", "diagnosed", "estimate_approved", "in_repair",
                "quality_check", "ready", "delivered", "on_hold",
                "cancelled", "unclaimed", "disposed")
# Guarded pipeline.  estimate_approved is reached only through
# approve_estimate; ready only through the QC gate; delivered,
# unclaimed and disposed have their own guarded operations, but are
# listed here so the transition table is the single source of truth.
TRANSITIONS = {
    "intake": ("diagnosed", "on_hold", "cancelled"),
    "diagnosed": ("estimate_approved", "on_hold", "cancelled"),
    "estimate_approved": ("in_repair", "on_hold", "cancelled"),
    "in_repair": ("quality_check", "on_hold"),
    "quality_check": ("ready", "in_repair", "on_hold"),
    "ready": ("delivered", "unclaimed"),
    "unclaimed": ("delivered", "disposed"),
    "on_hold": (),          # resume() returns to hold_from
    "delivered": (),
    "cancelled": (),
    "disposed": (),
}
OPEN_JOB_STATUSES = ("intake", "diagnosed", "estimate_approved",
                     "in_repair", "quality_check", "ready",
                     "on_hold", "unclaimed")
STAFF_ROLES = ("mechanic", "senior_mechanic", "apprentice", "sales",
               "manager")
ASSIGNMENT_STAGES = ("diagnosis", "brakes", "drivetrain", "wheels",
                     "suspension", "e_bike", "assembly", "finishing",
                     "quality_check", "general")
PART_CATEGORIES = ("brake", "drivetrain", "wheel", "tyre", "tube",
                   "suspension", "e_bike", "cockpit", "frame",
                   "accessory", "consumable", "other")
PRICING_MODES = ("flat", "hourly")
PAYMENT_METHODS = ("cash", "card", "bank", "gift_card", "account")
EXTERNAL_METHODS = ("cash", "card", "bank")
CLAIM_KINDS = ("damage", "loss", "theft")
CLAIM_STATUSES = ("open", "investigating", "approved", "rejected",
                  "paid")
CONDITION_GRADES = ("excellent", "good", "fair", "poor", "damaged",
                    "unknown")
BIKE_STATUSES = ("active", "for_sale", "sold", "disposed", "lost")
SALE_STATUSES = ("completed", "partially_returned", "returned",
                 "cancelled")
REMINDER_KINDS = ("service", "suspension", "brake_pads", "chain",
                  "tyre", "e_bike_battery", "safety_check", "other")
WARNING_CHANNELS = ("phone", "email", "sms", "letter", "in_person")
EXPENSE_CATEGORIES = ("parts", "rent", "utilities", "tools", "wages",
                      "insurance", "marketing", "other")
STOCK_REASONS = ("receive", "consume", "return_job", "sale",
                 "return_sale", "adjust", "waste", "opening")

DEFAULT_SETTINGS = {
    "shop_name": "BikeDesk Pro Workshop",
    "currency": "USD",
    "vat_bps": "0",
    "deposit_percent": "30",
    "free_storage_days": "14",
    "storage_fee_cents_per_day": "500",
    "disposal_notice_days": "60",
    "disposal_min_warnings": "3",
    "disposal_grace_days": "14",
    "claim_cap_multiplier_bps": "10000",
    "gift_card_expiry_days": "365",
    "qc_min_checks": "1",
    "qc_min_safety_score": "80",
    "next_service_days": "180",
    "reminder_warning_days": "30",
    "timezone": "UTC",
}
# key -> (minimum, maximum) for integer settings
INT_SETTINGS = {
    "vat_bps": (0, 10000),
    "deposit_percent": (0, 100),
    "free_storage_days": (0, 3650),
    "storage_fee_cents_per_day": (0, 10_000_000),
    "disposal_notice_days": (0, 3650),
    "disposal_min_warnings": (0, 100),
    "disposal_grace_days": (0, 3650),
    "claim_cap_multiplier_bps": (0, 100000),
    "gift_card_expiry_days": (0, 36500),
    "qc_min_checks": (1, 20),
    "qc_min_safety_score": (0, 100),
    "next_service_days": (0, 3650),
    "reminder_warning_days": (0, 3650),
}

MAX_CENTS = 10**15
MAX_QTY = 10**9


def require_int(value, field, minimum=None, maximum=None):
    if isinstance(value, bool) or not isinstance(value, int):
        raise ValidationError(f"{field} must be an integer")
    # A hard magnitude bound: absurd integers (e.g. 10**30 from a
    # CLI argument or a tampered backup) must be a clean validation
    # error, never an OverflowError from SQLite.
    if maximum is None:
        maximum = MAX_CENTS
    if minimum is None:
        minimum = -MAX_CENTS
    if minimum is not None and value < minimum:
        raise ValidationError(f"{field} must be at least {minimum}")
    if maximum is not None and value > maximum:
        raise ValidationError(f"{field} must be at most {maximum}")
    return value


def require_cents(value, field="amount_cents", minimum=0):
    return require_int(value, field, minimum, MAX_CENTS)


def require_text(value, field, required=True, max_len=500):
    if not isinstance(value, str):
        raise ValidationError(f"{field} must be text")
    value = value.strip()
    if required and not value:
        raise ValidationError(f"{field} is required")
    if len(value) > max_len:
        raise ValidationError(f"{field} is too long")
    if "\x00" in value:
        raise ValidationError(f"{field} contains a NUL byte")
    return value


def optional_text(value, field, max_len=2000):
    if value is None:
        return ""
    return require_text(value, field, required=False, max_len=max_len)


def require_enum(value, field, allowed):
    if not isinstance(value, str) or value not in allowed:
        raise ValidationError(
            f"{field} must be one of: {', '.join(allowed)}")
    return value


def require_bool(value, field):
    if isinstance(value, bool):
        return value
    if isinstance(value, int) and value in (0, 1):
        return bool(value)
    raise ValidationError(f"{field} must be a boolean")


_EMAIL_RE = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")


def validate_email(value, field="email"):
    value = optional_text(value, field, 254)
    if value and not _EMAIL_RE.match(value):
        raise ValidationError(f"{field} is not a valid email address")
    return value.lower() if value else ""


def validate_phone(value, field="phone"):
    value = optional_text(value, field, 40)
    if value:
        digits = re.sub(r"\D", "", value)
        if not (5 <= len(digits) <= 15):
            raise ValidationError(f"{field} is not a valid phone number")
        if re.search(r"[A-Za-z]", value):
            raise ValidationError(f"{field} is not a valid phone number")
    return value


def normalize_phone(value):
    """Digits only; a leading international 00 becomes the country code."""
    digits = re.sub(r"\D", "", value or "")
    if digits.startswith("00"):
        digits = digits[2:]
    return digits


def phones_match(left, right):
    a, b = normalize_phone(left), normalize_phone(right)
    if not a or not b:
        return False
    if a == b:
        return True
    # NANP local form vs +1 form.
    if len(a) == 10 and b == "1" + a:
        return True
    if len(b) == 10 and a == "1" + b:
        return True
    return False


def validate_currency(value, field="currency"):
    if not isinstance(value, str) or not re.fullmatch(r"[A-Z]{3}", value):
        raise ValidationError(f"{field} must be a 3-letter currency code")
    return value


_CODE_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._/-]{0,63}$")


def validate_code(value, field="code"):
    value = require_text(value, field, max_len=64)
    if not _CODE_RE.match(value):
        raise ValidationError(f"{field} contains invalid characters")
    return value


def normalize_identifier(value):
    """Canonical form for serials/codes/SKUs.

    Case, surrounding whitespace, separators and zero padding of
    *every* numeric run are all folded, so ``GC-0007``, ``gc 7``
    and `` GC7 `` are the same identifier, and so are
    ``WTU123456A`` and ``WTU0123456A`` (padding before a trailing
    letter) and ``A1B2`` / ``A01B2``.  A retired identifier can
    therefore never be reissued in a padded or respelled variant.
    """
    text = re.sub(r"[^A-Za-z0-9]", "", str(value or "")).upper()
    return re.sub(r"[0-9]+", lambda m: str(int(m.group(0))), text)


def validate_photo_refs(value, field="photo_refs"):
    """Comma-separated bare filenames only: no paths, no URLs."""
    value = optional_text(value, field, 1000)
    if not value:
        return ""
    names = []
    for part in value.split(","):
        name = part.strip()
        if not name:
            continue
        if ("/" in name or "\\" in name or "://" in name
                or name.startswith(".") or ":" in name):
            raise ValidationError(
                f"{field} must be bare filenames, not paths or URLs")
        names.append(name)
    return ",".join(names)


def parse_date(value, field="date"):
    if isinstance(value, date) and not isinstance(value, datetime):
        return value
    if not isinstance(value, str) or not re.fullmatch(
            r"\d{4}-\d{2}-\d{2}", value.strip()):
        raise ValidationError(f"{field} must be a YYYY-MM-DD date")
    try:
        return date.fromisoformat(value.strip())
    except ValueError:
        raise ValidationError(f"{field} is not a real calendar date")


def optional_date(value, field):
    if value is None or value == "":
        return ""
    return parse_date(value, field).isoformat()


def shop_timezone(name):
    try:
        return ZoneInfo(name or "UTC")
    except (ZoneInfoNotFoundError, ValueError, TypeError):
        raise ValidationError(f"unknown timezone: {name!r}")


def validate_timezone(name):
    name = require_text(name, "timezone", max_len=64)
    shop_timezone(name)
    return name


def round_half_up(numerator, denominator):
    """Integer division rounding half up (numerator >= 0)."""
    if denominator <= 0:
        raise ValidationError("denominator must be positive")
    return (2 * numerator + denominator) // (2 * denominator)


def bps_of(amount_cents, bps):
    return round_half_up(amount_cents * bps, 10000)


def percent_ceil(amount_cents, percent):
    """Ceiling percent: a deposit due never rounds down."""
    return -(-amount_cents * percent // 100)


def vat_split(gross_cents, vat_bps):
    """Split a VAT-inclusive gross into (net, vat), integer cents."""
    if vat_bps == 0:
        return gross_cents, 0
    net = round_half_up(gross_cents * 10000, 10000 + vat_bps)
    return net, gross_cents - net


def format_money(cents, currency="USD"):
    sign = "-" if cents < 0 else ""
    cents = abs(cents)
    return f"{sign}{currency} {cents // 100}.{cents % 100:02d}"


def check_no_unknown(fields, allowed, what="fields"):
    unknown = sorted(set(fields) - set(allowed))
    if unknown:
        raise ValidationError(
            f"unknown {what}: {', '.join(unknown)}")


def reject_non_finite(value, field):
    if isinstance(value, float) and not math.isfinite(value):
        raise ValidationError(f"{field} must be finite")


def add_days(iso_day, days):
    return (parse_date(iso_day) + timedelta(days=days)).isoformat()


def validate_setting(key, value):
    """Validate one setting; returns the canonical string value."""
    if key not in DEFAULT_SETTINGS:
        raise ValidationError(f"unknown setting: {key}")
    if key in INT_SETTINGS:
        if isinstance(value, bool):
            raise ValidationError(f"{key} must be an integer")
        if isinstance(value, int):
            number = value
        elif isinstance(value, str) and re.fullmatch(r"-?\d+", value.strip()):
            number = int(value.strip())
        else:
            raise ValidationError(f"{key} must be an integer")
        low, high = INT_SETTINGS[key]
        if not low <= number <= high:
            raise ValidationError(f"{key} must be between {low} and {high}")
        return str(number)
    if key == "currency":
        return validate_currency(str(value), "currency")
    if key == "timezone":
        return validate_timezone(str(value))
    return require_text(str(value), key, max_len=200)


def utc_now(clock=None):
    moment = clock() if clock else datetime.now(timezone.utc)
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=timezone.utc)
    return moment
