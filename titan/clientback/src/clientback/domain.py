"""Pure domain logic for ClientBack (no I/O, fully testable).

Core idea: every client has her own rhythm. A client who comes every
three weeks for nails and has not been seen for six weeks is overdue;
a client who comes every three months for highlights is not. ClientBack
learns the typical interval from the client's own visit history and
flags her only when she is late relative to herself.
"""

from __future__ import annotations

import re
import statistics
from dataclasses import dataclass
from datetime import date, timedelta
from decimal import Decimal, InvalidOperation
from typing import Iterable, Optional, Sequence

from .errors import ValidationError

MAX_NAME_LEN = 100
MAX_TREATMENT_LEN = 100
MAX_PHONE_LEN = 20
MAX_AMOUNT_CENTS = 100_000_00  # 100,000.00 in local currency
DEFAULT_GRACE_DAYS = 3
DEFAULT_COOLDOWN_DAYS = 30
DEFAULT_RETURN_WINDOW_DAYS = 30
MESSAGE_KINDS = ("winback", "birthday")

_PHONE_RE = re.compile(r"^\+?[0-9][0-9\- ]{5,18}[0-9]$")


@dataclass(frozen=True)
class Client:
    id: int
    name: str
    phone: str = ""
    birthday: Optional[date] = None


@dataclass(frozen=True)
class Visit:
    id: int
    client_id: int
    day: date
    treatment: str
    amount_cents: int


@dataclass(frozen=True)
class MessageLog:
    id: int
    client_id: int
    kind: str
    sent_day: date
    text: str = ""


# ---------------------------------------------------------------- validation

def validate_name(name: str) -> str:
    name = (name or "").strip()
    if not name:
        raise ValidationError("client name must not be empty")
    if len(name) > MAX_NAME_LEN:
        raise ValidationError(f"client name is longer than {MAX_NAME_LEN} characters")
    if any(ord(c) < 32 for c in name):
        raise ValidationError("client name contains control characters")
    return name


def validate_phone(phone: str) -> str:
    phone = (phone or "").strip()
    if not phone:
        return ""
    if len(phone) > MAX_PHONE_LEN or not _PHONE_RE.match(phone):
        raise ValidationError("phone must be 7-20 characters: digits, spaces, dashes, optional leading +")
    digits = sum(c.isdigit() for c in phone)
    if digits < 7 or digits > 15:
        raise ValidationError("phone must contain 7-15 digits")
    return phone


def validate_treatment(treatment: str) -> str:
    treatment = (treatment or "").strip()
    if not treatment:
        raise ValidationError("treatment must not be empty")
    if len(treatment) > MAX_TREATMENT_LEN:
        raise ValidationError(f"treatment is longer than {MAX_TREATMENT_LEN} characters")
    if any(ord(c) < 32 for c in treatment):
        raise ValidationError("treatment contains control characters")
    return treatment


def parse_date(value: str, field: str = "date") -> date:
    value = (value or "").strip()
    try:
        return date.fromisoformat(value)
    except ValueError:
        raise ValidationError(f"{field} must be YYYY-MM-DD, got {value!r}") from None


def validate_birthday(birthday: Optional[date], today: Optional[date] = None) -> Optional[date]:
    if birthday is None:
        return None
    today = today or date.today()
    if birthday > today:
        raise ValidationError("birthday must not be in the future")
    if birthday.year < 1900:
        raise ValidationError("birthday year must be 1900 or later")
    return birthday


def validate_visit_day(day: date, today: Optional[date] = None) -> date:
    today = today or date.today()
    if day > today:
        raise ValidationError("visit date must not be in the future")
    if day.year < 2000:
        raise ValidationError("visit date year must be 2000 or later")
    return day


def parse_amount_cents(value) -> int:
    """Parse a money amount ('180', '180.5', '180.50', 180) into cents."""
    if isinstance(value, bool):
        raise ValidationError("amount must be a number")
    if isinstance(value, int):
        cents = value * 100
    else:
        text = str(value).strip().replace(",", "")
        if not text:
            raise ValidationError("amount must not be empty")
        try:
            dec = Decimal(text)
        except InvalidOperation:
            raise ValidationError(f"amount is not a number: {value!r}") from None
        if dec != dec.quantize(Decimal("0.01")):
            raise ValidationError("amount may have at most two decimal places")
        cents = int(dec * 100)
    if cents < 0:
        raise ValidationError("amount must not be negative")
    if cents > MAX_AMOUNT_CENTS:
        raise ValidationError("amount is unreasonably large")
    return cents


