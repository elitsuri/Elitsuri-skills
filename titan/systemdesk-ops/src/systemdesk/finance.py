"""מנוע הכספים של SystemDesk Ops.

פונקציות טהורות בלבד על ``list[dict]``: אין גישה לרשת/דיסק,
אין שליחת הודעות ואין הבטחות הכנסה — רק סיכום של נתונים קיימים.
כל הסכומים בשקלים (ILS) ומעוגלים לשתי ספרות אחרי הנקודה.
``now`` אופציונלי (``datetime``) לבדיקות דטרמיניסטיות.
"""

from __future__ import annotations

import math
from datetime import datetime, timezone
from typing import Any, Iterable, Optional

__all__ = ["finance_summary", "overdue_payments", "monthly_series"]


# --------------------------------------------------------------------------
# עזרים פנימיים (טהורים, בלי תלות במודולים אחרים)
# --------------------------------------------------------------------------

def _rows(items: Optional[Iterable[Any]]) -> list[dict]:
    """מחזיר רק שורות שהן dict; None מתפרש כרשימה ריקה."""
    if not items:
        return []
    return [row for row in items if isinstance(row, dict)]


def _num(value: Any, default: float = 0.0) -> float:
    """המרה בטוחה למספר: bool/NaN/inf/טקסט לא מספרי חוזרים לברירת המחדל."""
    if isinstance(value, bool) or value is None:
        return default
    try:
        number = float(value)
    except (TypeError, ValueError):
        return default
    if math.isnan(number) or math.isinf(number):
        return default
    return number


def _amount(row: dict, field: str) -> float:
    """סכום כספי לא-שלילי משדה נתון."""
    return max(0.0, _num(row.get(field)))


def _parse_dt(value: Any) -> Optional[datetime]:
    """מפענח תאריך ISO-8601 (כולל סיומת Z ותאריך בלבד) ל-datetime מודע-אזור."""
    if value is None or value == "":
        return None
    if isinstance(value, datetime):
        parsed = value
    elif isinstance(value, str):
        text = value.strip()
        if not text:
            return None
        if text.endswith(("Z", "z")):
            text = text[:-1] + "+00:00"
        try:
            parsed = datetime.fromisoformat(text)
        except ValueError:
            return None
    else:
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed.astimezone(timezone.utc)


def _resolve_now(now: Optional[datetime]) -> datetime:
    parsed = _parse_dt(now)
    return parsed if parsed is not None else datetime.now(timezone.utc)


def _status(row: dict) -> str:
    return str(row.get("status") or "").strip().lower()


def _money(value: float) -> float:
    return round(max(0.0, value), 2)


def _is_overdue(payment: dict, moment: datetime) -> bool:
    """באיחור = סטטוס overdue, או pending שמועד התשלום שלו עבר."""
    status = _status(payment)
    if status == "overdue":
        return True
    if status == "pending":
        due_at = _parse_dt(payment.get("due_at"))
        return due_at is not None and due_at < moment
    return False


# --------------------------------------------------------------------------
# סיכום כספי
# --------------------------------------------------------------------------

def finance_summary(
    payments: Optional[Iterable[dict]],
    clients: Optional[Iterable[dict]],
    quotes: Optional[Iterable[dict]],
    now: Optional[datetime] = None,
) -> dict:
    """סיכום כספי מהנתונים הקיימים בלבד.

    הדליים הדדית-בלעדיים כדי שלא תהיה ספירה כפולה:
    ``paid_total`` שולם, ``overdue_total`` באיחור (כולל pending שעבר
    מועדו), ``pending_total`` ממתין וטרם הגיע מועדו. תשלומי
    refunded/cancelled לא נספרים באף דלי.
    ``mrr`` הוא סכום הערך החודשי של לקוחות פעילים ו-``arr`` הוא mrr*12.
    ``collection_rate`` הוא paid / (paid + pending + overdue), שבר 0–1.
    """
    moment = _resolve_now(now)
    paid_total = 0.0
    pending_total = 0.0
    overdue_total = 0.0

    for payment in _rows(payments):
        amount = _amount(payment, "amount_ils")
        if _status(payment) == "paid":
            paid_total += amount
        elif _is_overdue(payment, moment):
            overdue_total += amount
        elif _status(payment) == "pending":
            pending_total += amount

    active_clients = [c for c in _rows(clients) if _status(c) == "active"]
    mrr = sum(_amount(c, "monthly_value_ils") for c in active_clients)
    accepted_quotes_total = sum(
        _amount(q, "amount_ils") for q in _rows(quotes) if _status(q) == "accepted"
    )

    billable = paid_total + pending_total + overdue_total
    collection_rate = round(paid_total / billable, 4) if billable > 0 else 0.0

    return {
        "paid_total": _money(paid_total),
        "pending_total": _money(pending_total),
        "overdue_total": _money(overdue_total),
        "mrr": _money(mrr),
        "arr": _money(mrr * 12),
        "collection_rate": collection_rate,
        "accepted_quotes_total": _money(accepted_quotes_total),
        "active_clients": len(active_clients),
    }


# --------------------------------------------------------------------------
# תשלומים באיחור
# --------------------------------------------------------------------------

def overdue_payments(
    payments: Optional[Iterable[dict]], now: Optional[datetime] = None
) -> list[dict]:
    """תשלומים באיחור, ממוינים לפי מועד תשלום עולה (הישן ביותר ראשון)."""
    moment = _resolve_now(now)
    overdue = [dict(p) for p in _rows(payments) if _is_overdue(p, moment)]

    def sort_key(payment: dict) -> tuple:
        due_at = _parse_dt(payment.get("due_at"))
        return (due_at is None, due_at or moment, _num(payment.get("id")))

    overdue.sort(key=sort_key)
    return overdue


# --------------------------------------------------------------------------
# סדרה חודשית של תשלומים ששולמו
# --------------------------------------------------------------------------

def monthly_series(payments: Optional[Iterable[dict]]) -> list[dict]:
    """סכום ומספר תשלומים ששולמו, מקובצים לפי חודש (``YYYY-MM``).

    החודש נקבע לפי ``paid_at``; אם חסר, לפי ``due_at`` ואז ``created_at``.
    תשלום ששולם בלי שום תאריך תקין לא נכלל בסדרה. ממוין כרונולוגית.
    """
    buckets: dict[str, dict] = {}
    for payment in _rows(payments):
        if _status(payment) != "paid":
            continue
        moment = (
            _parse_dt(payment.get("paid_at"))
            or _parse_dt(payment.get("due_at"))
            or _parse_dt(payment.get("created_at"))
        )
        if moment is None:
            continue
        month = f"{moment.year:04d}-{moment.month:02d}"
        bucket = buckets.setdefault(month, {"month": month, "paid_ils": 0.0, "count": 0})
        bucket["paid_ils"] += _amount(payment, "amount_ils")
        bucket["count"] += 1

    series = [buckets[month] for month in sorted(buckets)]
    for bucket in series:
        bucket["paid_ils"] = _money(bucket["paid_ils"])
    return series
