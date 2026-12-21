"""Pure domain rules for WatchDesk Pro: constants and validation.

No I/O here. Money is integer minor units (cents; whole units for
zero-decimal currencies), never floats. Percentages needing
fractional precision are basis points (bps, 10000 = 100%). Dates are
ISO ``YYYY-MM-DD``; timestamps are timezone-aware ISO 8601 in UTC. A
naive timestamp is interpreted in the timezone the caller supplies
(the service passes the shop timezone), else UTC.
"""
from __future__ import annotations

import re
from datetime import date, datetime, timedelta, timezone

from .errors import ValidationError

# --- Repair pipeline -------------------------------------------------------
# Strict forward pipeline, no skipped stages. The only backward edge is
# quality_check -> in_progress (free rework after a failed timing /
# water-resistance test), taken through record_qc(fail), never through
# a bare advance. Bench work (in_progress) additionally requires a
# recorded customer estimate approval. Cancellation is only possible
# before bench work starts. picked_up / disposed / cancelled are
# terminal. ``unclaimed`` is reached from ``ready`` once the free
# storage window has passed; it can still be picked up or, after the
# policy period and recorded warnings, disposed.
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
BENCH_JOB_STATUSES = ("assessed", "in_progress", "quality_check")
LINE_EDITABLE_STATUSES = ("received", "assessed")

RUSH_LEVELS = ("standard", "express", "same_day")
RUSH_SURCHARGE_BPS = {"standard": 0, "express": 5000,
                      "same_day": 10000}
RUSH_TURNAROUND_DAYS = {"standard": 14, "express": 5, "same_day": 0}

# --- Watch / clock registry ------------------------------------------------
ITEM_KINDS = ("wristwatch", "pocket_watch", "wall_clock",
              "mantel_clock", "grandfather_clock", "alarm_clock",
              "stopwatch", "other")
MOVEMENT_TYPES = ("automatic", "manual", "quartz", "kinetic",
                  "solar", "spring_drive", "pendulum", "electric",
                  "other")
ITEM_CONDITIONS = ("new", "good", "worn", "heavily_worn", "damaged",
                   "fragile", "non_running", "water_damaged")
# Conditions that always need the customer's recorded acknowledgment
# at intake (pre-existing damage / fragility disputes), as does any
# piece flagged fragile or insured at/above the high-value threshold.
ACK_CONDITIONS = ("damaged", "fragile", "water_damaged")
CASE_MATERIALS = ("stainless_steel", "gold", "rose_gold",
                  "white_gold", "platinum", "titanium", "brass",
                  "chrome", "plastic", "ceramic", "wood", "other")
ITEM_STATUSES = ("registered", "received", "in_progress", "ready",
                 "picked_up", "lost", "damaged", "disposed",
                 "returned")

# --- Service catalog -------------------------------------------------------
SERVICE_CATEGORIES = ("overhaul", "battery", "crystal", "crown",
                      "strap", "bracelet", "regulation",
                      "water_resistance", "dial", "hands", "case",
                      "movement_swap", "gasket", "polish", "appraisal",
                      "other")
# Price units: per watch (wrist/pocket/stopwatch), per clock, per
# movement, or per item of any kind.
PRICE_UNITS = ("watch", "clock", "movement", "item")
UNIT_ITEM_KINDS = {
    "watch": ("wristwatch", "pocket_watch", "stopwatch"),
    "clock": ("wall_clock", "mantel_clock", "grandfather_clock",
              "alarm_clock"),
    "movement": ITEM_KINDS,
    "item": ITEM_KINDS,
}

# --- Inventory / retail ----------------------------------------------------
INVENTORY_CATEGORIES = ("movement", "crystal", "crown", "strap",
                        "bracelet", "battery", "gasket", "dial",
                        "hands", "spring_bar", "tool", "retail",
                        "packaging", "other")
INVENTORY_UNITS = ("piece", "pair", "box", "roll", "ml", "g")
STOCK_REASONS = ("receive", "consume", "adjust", "retail_sale",
                 "retail_return", "damage", "count", "job_return")
RETAIL_SALE_STATUSES = ("completed", "partially_returned", "returned")

# --- Staff / bench ---------------------------------------------------------
STAFF_ROLES = ("watchmaker", "master_watchmaker", "clockmaker",
               "counter", "apprentice", "manager", "other")
ASSIGNMENT_STAGES = ("assessment", "disassembly", "overhaul",
                     "regulation", "case_work", "strap_fitting",
                     "quality_check", "other")
ASSIGNMENT_STATUSES = ("assigned", "in_progress", "done", "cancelled")

