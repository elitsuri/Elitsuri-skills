"""Pure domain rules for SpaDesk Pro.

Money is always integer cents; VAT and revenue-share rates are integer
basis points (1700 == 17.00%). No float ever touches money. Prices are
net of tax; invoices add tax on top with exact round-half-up.

Dates are ISO ``YYYY-MM-DD`` and datetimes ISO ``YYYY-MM-DDTHH:MM:SS``
(naive local time, the way a single spa actually schedules).
"""
from __future__ import annotations

import re
from datetime import date, datetime, timedelta

from .errors import ValidationError

CLIENT_STATUSES = ("active", "paused", "left")
THERAPIST_STATUSES = ("active", "on_leave", "left")
ROOM_TYPES = ("massage", "facial", "wet", "hammam", "sauna", "couples")
SPECIALTIES = (
    "swedish", "deep_tissue", "sports", "prenatal", "hot_stone",
    "aromatherapy", "reflexology", "facial", "body_wrap", "scrub",
    "hammam", "sauna_ritual", "couples", "lymphatic", "shiatsu",
    "thai", "ayurveda",
)
# Health flags a client intake form can record. A service lists the
# flags it is contraindicated for; booking is refused on any match.
# Pregnancy is its own boolean on the client, but it also behaves as
# the implicit "pregnancy" flag for contraindication checks.
HEALTH_FLAGS = (
    "pregnancy", "hypertension", "heart_condition", "diabetes",
    "asthma", "epilepsy", "varicose_veins", "recent_surgery",
    "skin_condition", "cancer_history", "blood_thinners",
    "fever_or_infection", "joint_replacement", "osteoporosis",
)
# Heat treatments are always contraindicated for these flags, even if
# the catalog entry forgot to list them (defense in depth).
HEAT_CONTRAINDICATED = ("pregnancy", "hypertension", "heart_condition",
                        "fever_or_infection")
# Deep-pressure work is always contraindicated for these flags.
DEEP_PRESSURE_CONTRAINDICATED = ("pregnancy", "osteoporosis",
                                 "blood_thinners", "recent_surgery")
PACKAGE_STATUSES = ("active", "frozen", "expired", "exhausted",
                    "cancelled")
CREDIT_KINDS = ("grant", "consume", "refund", "expire", "forfeit",
                "adjust")
APPOINTMENT_STATUSES = ("booked", "checked_in", "completed",
                        "cancelled", "no_show")
BLOCKING_STATUSES = ("booked", "checked_in", "completed")
CANCEL_REASONS = ("client", "spa", "excused")
WAITLIST_STATUSES = ("waiting", "promoted", "cancelled", "expired")
INVOICE_KINDS = ("appointment", "package", "retail", "fee", "other")
INVOICE_STATUSES = ("open", "partial", "paid", "void", "written_off")
PAYMENT_METHODS = ("cash", "card", "bank_transfer", "gift_card",
                   "other")
PAYMENT_KINDS = ("payment", "refund")
GIFT_CARD_STATUSES = ("active", "depleted", "expired", "cancelled")
GIFT_LEDGER_KINDS = ("issue", "redeem", "refund", "expire", "cancel")
WEEKDAY_NAMES = ("monday", "tuesday", "wednesday", "thursday",
                 "friday", "saturday", "sunday")

SETTINGS_KEYS = (
    "spa_name", "currency", "tax_rate_bps", "free_cancel_hours",
    "late_cancel_fee_cents", "no_show_fee_cents",
    "booking_horizon_days", "consent_required",
    "checkin_early_minutes",
)
DEFAULT_SETTINGS = {
    "spa_name": "SpaDesk Spa",
    "currency": "",
    "tax_rate_bps": "0",
    "free_cancel_hours": "24",
    "late_cancel_fee_cents": "0",
    "no_show_fee_cents": "0",
    "booking_horizon_days": "180",
    "consent_required": "1",
    "checkin_early_minutes": "60",
}
# Numeric setting ranges: key -> (min, max)
SETTING_RANGES = {
    "tax_rate_bps": (0, 10000),
    "free_cancel_hours": (0, 24 * 30),
    "late_cancel_fee_cents": (0, 10 ** 9),
    "no_show_fee_cents": (0, 10 ** 9),
    "booking_horizon_days": (1, 3650),
    "consent_required": (0, 1),
    "checkin_early_minutes": (0, 24 * 60),
}

_EMAIL_RE = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")
_TIME_RE = re.compile(r"^([01]\d|2[0-3]):[0-5]\d$")
_DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
_DATETIME_RE = re.compile(r"^\d{4}-\d{2}-\d{2}[T ]\d{2}:\d{2}(:\d{2})?$")
_TOKEN_RE = re.compile(r"^[a-z0-9][a-z0-9_-]*$")
MAX_INT = 10 ** 15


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


