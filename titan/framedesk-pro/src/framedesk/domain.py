"""Pure domain rules for FrameDesk Pro: constants, validation, geometry.

No I/O here. Money is always integer minor units (cents; never
floats); fractional percentages are basis points (bps, 10000 = 100%).
All physical dimensions are integer millimetres (mm) and areas are
integer square millimetres (mm2), so framing geometry is exact
integer arithmetic too - no float ever enters a cut list or a price.

Geometry model (documented in docs/MEETING.md): the artwork package
(artwork + mat board) sits in the frame rabbet. The mat window is
the artwork shrunk by the overlap on every side (the mat lip covers
the artwork edge). The mat outer size is the artwork plus the mat
border on every side; that outer size is also the rabbet size.
Glass and backing are cut to the rabbet size minus a total clearance
so the package drops in. The frame outer size is the rabbet size
plus the visible moulding width on every side. Moulding is cut as
four mitred pieces whose long points are the outer width (x2) and
outer height (x2); the required length adds saw kerf per cut and a
waste allowance.
"""
from __future__ import annotations

import math
import re
import unicodedata
from datetime import date, datetime, timedelta, timezone
from zoneinfo import ZoneInfo

from .errors import ValidationError

# --- Artwork registry -------------------------------------------------------
ARTWORK_MEDIA = ("oil", "acrylic", "watercolor", "gouache", "pastel",
                 "charcoal", "pencil", "ink", "print", "photograph",
                 "textile", "poster", "certificate", "mirror",
                 "object", "mixed_media", "other")
ARTWORK_STATUSES = ("with_owner", "in_studio", "for_sale", "sold",
                    "disposed", "lost")
CONDITION_GRADES = ("excellent", "good", "fair", "poor", "fragile",
                    "damaged", "unknown")

# --- Framing jobs -------------------------------------------------------------
JOB_KINDS = ("custom_frame", "reframe", "mat_only", "glass_replacement",
             "mount_only", "frame_repair", "shadow_box",
             "canvas_stretch", "conservation_mount", "installation")
JOB_STATUSES = ("intake", "design", "estimate_approved", "cutting",
                "assembly", "quality_check", "ready", "delivered",
                "on_hold", "cancelled", "unclaimed", "disposed")
# Guarded pipeline: stages may not be skipped. Cancellation only
# before cutting starts; on_hold is reachable from any active
# pre-ready stage and resumes to the stage it came from (stored on
# the job). quality_check -> assembly is the rework loop.
JOB_TRANSITIONS = {
    "intake": ("design", "on_hold", "cancelled"),
    "design": ("estimate_approved", "on_hold", "cancelled"),
    "estimate_approved": ("cutting", "on_hold", "cancelled"),
    "cutting": ("assembly", "on_hold"),
    "assembly": ("quality_check", "on_hold"),
    "quality_check": ("ready", "assembly", "on_hold"),
    "ready": ("delivered", "unclaimed"),
    "unclaimed": ("delivered", "disposed"),
    "on_hold": ("cancelled",),   # resume is a dedicated operation
    "delivered": (), "cancelled": (), "disposed": (),
}
ACTIVE_JOB_STATUSES = ("intake", "design", "estimate_approved",
                       "cutting", "assembly", "quality_check",
                       "ready", "unclaimed", "on_hold")
TERMINAL_JOB_STATUSES = ("delivered", "cancelled", "disposed")
LINE_EDITABLE_STATUSES = ("intake", "design")
HOLDABLE_STATUSES = ("intake", "design", "estimate_approved",
                     "cutting", "assembly", "quality_check")
# Kinds that must pass the quality check before they may be ready:
# everything that leaves the bench as a finished package. A pure
# installation visit produces nothing to square-check.
QC_JOB_KINDS = tuple(k for k in JOB_KINDS if k != "installation")
# Kinds whose artwork physically waits in the studio for collection
# and can therefore become unclaimed. Installation finishes on site.
PICKUP_JOB_KINDS = tuple(k for k in JOB_KINDS if k != "installation")
# Kinds that consume cut materials from stock.
CUTTING_JOB_KINDS = ("custom_frame", "reframe", "mat_only",
                     "glass_replacement", "shadow_box",
                     "conservation_mount")
