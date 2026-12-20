"""Pure domain rules for DojoDesk Pro (no I/O).

Conventions
-----------
* Money is always integer cents. Floats are never accepted for money.
* Datetimes are stored as naive UTC ISO strings. Aware datetimes passed
  in are converted to UTC and made naive; naive datetimes are taken to
  already be UTC. Dates are ISO ``YYYY-MM-DD``.
* Belt ranks form one ordered ladder shared by all disciplines; a
  student's rank in a discipline is tracked per student record (one
  primary discipline per record).
"""
from __future__ import annotations

import re
from datetime import date, datetime, time, timedelta, timezone

from .errors import ValidationError

DISCIPLINES = (
    "karate", "judo", "bjj", "taekwondo", "muay-thai", "boxing",
    "mma", "kung-fu",
)

# Ordered belt ladder, lowest first.
RANKS = (
    "white", "yellow", "orange", "green", "blue", "purple", "brown",
    "black-1dan", "black-2dan", "black-3dan", "black-4dan",
    "black-5dan",
)

SURFACES = ("tatami", "mats", "padded", "wood", "ring", "cage",
            "concrete")

# Surfaces acceptable for each activity flag.
THROW_SURFACES = frozenset({"tatami", "mats"})
GRAPPLING_SURFACES = frozenset({"tatami", "mats", "padded", "cage"})
SPARRING_SURFACES = frozenset({"tatami", "mats", "padded", "ring",
                               "cage"})
WEAPONS_SURFACES = frozenset({"tatami", "mats", "padded", "wood"})
STRIKING_SURFACES = frozenset({"tatami", "mats", "padded", "wood",
                               "ring", "cage"})

CERT_TYPES = ("first-aid", "coaching", "weapons", "referee",
              "safeguarding", "other")

WEEKDAYS = ("monday", "tuesday", "wednesday", "thursday", "friday",
            "saturday", "sunday")

DEFAULT_SETTINGS = {
    "business_name": "DojoDesk Pro Dojo",
    "currency": "USD",
    "vat_bps": "0",
    "cancellation_hours": "24",
    "late_cancel_credit_forfeit": "1",
    "no_show_fee_cents": "0",
    "grading_min_classes": "20",
    "grading_min_days_in_grade": "90",
    "minor_age": "18",
}

# Sanity caps: no legitimate dojo amount/qty approaches these, and
# they keep every value far inside SQLite's 64-bit INTEGER.
MAX_MONEY_CENTS = 10 ** 12
MAX_QTY = 10 ** 6
MAX_STOCK = 10 ** 9
MAX_CREDITS = 100000

_EMAIL_RE = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")
_TIME_RE = re.compile(r"^([01]\d|2[0-3]):[0-5]\d$")


def rank_index(rank):
    """Position of *rank* on the ladder; ValidationError if unknown."""
    if rank not in RANKS:
        raise ValidationError(f"unknown belt rank: {rank!r}")
    return RANKS.index(rank)


def next_rank(rank):
    """Rank after *rank*, or None at the top of the ladder."""
    idx = rank_index(rank)
    return RANKS[idx + 1] if idx + 1 < len(RANKS) else None


def rank_at_least(rank, minimum):
    if not minimum:
        return True
    return rank_index(rank) >= rank_index(minimum)


def require_int(value, field, minimum=None, maximum=None):
    """Return *value* if it is a true int (bool rejected) in range."""
    if isinstance(value, bool) or not isinstance(value, int):
        raise ValidationError(f"{field} must be an integer")
    if minimum is not None and value < minimum:
        raise ValidationError(f"{field} must be >= {minimum}")
    if maximum is not None and value > maximum:
        raise ValidationError(f"{field} must be <= {maximum}")
    return value


def require_money(value, field="amount_cents", allow_zero=True):
    return require_int(value, field, minimum=0 if allow_zero else 1,
                       maximum=MAX_MONEY_CENTS)


def require_str(value, field, allow_empty=False, max_len=500):
    if not isinstance(value, str):
        raise ValidationError(f"{field} must be a string")
    value = value.strip()
    if not value and not allow_empty:
        raise ValidationError(f"{field} must not be empty")
    if len(value) > max_len:
        raise ValidationError(f"{field} is too long")
    return value


def require_bool(value, field):
    if not isinstance(value, bool):
        raise ValidationError(f"{field} must be a boolean")
    return value


def validate_email(value, field="email"):
    value = require_str(value, field, allow_empty=True, max_len=254)
    if value and not _EMAIL_RE.match(value):
        raise ValidationError(f"{field} is not a valid email address")
    return value


def parse_date(value, field="date"):
    """Parse an ISO date (or date object) -> date."""
    if isinstance(value, datetime):
        raise ValidationError(f"{field} must be a date, not datetime")
    if isinstance(value, date):
        return value
    if not isinstance(value, str) or not value.strip():
        raise ValidationError(f"{field} must be an ISO date string")
    text = value.strip()
    if not re.fullmatch(r"\d{4}-\d{2}-\d{2}", text):
        raise ValidationError(
            f"{field} must be a canonical ISO date (YYYY-MM-DD): "
            f"{value!r}")
    try:
        return date.fromisoformat(text)
    except ValueError:
        raise ValidationError(f"{field} is not a valid ISO date: "
                              f"{value!r}") from None


def parse_datetime(value, field="datetime"):
    """Parse ISO datetime -> naive UTC datetime (see module doc)."""
    if isinstance(value, datetime):
        dt = value
    elif isinstance(value, str) and value.strip():
        text = value.strip().replace("Z", "+00:00")
        try:
            dt = datetime.fromisoformat(text)
        except ValueError:
            raise ValidationError(
                f"{field} is not a valid ISO datetime: {value!r}"
            ) from None
    else:
        raise ValidationError(f"{field} must be an ISO datetime string")
    if dt.tzinfo is not None:
        dt = dt.astimezone(timezone.utc).replace(tzinfo=None)
    return dt


