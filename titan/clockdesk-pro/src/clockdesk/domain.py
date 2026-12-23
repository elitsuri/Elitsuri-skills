"""Pure domain rules for ClockDesk Pro: constants and validation.

No I/O here. Money is always integer minor units (cents; never
floats); percentages that need fractional precision are basis points
(bps, 10000 = 100%). Dates are ISO ``YYYY-MM-DD``; timestamps are
timezone-aware ISO 8601 stored in UTC. A naive timestamp passed to
:func:`parse_timestamp` is interpreted in the timezone the caller
supplies (the service layer passes the shop timezone); with no
timezone supplied it is interpreted as UTC.

Horological rules encoded here: clock types and movement types,
restoration job kinds, the guarded workshop pipeline with estimate
approval and deposit gates, and regulation/testing tolerances
(beat error, amplitude, rate deviation in seconds per day).
"""
from __future__ import annotations

import math
import re
from datetime import date, datetime, timedelta, timezone
from zoneinfo import ZoneInfo

from .errors import ValidationError

# --- Clocks -----------------------------------------------------------------
CLOCK_TYPES = ("longcase", "wall", "mantel", "carriage", "cuckoo",
               "tower", "bracket", "regulator", "skeleton", "other")
MOVEMENT_TYPES = ("weight_driven", "spring_driven", "fusee",
                  "electric", "quartz", "torsion", "other")
CLOCK_STATUSES = ("with_owner", "in_studio", "for_sale", "sold",
                  "disposed", "lost")
# Condition grades recorded at intake.
CONDITION_GRADES = ("excellent", "good", "fair", "poor",
                    "non_running", "incomplete", "unknown")

# --- Restoration jobs --------------------------------------------------------
JOB_KINDS = ("full_overhaul", "movement_service", "case_restoration",
             "dial_restoration", "pendulum_weight", "strike_repair",
             "appraisal", "house_call")
JOB_STATUSES = ("intake", "assessment", "estimate_approved",
                "in_workshop", "testing", "ready", "delivered",
                "on_hold", "cancelled", "unclaimed", "disposed")
# Guarded pipeline: stages may not be skipped. Cancellation only
# before workshop work starts; on_hold is reachable from any active
# pre-ready stage and resumes to the stage it came from (stored on
# the job). testing -> in_workshop is the regulation rework loop.
JOB_TRANSITIONS = {
    "intake": ("assessment", "on_hold", "cancelled"),
    "assessment": ("estimate_approved", "on_hold", "cancelled"),
    "estimate_approved": ("in_workshop", "on_hold", "cancelled"),
    "in_workshop": ("testing", "on_hold"),
    "testing": ("ready", "in_workshop", "on_hold"),
    "ready": ("delivered", "unclaimed"),
    "unclaimed": ("delivered", "disposed"),
    "on_hold": ("cancelled",),   # resume is a dedicated operation
    "delivered": (), "cancelled": (), "disposed": (),
}
ACTIVE_JOB_STATUSES = ("intake", "assessment", "estimate_approved",
                       "in_workshop", "testing", "ready",
                       "unclaimed", "on_hold")
TERMINAL_JOB_STATUSES = ("delivered", "cancelled", "disposed")
WORK_JOB_STATUSES = ("assessment", "estimate_approved",
                     "in_workshop", "testing")
LINE_EDITABLE_STATUSES = ("intake", "assessment",
                          "estimate_approved", "in_workshop")
HOLDABLE_STATUSES = ("intake", "assessment", "estimate_approved",
                     "in_workshop", "testing")
# Kinds that must pass regulation/testing before they may be ready:
# the movement was opened or adjusted, so rate must be proven.
REGULATION_JOB_KINDS = ("full_overhaul", "movement_service",
                        "pendulum_weight", "strike_repair")
# Kinds whose clock physically waits in the studio for collection
# and can therefore become unclaimed. A house call finishes on site.
PICKUP_JOB_KINDS = tuple(k for k in JOB_KINDS if k != "house_call")
MAX_DISCOUNT_BPS = 5000
# Disposal needs the minimum warnings on file AND a final-notice
# grace period after the most recent warning, so recording every
# warning on the disposal day can never satisfy the notice rule.
DISPOSAL_FINAL_WARNING_DAYS = 30

# --- Service catalog ---------------------------------------------------------
SERVICE_CATEGORIES = ("overhaul", "movement", "case", "dial",
                      "pendulum", "strike", "appraisal", "house_call",
                      "parts", "other")
PRICE_UNITS = ("job", "hour", "visit", "item", "day")