GLASS_TYPES = ("none", "clear", "anti_reflective", "museum",
               "uv_protective", "acrylic", "mirror")
MAT_TYPES = ("none", "standard", "acid_free", "museum_board",
             "linen", "suede", "double", "fillet")
MOUNT_TYPES = ("hinge", "dry_mount", "float", "spacer", "sinker",
               "none")
MAX_DISCOUNT_BPS = 5000
# Disposal needs the minimum warnings on file AND a final-notice
# grace period after the most recent warning, so recording every
# warning on the disposal day can never satisfy the notice rule.
DISPOSAL_FINAL_WARNING_DAYS = 30

# --- Service catalog ----------------------------------------------------------
SERVICE_CATEGORIES = ("design", "cutting", "joining", "mounting",
                      "glazing", "finishing", "repair", "stretching",
                      "installation", "delivery", "consultation",
                      "other")
PRICE_UNITS = ("job", "hour", "visit", "item", "day")

# --- Materials inventory / retail ---------------------------------------------
INVENTORY_CATEGORIES = ("moulding", "mat_board", "glass", "backing",
                        "hardware", "framed_art", "print", "tool",
                        "consumable", "packaging", "other")
INVENTORY_UNITS = ("mm", "sheet", "piece", "set", "box")
PRICE_BASES = ("per_meter", "per_sqm", "per_sheet", "per_piece")
# Which stock unit and price basis each material category uses.
# Moulding is stocked by the millimetre and priced per metre; sheet
# goods are stocked by the sheet and priced per square metre (or per
# sheet); everything else is stocked and priced per piece.
CATEGORY_UNITS = {"moulding": ("mm",), "mat_board": ("sheet",),
                  "glass": ("sheet",), "backing": ("sheet",)}
CATEGORY_BASES = {"moulding": ("per_meter",),
                  "mat_board": ("per_sqm", "per_sheet"),
                  "glass": ("per_sqm", "per_sheet"),
                  "backing": ("per_sqm", "per_sheet")}
STOCK_REASONS = ("receive", "cut", "consume", "adjust", "retail_sale",
                 "retail_return", "damage", "count", "job_return",
                 "offcut_return")
RETAIL_SALE_STATUSES = ("completed", "partially_returned", "returned")

# --- Staff / bench --------------------------------------------------------------
STAFF_ROLES = ("master_framer", "framer", "designer", "cutter",
               "apprentice", "counter", "manager", "installer",
               "other")
ASSIGNMENT_STAGES = ("design", "cutting", "joining", "mounting",
                     "glazing", "finishing", "quality_check",
                     "delivery", "installation", "other")
ASSIGNMENT_STATUSES = ("assigned", "in_progress", "done", "cancelled")

# --- Money ------------------------------------------------------------------------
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
CLAIM_KINDS = ("damage", "loss", "glass_damage", "mat_damage",
               "frame_damage", "mount_damage", "other")
WARNING_CHANNELS = ("phone", "sms", "email", "letter", "in_person")
CUSTOMER_SOURCES = ("walk_in", "phone", "referral", "gallery",
                    "artist", "insurer", "online", "other")
EXPENSE_CATEGORIES = ("materials", "tools", "rent", "insurance",
                      "utilities", "software", "transport", "other")

SETTING_INT_BOUNDS = {
    "vat_bps": (0, 10000),
    "deposit_percent": (0, 100),
    "free_storage_days": (0, 3650),
    "storage_fee_cents_per_day": (0, 10 ** 7),
    "disposal_after_days": (1, 3650),
    "disposal_min_warnings": (1, 100),
    "claim_cap_multiplier": (0, 100),
    "gift_card_expiry_days": (1, 36500),
    "qc_max_diagonal_diff_mm": (0, 100),
    "default_mat_overlap_mm": (0, 50),
    "default_glass_clearance_mm": (0, 50),
    "default_kerf_mm": (0, 20),
    "default_waste_bps": (0, 10000),
    "insurance_warn_days": (0, 3650),
}
ZERO_DECIMAL_CURRENCIES = frozenset({
    "BIF", "CLP", "DJF", "GNF", "ISK", "JPY", "KMF", "KRW", "PYG",
    "RWF", "UGX", "VND", "VUV", "XAF", "XOF", "XPF"})

