"""Pure domain rules for MusicDesk Pro.

Money is always integer cents. Dates are ISO ``YYYY-MM-DD`` and
datetimes ISO ``YYYY-MM-DDTHH:MM:SS`` (naive local time, the way a
single studio actually schedules). No floats anywhere near money:
payroll and per-lesson values use integer round-half-up division.
"""
from __future__ import annotations

import re
from datetime import date, datetime, time, timedelta

from .errors import ValidationError

STUDENT_STATUSES = ("active", "paused", "left")
LEVELS = ("beginner", "elementary", "intermediate", "advanced",
          "exam_prep", "professional")
PLAN_KINDS = ("monthly", "pack", "trial", "term")
ENROLLMENT_STATUSES = ("active", "paused", "expired", "cancelled",
                       "completed")
LESSON_KINDS = ("private", "group", "makeup", "trial", "workshop")
LESSON_STATUSES = ("scheduled", "completed", "cancelled_student",
                   "cancelled_teacher", "cancelled_school")
ATTENDANCE_STATUSES = ("pending", "present", "absent", "late", "excused",
                       "cancelled")
PAYMENT_METHODS = ("cash", "card", "bank_transfer", "check", "app",
                   "other")
INVOICE_KINDS = ("tuition", "retail", "rental", "fee", "other")
INVOICE_STATUSES = ("open", "paid", "void")
PAYMENT_KINDS = ("payment", "refund", "deposit_received",
                 "deposit_refund", "deposit_applied")
SETTLEMENTS = ("", "excused_makeup", "excused_released",
               "excused_no_credit", "cancelled_makeup",
               "cancelled_released", "cancelled_refunded",
               "cancelled_consumed", "cancelled_no_credit")
INSTRUMENT_STATUSES = ("available", "rented", "maintenance", "retired")
RENTAL_STATUSES = ("active", "returned", "cancelled")
MAKEUP_STATUSES = ("available", "used", "expired", "void")
WEEKDAY_NAMES = ("monday", "tuesday", "wednesday", "thursday",
                 "friday", "saturday", "sunday")

DEFAULT_SETTINGS = {
    "school_name": "MusicDesk Studio",
    "open_time": "08:00",
    "close_time": "21:00",
    "free_cancel_hours": "24",
    "late_cancel_fee_cents": "0",
    "late_cancel_consumes_credit": "1",
    "makeup_expiry_days": "60",
    "rental_late_fee_cents_per_day": "500",
    "currency": "",
}

_EMAIL_RE = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")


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
    """Pay for one lesson: minutes at an hourly rate, rounded half-up
    to whole cents per lesson so payroll lines always add up."""
    require_nonnegative_int(minutes, "minutes")
    require_nonnegative_int(hourly_rate_cents, "hourly_rate_cents")
    return round_half_up_div(minutes * hourly_rate_cents, 60)


def per_lesson_value_cents(price_cents, credits_total):
    """Earned value of one credit from a plan price."""
    require_nonnegative_int(price_cents, "price_cents")
    require_positive_int(credits_total, "credits_total")
    return round_half_up_div(price_cents, credits_total)


def percent_x100(part, whole):
    """Percentage times 100 as an integer (e.g. 4250 == 42.50%)."""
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
    if isinstance(value, bool) or not isinstance(value, int):
        raise ValidationError(f"{field} must be an integer.")
    return value


def require_nonnegative_int(value, field):
    require_int(value, field)
    if value < 0:
        raise ValidationError(f"{field} must not be negative.")
    return value


def require_positive_int(value, field):
    require_int(value, field)
    if value <= 0:
        raise ValidationError(f"{field} must be positive.")
    return value


def require_choice(value, choices, field):
    text = require_text(value, field).lower()
    if text not in choices:
        raise ValidationError(
            f"{field} must be one of: {', '.join(choices)}.")
    return text


def validate_email(value, field="email"):
    text = optional_text(value, field, 320)
    if text and not _EMAIL_RE.match(text):
        raise ValidationError(f"{field} is not a valid email address.")
    return text


def normalize_instrument(value, field="instrument"):
    return require_text(value, field, 80).lower()


def normalize_instruments(values):
    """Accept a list or comma string; return a clean lowercase list."""
    if values is None:
        return []
    if isinstance(values, str):
        parts = values.split(",")
    else:
        parts = list(values)
    result = []
    for part in parts:
        name = str(part).strip().lower()
        if name and name not in result:
            result.append(name)
    return result


# ------------------------------------------------------------------- dates
def parse_date(value, field="date"):
    if isinstance(value, datetime):
        return value.date()
    if isinstance(value, date):
        return value
    text = require_text(value, field, 30)
    try:
        return date.fromisoformat(text)
    except ValueError:
        raise ValidationError(
            f"{field} must be an ISO date (YYYY-MM-DD): {text!r}")


