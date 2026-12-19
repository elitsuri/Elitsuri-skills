"""מנוע צינור המכירות של SystemDesk Ops.

פונקציות טהורות בלבד: הקלט הוא ``list[dict]`` כפי שהוא מגיע מהמאגר,
אין גישה לרשת/דיסק ואין שליחת הודעות. כל פונקציה שרגישה לזמן מקבלת
``now`` אופציונלי (``datetime``) כדי שהבדיקות יהיו דטרמיניסטיות;
כשלא מועבר ``now`` משתמשים בזמן הנוכחי ב-UTC.
"""

from __future__ import annotations

import math
from datetime import datetime, timezone
from typing import Any, Iterable, Optional

__all__ = [
    "lead_score",
    "due_followups",
    "pipeline_forecast",
    "conversion_stats",
    "next_action",
]

LEAD_STATUSES = (
    "new",
    "contacted",
    "qualified",
    "proposal",
    "negotiation",
    "won",
    "lost",
    "do_not_contact",
)
QUOTE_STATUSES = ("draft", "sent", "accepted", "rejected", "expired")

# סטטוסים שבהם אין טעם בפולואפ נוסף.
_CLOSED_LEAD_STATUSES = frozenset({"won", "lost", "do_not_contact"})
# הצעות שעדיין פתוחות לצורך תחזית.
_OPEN_QUOTE_STATUSES = frozenset({"draft", "sent"})

MAX_FOLLOWUPS = 3

# ניקוד שלב במכירה (מתוך 100) — ככל שהליד מתקדם בצינור, הציון עולה.
_STAGE_POINTS = {
    "new": 0.0,
    "contacted": 5.0,
    "qualified": 12.0,
    "proposal": 18.0,
    "negotiation": 25.0,
    "won": 40.0,
}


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


# --------------------------------------------------------------------------
# ציון ליד
# --------------------------------------------------------------------------

def lead_score(lead: dict, now: Optional[datetime] = None) -> int:
    """ציון ליד 0–100.

    הרכב: רמת עניין (עד 60), שלב בצינור (עד 40), תקציב (עד 10),
    טריות קשר אחרון (עד 5), בניכוי פולואפים שכבר בוצעו (עד 9-).
    ליד ``lost`` או ``do_not_contact`` מקבל תמיד 0, וליד ``won`` מקבל 100.
    """
    if not isinstance(lead, dict):
        return 0
    status = _status(lead)
    if status in ("lost", "do_not_contact"):
        return 0
    if status == "won":
        return 100

    moment = _resolve_now(now)
    interest = min(100.0, max(0.0, _num(lead.get("interest"))))
    score = interest * 0.6
    score += _STAGE_POINTS.get(status, 0.0)

    budget = _num(lead.get("budget_ils"))
    if budget >= 10_000:
        score += 10.0
    elif budget >= 5_000:
        score += 7.0
    elif budget >= 2_000:
        score += 4.0
    elif budget > 0:
        score += 2.0

    last_contact = _parse_dt(lead.get("last_contact_at"))
    if last_contact is not None:
        age_days = (moment - last_contact).total_seconds() / 86_400
        if age_days <= 7:
            score += 5.0
        elif age_days <= 30:
            score += 2.0

    followups = max(0.0, _num(lead.get("followups")))
    score -= min(9.0, followups * 3.0)

    return int(round(min(100.0, max(0.0, score))))


# --------------------------------------------------------------------------
# פולואפים שהגיע זמנם
# --------------------------------------------------------------------------

def due_followups(
    leads: Optional[Iterable[dict]], now: Optional[datetime] = None
) -> list[dict]:
    """לידים שצריך לחזור אליהם עכשיו, ממוינים לפי ציון יורד.

    נכלל ליד רק אם: הוא לא ``won``/``lost``/``do_not_contact``,
    בוצעו לו פחות מ-3 פולואפים, וגם (מועד הפולואפ הבא עבר
    או שמעולם לא היה קשר אחרון).
    """
    moment = _resolve_now(now)
    due: list[dict] = []
    for lead in _rows(leads):
        if _status(lead) in _CLOSED_LEAD_STATUSES:
            continue
        if _num(lead.get("followups")) >= MAX_FOLLOWUPS:
            continue
        next_at = _parse_dt(lead.get("next_followup_at"))
        last_contact = _parse_dt(lead.get("last_contact_at"))
        if not ((next_at is not None and next_at <= moment) or last_contact is None):
            continue
        due.append(dict(lead))

    def sort_key(lead: dict) -> tuple:
        next_at = _parse_dt(lead.get("next_followup_at"))
        return (
            -lead_score(lead, moment),
            next_at is None,
            next_at or moment,
            _num(lead.get("id")),
        )

    due.sort(key=sort_key)
    return due