def format_money(cents: int) -> str:
    sign = "-" if cents < 0 else ""
    cents = abs(cents)
    return f"{sign}{cents // 100:,}.{cents % 100:02d}"


def validate_kind(kind: str) -> str:
    kind = (kind or "").strip().lower()
    if kind not in MESSAGE_KINDS:
        raise ValidationError(f"message kind must be one of {MESSAGE_KINDS}")
    return kind


# ---------------------------------------------------------------- rhythm

def visit_gaps(visits: Sequence[Visit]) -> list[int]:
    """Positive day gaps between consecutive visits, oldest first."""
    days = sorted(v.day for v in visits)
    return [(b - a).days for a, b in zip(days, days[1:]) if (b - a).days > 0]


def typical_interval_days(visits: Sequence[Visit]) -> Optional[int]:
    """Median gap between visits, or None with fewer than two visits.

    The median (not the mean) keeps one long holiday or one extra visit
    from distorting the client's rhythm.
    """
    gaps = visit_gaps(visits)
    if not gaps:
        return None
    return max(1, round(statistics.median(gaps)))


def last_visit(visits: Sequence[Visit]) -> Optional[Visit]:
    return max(visits, key=lambda v: (v.day, v.id)) if visits else None


def expected_next_day(visits: Sequence[Visit]) -> Optional[date]:
    interval = typical_interval_days(visits)
    last = last_visit(visits)
    if interval is None or last is None:
        return None
    return last.day + timedelta(days=interval)


@dataclass(frozen=True)
class Rhythm:
    client_id: int
    visit_count: int
    interval_days: Optional[int]
    last_day: Optional[date]
    expected_day: Optional[date]
    days_since_last: Optional[int]
    overdue_days: int          # >0 when past expected date
    overdue_ratio: float       # days_since_last / interval (0 when unknown)
    status: str                # new | active | due_soon | overdue | lapsed


def rhythm(client_id: int, visits: Sequence[Visit], today: date,
           grace_days: int = DEFAULT_GRACE_DAYS) -> Rhythm:
    interval = typical_interval_days(visits)
    last = last_visit(visits)
    if last is None:
        return Rhythm(client_id, 0, None, None, None, None, 0, 0.0, "new")
    days_since = (today - last.day).days
    if interval is None:
        return Rhythm(client_id, len(visits), None, last.day, None,
                      days_since, 0, 0.0, "new")
    expected = last.day + timedelta(days=interval)
    overdue = (today - expected).days
    ratio = days_since / interval if interval else 0.0
    if ratio >= 2.0:
        status = "lapsed"
    elif overdue >= grace_days:
        status = "overdue"
    elif overdue >= -grace_days:
        status = "due_soon"
    else:
        status = "active"
    return Rhythm(client_id, len(visits), interval, last.day, expected,
                  days_since, overdue, ratio, status)


def is_due(r: Rhythm, grace_days: int = DEFAULT_GRACE_DAYS) -> bool:
    return r.interval_days is not None and r.overdue_days >= grace_days


def recently_messaged(messages: Iterable[MessageLog], kind: str, today: date,
                      cooldown_days: int = DEFAULT_COOLDOWN_DAYS) -> bool:
    """True if a message of this kind was marked sent inside the cooldown."""
    for m in messages:
        if m.kind == kind and 0 <= (today - m.sent_day).days < cooldown_days:
            return True
    return False


# ---------------------------------------------------------------- birthdays

def _birthday_in_year(birthday: date, year: int) -> date:
    try:
        return birthday.replace(year=year)
    except ValueError:
        # 29 February in a non-leap year: celebrate on 28 February.
        return date(year, 2, 28)


def next_birthday(birthday: date, today: date) -> date:
    candidate = _birthday_in_year(birthday, today.year)
    if candidate < today:
        candidate = _birthday_in_year(birthday, today.year + 1)
    return candidate