# --- Parts inventory / retail -------------------------------------------------
INVENTORY_CATEGORIES = ("mainspring", "bushing", "hand", "dial",
                        "weight", "pendulum", "glass", "case_part",
                        "movement_part", "restored_clock", "tool",
                        "consumable", "packaging", "other")
INVENTORY_UNITS = ("piece", "pair", "set", "box")
STOCK_REASONS = ("receive", "consume", "adjust", "retail_sale",
                 "retail_return", "damage", "count", "job_return")
RETAIL_SALE_STATUSES = ("completed", "partially_returned", "returned")

# --- Staff / bench -------------------------------------------------------------
STAFF_ROLES = ("master_horologist", "horologist", "case_restorer",
               "dial_restorer", "apprentice", "counter", "manager",
               "other")
ASSIGNMENT_STAGES = ("assessment", "disassembly", "cleaning",
                     "bushing", "movement_repair", "case_work",
                     "dial_work", "assembly", "regulation",
                     "testing", "house_call", "finishing", "other")
ASSIGNMENT_STATUSES = ("assigned", "in_progress", "done", "cancelled")

# --- Money ----------------------------------------------------------------------
PAYMENT_KINDS = ("deposit", "payment", "account_settlement",
                 "retail", "gift_card_sale")
PAYMENT_METHODS = ("cash", "card", "bank_transfer", "gift_card",
                   "account", "other")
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
CLAIM_KINDS = ("damage", "loss", "case_damage", "dial_damage",
               "movement_damage", "glass_damage", "other")
WARNING_CHANNELS = ("phone", "sms", "email", "letter", "in_person")
CUSTOMER_SOURCES = ("walk_in", "phone", "referral", "estate",
                    "auction_house", "insurer", "online", "other")
EXPENSE_CATEGORIES = ("parts", "tools", "rent", "insurance",
                      "utilities", "software", "transport", "other")
APPRAISAL_PURPOSES = ("insurance", "estate", "sale", "probate",
                      "donation", "other")

SETTING_INT_BOUNDS = {
    "vat_bps": (0, 10000),
    "deposit_percent": (0, 100),
    "free_storage_days": (0, 3650),
    "storage_fee_cents_per_day": (0, 10 ** 7),
    "disposal_after_days": (1, 3650),
    "disposal_min_warnings": (1, 100),
    "claim_cap_multiplier": (0, 100),
    "gift_card_expiry_days": (1, 36500),
    "regulation_min_test_days": (0, 365),
    "regulation_rate_tolerance_sec": (0, 86400),
    "regulation_max_beat_error_ms": (0, 100000),
    "regulation_min_amplitude_deg": (0, 360),
    "appraisal_warn_days": (0, 3650),
    "insurance_warn_days": (0, 3650),
}
ZERO_DECIMAL_CURRENCIES = frozenset({
    "BIF", "CLP", "DJF", "GNF", "ISK", "JPY", "KMF", "KRW", "PYG",
    "RWF", "UGX", "VND", "VUV", "XAF", "XOF", "XPF"})

DEFAULT_SETTINGS = {
    "shop_name": "ClockDesk Pro",
    "currency": "USD",
    "vat_bps": "2000",
    "deposit_percent": "50",
    "free_storage_days": "30",
    "storage_fee_cents_per_day": "250",
    "disposal_after_days": "180",
    "disposal_min_warnings": "3",
    "claim_cap_multiplier": "10",
    "gift_card_expiry_days": "365",
    "regulation_min_test_days": "3",
    "regulation_rate_tolerance_sec": "30",
    "regulation_max_beat_error_ms": "50",
    "regulation_min_amplitude_deg": "180",
    "appraisal_warn_days": "30",
    "insurance_warn_days": "30",
    "timezone": "UTC",
}
STRING_SETTINGS = ("shop_name", "currency", "timezone")

MAX_CENTS = 10 ** 12
MAX_QUANTITY = 10 ** 6

_EMAIL_RE = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")
_CURRENCY_RE = re.compile(r"^[A-Z]{3}$")
_CODE_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$")
_PHOTO_RE = re.compile(r"^[^/\\:*?\"<>|]+\.(jpg|jpeg|png|webp|heic)$",
                       re.IGNORECASE)


def require_int(value, field, minimum=None, maximum=None):
    """Strict int: booleans and floats (incl. NaN/Infinity) rejected."""
    if isinstance(value, bool) or not isinstance(value, int):
        raise ValidationError(f"{field} must be an integer")
    if minimum is not None and value < minimum:
        raise ValidationError(f"{field} must be at least {minimum}")
    if maximum is not None and value > maximum:
        raise ValidationError(f"{field} must be at most {maximum}")
    return value


