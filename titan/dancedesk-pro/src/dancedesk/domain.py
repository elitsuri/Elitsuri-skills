"""Pure domain rules for DanceDesk Pro.

Money is always integer cents. Dates are ISO ``YYYY-MM-DD`` and
datetimes ISO ``YYYY-MM-DDTHH:MM:SS`` (naive local time, the way a
single dance studio actually schedules). No floats anywhere near
money: payroll and per-class values use integer round-half-up
division.
"""
from __future__ import annotations

import re
from datetime import date, datetime, time, timedelta

from .errors import ValidationError

STUDENT_STATUSES = ("active", "paused", "left")
LEVELS = ("beginner", "elementary", "intermediate", "advanced",
          "pre_professional", "professional", "company")
STYLES = ("ballet", "pointe", "contemporary", "modern", "jazz", "tap",
          "hip_hop", "lyrical", "acro", "ballroom", "latin", "folk",
          "musical_theatre", "conditioning", "improvisation", "other")
FLOOR_TYPES = ("sprung", "marley", "wood", "laminate", "concrete", "other")
SAFE_FLOORS_FOR_BALLET = ("sprung", "marley")
PLAN_KINDS = ("monthly_unlimited", "pack", "trial", "term")
ENROLLMENT_STATUSES = ("active", "paused", "expired", "cancelled",
                       "completed")
SESSION_KINDS = ("regular", "makeup", "trial", "workshop", "rehearsal",
                 "private", "open")
SESSION_STATUSES = ("scheduled", "completed", "cancelled_studio",
                    "cancelled_instructor")
BOOKING_STATUSES = ("booked", "cancelled")
ATTENDANCE_STATUSES = ("pending", "present", "absent", "late",
                       "excused", "cancelled")
WAITLIST_STATUSES = ("waiting", "promoted", "cancelled", "expired")
MAKEUP_STATUSES = ("available", "used", "expired", "void")
PAYMENT_METHODS = ("cash", "card", "bank_transfer", "check", "app",
                   "other")
INVOICE_KINDS = ("tuition", "retail", "costume_rental", "costume_deposit",
                 "ticket", "fee", "other")
INVOICE_STATUSES = ("open", "paid", "void", "written_off")
PAYMENT_KINDS = ("payment", "refund", "deposit_received",
                 "deposit_refund", "deposit_applied")
LOAN_STATUSES = ("active", "returned", "cancelled", "lost")
TICKET_STATUSES = ("sold", "cancelled", "refunded")
WEEKDAY_NAMES = ("monday", "tuesday", "wednesday", "thursday",
                 "friday", "saturday", "sunday")
SETTINGS_KEYS = ("studio_name", "open_time", "close_time",
                 "free_cancel_hours", "late_cancel_fee_cents",
                 "makeup_expiry_days", "waiver_required",
                 "costume_late_fee_cents_per_day", "currency")

DEFAULT_SETTINGS = {
    "studio_name": "DanceDesk Studio",
    "open_time": "07:00",
    "close_time": "22:00",
    "free_cancel_hours": "12",
    "late_cancel_fee_cents": "0",
    "makeup_expiry_days": "60",
    "waiver_required": "1",
    "costume_late_fee_cents_per_day": "500",
    "currency": "",
}

_EMAIL_RE = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")
_TIME_RE = re.compile(r"^([01]\d|2[0-3]):[0-5]\d$")
_DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
_DATETIME_RE = re.compile(
    r"^\d{4}-\d{2}-\d{2}[T ]\d{2}:\d{2}(:\d{2})?$")
# Sane ceiling for every integer that reaches SQLite/money math:
# far above any real studio value, far below SQLite's int64 limit,
# so overflow values are validation errors, not tracebacks.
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


def payroll_cents(minutes, hourly_rate_cents):
    """Pay for one class: minutes at an hourly rate, rounded half-up
    to whole cents per class so payroll lines always add up."""
    require_nonnegative_int(minutes, "minutes")
    require_nonnegative_int(hourly_rate_cents, "hourly_rate_cents")
    return round_half_up_div(minutes * hourly_rate_cents, 60)


def per_class_value_cents(price_cents, credits_total):
    require_nonnegative_int(price_cents, "price_cents")
    require_positive_int(credits_total, "credits_total")
    return round_half_up_div(price_cents, credits_total)


def percent_x100(part, whole):
    """Percentage times 100 as an integer (4250 == 42.50%)."""
    if whole <= 0:
        return 0
    return round_half_up_div(part * 10000, whole)


# -------------------------------------------------------------- validation
def require_text(value, field, max_len=500):
    if value is None:
        raise ValidationError(f"{field} is required.")
    text = str(value).strip()
    if not text:
        raise ValidationError(f"{field} must not be empty.")
    if len(text) > max_len:
        raise ValidationError(f"{field} is too long (max {max_len}).")
    return text


def optional_text(value, field="text", max_len=2000):
    if value is None:
        return ""
    text = str(value).strip()
    if len(text) > max_len:
        raise ValidationError(f"{field} is too long (max {max_len}).")
    return text


def require_int(value, field):
    if isinstance(value, bool):
        raise ValidationError(f"{field} must be an integer.")
    if isinstance(value, str):
        value = value.strip()
        if not re.fullmatch(r"-?\d+", value or ""):
            raise ValidationError(f"{field} must be an integer.")
        value = int(value)
    if not isinstance(value, int):
        raise ValidationError(f"{field} must be an integer.")
    if abs(value) > MAX_INT:
        raise ValidationError(f"{field} is unrealistically large.")
    return value


def require_positive_int(value, field):
    value = require_int(value, field)
    if value <= 0:
        raise ValidationError(f"{field} must be positive.")
    return value