# --------------------------------------------------------------------------
# תחזית הצעות מחיר
# --------------------------------------------------------------------------

def pipeline_forecast(
    quotes: Optional[Iterable[dict]], now: Optional[datetime] = None
) -> dict:
    """תחזית צינור מהצעות מחיר.

    ``open_ils`` — סכום ההצעות הפתוחות (draft/sent שטרם פג תוקפן).
    ``weighted_ils`` — אותו סכום משוקלל בהסתברות הסגירה של כל הצעה
    (הצעה בלי הסתברות תורמת 0 לשקלול; לא ממציאים הסתברות).
    ``count_by_status`` — ספירה לכל סטטוס מוכר (כולל אפסים).
    """
    moment = _resolve_now(now)
    count_by_status = {status: 0 for status in QUOTE_STATUSES}
    open_total = 0.0
    weighted_total = 0.0

    for quote in _rows(quotes):
        status = _status(quote)
        if status in count_by_status:
            count_by_status[status] += 1
        if status not in _OPEN_QUOTE_STATUSES:
            continue
        valid_until = _parse_dt(quote.get("valid_until"))
        if valid_until is not None and valid_until < moment:
            continue  # פג תוקף בפועל, גם אם הסטטוס עדיין פתוח
        amount = max(0.0, _num(quote.get("amount_ils")))
        probability = min(100.0, max(0.0, _num(quote.get("probability"))))
        open_total += amount
        weighted_total += amount * probability / 100.0

    return {
        "weighted_ils": _money(weighted_total),
        "open_ils": _money(open_total),
        "count_by_status": count_by_status,
    }


# --------------------------------------------------------------------------
# סטטיסטיקת המרה
# --------------------------------------------------------------------------

def conversion_stats(leads: Optional[Iterable[dict]]) -> dict:
    """סיכום לידים: סך הכול, פילוח לפי סטטוס ושיעור זכייה.

    ``win_rate`` הוא won / (won + lost) — שיעור הזכייה מתוך לידים
    שנסגרו, כשבר 0–1 (0 כשאין לידים סגורים).
    """
    rows = _rows(leads)
    by_status = {status: 0 for status in LEAD_STATUSES}
    for lead in rows:
        status = _status(lead)
        if status in by_status:
            by_status[status] += 1
    closed = by_status["won"] + by_status["lost"]
    win_rate = round(by_status["won"] / closed, 4) if closed else 0.0
    return {"total": len(rows), "by_status": by_status, "win_rate": win_rate}


# --------------------------------------------------------------------------
# פעולה הבאה מומלצת (עברית)
# --------------------------------------------------------------------------

def next_action(lead: dict, now: Optional[datetime] = None) -> str:
    """הפעולה הבאה המומלצת לליד, בעברית. המלצה בלבד — לא נשלח דבר."""
    if not isinstance(lead, dict):
        return "אין נתוני ליד — לבדוק את הרשומה"
    moment = _resolve_now(now)
    status = _status(lead)

    if status == "do_not_contact":
        return "לא ליצור קשר — הליד ביקש להפסיק פניות"
    if status == "lost":
        return "לסגור את הליד ולתעד את סיבת האובדן"
    if status == "won":
        return "להעביר את הליד ללקוח פעיל ולפתוח פרויקט"

    if _num(lead.get("followups")) >= MAX_FOLLOWUPS:
        return "עצירת מעקב לאחר 3 פולואפים — לבדוק ידנית לפני פנייה נוספת"

    next_at = _parse_dt(lead.get("next_followup_at"))
    last_contact = _parse_dt(lead.get("last_contact_at"))
    if next_at is not None and next_at <= moment:
        return "לבצע פולואפ עכשיו — הגיע מועד החזרה שנקבע"
    if last_contact is None and status in ("", "new"):
        return "ליצור קשר ראשוני ולהבין את הצורך"

    stage_actions = {
        "new": "ליצור קשר ראשוני ולהבין את הצורך",
        "contacted": "לברר צורך, תקציב ולוח זמנים כדי להסמיך את הליד",
        "qualified": "להכין הצעת מחיר מותאמת ולשלוח לאישור פנימי",
        "proposal": "לוודא שההצעה התקבלה ולתאם שיחת המשך",
        "negotiation": "לסכם תנאים סופיים ולתעד את ההסכמות בכתב",
    }
    action = stage_actions.get(status, "לבדוק את מצב הליד ולעדכן את הסטטוס")
    if next_at is not None and next_at > moment:
        action += f" (פולואפ הבא מתוכנן ל-{next_at.date().isoformat()})"
    return action