def parse_datetime(value, field="datetime"):
    """Parse an ISO datetime into naive *local* time.

    An explicit UTC offset is converted to local time first (never
    silently stripped). A date-only string parses as midnight here
    for range queries; lesson entry points reject date-only starts
    via :func:`require_lesson_datetime`.
    """
    if isinstance(value, datetime):
        parsed = value
    else:
        text = require_text(value, field, 40).replace(" ", "T")
        try:
            parsed = datetime.fromisoformat(text)
        except ValueError:
            raise ValidationError(
                f"{field} must be an ISO datetime "
                f"(YYYY-MM-DDTHH:MM): {value!r}")
    if parsed.tzinfo is not None:
        parsed = parsed.astimezone().replace(tzinfo=None)
    return parsed.replace(microsecond=0)


def require_lesson_datetime(value, field="starts_at"):
    """A lesson/cancellation time must carry a time of day."""
    if isinstance(value, datetime):
        return parse_datetime(value, field)
    text = require_text(value, field, 40)
    if "T" not in text and " " not in text.strip():
        raise ValidationError(
            f"{field} must include a time of day "
            f"(YYYY-MM-DDTHH:MM), not a date only: {value!r}")
    return parse_datetime(text, field)


def parse_time(value, field="time"):
    if isinstance(value, time):
        return value.replace(second=0, microsecond=0)
    text = require_text(value, field, 10)
    try:
        parsed = time.fromisoformat(text)
    except ValueError:
        raise ValidationError(f"{field} must be HH:MM: {text!r}")
    return parsed.replace(second=0, microsecond=0)


def iso_date(value):
    return parse_date(value).isoformat()


def iso_dt(value):
    return parse_datetime(value).isoformat(timespec="seconds")


def minutes_between(starts_at, ends_at):
    delta = parse_datetime(ends_at) - parse_datetime(starts_at)
    return int(delta.total_seconds() // 60)


def overlaps(a_start, a_end, b_start, b_end):
    """Half-open overlap: back-to-back lessons do not conflict."""
    return (parse_datetime(a_start) < parse_datetime(b_end)
            and parse_datetime(b_start) < parse_datetime(a_end))


def add_days(day, days):
    return parse_date(day) + timedelta(days=int(days))


def weekday_index(value):
    """0=Monday .. 6=Sunday, from an int or an English weekday name."""
    if isinstance(value, bool):
        raise ValidationError("weekday must be 0-6 or a weekday name.")
    if isinstance(value, int):
        if 0 <= value <= 6:
            return value
        raise ValidationError("weekday must be between 0 and 6.")
    name = require_text(value, "weekday", 20).lower()
    if name in WEEKDAY_NAMES:
        return WEEKDAY_NAMES.index(name)
    raise ValidationError(
        f"weekday must be 0-6 or one of: {', '.join(WEEKDAY_NAMES)}.")


# ----------------------------------------------------------- lesson policy
def cancellation_outcome(starts_at, cancelled_at, cancelled_by,
                         free_cancel_hours):
    """Classify a cancellation.

    Returns a dict: timely (bool), grants_makeup, consumes_credit,
    charges_fee. Teacher/school cancellations always grant a make-up
    credit and never charge the student. A student cancellation at or
    before the free window grants a make-up credit; inside the window
    it consumes the credit and may charge the configured fee.
    """
    by = require_choice(cancelled_by,
                        ("student", "teacher", "school"), "cancelled_by")
    require_nonnegative_int(free_cancel_hours, "free_cancel_hours")
    start = parse_datetime(starts_at, "starts_at")
    when = parse_datetime(cancelled_at, "cancelled_at")
    if by in ("teacher", "school"):
        return {"cancelled_by": by, "timely": True,
                "grants_makeup": True, "consumes_credit": False,
                "charges_fee": False}
    deadline = start - timedelta(hours=free_cancel_hours)
    timely = when <= deadline
    return {"cancelled_by": by, "timely": timely,
            "grants_makeup": timely, "consumes_credit": not timely,
            "charges_fee": not timely}


def within_working_hours(starts_at, ends_at, open_time, close_time):
    start = parse_datetime(starts_at)
    end = parse_datetime(ends_at)
    if start.date() != end.date():
        return False
    return (start.time() >= parse_time(open_time, "open_time")
            and end.time() <= parse_time(close_time, "close_time")
            and end > start)


def working_minutes_per_day(open_time, close_time):
    open_t = parse_time(open_time, "open_time")
    close_t = parse_time(close_time, "close_time")
    minutes = (close_t.hour * 60 + close_t.minute) - \
        (open_t.hour * 60 + open_t.minute)
    if minutes <= 0:
        raise ValidationError("close_time must be after open_time.")
    return minutes


def rental_late_days(due_on, returned_on):
    return max(0, (parse_date(returned_on) - parse_date(due_on)).days)


def age_years(birthdate, on=None):
    born = parse_date(birthdate, "birthdate")
    ref = parse_date(on) if on else date.today()
    if ref < born:
        raise ValidationError("birthdate is in the future.")
    years = ref.year - born.year - (
        (ref.month, ref.day) < (born.month, born.day))
    return years
