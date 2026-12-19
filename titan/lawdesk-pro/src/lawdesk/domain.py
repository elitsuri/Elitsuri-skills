"""Domain constants, validation and money/date helpers.

Money is integer agorot (cents) everywhere. Dates are ISO strings.
"""
from __future__ import annotations

import re
from datetime import date, datetime, timedelta

from .errors import ValidationError

MATTER_STATUSES = ("open", "active", "on_hold", "closed", "archived")
MATTER_AREAS = (
    "civil", "family", "criminal", "real_estate", "labor", "commercial",
    "tax", "administrative", "inheritance", "other",
)
DEADLINE_KINDS = ("hearing", "filing", "response", "payment", "meeting", "other")
DEADLINE_STATUSES = ("pending", "done", "cancelled")
PRIORITIES = ("low", "normal", "high", "critical")
CHARGE_KINDS = ("fee", "retainer", "expense", "court_fee", "other")
PAYMENT_METHODS = ("bank_transfer", "card", "cash", "check", "bit", "other")
TRUST_KINDS = ("deposit", "withdrawal", "fee_transfer", "refund")
VAT_RATE_PERCENT = 18
MAX_CENTS = 10**13
MAX_MINUTES = 60 * 24 * 31

_PHONE_RE = re.compile(r"^\+?[\d\-\s()]{6,20}$")
_EMAIL_RE = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")


def clean_text(value, field, *, required=False, max_len=500):
    if value is None:
        value = ""
    if not isinstance(value, str):
        raise ValidationError(f"{field} must be text")
    value = value.strip()
    if required and not value:
        raise ValidationError(f"{field} is required")
    if len(value) > max_len:
        raise ValidationError(f"{field} is too long (max {max_len})")
    if "\x00" in value or any(c in value for c in
                              "\u202a\u202b\u202c\u202d\u202e"
                              "\u2066\u2067\u2068\u2069"):
        raise ValidationError(f"{field} contains invalid characters")
    return value


def validate_choice(value, choices, field):
    if value not in choices:
        raise ValidationError(f"{field} must be one of: {', '.join(choices)}")
    return value


def validate_phone(value):
    value = clean_text(value, "phone", max_len=30)
    if value and (not _PHONE_RE.match(value)
                  or sum(c.isdigit() for c in value) < 7):
        raise ValidationError("phone looks invalid")
    return value


def validate_email(value):
    value = clean_text(value, "email", max_len=200)
    if value and not _EMAIL_RE.match(value):
        raise ValidationError("email looks invalid")
    return value


def validate_cents(value, field, *, allow_zero=False):
    if isinstance(value, bool) or not isinstance(value, int):
        raise ValidationError(f"{field} must be an integer number of agorot")
    if value < 0 or (value == 0 and not allow_zero):
        raise ValidationError(f"{field} must be positive")
    if value > MAX_CENTS:
        raise ValidationError(f"{field} is unreasonably large")
    return value


def parse_shekels_to_cents(text, field="amount"):
    """Parse '1234', '1234.5', '1,234.56' into integer agorot."""
    if isinstance(text, (int, float)) and not isinstance(text, bool):
        text = repr(text)
    if not isinstance(text, str):
        raise ValidationError(f"{field} must be a number")
    cleaned = text.strip().replace("₪", "").strip()
    if not re.fullmatch(r"(\d+|\d{1,3}(,\d{3})+)(\.\d{1,2})?", cleaned):
        raise ValidationError(f"{field} must be a positive amount like 1234.56")
    whole, _, frac = cleaned.replace(",", "").partition(".")
    cents = int(whole) * 100 + int((frac + "00")[:2])
    return validate_cents(cents, field)


def format_shekels(cents):
    sign = "-" if cents < 0 else ""
    cents = abs(int(cents))
    return f"{sign}{cents // 100:,}.{cents % 100:02d} ₪"


def parse_date(value, field="date"):
    if isinstance(value, date) and not isinstance(value, datetime):
        return value
    if not isinstance(value, str):
        raise ValidationError(f"{field} must be YYYY-MM-DD")
    try:
        return date.fromisoformat(value.strip())
    except ValueError:
        raise ValidationError(f"{field} must be YYYY-MM-DD") from None


def parse_datetime(value, field="datetime"):
    if isinstance(value, datetime):
        return value.replace(tzinfo=None)
    if not isinstance(value, str):
        raise ValidationError(f"{field} must be YYYY-MM-DDTHH:MM")
    text = value.strip().replace(" ", "T")
    try:
        parsed = datetime.fromisoformat(text)
    except ValueError:
        raise ValidationError(f"{field} must be YYYY-MM-DDTHH:MM") from None
    if parsed.second or parsed.microsecond:
        raise ValidationError(f"{field} must be whole minutes")
    if parsed.tzinfo is not None:
        raise ValidationError(f"{field} must not carry a timezone offset")
    return parsed


def vat_on(net_cents, rate_percent=VAT_RATE_PERCENT):
    """VAT amount in agorot, rounded half-up."""
    if isinstance(rate_percent, bool) or not isinstance(rate_percent, int) \
            or not 0 <= rate_percent <= 100:
        raise ValidationError("VAT rate must be an integer percent 0-100")
    return (net_cents * rate_percent + 50) // 100


def time_charge_cents(minutes, rate_cents_per_hour):
    """Charge for billable minutes at an hourly rate, rounded half-up."""
    if isinstance(minutes, bool) or not isinstance(minutes, int) \
            or not 1 <= minutes <= MAX_MINUTES:
        raise ValidationError("minutes must be a positive integer")
    validate_cents(rate_cents_per_hour, "hourly rate")
    return (minutes * rate_cents_per_hour + 30) // 60


def normalize_name(value):
    text = (value or "").strip().lower()
    text = re.sub(r"[.\"\u05f3\u05f4',]", "", text)
    return re.sub(r"\s+", " ", text)


def add_days(day, days):
    return day + timedelta(days=days)