def require_cents(value, field="amount_cents", minimum=0):
    return require_int(value, field, minimum, MAX_CENTS)


def require_text(value, field, required=True, max_len=500):
    if value is None:
        value = ""
    if not isinstance(value, str):
        raise ValidationError(f"{field} must be text")
    value = value.strip()
    if required and not value:
        raise ValidationError(f"{field} is required")
    if len(value) > max_len:
        raise ValidationError(f"{field} is too long")
    return value


def optional_text(value, field, max_len=2000):
    return require_text(value, field, required=False, max_len=max_len)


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


def validate_phone(value, field="phone"):
    value = optional_text(value, field, 40)
    if value:
        digits = re.sub(r"\D", "", value)
        if not (5 <= len(digits) <= 15) or \
                re.search(r"[A-Za-z]", value):
            raise ValidationError(f"{field} is not a valid phone number")
    return value


def normalize_phone(value):
    """Digits-only phone identity for uniqueness checks, so
    '555-0141', '5550141' and '+1 (555) 0141' are one contact.

    A leading international ``00`` is dropped, and a leading
    country ``1`` is dropped both from an 11-digit number
    (1 + area code + local) and from an 8-digit number
    (1 + 7-digit local, as in '+1 (555) 0141').
    """
    digits = re.sub(r"\D", "", value or "")
    if digits.startswith("00") and len(digits) > 2:
        digits = digits[2:]
    if len(digits) in (8, 11) and digits.startswith("1"):
        digits = digits[1:]
    return digits


def _parse_phone(value):
    """Split a phone spelling into (class, digits).

    The class is ``"nanp"`` for US/CA numbers -- an explicit
    ``+1``/``001`` country code, a domestic ``1-`` prefix, or
    no country code at all on a number of at most ten digits
    -- ``"intl"`` for any other explicit country code (digits
    keep the country code), and ``"domestic"`` for longer
    numbers written without a country code (e.g. a trunk-0
    national form), which only ever match themselves exactly.
    """
    text = str(value or "").strip()
    digits = re.sub(r"\D", "", text)
    if not digits:
        return "", ""
    if text.startswith("+") or digits.startswith("00"):
        if digits.startswith("00"):
            digits = digits[2:]
        if digits.startswith("1") and len(digits) in (8, 11):
            return "nanp", digits[1:]
        return "intl", digits
    if len(digits) == 11 and digits.startswith("1"):
        return "nanp", digits[1:]
    if len(digits) <= 10:
        return "nanp", digits
    return "domestic", digits


def phones_match(left, right):
    """True when two phone spellings are the same contact.

    Local/last-10 matching applies only inside the US/CA
    class (explicit ``+1`` or no country code): a bare 7-digit
    local number matches the last seven digits of a longer
    NANP number (so '555-0141' collides with '800-555-0141'
    and with '+1 (555) 0141'), while two full NANP numbers
    that merely share a local part under different area codes
    do not collide. Numbers carrying distinct explicit
    country codes never collide, however many trailing digits
    they share ('+44 20 7946 0958' is not '+1 207-946-0958'
    and not '+49 20 7946 0958'); within one explicit country
    code the trunk-0 spelling ('+44 020 ...') still matches
    the plain national form ('+44 20 ...').
    """
    class_a, a = _parse_phone(left)
    class_b, b = _parse_phone(right)
    if not a or not b or class_a != class_b:
        return False
    if a == b:
        return True
    if class_a == "nanp":
        if len(a) == 7 and len(b) > 7 and b.endswith(a):
            return True
        if len(b) == 7 and len(a) > 7 and a.endswith(b):
            return True
        return False
    if class_a == "intl":
        # Same explicit country code, one spelling carrying
        # the domestic trunk 0 after it. Country codes are
        # 1-3 digits; try each split and require the code
        # itself to be identical.
        for split in (1, 2, 3):
            if a[:split] != b[:split]:
                continue
            rest_a, rest_b = a[split:], b[split:]
            if rest_a == "0" + rest_b or rest_b == "0" + rest_a:
                return True
    return False


def normalize_serial(value):
    """Serial/marking identity: alphanumerics only, case-folded."""
    return re.sub(r"[^A-Za-z0-9]", "", value or "").upper()


