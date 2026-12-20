"""Pure domain rules for ShoeDesk Pro: constants and validation.

No I/O here. Money is always integer minor units (cents; never
floats); percentages that need fractional precision are basis points
(bps, 10000 = 100%). Dates are ISO ``YYYY-MM-DD``; timestamps are
timezone-aware ISO 8601 stored in UTC. A naive timestamp passed to
:func:`parse_timestamp` is interpreted in the timezone the caller
supplies (the service layer passes the shop timezone, so promised
ready wall times stay wall times); with no timezone supplied it is
interpreted as UTC.
"""
from __future__ import annotations

import re
from datetime import date, datetime, timedelta, timezone

from .errors import ValidationError

# --- Repair-job pipeline --------------------------------------------------
# Strict forward pipeline, no skipped stages. The only backward edge
# is quality_check -> in_progress (free rework), taken through
# record_qc(fail), never through a bare advance. Cancellation is only
# possible before bench work starts. picked_up / disposed / cancelled
# are terminal. ``unclaimed`` is reached from ``ready`` once the free
# storage window has passed; an unclaimed job can still be picked up
# or, after the policy period and recorded warnings, disposed.
JOB_STATUSES = ("received", "assessed", "in_progress",
                "quality_check", "ready", "unclaimed", "picked_up",
                "cancelled", "disposed")
JOB_TRANSITIONS = {
    "received": ("assessed", "cancelled"),
    "assessed": ("in_progress", "cancelled"),
    "in_progress": ("quality_check",),
    "quality_check": ("ready", "in_progress"),
    "ready": ("picked_up", "unclaimed"),
    "unclaimed": ("picked_up", "disposed"),
    "picked_up": (),
    "cancelled": (),
    "disposed": (),
}
ACTIVE_JOB_STATUSES = ("received", "assessed", "in_progress",
                       "quality_check", "ready", "unclaimed")
TERMINAL_JOB_STATUSES = ("picked_up", "cancelled", "disposed")
# Stages in which bench work / material consumption may happen.
BENCH_JOB_STATUSES = ("assessed", "in_progress", "quality_check")
# Stages in which extra service lines may still be added.
LINE_EDITABLE_STATUSES = ("received", "assessed")

RUSH_LEVELS = ("standard", "express", "same_day")
# Surcharge in bps of the service subtotal, per rush level.
RUSH_SURCHARGE_BPS = {"standard": 0, "express": 5000,
                      "same_day": 10000}
# Default promised turnaround in days, per rush level.
RUSH_TURNAROUND_DAYS = {"standard": 5, "express": 2, "same_day": 0}

# --- Items brought in -----------------------------------------------------
ITEM_KINDS = ("pair", "single", "bag", "belt", "leather_goods",
              "key", "other")
SHOE_TYPES = ("dress_shoes", "boots", "sneakers", "sandals",
              "heels", "loafers", "work_boots", "sports_shoes",
              "children_shoes", "handbag", "wallet", "belt",
              "leather_jacket", "key", "other")
ITEM_CONDITIONS = ("new", "good", "worn", "heavily_worn", "damaged",
                   "fragile")
# Conditions / materials that need the customer's recorded
# acknowledgment at intake (pre-existing damage disputes).
ACK_CONDITIONS = ("damaged", "fragile")
MATERIALS = ("leather", "suede", "nubuck", "synthetic", "canvas",
             "rubber", "patent", "exotic", "mixed", "other")
ACK_MATERIALS = ("suede", "nubuck", "patent", "exotic")
ITEM_STATUSES = ("received", "in_progress", "ready", "picked_up",
                 "lost", "damaged", "disposed", "returned")

# --- Service catalog ------------------------------------------------------
SERVICE_CATEGORIES = ("resole", "half_sole", "heel", "stitching",
                      "zipper", "leather_patch", "stretching",
                      "cleaning", "waterproofing", "key_cutting",
                      "hardware", "dyeing", "orthopedic", "other")
# Price units: per pair, per single shoe, per item, per key.
PRICE_UNITS = ("pair", "single", "item", "key")
# Which item kinds a price unit may be charged on. A "pair" price on
# a single shoe would overcharge; a "single" price on a pair is
# allowed (quantity 2) because shops often price per shoe.
UNIT_ITEM_KINDS = {
    "pair": ("pair",),
    "single": ("single", "pair"),
    "item": ITEM_KINDS,
    "key": ("key",),
}

