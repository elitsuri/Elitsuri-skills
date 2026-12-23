"""Pure domain rules for JewelDesk Pro: constants and validation.

No I/O here. Money is always integer minor units (cents; never
floats); percentages that need fractional precision are basis points
(bps, 10000 = 100%). Dates are ISO ``YYYY-MM-DD``; timestamps are
timezone-aware ISO 8601 stored in UTC. A naive timestamp passed to
:func:`parse_timestamp` is interpreted in the timezone the caller
supplies (the service layer passes the shop timezone); with no
timezone supplied it is interpreted as UTC.

Jewellery rules encoded here: piece types, metals and purities,
repair job kinds, the guarded bench pipeline with estimate
approval and deposit gates, QC tolerances (weight variance in
milligrams, finish score, stone-count variance, sizing), exact
ring-size conversion tables, and integer metal/stone pricing.
Weights are integer milligrams; stone weights are integer
hundredths of a carat. No float ever touches money, weight or size.
"""
from __future__ import annotations

import math
import re
from datetime import date, datetime, timedelta, timezone
from zoneinfo import ZoneInfo

from .errors import ValidationError

# --- Pieces -----------------------------------------------------------------
PIECE_TYPES = ("ring", "necklace", "bracelet", "earrings", "pendant",
               "brooch", "anklet", "cufflinks", "charm", "chain",
               "bangle", "tiara", "other")
METAL_TYPES = ("gold", "silver", "platinum", "palladium",
               "titanium", "steel", "other")
# Purity labels per metal, with fineness in permille (parts per
# thousand of pure metal). Gold karats: 9k=375, 14k=585, 18k=750,
# 22k=916, 24k=999. Silver 925 sterling, 999 fine. Platinum
# 850/900/950. A purity is only valid for its metal.
PURITIES = {
    "gold": {"9k": 375, "14k": 585, "18k": 750, "22k": 916,
             "24k": 999},
    "silver": {"800": 800, "925": 925, "999": 999},
    "platinum": {"850": 850, "900": 900, "950": 950},
    "palladium": {"500": 500, "950": 950},
    "titanium": {"": 1000},
    "steel": {"": 1000},
    "other": {"": 1000},
}
PIECE_STATUSES = ("with_owner", "in_studio", "for_sale", "sold",
                  "disposed", "lost")
# Condition grades recorded at intake.
CONDITION_GRADES = ("excellent", "good", "fair", "poor",
                    "damaged", "incomplete", "unknown")
STONE_TYPES = ("diamond", "ruby", "sapphire", "emerald", "pearl",
               "opal", "amethyst", "topaz", "garnet", "peridot",
               "citrine", "aquamarine", "turquoise", "onyx",
               "cubic_zirconia", "moissanite", "other")
STONE_SETTINGS = ("prong", "bezel", "pave", "channel", "flush",
                  "tension", "halo", "cluster", "strung", "other")

# --- Repair jobs --------------------------------------------------------------
JOB_KINDS = ("ring_resize", "stone_replacement", "stone_resetting",
             "prong_retipping", "chain_repair", "clasp_replacement",
             "polishing_plating", "engraving", "restringing",
             "custom_commission", "valuation")
JOB_STATUSES = ("intake", "assessment", "estimate_approved",
                "bench_work", "quality_check", "ready", "collected",
                "on_hold", "cancelled", "unclaimed", "disposed")
