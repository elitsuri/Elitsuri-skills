"""Pure domain rules for KeyDesk Pro: constants and validation.

No I/O here. Money is always integer minor units (cents; never
floats); percentages that need fractional precision are basis points
(bps, 10000 = 100%). Dates are ISO ``YYYY-MM-DD``; timestamps are
timezone-aware ISO 8601 stored in UTC. A naive timestamp passed to
:func:`parse_timestamp` is interpreted in the timezone the caller
supplies (the service layer passes the shop timezone); with no
timezone supplied it is interpreted as UTC.

Locksmith-specific rules encoded here: key types and blank keyway
profiles, duplication vs. code origination, emergency-callout ID
verification, master-key hierarchy levels, restricted blanks, VIN
shape for automotive work, and safe-opening authorization.
"""
from __future__ import annotations

import re
from datetime import date, datetime, timedelta, timezone
from zoneinfo import ZoneInfo

from .errors import ValidationError

# --- Job kinds and pipelines ----------------------------------------------
# One jobs table, eight kinds of locksmith work. Each kind has its own
# guarded pipeline: stages may not be skipped, and the only backward
# edge is quality_check -> in_progress (free rework, via record_qc).
# Cancellation is only possible before bench/site work starts.
JOB_KINDS = ("key_cutting", "callout", "installation", "rekey",
             "master_key", "safe", "automotive", "lock_repair")
JOB_STATUSES = ("received", "assessed", "scheduled", "dispatched",
                "on_site", "in_progress", "quality_check", "ready",
                "unclaimed", "completed", "cancelled", "disposed")
_BENCH = {"received": ("assessed", "cancelled"),
          "assessed": ("in_progress", "cancelled"),
          "in_progress": ("quality_check",),
          "quality_check": ("ready", "in_progress"),
          "ready": ("completed", "unclaimed"),
          "unclaimed": ("completed", "disposed"),
          "completed": (), "cancelled": (), "disposed": ()}
_SITE = {"received": ("assessed", "cancelled"),
         "assessed": ("scheduled", "cancelled"),
         "scheduled": ("in_progress", "cancelled"),
         "in_progress": ("quality_check",),
         "quality_check": ("ready", "in_progress"),
         "ready": ("completed", "unclaimed"),
         "unclaimed": ("completed", "disposed"),
         "completed": (), "cancelled": (), "disposed": ()}
_CALLOUT = {"received": ("dispatched", "cancelled"),
            "dispatched": ("on_site", "cancelled"),
            "on_site": ("in_progress",),
            "in_progress": ("quality_check",),
            "quality_check": ("ready", "in_progress"),
            "ready": ("completed",),
            "completed": (), "cancelled": (), "disposed": ()}
JOB_TRANSITIONS = {
    "key_cutting": _BENCH, "lock_repair": _BENCH, "automotive": _BENCH,
    "installation": _SITE, "rekey": _SITE, "master_key": _SITE,
    "safe": _SITE, "callout": _CALLOUT,
}
ACTIVE_JOB_STATUSES = ("received", "assessed", "scheduled",
                       "dispatched", "on_site", "in_progress",
                       "quality_check", "ready", "unclaimed")
TERMINAL_JOB_STATUSES = ("completed", "cancelled", "disposed")
# Stages in which bench/site work and stock consumption may happen.
WORK_JOB_STATUSES = ("assessed", "scheduled", "dispatched", "on_site",
                     "in_progress", "quality_check")
# Stages in which extra service lines may still be added.
LINE_EDITABLE_STATUSES = ("received", "assessed", "scheduled",
                          "dispatched")
# Kinds whose finished goods (cut keys, cylinders) wait for pickup and
# can therefore become unclaimed. A callout finishes on site.
PICKUP_JOB_KINDS = ("key_cutting", "installation", "rekey",
                    "master_key", "safe", "automotive", "lock_repair")

RUSH_LEVELS = ("standard", "express", "same_day", "emergency")
RUSH_SURCHARGE_BPS = {"standard": 0, "express": 5000,
                      "same_day": 10000, "emergency": 15000}
RUSH_TURNAROUND_DAYS = {"standard": 3, "express": 1, "same_day": 0,
                        "emergency": 0}
# Discounts above this share of the chargeable subtotal are rejected
# outright, never silently capped.
MAX_DISCOUNT_BPS = 5000

# --- Keys, blanks, codes ----------------------------------------------------
KEY_TYPES = ("house", "car", "transponder", "smart_key", "safe",
             "padlock", "mailbox", "cabinet", "restricted", "other")
