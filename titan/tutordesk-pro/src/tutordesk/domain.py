"""דומיין TutorDesk Pro: סכמות, ולידציה, כסף וזמן."""

from __future__ import annotations

import re
from datetime import date, datetime, time, timezone
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP
from typing import Any

from .errors import ValidationError

__all__ = [
    "STATUSES",
    "TABLES",
    "FIELDS",
    "REQUIRED",
    "validate_record",
    "parse_dt",
    "to_agorot",
    "format_ils",
    "now_iso",
]

STATUSES: dict[str, set[str]] = {
    "students": {"active", "paused", "graduated", "archived"},
    "tutors": {"active", "paused", "archived"},
    "packages": {"active", "exhausted", "expired", "refunded", "cancelled"},
    "lessons": {"scheduled", "completed", "cancelled", "no_show", "rescheduled"},
    "payments": {"pending", "paid", "partial", "overdue", "refunded", "cancelled"},
}

TABLES = ("students", "tutors", "packages", "lessons", "payments", "progress_notes")

FIELDS: dict[str, tuple[str, ...]] = {
    "students": ("name", "subject", "level", "guardian_name", "contact", "status", "notes"),
    "tutors": ("name", "subjects", "contact", "hourly_rate_agorot", "status", "notes"),
    "packages": (
        "student_id", "title", "total_sessions", "used_sessions", "price_agorot",
        "valid_from", "valid_until", "status", "notes",
    ),
    "lessons": (
        "student_id", "tutor_id", "package_id", "subject", "starts_at",
        "duration_minutes", "status", "topic", "homework", "notes",
    ),
    "payments": (
        "student_id", "package_id", "amount_agorot", "due_date", "paid_at",
        "method", "status", "notes",
    ),
    "progress_notes": ("student_id", "lesson_id", "skill", "score", "note", "created_for"),
}

REQUIRED: dict[str, tuple[str, ...]] = {
    "students": ("name",),
    "tutors": ("name",),
    "packages": ("student_id", "title", "total_sessions"),
    "lessons": ("student_id", "starts_at"),
    "payments": ("student_id", "amount_agorot"),
    "progress_notes": ("student_id", "skill"),
}

_DEFAULT_STATUS = {
    "students": "active",
    "tutors": "active",
    "packages": "active",
    "lessons": "scheduled",
    "payments": "pending",
}

_INTEGER_FIELDS = {
    "student_id", "tutor_id", "package_id", "lesson_id",
    "hourly_rate_agorot", "total_sessions", "used_sessions",
    "price_agorot", "duration_minutes", "amount_agorot", "score",
}
_ID_FIELDS = {"student_id", "tutor_id", "package_id", "lesson_id"}
# שדות תאריך/שעה; starts_at ו-paid_at מנורמלים ל-ISO עם Z,
# תאריך בלבד בשאר השדות נשמר כ-YYYY-MM-DD.
_DATETIME_FIELDS = {"starts_at", "paid_at"}
_DATE_FIELDS = {"valid_from", "valid_until", "due_date", "created_for"}
_DATE_ONLY_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")


def now_iso() -> str:
    """הזמן הנוכחי ב-UTC, ISO-8601 עם Z."""
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def parse_dt(value: Any) -> datetime:
    """מפרסר תאריך/שעה ISO ל-datetime מודע-אזור ב-UTC.

    מקבל date בלבד (חצות UTC), סיומת Z, offset, או בלי offset (=UTC),
    וגם אובייקטי date/datetime.
    """
    if isinstance(value, datetime):
        dt = value
    elif isinstance(value, date):
        dt = datetime.combine(value, time.min)
    elif isinstance(value, str):
        text = value.strip()
        if not text:
            raise ValidationError("תאריך ריק")
        if _DATE_ONLY_RE.match(text):
            try:
                parsed_date = date.fromisoformat(text)
            except ValueError as exc:
                raise ValidationError(f"תאריך לא תקין: {value!r}") from exc
            dt = datetime.combine(parsed_date, time.min)
        else:
            candidate = text[:-1] + "+00:00" if text.endswith(("Z", "z")) else text
            # רווח במקום T מקובל ב-ISO; fromisoformat מטפל בו.
            try:
                dt = datetime.fromisoformat(candidate)
            except ValueError as exc:
                raise ValidationError(f"תאריך/שעה לא תקינים: {value!r}") from exc
    else:
        raise ValidationError(f"תאריך/שעה לא תקינים: {value!r}")
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