# --- Money -----------------------------------------------------------------
PAYMENT_KINDS = ("deposit", "payment", "account_settlement",
                 "retail", "gift_card_sale")
PAYMENT_METHODS = ("cash", "card", "bank_transfer", "gift_card",
                   "account", "other")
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
EXPENSE_CATEGORIES = ("rent", "utilities", "parts", "tools", "wages",
                      "marketing", "insurance", "fees", "maintenance",
                      "other")
QC_RESULTS = ("pass", "fail")
WATER_TEST_RESULTS = ("pass", "fail", "not_tested")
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
    "business_name": "WatchDesk Watch Repair",
    "currency": "USD",
    "timezone": "",
    "vat_bps": "0",
    "invoice_due_days": "0",
    "deposit_percent": "50",
    # Discounts above this share of (subtotal + rush) are rejected.
    "max_discount_bps": "3000",
    # Default repair warranty when a catalog service sets none.
    "warranty_days": "365",
    # Insurance value at/above which intake needs acknowledgment.
    "high_value_threshold_cents": "500000",
    "storage_free_days": "30",
    "storage_fee_cents_per_day": "100",
    "disposal_after_days": "180",
    "disposal_min_warnings": "2",
    # Damage/loss liability cap: multiple of the repair charge.
    "claim_cap_multiple": "10",
    "gift_card_expiry_days": "365",
    "demo_seeded": "0",
}
SETTING_INT_RANGES = {
    "vat_bps": (0, 10000),
    "invoice_due_days": (0, 365),
    "deposit_percent": (0, 100),
    "max_discount_bps": (0, 10000),
    "warranty_days": (0, 3650),
    "high_value_threshold_cents": (0, 10 ** 12),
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
_CURRENCY_RE = re.compile(r"^[A-Z]{3}$")
_TAG_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9\-]{0,39}$")
_CODE_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9\-_]{0,39}$")
_SERIAL_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9.\-/ ]{0,59}$")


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
            f"{field} must be "
            f"{'non-negative' if allow_zero else 'positive'}",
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
    if not value:
        return ""
    return re.sub(r"\D", "", str(value))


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
    if not _CURRENCY_RE.match(value) or value not in CURRENCIES:
        raise ValidationError(
            f"{field} must be one of: {', '.join(CURRENCIES)}",
            "FORMAT")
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


def validate_serial(value, field="serial"):
    # Serials are case-insensitive identifiers: ABC-1 and abc-1 are
    # the same piece, so the canonical stored form is upper case.
    value = optional_text(value, field, 60).upper()
    if value and not _SERIAL_RE.match(value):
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
    if isinstance(value, datetime):
        parsed = value
    elif isinstance(value, str) and value.strip():
        text = value.strip()
        if text.endswith("Z"):
            text = text[:-1] + "+00:00"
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
    net = (total_cents * 20000 + (10000 + vat_bps)) \
        // (2 * (10000 + vat_bps))
    return net, total_cents - net


def allocate_account_settlements(charges, settlements,
                                 account_refunds):
    """FIFO allocation of account settlements over net charges.

    ``charges`` is an ordered iterable of ``(key, amount_cents)``
    on-account charges; ``settlements`` an iterable of
    ``(method, amount_cents)``; ``account_refunds`` maps a charge
    key to refunds already returned to the account for that key.
    Account refunds net against that key's earliest charges first,
    so money already refunded to the account can never be settled
    (and then refunded again by the settlement tender). Returns
    ``{key: {method: settled_cents}}``; the settled share of a key
    is attributed to settlement methods in proportion to their
    totals (exact when there is one method)."""
    refunds_left = dict(account_refunds)
    net_charges = []
    for key, amount in charges:
        net = amount
        take = min(net, refunds_left.get(key, 0))
        refunds_left[key] = refunds_left.get(key, 0) - take
        net -= take
        net_charges.append((key, net))
    by_method = {}
    for method, amount in settlements:
        by_method[method] = by_method.get(method, 0) + amount
    remaining = sum(by_method.values())
    settled_share = {}
    for key, net in net_charges:
        share = min(net, remaining)
        remaining -= share
        if share:
            settled_share[key] = settled_share.get(key, 0) + share
    total_settled = sum(by_method.values())
    result = {}
    for key, share in settled_share.items():
        parts = {}
        allocated = 0
        methods = sorted(by_method)
        for index, method in enumerate(methods):
            if index == len(methods) - 1:
                part = share - allocated
            else:
                part = share * by_method[method] // total_settled
                allocated += part
            if part:
                parts[method] = part
        result[key] = parts
    return result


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
            if isinstance(value, bool) \
                    or len(str(value).strip()) > 18:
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