DEFAULT_SETTINGS = {
    "shop_name": "FrameDesk Pro",
    "currency": "USD",
    "vat_bps": "2000",
    "deposit_percent": "50",
    "free_storage_days": "30",
    "storage_fee_cents_per_day": "250",
    "disposal_after_days": "180",
    "disposal_min_warnings": "3",
    "claim_cap_multiplier": "10",
    "gift_card_expiry_days": "365",
    "qc_max_diagonal_diff_mm": "3",
    "default_mat_overlap_mm": "5",
    "default_glass_clearance_mm": "2",
    "default_kerf_mm": "3",
    "default_waste_bps": "1000",
    "insurance_warn_days": "30",
    "timezone": "UTC",
}
STRING_SETTINGS = ("shop_name", "currency", "timezone")

MAX_CENTS = 10 ** 12
MAX_QUANTITY = 10 ** 7
# Physical bounds: a picture frame, not a building facade.
MIN_ARTWORK_MM = 10
MAX_ARTWORK_MM = 5000
MAX_MAT_BORDER_MM = 600
MAX_MOULDING_WIDTH_MM = 400
MAX_OUTER_MM = 6000
MAX_SHEET_MM = 5000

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


def require_mm(value, field, minimum=0, maximum=MAX_OUTER_MM):
    return require_int(value, field, minimum, maximum)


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


def _fold_digits(value):
    """Fold Unicode decimal digits (Arabic-Indic, full-width, ...)
    to ASCII so the same phone number is one identity however it
    was typed."""
    folded = []
    for char in value or "":
        digit = unicodedata.decimal(char, None)
        folded.append(str(digit) if digit is not None else char)
    return "".join(folded)


def validate_phone(value, field="phone"):
    value = optional_text(value, field, 40)
    if value:
        digits = re.sub(r"\D", "", _fold_digits(value))
        if not (5 <= len(digits) <= 15) or \
                any(char.isalpha() for char in value):
            raise ValidationError(f"{field} is not a valid phone number")
    return value


def normalize_phone(value):
    """Digits-only phone identity for uniqueness checks, so
    '555-0141', '5550141', '+1 (555) 0141', '0015550141' and the
    same digits typed in Arabic-Indic numerals are one contact."""
    digits = re.sub(r"\D", "", _fold_digits(value or ""))
    # International call prefix first: 001-555-... is +1 555-...,
    # so the 00 must come off before the NANP country-code check.
    while digits.startswith("00") and len(digits) > 2:
        digits = digits[2:]
    if len(digits) == 11 and digits.startswith("1"):
        digits = digits[1:]
    return digits


def validate_currency(value, field="currency"):
    value = require_text(value, field, max_len=3).upper()
    if not _CURRENCY_RE.match(value):
        raise ValidationError(f"{field} must be a 3-letter currency code")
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
    """Ceiling percent, so a deposit due is never under-collected."""
    return (amount_cents * percent + 99) // 100 if amount_cents else 0