def _iso_z(dt: datetime) -> str:
    """מחזיר ISO עם Z, בלי מיקרו-שניות מיותרות."""
    dt = dt.astimezone(timezone.utc)
    if dt.microsecond:
        return dt.strftime("%Y-%m-%dT%H:%M:%S.%f")[:-3] + "Z" if dt.microsecond % 1000 == 0 \
            else dt.strftime("%Y-%m-%dT%H:%M:%S.%f") + "Z"
    return dt.strftime("%Y-%m-%dT%H:%M:%SZ")


def to_agorot(value: Any) -> int:
    """ממיר סכום בשקלים לאגורות שלמות (Decimal, ROUND_HALF_UP)."""
    if isinstance(value, bool) or value is None:
        raise ValidationError(f"סכום לא תקין: {value!r}")
    if isinstance(value, Decimal):
        amount = value
    elif isinstance(value, int):
        amount = Decimal(value)
    elif isinstance(value, float):
        amount = Decimal(str(value))
    elif isinstance(value, str):
        text = value.strip().replace(",", "").replace("₪", "").strip()
        if not text:
            raise ValidationError("סכום ריק")
        try:
            amount = Decimal(text)
        except InvalidOperation as exc:
            raise ValidationError(f"סכום לא תקין: {value!r}") from exc
    else:
        raise ValidationError(f"סכום לא תקין: {value!r}")
    if not amount.is_finite():
        raise ValidationError(f"סכום לא תקין: {value!r}")
    if amount < 0:
        raise ValidationError("סכום לא יכול להיות שלילי")
    return int((amount * 100).quantize(Decimal("1"), rounding=ROUND_HALF_UP))


def format_ils(agorot: int) -> str:
    """מעצב אגורות כסכום בשקלים, למשל ``1,234.50 ₪``."""
    if isinstance(agorot, bool) or not isinstance(agorot, int):
        # מאפשר Decimal/מחרוזת מספרית שלמה, דוחה שברי אגורה.
        try:
            dec = Decimal(str(agorot))
        except (InvalidOperation, ValueError) as exc:
            raise ValidationError(f"אגורות לא תקינות: {agorot!r}") from exc
        if not dec.is_finite() or dec != dec.to_integral_value():
            raise ValidationError(f"אגורות לא תקינות: {agorot!r}")
        agorot = int(dec)
    sign = "-" if agorot < 0 else ""
    shekels, remainder = divmod(abs(agorot), 100)
    return f"{sign}{shekels:,}.{remainder:02d} ₪"


def _clean_int(table: str, field: str, value: Any) -> int:
    """מנקה ובודק שדה מספר שלם."""
    if isinstance(value, bool):
        raise ValidationError(f"{table}.{field}: נדרש מספר שלם")
    if isinstance(value, int):
        number = value
    elif isinstance(value, float) and value.is_integer():
        number = int(value)
    elif isinstance(value, str):
        text = value.strip()
        try:
            number = int(text, 10)
        except ValueError as exc:
            raise ValidationError(f"{table}.{field}: נדרש מספר שלם") from exc
    else:
        raise ValidationError(f"{table}.{field}: נדרש מספר שלם")
    if number < 0:
        raise ValidationError(f"{table}.{field}: לא יכול להיות שלילי")
    if field in _ID_FIELDS and number == 0:
        raise ValidationError(f"{table}.{field}: מזהה חייב להיות חיובי")
    if field == "total_sessions" and number == 0:
        raise ValidationError(f"{table}.total_sessions: חייב להיות גדול מאפס")
    if field == "duration_minutes" and not 5 <= number <= 480:
        raise ValidationError(f"{table}.duration_minutes: חייב להיות בין 5 ל-480")
    if field == "score" and not 0 <= number <= 100:
        raise ValidationError(f"{table}.score: חייב להיות בין 0 ל-100")
    return number