# --- Inventory / retail ---------------------------------------------------
INVENTORY_CATEGORIES = ("sole", "heel", "lace", "polish", "glue",
                        "leather", "zipper", "key_blank", "hardware",
                        "retail", "packaging", "other")
INVENTORY_UNITS = ("piece", "pair", "ml", "g", "box", "roll")
STOCK_REASONS = ("receive", "consume", "adjust", "retail_sale",
                 "retail_return", "damage", "count", "job_return")
RETAIL_SALE_STATUSES = ("completed", "partially_returned", "returned")

# --- Staff / bench --------------------------------------------------------
STAFF_ROLES = ("cobbler", "master_cobbler", "counter", "key_cutter",
               "apprentice", "manager", "other")
ASSIGNMENT_STAGES = ("assessment", "resole", "heel", "stitching",
                     "finishing", "cleaning", "key_cutting",
                     "quality_check", "other")
ASSIGNMENT_STATUSES = ("assigned", "in_progress", "done", "cancelled")

# --- Money ----------------------------------------------------------------
PAYMENT_KINDS = ("deposit", "payment", "account_settlement",
                 "retail", "gift_card_sale")
PAYMENT_METHODS = ("cash", "card", "bank_transfer", "gift_card",
                   "account", "other")
# Refunds return money by the route it arrived. Gift-card tenders
# are refunded back onto a gift card (store credit), never as cash;
# on-account charges are reversed back to the account.
REFUND_METHODS = ("cash", "card", "bank_transfer", "gift_card",
                  "account", "other")
PAYOUT_KINDS = ("claim", "gift_card_refund")
PAYOUT_METHODS = ("cash", "card", "bank_transfer", "other")
INVOICE_STATUSES = ("open", "paid", "void")
INVOICE_KINDS = ("standard", "supplementary", "retail")
GIFT_CARD_STATUSES = ("active", "exhausted", "expired", "cancelled")
GIFT_LEDGER_KINDS = ("issue", "redeem", "refund", "adjust", "cancel",
                     "expire")
CLAIM_KINDS = ("damage", "loss", "delay", "workmanship", "other")
CLAIM_STATUSES = ("open", "investigating", "approved", "rejected",
                  "paid")
EXPENSE_CATEGORIES = ("rent", "utilities", "materials", "tools",
                      "wages", "marketing", "insurance", "fees",
                      "maintenance", "other")
QC_RESULTS = ("pass", "fail")
WARNING_METHODS = ("phone", "sms", "email", "letter", "in_person",
                   "other")
CUSTOMER_SOURCES = ("walk_in", "referral", "repeat", "online",
                    "phone", "other")

CURRENCIES = ("USD", "EUR", "GBP", "ILS", "AUD", "CAD", "CHF",
              "JPY", "NZD", "ZAR", "INR", "AED")
ZERO_DECIMAL_CURRENCIES = ("JPY",)
MAX_MONEY_CENTS = 10 ** 12
MAX_QUANTITY = 10 ** 6

DEFAULT_SETTINGS = {
    "business_name": "ShoeDesk Shoe Repair",
    "currency": "USD",
    # IANA timezone name for "today"; empty = computer local timezone.
    "timezone": "",
    "vat_bps": "0",
    "invoice_due_days": "0",
    # Deposit due at intake, percent of the estimated total.
    "deposit_percent": "50",
    # Unclaimed-items policy: free storage days after ready, then a
    # per-day storage fee; disposal allowed after this many days
    # and at least this many recorded warnings.
    "storage_free_days": "14",
    "storage_fee_cents_per_day": "100",
    "disposal_after_days": "90",
    "disposal_min_warnings": "2",
    # Damage/loss liability cap: multiple of the repair charge.
    "claim_cap_multiple": "10",
    # Gift cards expire this many days after issue (0 = never).
    "gift_card_expiry_days": "365",
    "demo_seeded": "0",
}
SETTING_INT_RANGES = {
    "vat_bps": (0, 10000),
    "invoice_due_days": (0, 365),
    "deposit_percent": (0, 100),
    "storage_free_days": (0, 365),
    "storage_fee_cents_per_day": (0, 100000),
    "disposal_after_days": (1, 3650),
    "disposal_min_warnings": (0, 20),
    "claim_cap_multiple": (1, 100),
    "gift_card_expiry_days": (0, 3650),
}
SETTING_TEXT_KEYS = ("business_name", "currency", "timezone")
INTERNAL_SETTING_KEYS = ("demo_seeded",)

