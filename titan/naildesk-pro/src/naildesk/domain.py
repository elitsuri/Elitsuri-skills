"""Pure domain rules for NailDesk Pro: constants and validation.

No I/O here. Money is always integer cents; percentages that need
fractional precision are basis points (bps, 10000 = 100%).
"""
from __future__ import annotations

import re
from datetime import date, datetime, time, timedelta

from .errors import ValidationError

ALLERGENS = ("acrylate", "hema", "formaldehyde", "latex", "nickel",
             "fragrance", "acetone", "toluene", "camphor", "dbp")
MEDICAL_FLAGS = ("diabetes", "fungal-infection", "open-wounds", "pregnancy",
                 "eczema", "psoriasis", "immune-suppressed", "blood-thinners",
                 "neuropathy", "poor-circulation", "recent-surgery",
                 "nail-trauma")
# Flags that hard-refuse every hands-on service until cleared.
REFUSAL_FLAGS = frozenset({"fungal-infection", "open-wounds"})
# Flags that gate pedicures behind a recorded medical clearance.
PEDICURE_CAUTION_FLAGS = frozenset(
    {"diabetes", "neuropathy", "poor-circulation"})
NAIL_SHAPES = ("almond", "square", "squoval", "oval", "round", "coffin",
               "stiletto", "natural")
TECHNICIAN_SKILLS = ("manicure", "pedicure", "gel", "acrylic", "nail-art",
                     "removal")
STATION_TYPES = ("manicure-table", "pedicure-chair", "uv-lamp",
                 "ventilation", "consultation")
SERVICE_KINDS = ("manicure", "pedicure", "gel-polish", "acrylic-full-set",
                 "fill-in", "nail-art", "removal", "consultation")
# Chemical / enhancement kinds restricted for minors.
CHEMICAL_KINDS = frozenset({"gel-polish", "acrylic-full-set", "fill-in",
                            "removal"})
ENHANCEMENT_KINDS = frozenset({"gel-polish", "acrylic-full-set", "fill-in"})
KIND_SKILL = {"manicure": "manicure", "pedicure": "pedicure",
              "gel-polish": "gel", "acrylic-full-set": "acrylic",
              "fill-in": "acrylic", "nail-art": "nail-art",
              "removal": "removal", "consultation": ""}
KIND_STATION = {"manicure": "manicure-table", "pedicure": "pedicure-chair",
                "gel-polish": "manicure-table",
                "acrylic-full-set": "manicure-table",
                "fill-in": "manicure-table", "nail-art": "manicure-table",
                "removal": "manicure-table", "consultation": ""}
KIND_CHEMICALS = {"manicure": "", "pedicure": "",
                  "gel-polish": "hema,acrylate",
                  "acrylic-full-set": "acrylate,hema",
                  "fill-in": "acrylate,hema", "nail-art": "hema",
                  "removal": "acetone", "consultation": ""}
# Kinds cured under a UV/LED lamp.
LAMP_KINDS = frozenset({"gel-polish", "acrylic-full-set", "fill-in",
                        "nail-art"})
PRODUCT_CATEGORIES = ("gel-polish", "acrylic-powder", "acrylic-liquid",
                      "single-use", "retail", "chemical", "other")
APPOINTMENT_STATUSES = ("scheduled", "completed", "cancelled", "no-show")
WAITLIST_STATUSES = ("waiting", "offered", "booked", "expired", "cancelled")
MEMBERSHIP_STATUSES = ("active", "frozen", "exhausted", "expired",
                       "cancelled")
PAYMENT_METHODS = ("cash", "card", "transfer", "gift-card", "deposit",
                   "membership-credit", "other")
# Methods a caller may use to bring NEW money in. "deposit" and
# "membership-credit" are excluded: applying an existing deposit or a
# prepaid membership credit has its own ledger path, so accepting
# either as a payment method would create money from nothing.
EXTERNAL_PAYMENT_METHODS = ("cash", "card", "transfer", "gift-card", "other")
STERILIZATION_METHODS = ("autoclave", "chemical", "uv", "dry-heat")
MAINTENANCE_KINDS = ("lamp-bulb", "ventilation-filter", "general",
                     "pedicure-jet", "table-cleaning")
WEEKDAYS = ("monday", "tuesday", "wednesday", "thursday", "friday",
            "saturday", "sunday")