@dataclass(frozen=True)
class BirthdayInfo:
    client_id: int
    day: date          # upcoming occurrence
    days_until: int
    turning_age: int


def birthday_info(client: Client, today: date) -> Optional[BirthdayInfo]:
    if client.birthday is None:
        return None
    nxt = next_birthday(client.birthday, today)
    return BirthdayInfo(client.id, nxt, (nxt - today).days,
                        nxt.year - client.birthday.year)


def birthdays_within(clients: Iterable[Client], today: date,
                     days: int = 7) -> list[tuple[Client, BirthdayInfo]]:
    if days < 0:
        raise ValidationError("birthday window must not be negative")
    out = []
    for client in clients:
        info = birthday_info(client, today)
        if info is not None and info.days_until <= days:
            out.append((client, info))
    out.sort(key=lambda pair: (pair[1].days_until, pair[0].name))
    return out


# ---------------------------------------------------------------- messages

def first_name(name: str) -> str:
    parts = (name or "").strip().split()
    return parts[0] if parts else ""


_WINBACK_TEMPLATES = (
    "היי {name} 💛 מזמן לא ראינו אותך אצלנו! מתגעגעות אלייך. "
    "בא לך לקבוע תור ל{treatment} השבוע? נשמח לראות אותך 🌸",
    "שלום {name} 😊 עבר קצת זמן מאז הביקור האחרון שלך, וחשבנו עלייך. "
    "יש לנו מקומות פנויים השבוע ל{treatment} — מתאים לך שנקבע?",
    "היי {name} ✨ רק רצינו להגיד שאת חסרה לנו! "
    "אם בא לך להתפנק ב{treatment}, שלחי לנו הודעה ונמצא לך זמן נוח 💅",
)

_BIRTHDAY_TEMPLATES = (
    "מזל טוב {name}! 🎂🎉 מאחלות לך שנה מדהימה, בריאות והמון שמחה. "
    "לכבוד יום ההולדת מחכה לך פינוק קטן אצלנו — בואי לחגוג איתנו 💛",
    "יום הולדת שמח {name}! 🎈 שתהיה לך שנה יפה כמו שאת. "
    "נשמח לראות אותך השבוע ולפנק אותך לכבוד היום המיוחד 🌸",
)


def winback_message(client: Client, visits: Sequence[Visit]) -> str:
    last = last_visit(visits)
    treatment = last.treatment if last else "טיפול"
    template = _WINBACK_TEMPLATES[client.id % len(_WINBACK_TEMPLATES)]
    return template.format(name=first_name(client.name), treatment=treatment)


def birthday_message(client: Client) -> str:
    template = _BIRTHDAY_TEMPLATES[client.id % len(_BIRTHDAY_TEMPLATES)]
    return template.format(name=first_name(client.name))


def message_for(kind: str, client: Client, visits: Sequence[Visit]) -> str:
    kind = validate_kind(kind)
    return birthday_message(client) if kind == "birthday" else winback_message(client, visits)


# ---------------------------------------------------------------- return stats

def message_returned(message: MessageLog, visits: Sequence[Visit],
                     window_days: int = DEFAULT_RETURN_WINDOW_DAYS) -> bool:
    """True if the client visited within the window after the message."""
    return any(0 <= (v.day - message.sent_day).days <= window_days
               for v in visits if v.client_id == message.client_id)


@dataclass(frozen=True)
class ReturnStats:
    messages_sent: int
    clients_messaged: int
    clients_returned: int
    return_rate: float  # 0.0-1.0 over clients messaged


def return_stats(messages: Sequence[MessageLog], visits: Sequence[Visit],
                 window_days: int = DEFAULT_RETURN_WINDOW_DAYS) -> ReturnStats:
    by_client: dict[int, list[Visit]] = {}
    for v in visits:
        by_client.setdefault(v.client_id, []).append(v)
    messaged = {m.client_id for m in messages}
    returned = {m.client_id for m in messages
                if message_returned(m, by_client.get(m.client_id, []), window_days)}
    rate = len(returned) / len(messaged) if messaged else 0.0
    return ReturnStats(len(messages), len(messaged), len(returned), rate)