# ISO 4217 alphabetic codes for circulating currencies. A
# made-up code (ZZZ) or the no-currency code (XXX) is not money
# a studio can charge in, so it is rejected rather than stored.
ISO_CURRENCIES = frozenset(
    "AED AFN ALL AMD ANG AOA ARS AUD AWG AZN BAM BBD BDT BGN BHD "
    "BIF BMD BND BOB BRL BSD BTN BWP BYN BZD CAD CDF CHF CLP CNY "
    "COP CRC CUP CVE CZK DJF DKK DOP DZD EGP ERN ETB EUR FJD FKP "
    "GBP GEL GHS GIP GMD GNF GTQ GYD HKD HNL HTG HUF IDR ILS INR "
    "IQD IRR ISK JMD JOD JPY KES KGS KHR KMF KPW KRW KWD KYD KZT "
    "LAK LBP LKR LRD LSL LYD MAD MDL MGA MKD MMK MNT MOP MRU MUR "
    "MVR MWK MXN MYR MZN NAD NGN NIO NOK NPR NZD OMR PAB PEN PGK "
    "PHP PKR PLN PYG QAR RON RSD RUB RWF SAR SBD SCR SDG SEK SGD "
    "SHP SLE SLL SOS SRD SSP STN SVC SYP SZL THB TJS TMT TND TOP "
    "TRY TTD TWD TZS UAH UGX USD UYU UZS VES VND VUV WST XAF XCD "
    "XOF XPF YER ZAR ZMW ZWL".split())


def validate_currency(value, field="currency"):
    value = require_text(value, field, max_len=3).upper()
    if not _CURRENCY_RE.match(value) or \
            value not in ISO_CURRENCIES:
        raise ValidationError(
            f"{field} must be an ISO 4217 currency code")
    return value


def validate_code(value, field="code"):
    value = require_text(value, field, max_len=64)
    if not _CODE_RE.match(value):
        raise ValidationError(
            f"{field} may contain letters, digits, '.', '_' and '-'")
    return value


def validate_photo_refs(value, field="photo_refs"):
    """Photos are filename references only, never paths or URLs."""
    if value is None:
        return ""
    if isinstance(value, (list, tuple)):
        parts = [require_text(v, field, max_len=200) for v in value]
    elif isinstance(value, str):
        parts = [p.strip() for p in value.split(",") if p.strip()]
    else:
        raise ValidationError(f"{field} must be a list of filenames")
    for part in parts:
        if not _PHOTO_RE.match(part):
            raise ValidationError(
                f"{field} entries must be image filenames like "
                f"'front.jpg', got {part!r}")
    if len(parts) > 50:
        raise ValidationError(f"{field} allows at most 50 photos")
    return ",".join(parts)


def parse_date(value, field="date"):
    if isinstance(value, date) and not isinstance(value, datetime):
        return value
    if not isinstance(value, str):
        raise ValidationError(f"{field} must be an ISO date YYYY-MM-DD")
    try:
        return date.fromisoformat(value.strip())
    except ValueError:
        raise ValidationError(f"{field} must be an ISO date YYYY-MM-DD")


def optional_date(value, field):
    if value in (None, ""):
        return ""
    return parse_date(value, field).isoformat()


def parse_timestamp(value, field="timestamp", tz=None):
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


def shop_timezone(name):
    try:
        return ZoneInfo(name or "UTC")
    except Exception:
        raise ValidationError(f"unknown timezone {name!r}")


def validate_timezone(name):
    name = require_text(name, "timezone", max_len=64)
    shop_timezone(name)
    return name


def bps_of(amount_cents, bps):
    """amount * bps / 10000, rounded half up, integer math only."""
    sign = -1 if amount_cents < 0 else 1
    return sign * ((abs(amount_cents) * bps + 5000) // 10000)


def percent_of(amount_cents, percent):
    return (amount_cents * percent + 99) // 100 if amount_cents else 0


def format_money(cents, currency="USD"):
    if isinstance(cents, bool) or not isinstance(cents, int):
        raise ValidationError("cents must be an integer")
    sign = "-" if cents < 0 else ""
    cents = abs(cents)
    if currency in ZERO_DECIMAL_CURRENCIES:
        return f"{sign}{cents} {currency}"
    return f"{sign}{cents // 100}.{cents % 100:02d} {currency}"


def check_no_unknown(fields, allowed, what="fields"):
    unknown = sorted(set(fields) - set(allowed))
    if unknown:
        raise ValidationError(
            f"unknown {what}: {', '.join(unknown)}")


def reject_non_finite(value, field):
    if isinstance(value, float) and not math.isfinite(value):
        raise ValidationError(f"{field} must be finite")
    return value


def add_days(iso_day, days):
    return (parse_date(iso_day) + timedelta(days=days)).isoformat()