DEFAULT_SETTINGS = {
    "business_name": "NailDesk Salon",
    "currency": "USD",
    "vat_bps": "0",
    "demo_seeded": "0",
    "default_deposit_percent": "20",
    "cancel_window_hours": "24",
    "late_cancel_forfeit_percent": "100",
    "no_show_forfeit_percent": "100",
    "consent_valid_days": "365",
    "sterilization_valid_days": "1",
    "minor_enhancement_age": "16",
    "chemical_min_age": "12",
    "fill_cycle_weeks": "2",
    "invoice_due_days": "14",
    "gift_card_valid_days": "365",
    "membership_valid_days": "180",
    "lamp_bulb_max_hours": "1000",
    "filter_interval_days": "90",
}

SETTING_INT_RANGES = {
    "vat_bps": (0, 10000),
    "demo_seeded": (0, 1),
    "default_deposit_percent": (0, 100),
    "cancel_window_hours": (0, 24 * 30),
    "late_cancel_forfeit_percent": (0, 100),
    "no_show_forfeit_percent": (0, 100),
    "consent_valid_days": (1, 3650),
    "sterilization_valid_days": (1, 365),
    "minor_enhancement_age": (0, 21),
    "chemical_min_age": (0, 21),
    "fill_cycle_weeks": (1, 8),
    "invoice_due_days": (0, 365),
    "gift_card_valid_days": (0, 3650),
    "membership_valid_days": (1, 3650),
    "lamp_bulb_max_hours": (1, 100000),
    "filter_interval_days": (1, 3650),
}
SETTING_TEXT_KEYS = ("business_name", "currency")

_EMAIL_RE = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")
_TIME_RE = re.compile(r"^([01]\d|2[0-3]):[0-5]\d$")


def require_text(value, field, max_len=500):
    if not isinstance(value, str) or not value.strip():
        raise ValidationError(f"{field} is required")
    value = value.strip()
    if len(value) > max_len:
        raise ValidationError(f"{field} is too long (max {max_len})")
    return value


def optional_text(value, field, max_len=2000):
    if value is None:
        return ""
    if not isinstance(value, str):
        raise ValidationError(f"{field} must be text")
    value = value.strip()
    if len(value) > max_len:
        raise ValidationError(f"{field} is too long (max {max_len})")
    return value


def require_int(value, field, minimum=None, maximum=None):
    if isinstance(value, bool) or not isinstance(value, int):
        raise ValidationError(f"{field} must be an integer")
    if minimum is not None and value < minimum:
        raise ValidationError(f"{field} must be >= {minimum}")
    if maximum is not None and value > maximum:
        raise ValidationError(f"{field} must be <= {maximum}")
    return value


def require_cents(value, field="amount_cents", minimum=0):
    return require_int(value, field, minimum=minimum,
                       maximum=100_000_000_00)


def validate_email(value, field="email"):
    value = optional_text(value, field, 254)
    if value and not _EMAIL_RE.match(value):
        raise ValidationError(f"{field} is not a valid email address")
    return value


def validate_choice(value, choices, field):
    if value not in choices:
        raise ValidationError(
            f"{field} must be one of: {', '.join(choices)}")
    return value


def validate_csv_choices(value, choices, field):
    """Accept list or comma string; return canonical comma string."""
    if value is None:
        items = []
    elif isinstance(value, str):
        items = [p.strip() for p in value.split(",") if p.strip()]
    elif isinstance(value, (list, tuple)):
        items = [str(p).strip() for p in value if str(p).strip()]
    else:
        raise ValidationError(f"{field} must be a list or comma string")
    seen = []
    for item in items:
        validate_choice(item, choices, field)
        if item not in seen:
            seen.append(item)
    return ",".join(seen)


def split_csv(value):
    return [p for p in (value or "").split(",") if p]


def parse_date(value, field="date", required=False):
    if value in (None, ""):
        if required:
            raise ValidationError(f"{field} is required (YYYY-MM-DD)")
        return None
    if isinstance(value, datetime):
        return value.date()
    if isinstance(value, date):
        return value
    try:
        return date.fromisoformat(str(value).strip())
    except ValueError:
        raise ValidationError(f"{field} must be YYYY-MM-DD") from None