_EMAIL_RE = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")
_TIME_RE = re.compile(r"^([01]\d|2[0-3]):[0-5]\d$")
_CURRENCY_RE = re.compile(r"^[A-Z]{3}$")
_TAG_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9\-]{0,39}$")
_CODE_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9\-_]{0,39}$")
_SIZE_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9.\-/ ]{0,19}$")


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


def require_choice(value, choices, field):
    if value not in choices:
        raise ValidationError(
            f"{field} must be one of: {', '.join(choices)}",
            "CHOICE")
    return value


def require_bool(value, field):
    if not isinstance(value, bool):
        raise ValidationError(f"{field} must be true or false",
                              "TYPE")
    return value


def require_int(value, field, minimum=None, maximum=None):
    if isinstance(value, bool) or not isinstance(value, int):
        raise ValidationError(f"{field} must be a whole number",
                              "TYPE")
    if minimum is not None and value < minimum:
        raise ValidationError(f"{field} must be at least {minimum}",
                              "RANGE")
    if maximum is not None and value > maximum:
        raise ValidationError(f"{field} must be at most {maximum}",
                              "RANGE")
    return value


def require_money(value, field="amount_cents", allow_zero=False):
    value = require_int(value, field)
    if value < 0 or (value == 0 and not allow_zero):
        raise ValidationError(
            f"{field} must be {'non-negative' if allow_zero else 'positive'}",
            "RANGE")
    if value > MAX_MONEY_CENTS:
        raise ValidationError(f"{field} is unreasonably large",
                              "RANGE")
    return value


def require_bps(value, field):
    return require_int(value, field, 0, 10000)


def validate_email(value, field="email"):
    value = optional_text(value, field, 254)
    if value and not _EMAIL_RE.match(value):
        raise ValidationError(f"{field} is not a valid email address",
                              "FORMAT")
    return value.lower()


def normalize_phone(value):
    """Digits (and a leading +) only, for uniqueness comparisons."""
    if not value:
        return ""
    digits = re.sub(r"\D", "", str(value))
    return digits


def validate_phone(value, field="phone"):
    value = optional_text(value, field, 40)
    if value and len(normalize_phone(value)) < 5:
        raise ValidationError(f"{field} is not a valid phone number",
                              "FORMAT")
    return value


def validate_currency(value, field="currency"):
    if not isinstance(value, str):
        raise ValidationError(f"{field} must be text", "TYPE")
    value = value.strip().upper()
    if not _CURRENCY_RE.match(value):
        raise ValidationError(
            f"{field} must be a 3-letter currency code", "FORMAT")
    return value


def validate_code(value, field="code"):
    value = require_text(value, field, 40).upper()
    if not _CODE_RE.match(value):
        raise ValidationError(
            f"{field} may contain letters, digits, '-' and '_'",
            "FORMAT")
    return value


def validate_tag(value, field="tag"):
    value = require_text(value, field, 40).upper()
    if not _TAG_RE.match(value):
        raise ValidationError(
            f"{field} may contain letters, digits and '-'",
            "FORMAT")
    return value


def validate_size(value, field="size_label"):
    value = optional_text(value, field, 20)
    if value and not _SIZE_RE.match(value):
        raise ValidationError(f"{field} has unexpected characters",
                              "FORMAT")
    return value


def parse_date(value, field="date", allow_empty=False):
    if value in (None, ""):
        if allow_empty:
            return None
        raise ValidationError(f"{field} is required", "REQUIRED")
    if isinstance(value, date) and not isinstance(value, datetime):
        return value
    if not isinstance(value, str):
        raise ValidationError(f"{field} must be YYYY-MM-DD", "FORMAT")
    try:
        return date.fromisoformat(value.strip())
    except ValueError:
        raise ValidationError(f"{field} must be YYYY-MM-DD",
                              "FORMAT") from None


def parse_timestamp(value, field="timestamp", tz=None):
    """Parse ISO 8601 into an aware UTC datetime."""
    if isinstance(value, datetime):
        parsed = value
    elif isinstance(value, str) and value.strip():
        text = value.strip().replace("Z", "+00:00") \
            if value.strip().endswith("Z") else value.strip()
        try:
            parsed = datetime.fromisoformat(text)
        except ValueError:
            raise ValidationError(
                f"{field} must be an ISO 8601 timestamp",
                "FORMAT") from None
    else:
        raise ValidationError(f"{field} is required", "REQUIRED")
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=tz or timezone.utc)
    return parsed.astimezone(timezone.utc)