def ceil_div(numerator, denominator):
    if denominator <= 0:
        raise ValidationError("divisor must be positive")
    return -(-numerator // denominator)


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


# --- Framing geometry ---------------------------------------------------------

def frame_geometry(artwork_width_mm, artwork_height_mm,
                   mat_border_mm=0, moulding_width_mm=30,
                   mat_overlap_mm=5, glass_clearance_mm=2,
                   kerf_mm=3, waste_bps=1000):
    """Exact cut geometry for one framed package, integer mm/mm2.

    Returns every derived size a framer needs: mat window, mat outer
    (rabbet) size, glass/backing cut size, frame outer size, the
    four mitred moulding pieces, total moulding length including
    kerf and waste, and the material areas. Raises ValidationError
    on impossible geometry (window swallowed by the overlap, glass
    clearance larger than the package, out-of-range dimensions).
    """
    art_w = require_mm(artwork_width_mm, "artwork_width_mm",
                       MIN_ARTWORK_MM, MAX_ARTWORK_MM)
    art_h = require_mm(artwork_height_mm, "artwork_height_mm",
                       MIN_ARTWORK_MM, MAX_ARTWORK_MM)
    border = require_mm(mat_border_mm, "mat_border_mm",
                        0, MAX_MAT_BORDER_MM)
    moulding = require_mm(moulding_width_mm, "moulding_width_mm",
                          0, MAX_MOULDING_WIDTH_MM)
    overlap = require_mm(mat_overlap_mm, "mat_overlap_mm", 0, 50)
    clearance = require_mm(glass_clearance_mm, "glass_clearance_mm",
                           0, 50)
    kerf = require_mm(kerf_mm, "kerf_mm", 0, 20)
    waste = require_int(waste_bps, "waste_bps", 0, 10000)

    if border:
        window_w = art_w - 2 * overlap
        window_h = art_h - 2 * overlap
        if window_w <= 0 or window_h <= 0:
            raise ValidationError(
                "mat overlap swallows the artwork: window would be "
                f"{window_w}x{window_h}mm")
    else:
        # No mat: the full artwork shows, overlap is meaningless.
        window_w, window_h = art_w, art_h
        overlap = 0
    mat_outer_w = art_w + 2 * border
    mat_outer_h = art_h + 2 * border
    glass_w = mat_outer_w - clearance
    glass_h = mat_outer_h - clearance
    if glass_w <= 0 or glass_h <= 0:
        raise ValidationError(
            "glass clearance is larger than the package")
    outer_w = mat_outer_w + 2 * moulding
    outer_h = mat_outer_h + 2 * moulding
    if outer_w > MAX_OUTER_MM or outer_h > MAX_OUTER_MM:
        raise ValidationError(
            f"finished frame {outer_w}x{outer_h}mm exceeds the "
            f"{MAX_OUTER_MM}mm studio limit")
    pieces = [outer_w, outer_w, outer_h, outer_h]
    perimeter = 2 * (outer_w + outer_h)
    cut_length = perimeter + 4 * kerf
    required = ceil_div(cut_length * (10000 + waste), 10000)
    diagonal = math.isqrt(outer_w * outer_w + outer_h * outer_h)
    return {
        "artwork_width_mm": art_w, "artwork_height_mm": art_h,
        "mat_border_mm": border, "moulding_width_mm": moulding,
        "mat_overlap_mm": overlap,
        "glass_clearance_mm": clearance, "kerf_mm": kerf,
        "waste_bps": waste,
        "window_width_mm": window_w, "window_height_mm": window_h,
        "mat_outer_width_mm": mat_outer_w,
        "mat_outer_height_mm": mat_outer_h,
        "rabbet_width_mm": mat_outer_w,
        "rabbet_height_mm": mat_outer_h,
        "glass_width_mm": glass_w, "glass_height_mm": glass_h,
        "backing_width_mm": glass_w, "backing_height_mm": glass_h,
        "outer_width_mm": outer_w, "outer_height_mm": outer_h,
        "moulding_pieces_mm": pieces,
        "moulding_perimeter_mm": perimeter,
        "moulding_cut_length_mm": cut_length,
        "moulding_required_mm": required,
        "moulding_waste_mm": required - perimeter,
        "artwork_area_mm2": art_w * art_h,
        "window_area_mm2": window_w * window_h,
        "mat_board_area_mm2": mat_outer_w * mat_outer_h,
        "mat_visible_area_mm2": mat_outer_w * mat_outer_h
        - window_w * window_h,
        "glass_area_mm2": glass_w * glass_h,
        "backing_area_mm2": glass_w * glass_h,
        "outer_area_mm2": outer_w * outer_h,
        "diagonal_mm": diagonal,
        "aspect_ratio_bps": art_w * 10000 // art_h,
    }


def sheets_needed(piece_width_mm, piece_height_mm,
                  sheet_width_mm, sheet_height_mm):
    """Sheets of board/glass for one rectangular piece.

    The piece must fit the sheet in one orientation or rotated 90
    degrees; a piece larger than the sheet in both orientations
    cannot be cut from it at all. Returns sheet count (by area,
    at least one), waste area and utilisation in bps.
    """
    pw = require_mm(piece_width_mm, "piece_width_mm", 1, MAX_OUTER_MM)
    ph = require_mm(piece_height_mm, "piece_height_mm", 1, MAX_OUTER_MM)
    sw = require_mm(sheet_width_mm, "sheet_width_mm", 1, MAX_SHEET_MM)
    sh = require_mm(sheet_height_mm, "sheet_height_mm", 1, MAX_SHEET_MM)
    fits = (pw <= sw and ph <= sh) or (pw <= sh and ph <= sw)
    if not fits:
        raise ValidationError(
            f"piece {pw}x{ph}mm does not fit a {sw}x{sh}mm sheet "
            "in either orientation")
    piece_area = pw * ph
    sheet_area = sw * sh
    sheets = max(1, ceil_div(piece_area, sheet_area))
    waste_area = sheets * sheet_area - piece_area
    return {
        "sheets": sheets,
        "piece_area_mm2": piece_area,
        "sheet_area_mm2": sheet_area,
        "waste_area_mm2": waste_area,
        "utilization_bps": piece_area * 10000 // (sheets * sheet_area),
        "rotated": not (pw <= sw and ph <= sh),
    }


def price_material(quantity_basis_amount, price_cents, basis):
    """Price one material from its basis, rounding up to the cent.

    ``quantity_basis_amount`` is millimetres for per_meter, mm2 for
    per_sqm, and a plain count for per_sheet / per_piece.
    """
    require_int(quantity_basis_amount, "quantity", 0, 10 ** 12)
    require_cents(price_cents, "price_cents")
    require_enum(basis, "price_basis", PRICE_BASES)
    if basis == "per_meter":
        result = ceil_div(quantity_basis_amount * price_cents, 1000)
    elif basis == "per_sqm":
        result = ceil_div(quantity_basis_amount * price_cents,
                          1000000)
    else:
        result = quantity_basis_amount * price_cents
    if result > MAX_CENTS:
        raise ValidationError(
            "priced amount exceeds the maximum supported amount")
    return result


def money_product(quantity, unit_price_cents, field="line_total_cents"):
    """quantity x unit price, capped so a huge line is a clean
    ValidationError instead of a raw SQLite OverflowError."""
    total = quantity * unit_price_cents
    if total > MAX_CENTS:
        raise ValidationError(
            f"{field} exceeds the maximum supported amount")
    return total


def quote_frame(artwork_width_mm, artwork_height_mm,
                mat_border_mm=0, moulding_width_mm=30,
                mat_overlap_mm=5, glass_clearance_mm=2, kerf_mm=3,
                waste_bps=1000,
                moulding_price_per_meter_cents=0,
                mat_price_per_sqm_cents=0,
                glass_price_per_sqm_cents=0,
                backing_price_per_sqm_cents=0,
                labor_minutes=0, labor_rate_cents_per_hour=0,
                hardware_cents=0, markup_bps=0, discount_bps=0):
    """Materials + labor price for one frame, integer cents.

    Every component rounds up independently (a studio never loses a
    fraction of a cent on a cut), then markup, then discount capped
    at MAX_DISCOUNT_BPS.
    """
    geo = frame_geometry(artwork_width_mm, artwork_height_mm,
                         mat_border_mm, moulding_width_mm,
                         mat_overlap_mm, glass_clearance_mm,
                         kerf_mm, waste_bps)
    for value, field in (
            (moulding_price_per_meter_cents, "moulding_price"),
            (mat_price_per_sqm_cents, "mat_price"),
            (glass_price_per_sqm_cents, "glass_price"),
            (backing_price_per_sqm_cents, "backing_price"),
            (labor_rate_cents_per_hour, "labor_rate"),
            (hardware_cents, "hardware_cents")):
        require_cents(value, field)
    require_int(labor_minutes, "labor_minutes", 0, 100000)
    require_int(markup_bps, "markup_bps", 0, 100000)
    require_int(discount_bps, "discount_bps", 0, MAX_DISCOUNT_BPS)
    moulding_cents = price_material(
        geo["moulding_required_mm"],
        moulding_price_per_meter_cents, "per_meter") \
        if moulding_width_mm else 0
    mat_cents = price_material(geo["mat_board_area_mm2"],
                               mat_price_per_sqm_cents, "per_sqm") \
        if mat_border_mm else 0
    glass_cents = price_material(geo["glass_area_mm2"],
                                 glass_price_per_sqm_cents, "per_sqm")
    backing_cents = price_material(geo["backing_area_mm2"],
                                   backing_price_per_sqm_cents,
                                   "per_sqm")
    labor_cents = ceil_div(labor_minutes * labor_rate_cents_per_hour,
                           60)
    materials_cents = moulding_cents + mat_cents + glass_cents \
        + backing_cents + hardware_cents
    subtotal = materials_cents + labor_cents
    markup = bps_of(subtotal, markup_bps)
    discount = bps_of(subtotal + markup, discount_bps)
    if subtotal + markup > MAX_CENTS:
        raise ValidationError(
            "quoted total exceeds the maximum supported amount")
    return {
        "geometry": geo,
        "moulding_cents": moulding_cents,
        "mat_cents": mat_cents,
        "glass_cents": glass_cents,
        "backing_cents": backing_cents,
        "hardware_cents": hardware_cents,
        "materials_cents": materials_cents,
        "labor_minutes": labor_minutes,
        "labor_cents": labor_cents,
        "subtotal_cents": subtotal,
        "markup_bps": markup_bps, "markup_cents": markup,
        "discount_bps": discount_bps, "discount_cents": discount,
        "total_cents": subtotal + markup - discount,
    }


def suggest_mat_border(artwork_width_mm, artwork_height_mm,
                       style="standard"):
    """A starting mat border for the design table.

    Standard: about a fifth of the short side, clamped to a sane
    band. Wide: a third. Bottom-weighted: standard sides/top with a
    deeper bottom border, the classic optical correction.
    """
    art_w = require_mm(artwork_width_mm, "artwork_width_mm",
                       MIN_ARTWORK_MM, MAX_ARTWORK_MM)
    art_h = require_mm(artwork_height_mm, "artwork_height_mm",
                       MIN_ARTWORK_MM, MAX_ARTWORK_MM)
    require_enum(style, "style", ("standard", "wide",
                                  "bottom_weighted", "narrow"))
    short = min(art_w, art_h)
    if style == "wide":
        border = max(60, min(300, short // 3))
    elif style == "narrow":
        border = max(25, min(80, short // 8))
    else:
        border = max(40, min(200, short // 5))
    bottom = border + border // 4 if style == "bottom_weighted" \
        else border
    return {
        "style": style,
        "border_mm": border,
        "top_mm": border, "left_mm": border, "right_mm": border,
        "bottom_mm": bottom,
        "outer_width_mm": art_w + 2 * border,
        "outer_height_mm": art_h + border + bottom,
    }


# Common ready-made frame sizes (mm), smallest first.
STANDARD_SIZES_MM = (
    ("4x6in", 102, 152), ("5x7in", 127, 178), ("8x10in", 203, 254),
    ("A4", 210, 297), ("11x14in", 279, 356), ("A3", 297, 420),
    ("16x20in", 406, 508), ("A2", 420, 594), ("18x24in", 457, 610),
    ("A1", 594, 841), ("24x36in", 610, 914), ("A0", 841, 1189),
)


def standard_size_fit(width_mm, height_mm):
    """Smallest standard size the piece fits (rotation allowed)."""
    w = require_mm(width_mm, "width_mm", 1, MAX_OUTER_MM)
    h = require_mm(height_mm, "height_mm", 1, MAX_OUTER_MM)
    for name, sw, sh in STANDARD_SIZES_MM:
        if (w <= sw and h <= sh) or (w <= sh and h <= sw):
            return {"name": name, "width_mm": sw, "height_mm": sh,
                    "fits": True,
                    "rotated": not (w <= sw and h <= sh),
                    "waste_area_mm2": sw * sh - w * h}
    return {"name": "", "width_mm": 0, "height_mm": 0, "fits": False,
            "rotated": False, "waste_area_mm2": 0}
