"""Pure domain rules for TattooDesk Pro: constants and validation.

No I/O here. Money is always integer cents; percentages that need
fractional precision are basis points (bps, 10000 = 100%).
"""
from __future__ import annotations

import re
from datetime import date, datetime, time, timedelta

from .errors import ValidationError

TATTOO_STYLES = ("traditional", "neo-traditional", "realism", "blackwork",
                 "fine-line", "geometric", "watercolor", "japanese",
                 "tribal", "dotwork", "lettering", "cover-up")
PIERCING_TYPES = ("ear-lobe", "helix", "tragus", "conch", "daith", "rook",
                  "nostril", "septum", "eyebrow", "lip", "tongue", "navel",
                  "nipple", "surface", "dermal")
MEDICAL_FLAGS = ("keloid", "blood-thinners", "diabetes", "pregnancy",
                 "eczema", "psoriasis", "immune-suppressed", "heart-condition",
                 "epilepsy", "latex-allergy", "nickel-allergy", "hepatitis",
                 "hiv", "hemophilia", "isotretinoin", "recent-surgery")
# Flags that hard-block tattoo/piercing work until cleared by a clinician.
BLOCKING_FLAGS = frozenset({"pregnancy", "hemophilia", "isotretinoin"})
ARTIST_ROLES = ("artist", "piercer", "both")
STATION_TYPES = ("tattoo", "piercing", "consultation")
SERVICE_KINDS = ("tattoo_hourly", "tattoo_flat", "piercing", "consultation",
                 "touchup", "coverup")
PRODUCT_CATEGORIES = ("ink", "needle", "jewelry", "aftercare", "other")
JEWELRY_MATERIALS = ("titanium", "surgical-steel", "gold-14k", "gold-18k",
                     "niobium", "glass", "bioplast", "other")
APPOINTMENT_STATUSES = ("scheduled", "completed", "cancelled", "no_show")
DESIGN_STATUSES = ("not_required", "sketch", "revision", "approved")
PAYMENT_METHODS = ("cash", "card", "transfer", "gift_card", "deposit", "other")
# Methods a caller may use to bring NEW money in (invoice payment or
# deposit payment). "deposit" is deliberately excluded: applying an
# existing deposit to an invoice has its own ledger path
# (create_invoice apply_deposit), so accepting it as a payment method
# would create money from nothing.
EXTERNAL_PAYMENT_METHODS = ("cash", "card", "transfer", "gift_card", "other")
WEEKDAYS = ("monday", "tuesday", "wednesday", "thursday", "friday",
            "saturday", "sunday")

DEFAULT_SETTINGS = {
    "business_name": "TattooDesk Studio",
    "currency": "USD",
    "vat_bps": "0",
    "min_age": "18",
    "allow_minor_with_guardian": "0",
    "guardian_min_age": "16",
    "demo_seeded": "0",
    "default_deposit_percent": "30",
    "cancel_window_hours": "48",
    "late_cancel_forfeit_percent": "100",
    "no_show_forfeit_percent": "100",
    "touchup_free_days": "90",
    "consent_valid_days": "365",
    "spore_test_interval_days": "7",
    "sterilization_valid_days": "30",
    "healing_check_1_days": "14",
    "healing_check_2_days": "42",
    "quote_range_percent": "20",
    "invoice_due_days": "14",
}

# Inclusive (min, max) ranges for integer settings; shared by
# set_setting and backup-restore validation.
SETTING_INT_RANGES = {
    "vat_bps": (0, 10000), "min_age": (0, 99),
    "allow_minor_with_guardian": (0, 1), "guardian_min_age": (0, 99),
    "demo_seeded": (0, 1),
    "default_deposit_percent": (0, 100),
    "cancel_window_hours": (0, 24 * 30),
    "late_cancel_forfeit_percent": (0, 100),
    "no_show_forfeit_percent": (0, 100),
    "touchup_free_days": (0, 3650),
    "consent_valid_days": (1, 3650),
    "spore_test_interval_days": (1, 365),
    "sterilization_valid_days": (1, 365),
    "healing_check_1_days": (1, 365),
    "healing_check_2_days": (1, 365),
    "quote_range_percent": (0, 100),
    "invoice_due_days": (0, 365),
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
    return require_int(value, field, minimum=minimum, maximum=100_000_000_00)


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
            return datetime.strptime(text, fmt).replace(second=0, microsecond=0)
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


def hourly_charge(rate_cents_per_hour, minutes, min_charge_cents=0):
    require_cents(rate_cents_per_hour, "hourly_rate_cents")
    require_int(minutes, "minutes", 1, 24 * 60)
    require_cents(min_charge_cents, "min_charge_cents")
    charge = (rate_cents_per_hour * minutes + 30) // 60
    return max(charge, min_charge_cents)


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


def format_money(cents, currency="USD"):
    sign = "-" if cents < 0 else ""
    cents = abs(int(cents))
    return f"{sign}{currency} {cents // 100}.{cents % 100:02d}"


def add_days(d, days):
    return d + timedelta(days=days)


def day_bounds(d):
    return datetime.combine(d, time.min), datetime.combine(d, time.max)