def parse_time(value, field="time"):
    if isinstance(value, time):
        return value
    if not isinstance(value, str) or not _TIME_RE.match(value.strip()):
        raise ValidationError(f"{field} must be HH:MM (24h)")
    hh, mm = value.strip().split(":")
    return time(int(hh), int(mm))


def age_on(dob, on):
    """Whole years of age of someone born *dob* on date *on*."""
    dob = parse_date(dob, "date_of_birth")
    on = parse_date(on, "on")
    if on < dob:
        raise ValidationError("date is before date of birth")
    years = on.year - dob.year
    if (on.month, on.day) < (dob.month, dob.day):
        years -= 1
    return years


def tax_cents(subtotal_cents, vat_bps):
    """VAT on a subtotal, half-up, integer cents only."""
    require_money(subtotal_cents, "subtotal_cents")
    require_int(vat_bps, "vat_bps", minimum=0, maximum=10000)
    return (subtotal_cents * vat_bps + 5000) // 10000


def format_cents(cents, currency="USD"):
    require_int(cents, "cents")
    sign = "-" if cents < 0 else ""
    cents = abs(cents)
    return f"{sign}{currency} {cents // 100}.{cents % 100:02d}"


def cancellation_outcome(hours_before, cancellation_hours,
                         forfeit_late=True):
    """Return dict describing a cancellation at *hours_before* start.

    On time (>= policy window): credits refunded, no fee. Late:
    credits forfeited when policy says so. After start: treated as
    no-show territory (no refund).
    """
    if isinstance(hours_before, bool) or not isinstance(
            hours_before, (int, float)):
        raise ValidationError("hours_before must be a number")
    require_int(cancellation_hours, "cancellation_hours", minimum=0)
    if hours_before < 0:
        return {"timing": "after_start", "refund_credits": False,
                "fee_applies": True}
    if hours_before >= cancellation_hours:
        return {"timing": "on_time", "refund_credits": True,
                "fee_applies": False}
    return {"timing": "late",
            "refund_credits": not forfeit_late,
            "fee_applies": True}


def surface_ok(surface, *, is_sparring=False, is_weapons=False,
               is_throws=False, is_grappling=False):
    """True if *surface* is safe for the flagged activities."""
    if surface not in SURFACES:
        raise ValidationError(f"unknown surface: {surface!r}")
    if is_throws and surface not in THROW_SURFACES:
        return False
    if is_grappling and surface not in GRAPPLING_SURFACES:
        return False
    if is_sparring and surface not in SPARRING_SURFACES:
        return False
    if is_weapons and surface not in WEAPONS_SURFACES:
        return False
    if surface == "concrete" and (is_sparring or is_weapons
                                  or is_throws or is_grappling):
        return False
    return True


def grading_eligible(classes_attended, days_in_grade, min_classes,
                     min_days):
    """Pure eligibility check -> (bool, [reasons])."""
    require_int(classes_attended, "classes_attended", minimum=0)
    require_int(days_in_grade, "days_in_grade", minimum=0)
    require_int(min_classes, "min_classes", minimum=0)
    require_int(min_days, "min_days", minimum=0)
    reasons = []
    if classes_attended < min_classes:
        reasons.append(
            f"needs {min_classes - classes_attended} more classes "
            f"({classes_attended}/{min_classes})")
    if days_in_grade < min_days:
        reasons.append(
            f"needs {min_days - days_in_grade} more days in grade "
            f"({days_in_grade}/{min_days})")
    return (not reasons, reasons)


def overlaps(a_start, a_end, b_start, b_end):
    """Half-open interval overlap for datetimes."""
    return a_start < b_end and b_start < a_end


def validate_availability(value):
    """Normalize {weekday: [[HH:MM, HH:MM], ...]} or raise."""
    if value is None:
        return {}
    if not isinstance(value, dict):
        raise ValidationError("availability must be an object")
    out = {}
    for day, windows in value.items():
        if day not in WEEKDAYS:
            raise ValidationError(f"unknown weekday: {day!r}")
        if not isinstance(windows, (list, tuple)):
            raise ValidationError(f"availability[{day}] must be a list")
        norm = []
        for window in windows:
            if not isinstance(window, (list, tuple)) or len(window) != 2:
                raise ValidationError(
                    "availability windows are [start, end] pairs")
            start = parse_time(window[0], "availability start")
            end = parse_time(window[1], "availability end")
            if end <= start:
                raise ValidationError(
                    "availability window end must be after start")
            norm.append([start.strftime("%H:%M"),
                         end.strftime("%H:%M")])
        out[day] = sorted(norm)
    return out


def is_available(availability, starts_at, ends_at):
    """True if [starts_at, ends_at) fits one availability window.

    Empty availability means 'no restriction recorded' -> available.
    Sessions crossing midnight are never inside a window.
    """
    if not availability:
        return True
    if starts_at.date() != ends_at.date() and not (
            ends_at.time() == time(0, 0)
            and ends_at.date() == starts_at.date() + timedelta(days=1)):
        return False
    day = WEEKDAYS[starts_at.weekday()]
    for start_s, end_s in availability.get(day, []):
        win_start = datetime.combine(starts_at.date(),
                                     parse_time(start_s))
        win_end = datetime.combine(starts_at.date(), parse_time(end_s))
        if win_start <= starts_at and ends_at <= win_end:
            return True
    return False