# Guarded pipeline: stages may not be skipped. Cancellation only
# before bench work starts; on_hold is reachable from any active
# pre-ready stage and resumes to the stage it came from (stored on
# the job). quality_check -> bench_work is the rework loop, and it
# invalidates any earlier QC pass (qc_epoch increments).
JOB_TRANSITIONS = {
    "intake": ("assessment", "on_hold", "cancelled"),
    "assessment": ("estimate_approved", "on_hold", "cancelled"),
    "estimate_approved": ("bench_work", "on_hold", "cancelled"),
    "bench_work": ("quality_check", "on_hold"),
    "quality_check": ("ready", "bench_work", "on_hold"),
    "ready": ("collected", "unclaimed"),
    "unclaimed": ("collected", "disposed"),
    "on_hold": ("cancelled",),   # resume is a dedicated operation
    "collected": (), "cancelled": (), "disposed": (),
}
ACTIVE_JOB_STATUSES = ("intake", "assessment", "estimate_approved",
                       "bench_work", "quality_check", "ready",
                       "unclaimed", "on_hold")
TERMINAL_JOB_STATUSES = ("collected", "cancelled", "disposed")
# Materials are fitted/consumed only once bench work has
# legitimately started (estimate approved and deposit
# collected, which entering bench_work enforces) -- never in
# assessment or merely estimate_approved, and never while
# the job is on hold.
WORK_JOB_STATUSES = ("bench_work", "quality_check")
LINE_EDITABLE_STATUSES = ("intake", "assessment",
                          "estimate_approved", "bench_work")
HOLDABLE_STATUSES = ("intake", "assessment", "estimate_approved",
                     "bench_work", "quality_check")
# Kinds that must pass QC before they may be ready: bench work was
# done on the piece, so weight, stones, finish and sizing must be
# verified. A valuation touches nothing and is exempt.
QC_JOB_KINDS = tuple(k for k in JOB_KINDS if k != "valuation")
# Every kind leaves the piece in the studio for collection.
PICKUP_JOB_KINDS = JOB_KINDS
MAX_DISCOUNT_BPS = 5000
# Disposal needs the minimum warnings on file AND a final-notice
# grace period after the most recent warning, so recording every
# warning on the disposal day can never satisfy the notice rule.
DISPOSAL_FINAL_WARNING_DAYS = 30

# --- Service catalog ---------------------------------------------------------
SERVICE_CATEGORIES = ("resize", "stone_work", "prong", "chain",
                      "finishing", "engraving", "restringing",
                      "commission", "valuation", "materials",
                      "other")
PRICE_UNITS = ("job", "hour", "visit", "item", "day", "mg",
               "stone")

# --- Materials inventory / retail ---------------------------------------------
INVENTORY_CATEGORIES = ("metal_wire", "metal_sheet", "metal_grain",
                        "solder", "stone", "finding", "clasp",
                        "chain", "setting", "bead",
                        "finished_jewellery", "tool",
                        "consumable", "packaging", "other")
# "mg" quantities are integer milligrams (metal wire/sheet/solder
# by weight); the rest are counted pieces.
INVENTORY_UNITS = ("mg", "piece", "pair", "set", "box")
STOCK_REASONS = ("receive", "consume", "adjust", "retail_sale",
                 "retail_return", "damage", "count", "job_return",
                 "waste")
RETAIL_SALE_STATUSES = ("completed", "partially_returned", "returned")

# --- Staff / bench ------------------------------------------------------------
STAFF_ROLES = ("master_jeweller", "jeweller", "setter", "polisher",
               "gemmologist", "engraver", "apprentice", "counter",
               "manager", "other")
ASSIGNMENT_STAGES = ("assessment", "design", "casting", "soldering",
                     "stone_setting", "polishing", "plating",
                     "engraving", "restringing", "quality_check",
                     "finishing", "other")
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
CLAIM_KINDS = ("damage", "loss", "stone_loss", "metal_damage",
               "setting_damage", "finish_damage", "other")
WARNING_CHANNELS = ("phone", "sms", "email", "letter", "in_person")
CUSTOMER_SOURCES = ("walk_in", "phone", "referral", "estate",
                    "auction_house", "insurer", "online", "other")
