"""Pure domain rules for BarberDesk Pro: constants and validation.

No I/O here. Money is always integer cents (never floats); percentages
that need fractional precision are basis points (bps, 10000 = 100%).
Timestamps are timezone-aware ISO 8601 strings; a naive timestamp given
by a caller is interpreted as shop-local wall time and stored with a
+00:00 offset so ordering stays deterministic.
"""
from __future__ import annotations

import re
from datetime import date, datetime, time, timedelta, timezone

from .errors import ValidationError

SPECIALTIES = ("fades", "beard", "hot-towel-shave", "color", "kids-cuts",
               "classic-cuts", "scissor-work", "perms", "designs",
               "grey-blending")
CHAIR_TYPES = ("standard", "shave", "wash")
SERVICE_CATEGORIES = ("cut", "beard", "shave", "color", "kids", "package",
                      "other")
PRODUCT_CATEGORIES = ("pomade", "oil", "shampoo", "conditioner", "tool",
                      "aftershave", "color-supply", "other")
APPOINTMENT_STATUSES = ("booked", "checked_in", "in_service", "completed",
                        "cancelled", "no_show")
ACTIVE_APPOINTMENT_STATUSES = ("booked", "checked_in", "in_service")
WALKIN_STATUSES = ("waiting", "called", "in_service", "done", "left")
PAYMENT_METHODS = ("cash", "card", "other", "gift_card", "client_credit",
                   "deposit")
# Methods that bring NEW money in. "deposit" and "client_credit" move
# money already held, so they have their own ledger paths and are not
# accepted as fresh payments (that would create money from nothing).
EXTERNAL_PAYMENT_METHODS = ("cash", "card", "other", "gift_card")
PLAN_TYPES = ("monthly", "pack", "family")
MEMBERSHIP_STATUSES = ("active", "frozen", "expired", "cancelled")
INVOICE_STATUSES = ("open", "paid", "void")
WEEKDAYS = ("monday", "tuesday", "wednesday", "thursday", "friday",
            "saturday", "sunday")
SANITATION_METHODS = ("disinfectant", "uv", "barbicide", "steam", "other")
PATCH_RESULTS = ("pass", "fail", "pending")

