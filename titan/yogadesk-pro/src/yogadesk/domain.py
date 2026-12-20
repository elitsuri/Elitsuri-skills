"""Pure domain rules for YogaDesk Pro.

Money is always integer cents; tax rates and revenue-share rates are
integer basis points (1700 == 17.00%). No float ever touches money.
Dates are ISO ``YYYY-MM-DD`` and datetimes ISO ``YYYY-MM-DDTHH:MM:SS``
(naive local time, the way a single studio actually schedules).
"""
from __future__ import annotations

import re
from datetime import date, datetime, time, timedelta

from .errors import ValidationError

MEMBER_STATUSES = ("active", "paused", "left")
LEVELS = ("beginner", "intermediate", "advanced", "all_levels")
LEVEL_RANK = {"beginner": 1, "intermediate": 2, "advanced": 3}
SPECIALTIES = (
    "hatha", "vinyasa", "yin", "restorative", "ashtanga", "kundalini",
    "hot", "prenatal", "postnatal", "aerial", "pilates_mat",
    "pilates_reformer", "meditation", "breathwork", "kids", "seniors",
    "yoga_therapy",
)
# Class types a session/workshop/private focus can carry. Most map to
# the instructor specialty of the same name; hot_yoga maps to "hot".
CLASS_TYPES = (
    "hatha", "vinyasa", "yin", "restorative", "ashtanga", "kundalini",
    "hot_yoga", "prenatal", "postnatal", "aerial", "pilates_mat",
    "pilates_reformer", "meditation", "breathwork", "kids", "seniors",
    "yoga_therapy",
)
CLASS_TYPE_SPECIALTY = {c: c for c in CLASS_TYPES}
CLASS_TYPE_SPECIALTY["hot_yoga"] = "hot"

PLAN_KINDS = ("unlimited", "pack", "intro", "drop_in")
MEMBERSHIP_STATUSES = ("active", "frozen", "expired", "cancelled",
                       "completed")
CREDIT_KINDS = ("grant", "consume", "expire", "refund", "adjust",
                "forfeit")
SESSION_STATUSES = ("scheduled", "completed", "cancelled")
BOOKING_STATUSES = ("booked", "cancelled")
ATTENDANCE_STATUSES = ("pending", "present", "absent", "late",
                       "excused", "no_show")
WAITLIST_STATUSES = ("waiting", "promoted", "cancelled", "expired")
SETTLEMENTS = ("", "attended", "excused", "excused_credit_refunded",
               "no_show", "cancelled_free", "cancelled_late",
               "studio_cancelled")
PRIVATE_STATUSES = ("scheduled", "completed", "cancelled")
WORKSHOP_STATUSES = ("scheduled", "completed", "cancelled")
TICKET_STATUSES = ("sold", "cancelled", "refunded")
RENTAL_STATUSES = ("active", "returned", "lost", "cancelled")
PROP_KINDS = ("mat", "towel", "bolster", "blanket", "strap", "blocks",
              "wheel")
PRODUCT_CATEGORIES = ("mat", "prop", "apparel", "accessory", "drink",
                      "book", "other")
PAYMENT_METHODS = ("cash", "card", "bank_transfer", "check", "app",
                   "other")
INVOICE_KINDS = ("membership", "private", "workshop", "retail",
                 "rental", "fee", "other")
INVOICE_STATUSES = ("open", "paid", "void", "written_off")
PAYMENT_KINDS = ("payment", "refund", "deposit_applied")
WEEKDAY_NAMES = ("monday", "tuesday", "wednesday", "thursday",
                 "friday", "saturday", "sunday")

SETTINGS_KEYS = (
    "studio_name", "open_time", "close_time", "free_cancel_hours",
    "late_cancel_fee_cents", "no_show_fee_cents", "booking_window_days",
    "waiver_required", "tax_rate_bps", "currency",
    "unlimited_visit_value_cents", "rental_late_fee_cents_per_day",
)
DEFAULT_SETTINGS = {
    "studio_name": "YogaDesk Studio",
    "open_time": "06:00",
    "close_time": "22:00",
    "free_cancel_hours": "8",
    "late_cancel_fee_cents": "0",
    "no_show_fee_cents": "0",
    "booking_window_days": "30",
    "waiver_required": "1",
    "tax_rate_bps": "0",
    "currency": "",
    "unlimited_visit_value_cents": "0",
    "rental_late_fee_cents_per_day": "300",
}

_EMAIL_RE = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")
_TIME_RE = re.compile(r"^([01]\d|2[0-3]):[0-5]\d$")
_DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
_DATETIME_RE = re.compile(r"^\d{4}-\d{2}-\d{2}[T ]\d{2}:\d{2}(:\d{2})?$")
MAX_INT = 10 ** 15
MAX_SETTING_CENTS = 10 ** 9