EXPENSE_CATEGORIES = ("materials", "tools", "rent", "insurance",
                      "utilities", "software", "transport", "assay",
                      "other")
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
    "qc_min_checks": (0, 365),
    "qc_weight_tolerance_mg": (0, 100000),
    "qc_max_stone_variance": (0, 1000),
    "qc_min_finish_score": (0, 100),
    "appraisal_warn_days": (0, 3650),
    "insurance_warn_days": (0, 3650),
}
ZERO_DECIMAL_CURRENCIES = frozenset({
    "BIF", "CLP", "DJF", "GNF", "ISK", "JPY", "KMF", "KRW", "PYG",
    "RWF", "UGX", "VND", "VUV", "XAF", "XOF", "XPF"})

DEFAULT_SETTINGS = {
    "shop_name": "JewelDesk Pro",
    "currency": "USD",
    "vat_bps": "2000",
    "deposit_percent": "50",
    "free_storage_days": "30",
    "storage_fee_cents_per_day": "250",
    "disposal_after_days": "180",
    "disposal_min_warnings": "3",
    "claim_cap_multiplier": "10",
    "gift_card_expiry_days": "365",
    "qc_min_checks": "1",
    "qc_weight_tolerance_mg": "100",
    "qc_max_stone_variance": "0",
    "qc_min_finish_score": "80",
    "appraisal_warn_days": "30",
    "insurance_warn_days": "30",
    "timezone": "UTC",
}
STRING_SETTINGS = ("shop_name", "currency", "timezone")

MAX_CENTS = 10 ** 12
MAX_QUANTITY = 10 ** 6
MAX_WEIGHT_MG = 10 ** 7          # 10 kg, far above any piece
MAX_CARAT_HUNDREDTHS = 10 ** 6   # 10,000 carats

_EMAIL_RE = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")
_CURRENCY_RE = re.compile(r"^[A-Z]{3}$")
_CODE_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$")
_PHOTO_RE = re.compile(r"^[^/\\:*?\"<>|]+\.(jpg|jpeg|png|webp|heic)$",
                       re.IGNORECASE)


# --- Jewellery math (integer only) ---------------------------------------------
def purity_permille(metal_type, purity):
    """Fineness permille for a metal/purity pair, or raise."""
    table = PURITIES.get(metal_type)
    if table is None or purity not in table:
        raise ValidationError(
            f"purity {purity!r} is not valid for metal "
            f"{metal_type!r}")
    return table[purity]


def validate_purity(metal_type, purity):
    purity = "" if purity is None else purity
    if not isinstance(purity, str):
        raise ValidationError("purity must be text")
    purity = purity.strip().lower()
    purity_permille(metal_type, purity)
    return purity


def pure_metal_mg(weight_mg, metal_type, purity):
    """Pure-metal content of an alloy weight, in milligrams.

    Integer math, rounded half up: 4,200 mg of 18k (750 permille)
    holds exactly 3,150 mg of pure gold.
    """
    require_int(weight_mg, "weight_mg", 0, MAX_WEIGHT_MG)
    permille = purity_permille(metal_type, purity)
    return (weight_mg * permille + 500) // 1000


def metal_value_cents(weight_mg, metal_type, purity,
                      spot_cents_per_gram):
    """Metal value at a pure-metal spot price (cents per gram).

    value = pure_mg * spot / 1000, rounded half up to the cent.
    Example: 4,200 mg of 18k at 6,000 cents/g pure gold is
    3,150 mg pure, worth 3,150*6,000/1,000 = 18,900 cents.
    """
    require_cents(spot_cents_per_gram, "spot_cents_per_gram")
    pure = pure_metal_mg(weight_mg, metal_type, purity)
    value = (pure * spot_cents_per_gram + 500) // 1000
    if value > MAX_CENTS:
        raise ValidationError("metal value exceeds the maximum")
    return value


def alloy_price_cents_per_gram(metal_type, purity,
                               spot_cents_per_gram):
    """Alloy price per gram from the pure spot price, half up."""
    require_cents(spot_cents_per_gram, "spot_cents_per_gram")
    permille = purity_permille(metal_type, purity)
    return (spot_cents_per_gram * permille + 500) // 1000