# How a key comes to exist: copied from a sample, originated from a
# code (bitting / key code), or decoded from the lock itself.
KEY_ORIGINS = ("duplication", "code_cut", "decode", "rekey_new",
               "master_system")
# Keyway profiles a blank can carry (generic profile families).
KEYWAY_PROFILES = ("kwickset_kw1", "schlage_sc1", "yale_y1",
                   "corbin_co87", "sargent_la", "medeco", "mul_t_lock",
                   "abus", "dimple", "tubular", "cruciform",
                   "automotive_hu66", "automotive_toy43", "other")
# Origins that create a key without a sample in hand: the shop must
# record authorization (ownership / authority to have the key made).
AUTHORIZATION_ORIGINS = ("code_cut", "decode")
LOCK_TYPES = ("deadbolt", "knob", "lever", "mortise", "rim",
              "padlock", "cam", "safe_lock", "vehicle_ignition",
              "vehicle_door", "electronic", "other")
SAFE_OPENING_METHODS = ("manipulation", "scoping", "drilling",
                        "combination_recovery", "electronic_override",
                        "servicing_only")
# Destructive safe opening needs explicit recorded authorization.
DESTRUCTIVE_SAFE_METHODS = ("drilling",)
CALLOUT_REASONS = ("locked_out_home", "locked_out_car",
                   "locked_out_business", "broken_key_in_lock",
                   "lost_keys", "burglary_damage", "eviction_assist",
                   "other")
ID_TYPES = ("driving_licence", "passport", "national_id",
            "utility_bill", "tenancy_agreement", "vehicle_registration",
            "other")

# --- Master-key systems -----------------------------------------------------
# Hierarchy from broadest to narrowest. A key at one level opens locks
# keyed to its own level and below within the same system.
MASTER_LEVELS = ("grand_master", "master", "sub_master", "change")
KEY_REGISTRY_STATUSES = ("issued", "returned", "lost", "destroyed")

# --- Service catalog --------------------------------------------------------
SERVICE_CATEGORIES = ("key_cutting", "transponder_programming",
                      "lockout", "installation", "rekeying",
                      "master_keying", "safe_work", "automotive",
                      "lock_repair", "hardware", "callout_fee",
                      "other")
# Price units: per key, per lock/cylinder, per visit, per hour, item.
PRICE_UNITS = ("key", "lock", "visit", "hour", "item")
UNIT_JOB_KINDS = {
    "key": ("key_cutting", "automotive", "master_key", "rekey",
            "installation", "callout", "lock_repair", "safe"),
    "lock": JOB_KINDS, "visit": JOB_KINDS, "hour": JOB_KINDS,
    "item": JOB_KINDS,
}

# --- Inventory / retail -----------------------------------------------------
INVENTORY_CATEGORIES = ("key_blank", "cylinder", "lockset", "padlock",
                        "smart_lock", "transponder_chip", "remote_fob",
                        "safe", "hardware", "lubricant", "retail",
                        "packaging", "other")
INVENTORY_UNITS = ("piece", "box", "pair", "set")
STOCK_REASONS = ("receive", "consume", "adjust", "retail_sale",
                 "retail_return", "damage", "count", "job_return",
                 "key_issued")
RETAIL_SALE_STATUSES = ("completed", "partially_returned", "returned")

# --- Staff / bench ----------------------------------------------------------
STAFF_ROLES = ("master_locksmith", "locksmith", "apprentice",
               "dispatcher", "counter", "manager", "other")
# Roles allowed to reveal restricted key codes / bittings.
CODE_ACCESS_ROLES = ("master_locksmith", "manager")
ASSIGNMENT_STAGES = ("assessment", "key_cutting", "programming",
                     "installation", "rekeying", "safe_work",
                     "callout", "finishing", "quality_check", "other")
ASSIGNMENT_STATUSES = ("assigned", "in_progress", "done", "cancelled")

# --- Money ------------------------------------------------------------------
PAYMENT_KINDS = ("deposit", "payment", "account_settlement",
                 "retail", "gift_card_sale")
PAYMENT_METHODS = ("cash", "card", "bank_transfer", "gift_card",
                   "account", "other")
# Refunds return money by the route it arrived. Gift-card tenders are
# refunded back onto a gift card (store credit), never as cash;
# on-account charges are reversed back to the account.
REFUND_METHODS = ("cash", "card", "bank_transfer", "gift_card",
                  "account", "other")
PAYOUT_KINDS = ("claim", "gift_card_refund")
PAYOUT_METHODS = ("cash", "card", "bank_transfer", "other")
INVOICE_STATUSES = ("open", "paid", "void")
INVOICE_KINDS = ("standard", "supplementary", "credit")
GIFT_CARD_STATUSES = ("active", "redeemed", "expired", "cancelled")
GIFT_LEDGER_KINDS = ("issue", "redeem", "refund", "expire", "cancel",
                     "adjust")