DEFAULT_SETTINGS = {
    "business_name": "BarberDesk Barbershop",
    "currency": "USD",
    "vat_bps": "0",
    "sanitation_max_hours": "24",
    "consent_valid_days": "365",
    "patch_test_valid_days": "180",
    "cancel_window_hours": "24",
    "late_cancel_fee_percent": "50",
    "no_show_fee_percent": "100",
    "deposit_percent_long": "30",
    "deposit_min_minutes": "90",
    "no_show_flag_threshold": "3",
    "no_show_deposit_percent": "100",
    "max_discount_percent": "30",
    "commission_on_retail": "0",
    "commission_on_fees": "0",
    "invoice_due_days": "14",
    "demo_seeded": "0",
}
SETTING_INT_RANGES = {
    "vat_bps": (0, 10000),
    "sanitation_max_hours": (1, 24 * 30),
    "consent_valid_days": (1, 3650),
    "patch_test_valid_days": (1, 3650),
    "cancel_window_hours": (0, 24 * 30),
    "late_cancel_fee_percent": (0, 100),
    "no_show_fee_percent": (0, 100),
    "deposit_percent_long": (0, 100),
    "deposit_min_minutes": (0, 24 * 60),
    "no_show_flag_threshold": (1, 100),
    "no_show_deposit_percent": (0, 100),
    "max_discount_percent": (0, 100),
    "commission_on_retail": (0, 1),
    "commission_on_fees": (0, 1),
    "invoice_due_days": (0, 365),
    "demo_seeded": (0, 1),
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


def optional_int(value, field, minimum=None, maximum=None):
    if value is None:
        return None
    return require_int(value, field, minimum, maximum)


def require_bool(value, field):
    if not isinstance(value, bool):
        raise ValidationError(f"{field} must be true or false")
    return value


def valid_email(value, field="email"):
    value = optional_text(value, field, 254)
    if value and not _EMAIL_RE.match(value):
        raise ValidationError(f"{field} is not a valid email address")
    return value


def parse_date(value, field):
    """Return a date or None for empty; raise on garbage."""
    if value in (None, ""):
        return None
    if isinstance(value, date) and not isinstance(value, datetime):
        return value
    if not isinstance(value, str):
        raise ValidationError(f"{field} must be a YYYY-MM-DD date")
    try:
        return date.fromisoformat(value.strip())
    except ValueError:
        raise ValidationError(f"{field} must be a YYYY-MM-DD date") from None


def date_str(value, field):
    parsed = parse_date(value, field)
    return parsed.isoformat() if parsed else ""


def parse_datetime(value, field="timestamp"):
    """Parse ISO 8601 (accepts 'YYYY-MM-DD HH:MM'); result is aware."""
    if isinstance(value, datetime):
        parsed = value
    elif isinstance(value, str) and value.strip():
        text = value.strip().replace(" ", "T", 1) if "T" not in value else value.strip()
        if text.endswith("Z"):
            text = text[:-1] + "+00:00"
        try:
            parsed = datetime.fromisoformat(text)
        except ValueError:
            raise ValidationError(
                f"{field} must be an ISO 8601 timestamp") from None
    else:
        raise ValidationError(f"{field} is required")
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed


def iso(value):
    return parse_datetime(value).isoformat()


def age_on(dob, on):
    """Whole years of age on a date; None when dob unknown."""
    if dob is None:
        return None
    years = on.year - dob.year - ((on.month, on.day) < (dob.month, dob.day))
    return years


def parse_csv_list(value, field, allowed=None):
    """Normalize 'a, b' or a list into a sorted unique csv string."""
    if value is None:
        items = []
    elif isinstance(value, str):
        items = [part.strip().lower() for part in value.split(",")]
    elif isinstance(value, (list, tuple)):
        items = [str(part).strip().lower() for part in value]
    else:
        raise ValidationError(f"{field} must be a comma-separated list")
    items = [item for item in items if item]
    if allowed is not None:
        unknown = [item for item in items if item not in allowed]
        if unknown:
            raise ValidationError(
                f"{field} has unknown values: {', '.join(unknown)} "
                f"(allowed: {', '.join(allowed)})")
    return ",".join(sorted(set(items)))


def csv_items(value):
    return [item for item in (value or "").split(",") if item]


def validate_working_hours(value):
    """{weekday: [['HH:MM','HH:MM'], ...]} -> normalized dict."""
    if value in (None, ""):
        return {}
    if isinstance(value, str):
        import json
        try:
            value = json.loads(value)
        except ValueError:
            raise ValidationError("working_hours must be JSON") from None
    if not isinstance(value, dict):
        raise ValidationError("working_hours must be an object by weekday")
    result = {}
    for day, ranges in value.items():
        day = str(day).strip().lower()
        if day not in WEEKDAYS:
            raise ValidationError(f"working_hours has unknown weekday {day!r}")
        if not isinstance(ranges, list):
            raise ValidationError(f"working_hours[{day}] must be a list")
        cleaned = []
        for entry in ranges:
            if (not isinstance(entry, (list, tuple)) or len(entry) != 2
                    or not _TIME_RE.match(str(entry[0]))
                    or not _TIME_RE.match(str(entry[1]))):
                raise ValidationError(
                    f"working_hours[{day}] entries must be ['HH:MM','HH:MM']")
            if entry[0] >= entry[1]:
                raise ValidationError(
                    f"working_hours[{day}] range start must be before end")
            cleaned.append([entry[0], entry[1]])
        cleaned.sort()
        for prev, nxt in zip(cleaned, cleaned[1:]):
            if nxt[0] < prev[1]:
                raise ValidationError(
                    f"working_hours[{day}] ranges overlap")
        if cleaned:
            result[day] = cleaned
    return result


def within_working_hours(hours, starts, ends):
    """True when [starts, ends) fits one range of that weekday.

    An empty schedule means 'not configured' and does not block; a
    configured schedule with no range that weekday blocks.
    """
    if not hours:
        return True
    day = WEEKDAYS[starts.weekday()]
    ranges = hours.get(day, [])
    start_t = starts.strftime("%H:%M")
    # An appointment ending exactly at midnight formats as 00:00 next
    # day; treat that as 24:00 of the start day.
    if ends.date() != starts.date():
        if ends.time() == time(0, 0) and ends.date() == starts.date() + timedelta(days=1):
            end_t = "24:00"
        else:
            return False
    else:
        end_t = ends.strftime("%H:%M")
        if end_t == "00:00" and ends > starts:
            end_t = "24:00"
    return any(lo <= start_t and end_t <= hi for lo, hi in ranges)


def scheduled_minutes(hours, start_date, end_date, days_off):
    """Scheduled working minutes in [start_date, end_date] inclusive."""
    total = 0
    current = start_date
    while current <= end_date:
        if current not in days_off:
            for lo, hi in hours.get(WEEKDAYS[current.weekday()], []):
                lo_m = int(lo[:2]) * 60 + int(lo[3:])
                hi_m = int(hi[:2]) * 60 + int(hi[3:])
                total += hi_m - lo_m
        current += timedelta(days=1)
    return total


def percent_of(amount_cents, percent):
    """Integer percent of cents, rounded half-up (away from zero
    for negative amounts, e.g. payroll clawbacks)."""
    sign = -1 if amount_cents < 0 else 1
    return sign * ((abs(amount_cents) * percent + 50) // 100)


def bps_of(amount_cents, bps):
    """Integer basis-points of cents, rounded half-up (away from
    zero for negative amounts)."""
    sign = -1 if amount_cents < 0 else 1
    return sign * ((abs(amount_cents) * bps + 5000) // 10000)


def money_str(cents, currency="USD"):
    sign = "-" if cents < 0 else ""
    cents = abs(cents)
    return f"{sign}{currency} {cents // 100}.{cents % 100:02d}"