def parse_datetime(value, field="datetime"):
    if isinstance(value, datetime):
        return value.replace(second=0, microsecond=0)
    text = str(value).strip().replace("T", " ")
    for fmt in ("%Y-%m-%d %H:%M", "%Y-%m-%d %H:%M:%S"):
        try:
            return datetime.strptime(text, fmt).replace(second=0,
                                                         microsecond=0)
        except ValueError:
            continue
    raise ValidationError(f"{field} must be 'YYYY-MM-DD HH:MM'")


def age_on(dob, on):
    """Whole years of age on a date; birthday itself counts."""
    years = on.year - dob.year
    if (on.month, on.day) < (dob.month, dob.day):
        years -= 1
    return years


def overlaps(a_start, a_end, b_start, b_end):
    """Half-open overlap: back-to-back appointments do not conflict."""
    return a_start < b_end and b_start < a_end


def percent_of(cents, percent):
    """Round half up, integer math only."""
    require_cents(cents)
    require_int(percent, "percent", 0, 100)
    return (cents * percent + 50) // 100


def bps_of(cents, bps):
    require_cents(cents)
    require_int(bps, "bps", 0, 10000)
    return (cents * bps + 5000) // 10000


def vat_on(subtotal_cents, vat_bps):
    return bps_of(subtotal_cents, vat_bps)


def validate_availability(value):
    """Return {weekday: [[start,end],...]} validated and sorted."""
    if value in (None, ""):
        return {}
    if not isinstance(value, dict):
        raise ValidationError("availability must be an object by weekday")
    result = {}
    for day, windows in value.items():
        validate_choice(day, WEEKDAYS, "availability weekday")
        if not isinstance(windows, list):
            raise ValidationError(f"availability[{day}] must be a list")
        cleaned = []
        for window in windows:
            if (not isinstance(window, (list, tuple)) or len(window) != 2
                    or not _TIME_RE.match(str(window[0]))
                    or not _TIME_RE.match(str(window[1]))):
                raise ValidationError(
                    f"availability[{day}] windows must be ['HH:MM','HH:MM']")
            if window[0] >= window[1]:
                raise ValidationError(
                    f"availability[{day}] window start must precede end")
            cleaned.append([str(window[0]), str(window[1])])
        cleaned.sort()
        for prev, cur in zip(cleaned, cleaned[1:]):
            if cur[0] < prev[1]:
                raise ValidationError(
                    f"availability[{day}] windows overlap")
        if cleaned:
            result[day] = cleaned
    return result


def within_availability(availability, starts_at, ends_at):
    """Empty availability means unrestricted (documented behaviour)."""
    if not availability:
        return True
    if starts_at.date() != (ends_at - timedelta(minutes=1)).date():
        return False
    day = WEEKDAYS[starts_at.weekday()]
    start_s = starts_at.strftime("%H:%M")
    end_s = ends_at.strftime("%H:%M")
    if end_s == "00:00":
        end_s = "23:59"
    return any(w[0] <= start_s and end_s <= w[1]
               for w in availability.get(day, []))


def availability_minutes(availability, day):
    """Scheduled working minutes for one calendar day."""
    total = 0
    for start, end in (availability or {}).get(
            WEEKDAYS[day.weekday()], []):
        sh, sm = (int(p) for p in start.split(":"))
        eh, em = (int(p) for p in end.split(":"))
        total += (eh * 60 + em) - (sh * 60 + sm)
    return total


def validate_days_off(value):
    """Accept list/comma string of ISO dates; return canonical string."""
    if value in (None, ""):
        return ""
    if isinstance(value, str):
        items = [p.strip() for p in value.split(",") if p.strip()]
    elif isinstance(value, (list, tuple)):
        items = [str(p).strip() for p in value if str(p).strip()]
    else:
        raise ValidationError("days_off must be a list or comma string")
    parsed = sorted({parse_date(i, "days_off").isoformat() for i in items})
    return ",".join(parsed)


def format_money(cents, currency="USD"):
    sign = "-" if cents < 0 else ""
    cents = abs(int(cents))
    return f"{sign}{currency} {cents // 100}.{cents % 100:02d}"


def add_days(d, days):
    return d + timedelta(days=days)


def day_bounds(d):
    return datetime.combine(d, time.min), datetime.combine(d, time.max)