def tax_cents(net_cents, tax_rate_bps):
    """VAT on a net amount, exact integer round-half-up."""
    require_nonnegative_int(net_cents, "net_cents")
    require_nonnegative_int(tax_rate_bps, "tax_rate_bps")
    if tax_rate_bps > 10000:
        raise ValidationError("tax_rate_bps must be at most 10000.")
    return round_half_up_div(net_cents * tax_rate_bps, 10000)


def share_cents(amount_cents, share_bps):
    """Revenue share of an amount, exact integer round-half-up."""
    require_nonnegative_int(amount_cents, "amount_cents")
    require_nonnegative_int(share_bps, "share_bps")
    if share_bps > 10000:
        raise ValidationError("share_bps must be at most 10000.")
    return round_half_up_div(amount_cents * share_bps, 10000)


# -------------------------------------------------------------- validation
def require_int(value, field, minimum=None, maximum=None):
    if isinstance(value, bool) or not isinstance(value, int):
        raise ValidationError(f"{field} must be an integer.")
    if abs(value) > MAX_INT:
        raise ValidationError(f"{field} is too large.")
    if minimum is not None and value < minimum:
        raise ValidationError(f"{field} must be at least {minimum}.")
    if maximum is not None and value > maximum:
        raise ValidationError(f"{field} must be at most {maximum}.")
    return value


def require_nonnegative_int(value, field):
    return require_int(value, field, minimum=0)


def require_positive_int(value, field):
    return require_int(value, field, minimum=1)


def require_text(value, field, required=True, max_len=500):
    if value is None:
        value = ""
    if not isinstance(value, str):
        raise ValidationError(f"{field} must be text.")
    value = value.strip()
    if required and not value:
        raise ValidationError(f"{field} is required.")
    if len(value) > max_len:
        raise ValidationError(f"{field} is too long.")
    return value


def require_email(value, field="email", required=False):
    value = require_text(value, field, required=required, max_len=254)
    if value and not _EMAIL_RE.match(value):
        raise ValidationError(f"{field} is not a valid email address.")
    return value


def require_choice(value, choices, field):
    if value not in choices:
        raise ValidationError(
            f"{field} must be one of: {', '.join(choices)}.")
    return value


def require_bool(value, field):
    if isinstance(value, bool):
        return value
    if value in (0, 1):
        return bool(value)
    raise ValidationError(f"{field} must be true or false.")


def parse_date(value, field="date", required=True):
    """Return a date, or None for an empty optional value."""
    if value is None or value == "":
        if required:
            raise ValidationError(f"{field} is required.")
        return None
    if isinstance(value, datetime):
        return value.date()
    if isinstance(value, date):
        return value
    if not isinstance(value, str) or not _DATE_RE.match(value.strip()):
        raise ValidationError(f"{field} must be YYYY-MM-DD.")
    try:
        return date.fromisoformat(value.strip())
    except ValueError:
        raise ValidationError(f"{field} is not a real calendar date.")


def parse_datetime(value, field="datetime"):
    """Return a naive datetime from ISO text or a datetime."""
    if isinstance(value, datetime):
        if value.tzinfo is not None:
            raise ValidationError(f"{field} must be naive local time.")
        return value.replace(microsecond=0)
    if not isinstance(value, str) or not _DATETIME_RE.match(value.strip()):
        raise ValidationError(f"{field} must be YYYY-MM-DDTHH:MM[:SS].")
    text = value.strip().replace(" ", "T")
    if len(text) == 16:
        text += ":00"
    try:
        return datetime.fromisoformat(text)
    except ValueError:
        raise ValidationError(f"{field} is not a real date/time.")


def fmt_dt(value):
    return value.strftime("%Y-%m-%dT%H:%M:%S")


def fmt_date(value):
    return value.isoformat() if value else ""


def parse_time_of_day(value, field="time"):
    """'HH:MM' -> minutes since midnight. '24:00' allowed as an end."""
    if value == "24:00":
        return 24 * 60
    if not isinstance(value, str) or not _TIME_RE.match(value.strip()):
        raise ValidationError(f"{field} must be HH:MM.")
    hours, minutes = value.strip().split(":")
    return int(hours) * 60 + int(minutes)


def validate_health_flags(flags, field="health_flags"):
    if flags is None:
        return []
    if not isinstance(flags, (list, tuple)):
        raise ValidationError(f"{field} must be a list.")
    out = []
    for flag in flags:
        require_choice(flag, HEALTH_FLAGS, field)
        if flag not in out:
            out.append(flag)
    return out