def require_nonnegative_int(value, field):
    value = require_int(value, field)
    if value < 0:
        raise ValidationError(f"{field} must not be negative.")
    return value


def require_bool(value, field):
    if isinstance(value, bool):
        return value
    if isinstance(value, int) and value in (0, 1):
        return bool(value)
    if isinstance(value, str) and value.strip().lower() in (
            "1", "0", "true", "false", "yes", "no"):
        return value.strip().lower() in ("1", "true", "yes")
    raise ValidationError(f"{field} must be a boolean.")


def require_choice(value, choices, field):
    text = require_text(value, field, 100).lower().replace(" ", "_") \
        .replace("-", "_")
    if text not in choices:
        raise ValidationError(
            f"{field} must be one of: {', '.join(choices)}.")
    return text


def optional_email(value, field="email"):
    text = optional_text(value, field, 254)
    if text and not _EMAIL_RE.match(text):
        raise ValidationError(f"{field} is not a valid email address.")
    return text


def normalize_styles(value, field="styles"):
    """Accept a list/tuple or comma-separated string of dance styles.
    Returns a sorted tuple of unique validated styles."""
    if value is None:
        return ()
    if isinstance(value, str):
        parts = [p for p in re.split(r"[,;]", value) if p.strip()]
    elif isinstance(value, (list, tuple, set)):
        parts = list(value)
    else:
        raise ValidationError(f"{field} must be a list of styles.")
    out = []
    for part in parts:
        style = require_choice(part, STYLES, field)
        if style not in out:
            out.append(style)
    return tuple(sorted(out))


def require_style(value, field="style"):
    return require_choice(value, STYLES, field)


def floor_is_safe_for(style, is_pointe, floor_type):
    """Pointe and ballet work needs a sprung or marley floor."""
    if is_pointe or style in ("ballet", "pointe"):
        return floor_type in SAFE_FLOORS_FOR_BALLET
    return True


# ------------------------------------------------------------------- dates
def parse_date(value, field="date"):
    if isinstance(value, datetime):
        return value.date()
    if isinstance(value, date):
        return value
    text = require_text(value, field, 30)
    if not _DATE_RE.match(text):
        raise ValidationError(
            f"{field} must be an ISO date YYYY-MM-DD.")
    try:
        return date.fromisoformat(text)
    except ValueError:
        raise ValidationError(
            f"{field} must be an ISO date YYYY-MM-DD.") from None


def parse_datetime(value, field="datetime"):
    """Naive local datetime only. Timezone offsets are rejected
    rather than silently dropped, and a bare date is not a
    datetime."""
    if isinstance(value, datetime):
        if value.tzinfo is not None:
            raise ValidationError(
                f"{field} must be naive local time (no timezone).")
        return value.replace(microsecond=0)
    text = require_text(value, field, 40)
    if not _DATETIME_RE.match(text):
        raise ValidationError(
            f"{field} must be an ISO datetime YYYY-MM-DDTHH:MM "
            "(naive local time, no timezone offset).")
    try:
        parsed = datetime.fromisoformat(text.replace(" ", "T"))
    except ValueError:
        raise ValidationError(
            f"{field} must be an ISO datetime YYYY-MM-DDTHH:MM.") from None
    return parsed.replace(microsecond=0)


def parse_time(value, field="time"):
    if isinstance(value, time):
        return value.replace(second=0, microsecond=0)
    text = require_text(value, field, 10)
    if not _TIME_RE.match(text):
        raise ValidationError(f"{field} must be HH:MM (24-hour).")
    hour, minute = text.split(":")
    return time(int(hour), int(minute))


def fmt_date(value):
    return parse_date(value).isoformat() if value else ""


def fmt_datetime(value):
    return parse_datetime(value).isoformat(timespec="seconds")


def age_on(birthdate, on_date):
    """Whole years of age on a given date."""
    born = parse_date(birthdate, "birthdate")
    on = parse_date(on_date, "on_date")
    if on < born:
        raise ValidationError("on_date is before birthdate.")
    years = on.year - born.year
    if (on.month, on.day) < (born.month, born.day):
        years -= 1
    return years


def overlaps(start_a, end_a, start_b, end_b):
    """Half-open [start, end) overlap: back-to-back classes that only
    touch at an endpoint do not conflict."""
    return start_a < end_b and start_b < end_a


def cancellation_outcome(now, starts_at, free_cancel_hours):
    """'timely' when cancelling at least free_cancel_hours before the
    class starts (boundary inclusive), otherwise 'late'."""
    hours = require_nonnegative_int(free_cancel_hours,
                                    "free_cancel_hours")
    deadline = parse_datetime(starts_at) - timedelta(hours=hours)
    return "timely" if parse_datetime(now) <= deadline else "late"


def validate_setting(key, value):
    key = require_choice(key, SETTINGS_KEYS, "setting")
    text = optional_text(value, key, 200)
    if key in ("open_time", "close_time"):
        parse_time(text, key)
    elif key in ("free_cancel_hours", "makeup_expiry_days"):
        number = require_nonnegative_int(text, key)
        limit = 24 * 366 if key == "free_cancel_hours" else 3650
        if number > limit:
            raise ValidationError(f"{key} must be at most {limit}.")
        if key == "makeup_expiry_days":
            require_positive_int(text, key)
    elif key in ("late_cancel_fee_cents",
                 "costume_late_fee_cents_per_day"):
        if require_nonnegative_int(text, key) > MAX_SETTING_CENTS:
            raise ValidationError(
                f"{key} must be at most {MAX_SETTING_CENTS}.")
    elif key == "waiver_required":
        text = "1" if require_bool(text, key) else "0"
    elif key == "studio_name":
        text = require_text(text, key, 200)
    return key, text