CLAIM_STATUSES = ("open", "investigating", "approved", "rejected",
                  "paid")
CLAIM_KINDS = ("damage", "loss", "wrong_key", "lock_damage",
               "vehicle_damage", "other")
WARNING_CHANNELS = ("phone", "sms", "email", "letter", "in_person")
CUSTOMER_SOURCES = ("walk_in", "phone", "referral", "contract",
                    "property_manager", "online", "other")
EXPENSE_CATEGORIES = ("blanks", "hardware", "fuel", "tools", "rent",
                      "insurance", "licensing", "software", "other")
QC_RESULTS = ("pass", "fail")

# Bounds for integer settings. A setting outside its bound is
# rejected at update time (and on backup restore) instead of
# distorting invoices or breaking every later job creation.
SETTING_INT_BOUNDS = {
    "vat_bps": (0, 10000),
    "deposit_percent": (0, 100),
    "free_storage_days": (0, 3650),
    "storage_fee_cents_per_day": (0, 10 ** 7),
    "disposal_after_days": (1, 3650),
    "disposal_min_warnings": (1, 100),
    "claim_cap_multiplier": (0, 100),
    "gift_card_expiry_days": (1, 36500),
    "travel_fee_cents": (0, 10 ** 9),
    "after_hours_bps": (0, 10000),
    "licence_warn_days": (0, 3650),
}

# Currencies with no minor unit in everyday use: amounts are whole
# units, so 10000 JPY renders as "10000 JPY", never "100.00 JPY".
ZERO_DECIMAL_CURRENCIES = frozenset({
    "BIF", "CLP", "DJF", "GNF", "ISK", "JPY", "KMF", "KRW", "PYG",
    "RWF", "UGX", "VND", "VUV", "XAF", "XOF", "XPF"})

DEFAULT_SETTINGS = {
    "shop_name": "KeyDesk Pro",
    "currency": "USD",
    "vat_bps": "2000",            # 20% VAT
    "deposit_percent": "50",
    "free_storage_days": "14",
    "storage_fee_cents_per_day": "150",
    "disposal_after_days": "90",
    "disposal_min_warnings": "3",
    "claim_cap_multiplier": "10",
    "gift_card_expiry_days": "365",
    "travel_fee_cents": "4500",   # default callout travel fee
    "after_hours_bps": "5000",    # +50% after-hours surcharge
    "licence_warn_days": "60",
    "timezone": "UTC",
}

_EMAIL_RE = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")
_CURRENCY_RE = re.compile(r"^[A-Z]{3}$")
_CODE_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$")
# VIN: 17 chars, no I/O/Q (ISO 3779).
_VIN_RE = re.compile(r"^[A-HJ-NPR-Z0-9]{17}$")


# --- Validation helpers -----------------------------------------------------
def require_text(value, field, max_len=500):
    if not isinstance(value, str) or not value.strip():
        raise ValidationError(f"{field} is required")
    value = value.strip()
    if len(value) > max_len:
        raise ValidationError(f"{field} is too long")
    return value


def optional_text(value, field, max_len=2000):
    if value is None:
        return ""
    if not isinstance(value, str):
        raise ValidationError(f"{field} must be text")
    value = value.strip()
    if len(value) > max_len:
        raise ValidationError(f"{field} is too long")
    return value


def require_int(value, field, minimum=None, maximum=None):
    if isinstance(value, bool) or not isinstance(value, int):
        raise ValidationError(f"{field} must be an integer")
    if minimum is not None and value < minimum:
        raise ValidationError(f"{field} must be at least {minimum}")
    if maximum is not None and value > maximum:
        raise ValidationError(f"{field} must be at most {maximum}")
    return value


def require_money(value, field, allow_zero=True):
    return require_int(value, field, 0 if allow_zero else 1,
                       10 ** 12)


def require_bps(value, field, maximum=10000):
    return require_int(value, field, 0, maximum)


def require_enum(value, field, allowed):
    if value not in allowed:
        raise ValidationError(
            f"{field} must be one of: {', '.join(allowed)}")
    return value


def require_bool(value, field):
    if not isinstance(value, bool):
        raise ValidationError(f"{field} must be true or false")
    return value


def validate_email(value, field="email"):
    value = optional_text(value, field, 254)
    if value and not _EMAIL_RE.match(value):
        raise ValidationError(f"{field} is not a valid email address")
    return value