# ------------------------------------------------------------------ money
def format_cents(cents, currency=""):
    """123456 -> '1,234.56'; negative keeps its sign."""
    if isinstance(cents, bool) or not isinstance(cents, int):
        raise ValidationError("Amount must be integer cents.")
    sign = "-" if cents < 0 else ""
    whole, frac = divmod(abs(cents), 100)
    text = f"{sign}{whole:,}.{frac:02d}"
    return f"{text} {currency}".strip() if currency else text


def round_half_up_div(numerator, denominator):
    """Integer division rounding half away from zero (money-safe)."""
    if denominator <= 0:
        raise ValidationError("Denominator must be positive.")
    if numerator >= 0:
        return (2 * numerator + denominator) // (2 * denominator)
    return -round_half_up_div(-numerator, denominator)


def tax_cents(subtotal_cents, tax_rate_bps):
    """VAT/tax on a net amount, exact integer round-half-up.

    Prices in YogaDesk are net (ex-tax); the invoice adds tax on top.
    """
    require_nonnegative_int(subtotal_cents, "subtotal_cents")
    require_nonnegative_int(tax_rate_bps, "tax_rate_bps")
    if tax_rate_bps > 10000:
        raise ValidationError("tax_rate_bps cannot exceed 10000 (100%).")
    return round_half_up_div(subtotal_cents * tax_rate_bps, 10000)


def percent_of_cents(amount_cents, percent_bps):
    """A basis-point share of an amount, round-half-up to cents."""
    require_nonnegative_int(amount_cents, "amount_cents")
    require_nonnegative_int(percent_bps, "percent_bps")
    if percent_bps > 10000:
        raise ValidationError("percent_bps cannot exceed 10000 (100%).")
    return round_half_up_div(amount_cents * percent_bps, 10000)


def per_credit_value_cents(price_cents, credits_total):
    require_nonnegative_int(price_cents, "price_cents")
    require_positive_int(credits_total, "credits_total")
    return round_half_up_div(price_cents, credits_total)


def credit_value_cents(price_cents, credits_total, credit_index):
    """Value attributed to the credit_index-th (0-based) credit.

    Cumulative rounding: the values of all credits in a pack sum to
    exactly the pack price (a 101-cent 2-credit pack attributes
    51 + 50, never 51 + 51). Credits beyond the sold pack size
    (goodwill adjustments) attribute the plain average.
    """
    require_nonnegative_int(price_cents, "price_cents")
    require_positive_int(credits_total, "credits_total")
    require_nonnegative_int(credit_index, "credit_index")
    if credit_index >= credits_total:
        return per_credit_value_cents(price_cents, credits_total)
    upto = round_half_up_div(price_cents * (credit_index + 1),
                             credits_total)
    before = round_half_up_div(price_cents * credit_index,
                               credits_total)
    return upto - before


def percent_x100(part, whole):
    """Percentage times 100 as an integer (4250 == 42.50%)."""
    if whole <= 0:
        return 0
    return round_half_up_div(part * 10000, whole)


# -------------------------------------------------------------- validation
def require_text(value, field, max_len=500, allow_empty=False):
    if value is None:
        raise ValidationError(f"{field} is required.")
    if not isinstance(value, str):
        raise ValidationError(f"{field} must be text.")
    value = value.strip()
    if not value and not allow_empty:
        raise ValidationError(f"{field} must not be empty.")
    if len(value) > max_len:
        raise ValidationError(f"{field} is too long (max {max_len}).")
    return value


def optional_text(value, field, max_len=2000):
    if value is None:
        return ""
    return require_text(value, field, max_len=max_len, allow_empty=True)


def require_int(value, field):
    if isinstance(value, bool) or not isinstance(value, int):
        raise ValidationError(f"{field} must be an integer.")
    if abs(value) > MAX_INT:
        raise ValidationError(f"{field} is unreasonably large.")
    return value


def require_nonnegative_int(value, field):
    value = require_int(value, field)
    if value < 0:
        raise ValidationError(f"{field} must not be negative.")
    return value


def require_positive_int(value, field):
    value = require_int(value, field)
    if value <= 0:
        raise ValidationError(f"{field} must be positive.")
    return value


def require_bool(value, field):
    if isinstance(value, bool):
        return value
    if value in (0, 1):
        return bool(value)
    raise ValidationError(f"{field} must be true or false.")


def require_choice(value, choices, field):
    if not isinstance(value, str):
        raise ValidationError(f"{field} must be one of {choices}.")
    normalized = value.strip().lower().replace("-", "_").replace(" ", "_")
    if normalized not in choices:
        raise ValidationError(
            f"{field} must be one of {', '.join(choices)}; "
            f"got {value!r}.")
    return normalized


def optional_choice(value, choices, field):
    if value is None or (isinstance(value, str) and not value.strip()):
        return ""
    return require_choice(value, choices, field)