def _clean_date_field(table: str, field: str, value: Any) -> str:
    """בודק שדה תאריך ומחזיר אותו מנורמל."""
    if isinstance(value, (date, datetime)):
        dt = parse_dt(value)
        if field in _DATE_FIELDS and not isinstance(value, datetime):
            return value.isoformat()
        return _iso_z(dt)
    if not isinstance(value, str):
        raise ValidationError(f"{table}.{field}: תאריך לא תקין")
    text = value.strip()
    dt = parse_dt(text)  # מעלה ValidationError אם לא תקין
    if field in _DATE_FIELDS and _DATE_ONLY_RE.match(text):
        return text
    return _iso_z(dt)


def validate_record(table: str, data: Any, partial: bool = False) -> dict:
    """מנקה ובודק רשומה לטבלה; מחזיר dict נקי או מעלה ValidationError.

    ב-``partial=True`` (עדכון) לא נדרשים שדות חובה ולא נוספות ברירות מחדל.
    מחרוזות ריקות בשדות אופציונליים הופכות ל-None.
    """
    if table not in FIELDS:
        raise ValidationError(f"טבלה לא מוכרת: {table!r}")
    if not isinstance(data, dict):
        raise ValidationError(f"{table}: נדרש dict")

    unknown = sorted(set(data) - set(FIELDS[table]))
    if unknown:
        raise ValidationError(f"{table}: שדות לא מוכרים: {', '.join(unknown)}")

    cleaned: dict[str, Any] = {}
    for field in FIELDS[table]:
        if field not in data:
            continue
        value = data[field]
        if isinstance(value, str):
            value = value.strip()
            if value == "":
                value = None
        if value is None:
            cleaned[field] = None
        elif field in _INTEGER_FIELDS:
            cleaned[field] = _clean_int(table, field, value)
        elif field in _DATETIME_FIELDS or field in _DATE_FIELDS:
            cleaned[field] = _clean_date_field(table, field, value)
        elif isinstance(value, str):
            cleaned[field] = value
        else:
            raise ValidationError(f"{table}.{field}: נדרשת מחרוזת")

    if not partial:
        if table == "packages":
            cleaned.setdefault("used_sessions", 0)
            if cleaned["used_sessions"] is None:
                cleaned["used_sessions"] = 0
        if table == "lessons":
            cleaned.setdefault("duration_minutes", 60)
            if cleaned["duration_minutes"] is None:
                cleaned["duration_minutes"] = 60
        if table in _DEFAULT_STATUS:
            if cleaned.get("status") is None:
                cleaned["status"] = _DEFAULT_STATUS[table]

    for field in REQUIRED[table]:
        if field not in cleaned:
            if not partial:
                raise ValidationError(f"{table}.{field}: שדה חובה חסר")
        elif cleaned[field] is None:
            raise ValidationError(f"{table}.{field}: שדה חובה ריק")

    if partial:
        for field in ("status", "used_sessions", "duration_minutes"):
            if field in cleaned and cleaned[field] is None:
                raise ValidationError(f"{table}.{field}: לא יכול להיות ריק")

    status = cleaned.get("status")
    if status is not None and table in STATUSES and status not in STATUSES[table]:
        raise ValidationError(
            f"{table}.status: סטטוס לא חוקי {status!r}; "
            f"מותר: {', '.join(sorted(STATUSES[table]))}"
        )

    if table == "packages":
        used, total = cleaned.get("used_sessions"), cleaned.get("total_sessions")
        if used is not None and total is not None and used > total:
            raise ValidationError("packages.used_sessions: גדול מ-total_sessions")
        valid_from, valid_until = cleaned.get("valid_from"), cleaned.get("valid_until")
        if valid_from and valid_until and parse_dt(valid_until) < parse_dt(valid_from):
            raise ValidationError("packages.valid_until: לפני valid_from")

    return cleaned