def normalize_phone(value):
    """Digits-only form for format-insensitive uniqueness."""
    return re.sub(r"\D", "", value or "")


def validate_phone(value, field="phone"):
    value = optional_text(value, field, 40)
    if value and len(normalize_phone(value)) < 5:
        raise ValidationError(f"{field} is not a valid phone number")
    return value


def validate_currency(value, field="currency"):
    value = require_text(value, field, 3).upper()
    if not _CURRENCY_RE.match(value):
        raise ValidationError(f"{field} must be a 3-letter code")
    return value


def validate_code(value, field="code"):
    value = require_text(value, field, 64)
    if not _CODE_RE.match(value):
        raise ValidationError(
            f"{field} may use letters, digits, '.', '_' and '-'")
    return value


def normalize_key_code(value):
    """Canonical form for key-code uniqueness: trimmed, internal
    whitespace collapsed, case-folded. " MK-1 ", "mk-1" and "MK-1"
    are the same key code."""
    return " ".join(str(value or "").split()).casefold()


def validate_id_last4(value, field="id_last4"):
    """The recorded tail of a checked ID: exactly four
    alphanumeric characters. Empty or shorter values are not a
    usable ID record."""
    value = require_text(value, field, 4)
    if len(value) != 4 or not value.isalnum():
        raise ValidationError(
            f"{field} must be the last 4 alphanumeric characters "
            "of the ID checked")
    return value.upper()


def format_money(amount_cents, currency=""):
    """Render integer minor units; zero-decimal currencies are
    whole units and never get a fractional part."""
    sign = "-" if amount_cents < 0 else ""
    amount = abs(amount_cents)
    if currency.upper() in ZERO_DECIMAL_CURRENCIES:
        text = f"{sign}{amount}"
    else:
        text = f"{sign}{amount // 100}.{amount % 100:02d}"
    return f"{text} {currency}".strip()


def validate_vin(value, field="vin"):
    value = optional_text(value, field, 17).upper().replace(" ", "")
    if value and not _VIN_RE.match(value):
        raise ValidationError(
            f"{field} must be 17 characters with no I, O or Q")
    return value


def parse_date(value, field="date"):
    if isinstance(value, date) and not isinstance(value, datetime):
        return value
    if not isinstance(value, str):
        raise ValidationError(f"{field} must be an ISO date")
    try:
        return date.fromisoformat(value.strip())
    except ValueError:
        raise ValidationError(f"{field} must be an ISO date "
                              "(YYYY-MM-DD)")


def parse_timestamp(value, field="timestamp", tz=None):
    """Parse an ISO timestamp into an aware UTC datetime."""
    if isinstance(value, datetime):
        moment = value
    elif isinstance(value, str):
        text = value.strip().replace("Z", "+00:00")
        try:
            moment = datetime.fromisoformat(text)
        except ValueError:
            raise ValidationError(f"{field} must be an ISO timestamp")
    else:
        raise ValidationError(f"{field} must be an ISO timestamp")
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=tz or timezone.utc)
    return moment.astimezone(timezone.utc)


def iso_z(moment):
    return moment.astimezone(timezone.utc).isoformat().replace(
        "+00:00", "Z")


def bps_of(amount_cents, bps):
    """amount * bps / 10000, rounded half-up, integer math only."""
    return (amount_cents * bps + 5000) // 10000


def vat_split(gross_cents, vat_bps):
    """Split a VAT-inclusive gross into (net, vat), half-up."""
    if vat_bps == 0:
        return gross_cents, 0
    net = (gross_cents * 10000 * 2 + (10000 + vat_bps)) // (
        2 * (10000 + vat_bps))
    return net, gross_cents - net


def add_days(day, days):
    return day + timedelta(days=days)


def validate_setting_value(key, value):
    """Normalize one setting value to its stored string form,
    enforcing the per-key bounds. Used by update_settings and by
    backup validation, so a restored shop can never carry settings
    the live shop would reject."""
    if key == "currency":
        return validate_currency(str(value))
    if key in ("shop_name", "timezone"):
        value = require_text(str(value), key, 120)
        if key == "timezone":
            try:
                ZoneInfo(value)
            except Exception:
                raise ValidationError(
                    "timezone must be an IANA name")
        return value
    low, high = SETTING_INT_BOUNDS[key]
    if isinstance(value, bool):
        raise ValidationError(f"{key} must be an integer")
    if isinstance(value, str):
        text = value.strip()
        if not text.lstrip("-").isdigit() or len(text) > 12:
            raise ValidationError(f"{key} must be an integer")
        value = int(text)
    return str(require_int(value, key, low, high))