def format_timestamp(moment):
    return moment.astimezone(timezone.utc).isoformat()


def add_days(day, days):
    return day + timedelta(days=days)


def percent_of(amount_cents, bps):
    """``bps`` of ``amount_cents``, rounded half-up, integer math."""
    if amount_cents < 0 or bps < 0:
        raise ValidationError("percent_of needs non-negative inputs",
                              "RANGE")
    return (amount_cents * bps + 5000) // 10000


def vat_split(total_cents, vat_bps):
    """Split a VAT-inclusive total into (net, vat), integer cents."""
    if vat_bps == 0:
        return total_cents, 0
    net = (total_cents * 10000 * 2 + (10000 + vat_bps)) \
        // (2 * (10000 + vat_bps))
    return net, total_cents - net


def parse_money(text, currency=None, field="amount"):
    """Parse '12', '12.3', '12.34' (or '1200' for JPY) into cents."""
    if isinstance(text, bool):
        raise ValidationError(f"{field} must be an amount", "TYPE")
    if isinstance(text, int):
        return require_money(text, field, allow_zero=True)
    if not isinstance(text, str) or not text.strip():
        raise ValidationError(f"{field} must be an amount", "REQUIRED")
    cleaned = text.strip().replace(",", "")
    if len(cleaned) > 20:
        raise ValidationError(f"{field} is unreasonably large",
                              "RANGE")
    negative = cleaned.startswith("-")
    if negative:
        cleaned = cleaned[1:]
    zero_decimal = (currency or "").upper() in ZERO_DECIMAL_CURRENCIES
    if zero_decimal:
        if not re.fullmatch(r"\d+", cleaned):
            raise ValidationError(
                f"{field} must be a whole number for {currency}",
                "FORMAT")
        cents = int(cleaned)
    else:
        match = re.fullmatch(r"(\d+)(?:\.(\d{1,2}))?", cleaned)
        if not match:
            raise ValidationError(
                f"{field} must look like 12 or 12.34", "FORMAT")
        cents = int(match.group(1)) * 100
        if match.group(2):
            cents += int(match.group(2).ljust(2, "0"))
    if negative:
        cents = -cents
    if abs(cents) > MAX_MONEY_CENTS:
        raise ValidationError(f"{field} is unreasonably large",
                              "RANGE")
    return cents


def format_money(cents, currency="USD"):
    currency = (currency or "USD").upper()
    sign = "-" if cents < 0 else ""
    cents = abs(int(cents))
    if currency in ZERO_DECIMAL_CURRENCIES:
        return f"{sign}{currency} {cents:,}"
    return f"{sign}{currency} {cents // 100:,}.{cents % 100:02d}"


def validate_settings(values, current=None):
    """Validate a settings update; returns cleaned string values."""
    cleaned = {}
    for key, value in values.items():
        if key in INTERNAL_SETTING_KEYS:
            raise ValidationError(
                f"setting {key} is managed internally", "SETTING")
        if key in SETTING_INT_RANGES:
            if isinstance(value, bool):
                raise ValidationError(f"{key} must be a whole number",
                                      "SETTING")
            if len(str(value).strip()) > 18:
                raise ValidationError(
                    f"{key} must be a whole number", "SETTING")
            try:
                number = int(str(value).strip())
            except (TypeError, ValueError):
                raise ValidationError(
                    f"{key} must be a whole number",
                    "SETTING") from None
            low, high = SETTING_INT_RANGES[key]
            if not low <= number <= high:
                raise ValidationError(
                    f"{key} must be between {low} and {high}",
                    "SETTING")
            cleaned[key] = str(number)
        elif key == "currency":
            cleaned[key] = validate_currency(str(value))
        elif key == "business_name":
            cleaned[key] = require_text(str(value), key, 120)
        elif key == "timezone":
            name = optional_text(str(value), key, 64)
            if name:
                try:
                    from zoneinfo import ZoneInfo
                    ZoneInfo(name)
                except Exception:
                    raise ValidationError(
                        f"timezone {name!r} is not a known IANA "
                        "timezone", "SETTING") from None
            cleaned[key] = name
        else:
            raise ValidationError(f"unknown setting {key!r}",
                                  "SETTING")
    merged = dict(current or DEFAULT_SETTINGS)
    merged.update(cleaned)
    if int(merged["disposal_after_days"]) <= \
            int(merged["storage_free_days"]):
        raise ValidationError(
            "disposal_after_days must exceed storage_free_days",
            "SETTING")
    return cleaned