def validate_specialties(specialties, field="specialties"):
    if specialties is None:
        return []
    if not isinstance(specialties, (list, tuple)):
        raise ValidationError(f"{field} must be a list.")
    out = []
    for spec in specialties:
        require_choice(spec, SPECIALTIES, field)
        if spec not in out:
            out.append(spec)
    return out


def validate_tokens(values, field):
    """Free-form lowercase tokens (allergies, allergen tags)."""
    if values is None:
        return []
    if isinstance(values, str):
        values = [v for v in re.split(r"[,\s]+", values) if v]
    if not isinstance(values, (list, tuple)):
        raise ValidationError(f"{field} must be a list.")
    out = []
    for value in values:
        if not isinstance(value, str):
            raise ValidationError(f"{field} entries must be text.")
        token = value.strip().lower().replace(" ", "_")
        if not token:
            continue
        if not _TOKEN_RE.match(token) or len(token) > 60:
            raise ValidationError(f"{field} entry {value!r} is invalid.")
        if token not in out:
            out.append(token)
    return out


def validate_availability(availability):
    """Normalize weekly availability.

    Input: {weekday_name: [["09:00", "17:00"], ...], ...} or the same
    with integer weekday keys 0..6 (Monday=0). Returns a dict keyed by
    weekday name with sorted, non-overlapping [start, end] pairs.
    An empty dict means the therapist is never available.
    """
    if availability is None:
        return {}
    if not isinstance(availability, dict):
        raise ValidationError("availability must be an object.")
    out = {}
    for key, windows in availability.items():
        if isinstance(key, int) and not isinstance(key, bool):
            if not 0 <= key <= 6:
                raise ValidationError("availability weekday must be 0-6.")
            name = WEEKDAY_NAMES[key]
        else:
            name = require_choice(str(key).lower(), WEEKDAY_NAMES,
                                  "availability weekday")
        if not isinstance(windows, (list, tuple)):
            raise ValidationError("availability windows must be a list.")
        spans = []
        for window in windows:
            if (not isinstance(window, (list, tuple))
                    or len(window) != 2):
                raise ValidationError(
                    "availability window must be [start, end].")
            start = parse_time_of_day(window[0], "availability start")
            end = parse_time_of_day(window[1], "availability end")
            if end <= start:
                raise ValidationError(
                    "availability window end must be after start.")
            spans.append((start, end, window[0], window[1]))
        spans.sort()
        for prev, cur in zip(spans, spans[1:]):
            if cur[0] < prev[1]:
                raise ValidationError(
                    "availability windows must not overlap.")
        if spans:
            out[name] = [[s[2], s[3]] for s in spans]
    return out


def availability_covers(availability, start_dt, end_dt):
    """True if [start, end) fits inside one window on start's weekday.
    Treatments may not cross midnight."""
    if end_dt.date() != start_dt.date() and not (
            end_dt.time().isoformat() == "00:00:00"
            and end_dt.date() == start_dt.date() + timedelta(days=1)):
        return False
    windows = availability.get(WEEKDAY_NAMES[start_dt.weekday()], [])
    start_min = start_dt.hour * 60 + start_dt.minute
    if end_dt.date() == start_dt.date():
        end_min = end_dt.hour * 60 + end_dt.minute
        if end_dt.second:
            end_min += 1
    else:
        end_min = 24 * 60
    return any(parse_time_of_day(w[0]) <= start_min
               and end_min <= parse_time_of_day(w[1]) for w in windows)


def contraindications(client_flags, pregnant, service):
    """Return the list of health flags blocking this service, if any.

    ``service`` is a mapping with contraindicated_flags, is_heat and
    is_deep_pressure keys. Pregnancy counts both as the explicit
    client flag and as a recorded health flag.
    """
    flags = set(client_flags or [])
    if pregnant:
        flags.add("pregnancy")
    blocked = set(service.get("contraindicated_flags") or [])
    # A sauna/hammam room is a heat treatment by definition, even if
    # the catalog entry forgot is_heat (defense in depth, M10).
    if service.get("is_heat") or service.get("room_type") in (
            "sauna", "hammam"):
        blocked.update(HEAT_CONTRAINDICATED)
    if service.get("is_deep_pressure"):
        blocked.update(DEEP_PRESSURE_CONTRAINDICATED)
    return sorted(flags & blocked)


def cancellation_outcome(starts_at, now, free_cancel_hours, reason):
    """Classify a cancellation: 'free', 'late', 'spa' or 'excused'.

    Free means at least free_cancel_hours before the start (the exact
    boundary counts as free). Spa-initiated and excused cancellations
    always refund in full regardless of timing.
    """
    require_choice(reason, CANCEL_REASONS, "reason")
    if reason == "spa":
        return "spa"
    if reason == "excused":
        return "excused"
    deadline = starts_at - timedelta(hours=free_cancel_hours)
    return "free" if now <= deadline else "late"