def stone_price_cents(carat_hundredths, count,
                      price_cents_per_carat):
    """Stone lot price: carats * count * per-carat price, half up.

    Example: one 50-hundredth (0.50 ct) stone at 400,000
    cents/carat is exactly 200,000 cents.
    """
    require_int(carat_hundredths, "carat_hundredths", 0,
                MAX_CARAT_HUNDREDTHS)
    require_int(count, "count", 1, MAX_QUANTITY)
    require_cents(price_cents_per_carat, "price_cents_per_carat")
    value = (carat_hundredths * count * price_cents_per_carat
             + 50) // 100
    if value > MAX_CENTS:
        raise ValidationError("stone price exceeds the maximum")
    return value


# Ring sizes: exact conversion table. US size in half steps is
# stored as us_x2 (US 7 = 14). Circumference in tenths of a
# millimetre (EU size is the circumference in whole mm, rounded);
# UK sizes are letters. Values are the standard jewellers' chart:
# US 3 = 44.2 mm / UK F, each half size adds ~1.27 mm.
_RING_TABLE = [
    # us_x2, circumference_tenths_mm, uk
    (6, 442, "F"), (7, 455, "G"), (8, 468, "H"), (9, 480, "I"),
    (10, 493, "J"), (11, 506, "K"), (12, 519, "L"), (13, 531, "M"),
    (14, 544, "N"), (15, 557, "O"), (16, 570, "P"), (17, 582, "Q"),
    (18, 595, "R"), (19, 608, "S"), (20, 621, "T"), (21, 633, "U"),
    (22, 646, "V"), (23, 659, "W"), (24, 672, "X"), (25, 684, "Y"),
    (26, 697, "Z"),
]
RING_SIZES = {row[0]: {"us_x2": row[0],
                       "circumference_tenths_mm": row[1],
                       "eu": (row[1] + 5) // 10,
                       "uk": row[2]}
              for row in _RING_TABLE}


def ring_size(us_x2):
    """All size systems for a US half-size (us_x2), exact table."""
    require_int(us_x2, "ring_size_us_x2", 0, 100)
    if us_x2 not in RING_SIZES:
        raise ValidationError(
            "ring_size_us_x2 must be a US half size from 3 to 13 "
            "(us_x2 6..26), or 0 for none")
    row = RING_SIZES[us_x2]
    return {"us": (f"{us_x2 // 2}" if us_x2 % 2 == 0
                   else f"{us_x2 // 2}.5"),
            "us_x2": us_x2, "uk": row["uk"], "eu": row["eu"],
            "circumference_tenths_mm":
                row["circumference_tenths_mm"],
            "diameter_tenths_mm":
                (row["circumference_tenths_mm"] * 1000 + 1571)
                // 3142}


def ring_size_from_uk(uk):
    if not isinstance(uk, str):
        raise ValidationError("uk size must be a letter F-Z")
    letter = uk.strip().upper()
    for us_x2, row in RING_SIZES.items():
        if row["uk"] == letter:
            return ring_size(us_x2)
    raise ValidationError("uk size must be a letter F-Z")


def ring_size_from_circumference(tenths_mm):
    """Nearest table size for an inside circumference (0.1 mm)."""
    require_int(tenths_mm, "circumference_tenths_mm", 1, 10000)
    best = min(RING_SIZES.values(),
               key=lambda r: (abs(r["circumference_tenths_mm"]
                                  - tenths_mm), r["us_x2"]))
    return ring_size(best["us_x2"])


def ring_size_from_eu(eu):
    require_int(eu, "eu_size", 1, 200)
    return ring_size_from_circumference(eu * 10)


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


def normalize_marks(value):
    """Identifying-marks identity: alphanumerics only, case-folded."""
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