def validate_email(value, field="email", required=False):
    value = optional_text(value, field, max_len=254)
    if not value:
        if required:
            raise ValidationError(f"{field} is required.")
        return ""
    if not _EMAIL_RE.match(value):
        raise ValidationError(f"{field} is not a valid email address.")
    return value.lower()


def validate_phone(value, field="phone", required=False):
    value = optional_text(value, field, max_len=40)
    if not value:
        if required:
            raise ValidationError(f"{field} is required.")
        return ""
    digits = sum(ch.isdigit() for ch in value)
    if digits < 7 or any(ch.isalpha() for ch in value):
        raise ValidationError(f"{field} is not a valid phone number.")
    return value


def parse_date(value, field="date"):
    if isinstance(value, date) and not isinstance(value, datetime):
        return value
    if not isinstance(value, str) or not _DATE_RE.match(value.strip()):
        raise ValidationError(f"{field} must be a date YYYY-MM-DD.")
    try:
        return date.fromisoformat(value.strip())
    except ValueError:
        raise ValidationError(f"{field} is not a real calendar date.")


def optional_date(value, field="date"):
    if value is None or (isinstance(value, str) and not value.strip()):
        return ""
    return parse_date(value, field).isoformat()


def parse_datetime(value, field="datetime"):
    if isinstance(value, datetime):
        if value.tzinfo is not None:
            raise ValidationError(
                f"{field} must be naive local time (no timezone).")
        return value.replace(microsecond=0)
    if not isinstance(value, str) or not _DATETIME_RE.match(value.strip()):
        raise ValidationError(
            f"{field} must be YYYY-MM-DDTHH:MM (naive local time).")
    try:
        return datetime.fromisoformat(value.strip().replace(" ", "T"))
    except ValueError:
        raise ValidationError(f"{field} is not a real date/time.")


def parse_time(value, field="time"):
    if isinstance(value, time):
        return value.replace(second=0, microsecond=0)
    if not isinstance(value, str) or not _TIME_RE.match(value.strip()):
        raise ValidationError(f"{field} must be HH:MM (24-hour).")
    hour, minute = value.strip().split(":")
    return time(int(hour), int(minute))


def format_time(value):
    return value.strftime("%H:%M")


def age_on(birthdate, on_date):
    born = parse_date(birthdate, "birthdate")
    on = parse_date(on_date, "date") if not isinstance(on_date, date) \
        else on_date
    years = on.year - born.year - (
        (on.month, on.day) < (born.month, born.day))
    return years


def overlaps(start_a, end_a, start_b, end_b):
    """Half-open overlap: back-to-back classes do not conflict."""
    return start_a < end_b and start_b < end_a


def cancellation_outcome(starts_at, now, free_cancel_hours):
    """'free' when cancelling at least free_cancel_hours ahead."""
    require_nonnegative_int(free_cancel_hours, "free_cancel_hours")
    deadline = starts_at - timedelta(hours=free_cancel_hours)
    return "free" if now <= deadline else "late"


def level_allows(member_level, session_level):
    """Whether a member may book a session pitched at session_level."""
    if not session_level or session_level == "all_levels":
        return True
    if member_level == "all_levels":
        return True
    return LEVEL_RANK.get(member_level, 0) >= LEVEL_RANK[session_level]


def validate_setting(key, value):
    """Validate one setting; returns the canonical string value."""
    if key not in SETTINGS_KEYS:
        raise ValidationError(
            f"Unknown setting {key!r}. Known: {', '.join(SETTINGS_KEYS)}.")
    if key == "studio_name":
        return require_text(str(value), key, max_len=200)
    if key in ("open_time", "close_time"):
        return format_time(parse_time(str(value), key))
    if key == "currency":
        return optional_text(str(value), key, max_len=10)
    if key == "waiver_required":
        if isinstance(value, bool):
            return "1" if value else "0"
        text = str(value).strip().lower()
        if text in ("1", "true", "yes", "on"):
            return "1"
        if text in ("0", "false", "no", "off"):
            return "0"
        raise ValidationError("waiver_required must be 0 or 1.")
    # integer settings
    try:
        number = int(str(value).strip())
    except (TypeError, ValueError):
        raise ValidationError(f"{key} must be an integer.")
    bounds = {
        "free_cancel_hours": (0, 24 * 30),
        "late_cancel_fee_cents": (0, MAX_SETTING_CENTS),
        "no_show_fee_cents": (0, MAX_SETTING_CENTS),
        "booking_window_days": (1, 3650),
        "tax_rate_bps": (0, 10000),
        "unlimited_visit_value_cents": (0, MAX_SETTING_CENTS),
        "rental_late_fee_cents_per_day": (0, MAX_SETTING_CENTS),
    }
    low, high = bounds[key]
    if not low <= number <= high:
        raise ValidationError(f"{key} must be between {low} and {high}.")
    return str(number)
