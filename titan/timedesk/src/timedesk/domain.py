"""Pure domain logic for TimeDesk: validation, Decimal money/time math,
rounding rules, and alert evaluation. No I/O happens in this module.

Rounding and money rules (the contract every report follows)
------------------------------------------------------------
* Durations are stored as whole seconds (integers). Sub-second precision
  is truncated when a timer stops, never rounded up.
* Each project may set a billing increment in minutes (0, 1, 5, 6, 10, 15
  or 30). When set, an entry's *billable* seconds are its raw seconds
  rounded UP to the next whole increment (a started increment is billed
  in full). Increment 0 means exact seconds are billed. The raw seconds
  are always kept alongside, so nothing is hidden.
* Money is :class:`decimal.Decimal` end to end; floats never touch an
  amount. An entry amount is ``billable_seconds * hourly_rate / 3600``
  quantized to cents (0.01) with ROUND_HALF_UP, computed from the exact
  seconds -- never from the rounded display hours.
* A monthly report subtotal is the exact sum of the per-entry cent
  amounts. VAT is 18% of that subtotal, quantized to cents with
  ROUND_HALF_UP. The final total is subtotal + VAT, so the three
  printed numbers always add up exactly.
* Displayed hours are seconds/3600 quantized to 2 decimal places with
  ROUND_HALF_UP. They are presentation only.
* An entry belongs to the calendar date (and month) on which it
  *started*, in the local offset recorded with it. An entry crossing
  midnight is reported on its start date.
* Each entry snapshots the project hourly rate at creation time, so
  later rate changes never rewrite history.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta
from decimal import ROUND_HALF_UP, Decimal, InvalidOperation
from typing import Iterable, Optional

from .errors import ValidationError

__all__ = [
    "VAT_RATE",
    "CENT",
    "ALLOWED_ROUNDING_MINUTES",
    "MAX_MANUAL_SECONDS",
    "MAX_TIMER_SECONDS",
    "MAX_RATE",
    "DEFAULT_LONG_TIMER_HOURS",
    "DEFAULT_WORKDAY_ALERT_TIME",
    "DEFAULT_WORKDAYS",
    "Alert",
    "parse_rate",
    "parse_money",
    "quantize_cents",
    "billable_seconds",
    "entry_amount",
    "hours_decimal",
    "format_hours",
    "format_duration",
    "format_money",
    "validate_name",
    "validate_email",
    "validate_description",
    "validate_rounding_minutes",
    "validate_month",
    "month_bounds",
    "parse_date",
    "parse_clock",
    "parse_datetime",
    "ensure_aware",
    "week_start_sunday",
    "evaluate_alerts",
]

#: Israeli VAT rate applied to monthly report subtotals.
VAT_RATE = Decimal("0.18")
CENT = Decimal("0.01")
ALLOWED_ROUNDING_MINUTES = (0, 1, 5, 6, 10, 15, 30)
#: A manual entry may span at most 24 hours.
MAX_MANUAL_SECONDS = 24 * 3600
#: A forgotten timer may span at most 7 days before stop is refused
#: (discard it or add manual entries instead).
MAX_TIMER_SECONDS = 7 * 24 * 3600
MAX_RATE = Decimal("100000")
DEFAULT_LONG_TIMER_HOURS = Decimal("4")
DEFAULT_WORKDAY_ALERT_TIME = "10:00"
#: Python weekday() values (Mon=0 .. Sun=6): Sunday-Thursday.
DEFAULT_WORKDAYS = (6, 0, 1, 2, 3)

_MONTH_RE = re.compile(r"^(\d{4})-(\d{2})$")
_EMAIL_RE = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")


# ---------------------------------------------------------------------------
# Decimal helpers
# ---------------------------------------------------------------------------

def _to_decimal(value, field: str) -> Decimal:
    if isinstance(value, bool) or value is None:
        raise ValidationError(f"{field} must be a number")
    if isinstance(value, float):
        # Reject floats outright: binary float noise must never enter money.
        raise ValidationError(f"{field} must be given as text or Decimal, not float")
    try:
        result = Decimal(str(value).strip())
    except (InvalidOperation, ValueError, AttributeError):
        raise ValidationError(f"{field} is not a valid number: {value!r}") from None
    if not result.is_finite():
        raise ValidationError(f"{field} must be finite")
    return result


def quantize_cents(value: Decimal) -> Decimal:
    """Quantize to cents with ROUND_HALF_UP (the only money rounding)."""
    return Decimal(value).quantize(CENT, rounding=ROUND_HALF_UP)


def parse_rate(value) -> Decimal:
    """Parse and validate an hourly rate; stored quantized to cents."""
    rate = _to_decimal(value, "hourly rate")
    if rate <= 0:
        raise ValidationError("hourly rate must be greater than zero")
    if rate > MAX_RATE:
        raise ValidationError(f"hourly rate must not exceed {MAX_RATE}")
    rate = quantize_cents(rate)
    if rate <= 0:
        raise ValidationError("hourly rate rounds to zero; give at least 0.01")
    return rate


def parse_money(value, field: str = "amount") -> Decimal:
    amount = _to_decimal(value, field)
    if amount < 0:
        raise ValidationError(f"{field} must not be negative")
    return quantize_cents(amount)


def billable_seconds(raw_seconds: int, rounding_minutes: int = 0) -> int:
    """Raw seconds rounded UP to the project's billing increment."""
    if isinstance(raw_seconds, bool) or not isinstance(raw_seconds, int):
        raise ValidationError("duration seconds must be an integer")
    if raw_seconds < 0:
        raise ValidationError("duration must not be negative")
    validate_rounding_minutes(rounding_minutes)
    if rounding_minutes == 0 or raw_seconds == 0:
        return raw_seconds
    increment = rounding_minutes * 60
    return ((raw_seconds + increment - 1) // increment) * increment


def entry_amount(billable_secs: int, hourly_rate: Decimal, billable: bool = True) -> Decimal:
    """Exact entry amount in cents: seconds * rate / 3600, HALF_UP."""
    if not billable:
        return Decimal("0.00")
    rate = _to_decimal(hourly_rate, "hourly rate")
    return quantize_cents(Decimal(int(billable_secs)) * rate / Decimal(3600))


def hours_decimal(seconds: int) -> Decimal:
    """Display hours: seconds/3600 at 2dp, ROUND_HALF_UP. Presentation only."""
    return (Decimal(int(seconds)) / Decimal(3600)).quantize(
        CENT, rounding=ROUND_HALF_UP
    )


def format_hours(seconds: int) -> str:
    return f"{hours_decimal(seconds):.2f}"


def format_duration(seconds: int) -> str:
    """``H:MM:SS`` (hours may exceed 24 for a forgotten timer)."""
    seconds = int(seconds)
    sign = "-" if seconds < 0 else ""
    seconds = abs(seconds)
    hours, rem = divmod(seconds, 3600)
    minutes, secs = divmod(rem, 60)
    return f"{sign}{hours}:{minutes:02d}:{secs:02d}"


def format_money(amount: Decimal, symbol: str = "₪") -> str:
    amount = quantize_cents(Decimal(amount))
    return f"{symbol}{amount:,.2f}"


# ---------------------------------------------------------------------------
# Field validation
# ---------------------------------------------------------------------------

def validate_name(value, field: str = "name", max_len: int = 120) -> str:
    if not isinstance(value, str):
        raise ValidationError(f"{field} must be text")
    name = " ".join(value.split())
    if not name:
        raise ValidationError(f"{field} must not be empty")
    if len(name) > max_len:
        raise ValidationError(f"{field} must be at most {max_len} characters")
    if any(ord(c) < 32 or ord(c) == 127 for c in name):
        raise ValidationError(f"{field} contains control characters")
    return name


def validate_email(value) -> Optional[str]:
    if value is None or (isinstance(value, str) and not value.strip()):
        return None
    if not isinstance(value, str):
        raise ValidationError("email must be text")
    email = value.strip()
    if len(email) > 254 or not _EMAIL_RE.match(email):
        raise ValidationError(f"invalid email address: {value!r}")
    return email


def validate_description(value, max_len: int = 500) -> str:
    if value is None:
        return ""
    if not isinstance(value, str):
        raise ValidationError("description must be text")
    text = value.strip()
    if len(text) > max_len:
        raise ValidationError(f"description must be at most {max_len} characters")
    if any((ord(c) < 32 and c not in "\n\t") or ord(c) == 127 for c in text):
        raise ValidationError("description contains control characters")
    return text


def validate_rounding_minutes(value) -> int:
    if isinstance(value, bool):
        raise ValidationError("rounding minutes must be an integer")
    try:
        minutes = int(value)
    except (TypeError, ValueError):
        raise ValidationError("rounding minutes must be an integer") from None
    if str(value).strip() not in {str(m) for m in ALLOWED_ROUNDING_MINUTES} \
            and minutes not in ALLOWED_ROUNDING_MINUTES:
        raise ValidationError(
            "rounding minutes must be one of "
            + ", ".join(str(m) for m in ALLOWED_ROUNDING_MINUTES)
        )
    if minutes not in ALLOWED_ROUNDING_MINUTES:
        raise ValidationError(
            "rounding minutes must be one of "
            + ", ".join(str(m) for m in ALLOWED_ROUNDING_MINUTES)
        )
    return minutes


def validate_month(value) -> str:
    """Validate a ``YYYY-MM`` month string; returns it normalized."""
    if not isinstance(value, str):
        raise ValidationError("month must look like YYYY-MM")
    match = _MONTH_RE.match(value.strip())
    if not match:
        raise ValidationError(f"month must look like YYYY-MM, got {value!r}")
    year, month = int(match.group(1)), int(match.group(2))
    if not (1970 <= year <= 2100) or not (1 <= month <= 12):
        raise ValidationError(f"month out of range: {value!r}")
    return f"{year:04d}-{month:02d}"


def month_bounds(month: str) -> tuple[date, date]:
    """First and last calendar dates of a ``YYYY-MM`` month."""
    month = validate_month(month)
    year, mon = int(month[:4]), int(month[5:7])
    first = date(year, mon, 1)
    nxt = date(year + (mon == 12), mon % 12 + 1, 1)
    return first, nxt - timedelta(days=1)


def parse_date(value) -> date:
    if isinstance(value, datetime):
        return value.date()
    if isinstance(value, date):
        return value
    if not isinstance(value, str):
        raise ValidationError("date must look like YYYY-MM-DD")
    try:
        return date.fromisoformat(value.strip())
    except ValueError:
        raise ValidationError(f"date must look like YYYY-MM-DD, got {value!r}") from None


def parse_clock(value) -> time:
    """Parse ``HH:MM`` (24h)."""
    if isinstance(value, time):
        return value
    if not isinstance(value, str):
        raise ValidationError("time must look like HH:MM")
    parts = value.strip().split(":")
    if len(parts) != 2:
        raise ValidationError(f"time must look like HH:MM, got {value!r}")
    try:
        hour, minute = int(parts[0]), int(parts[1])
    except ValueError:
        raise ValidationError(f"time must look like HH:MM, got {value!r}") from None
    if not (0 <= hour <= 23 and 0 <= minute <= 59):
        raise ValidationError(f"time out of range: {value!r}")
    return time(hour, minute)


def parse_datetime(value) -> datetime:
    """Parse an ISO datetime; a bare date means local midnight."""
    if isinstance(value, datetime):
        return ensure_aware(value)
    if not isinstance(value, str) or not value.strip():
        raise ValidationError("datetime must be ISO format, e.g. 2026-12-19T09:00")
    text = value.strip().replace("Z", "+00:00")
    try:
        parsed = datetime.fromisoformat(text)
    except ValueError:
        raise ValidationError(f"invalid datetime: {value!r}") from None
    return ensure_aware(parsed)


def ensure_aware(value: datetime) -> datetime:
    """Attach the local timezone to a naive datetime; keep aware ones."""
    if value.tzinfo is None:
        return value.astimezone()
    return value


def week_start_sunday(day: date) -> date:
    """Sunday on or before ``day`` (Israeli work week starts Sunday)."""
    # weekday(): Mon=0..Sun=6; days since Sunday = (weekday+1) % 7
    return day - timedelta(days=(day.weekday() + 1) % 7)


# ---------------------------------------------------------------------------
# Alerts
# ---------------------------------------------------------------------------

@dataclass(frozen=True)
class Alert:
    code: str            # LONG_TIMER | NO_TIMER_TODAY | RUNNING_OVERNIGHT
    message_en: str
    message_he: str
    elapsed_seconds: Optional[int] = None


def evaluate_alerts(
    *,
    now: datetime,
    running_started_at: Optional[datetime],
    timer_started_today: bool,
    entries_today: int,
    long_timer_hours: Decimal = DEFAULT_LONG_TIMER_HOURS,
    workday_alert_time: str = DEFAULT_WORKDAY_ALERT_TIME,
    workdays: Iterable[int] = DEFAULT_WORKDAYS,
) -> list[Alert]:
    """Pure alert rules; the service supplies the facts.

    * ``LONG_TIMER``: a timer has run strictly longer than
      ``long_timer_hours`` hours straight.
    * ``RUNNING_OVERNIGHT``: the running timer started on an earlier
      calendar date than today (likely forgotten).
    * ``NO_TIMER_TODAY``: today is a configured workday, the configured
      alert time has been reached, no timer is running, and no timer
      was started and no entry was recorded today.
    """
    now = ensure_aware(now)
    alerts: list[Alert] = []
    if running_started_at is not None:
        started = ensure_aware(running_started_at)
        elapsed = int((now - started).total_seconds())
        threshold = int(Decimal(long_timer_hours) * 3600)
        if elapsed > threshold:
            alerts.append(Alert(
                code="LONG_TIMER",
                message_en=(
                    f"Timer has been running {format_duration(elapsed)} "
                    f"(over {long_timer_hours} hours straight)."
                ),
                message_he=(
                    f"הטיימר רץ כבר {format_duration(elapsed)} "
                    f"(יותר מ־{long_timer_hours} שעות ברצף)."
                ),
                elapsed_seconds=elapsed,
            ))
        if started.date() < now.date():
            alerts.append(Alert(
                code="RUNNING_OVERNIGHT",
                message_en="Timer started on an earlier day; did you forget to stop it?",
                message_he="הטיימר התחיל ביום קודם; שכחת לעצור אותו?",
                elapsed_seconds=elapsed,
            ))
    else:
        workday_set = {int(d) for d in workdays}
        alert_at = parse_clock(workday_alert_time)
        if (
            now.weekday() in workday_set
            and now.time() >= alert_at
            and not timer_started_today
            and entries_today == 0
        ):
            alerts.append(Alert(
                code="NO_TIMER_TODAY",
                message_en=(
                    f"Workday alert time {workday_alert_time} passed and "
                    "no timer was started today."
                ),
                message_he=(
                    f"עברה שעת ההתראה {workday_alert_time} ועדיין לא הופעל "
                    "טיימר היום."
                ),
            ))
    return alerts
