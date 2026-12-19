"""מנוע התפעול של SystemDesk Ops.

פונקציות טהורות בלבד על ``list[dict]``: אין גישה לרשת/דיסק ואין
שליחת הודעות. סיבות והתראות בעברית. ``now`` אופציונלי (``datetime``)
לבדיקות דטרמיניסטיות; כשלא מועבר משתמשים בזמן הנוכחי ב-UTC.
"""

from __future__ import annotations

import math
from datetime import datetime, timedelta, timezone
from typing import Any, Iterable, Optional

__all__ = [
    "project_health",
    "automation_alerts",
    "content_calendar",
    "tutoring_summary",
    "schedule_conflicts",
    "task_board",
]

TASK_STATUSES = ("todo", "doing", "blocked", "done")
CONTENT_STATUSES = ("idea", "draft", "review", "scheduled", "published")

_OPEN_TASK_STATUSES = frozenset({"todo", "doing", "blocked"})
_PRIORITY_RANK = {"critical": 0, "high": 1, "normal": 2, "low": 3}
_SEVERITY_RANK = {"critical": 0, "warning": 1}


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


def _is_paid(session: dict) -> bool:
    paid = session.get("paid")
    if isinstance(paid, bool):
        return paid
    return _num(paid) == 1


# --------------------------------------------------------------------------
# בריאות פרויקטים
# --------------------------------------------------------------------------

def project_health(
    projects: Optional[Iterable[dict]],
    tasks: Optional[Iterable[dict]],
    now: Optional[datetime] = None,
) -> list[dict]:
    """בריאות לכל פרויקט: green/yellow/red עם סיבות בעברית.

    אדום: מועד היעד עבר, 2+ משימות חסומות, או יעד בתוך 3 ימים
    עם התקדמות מתחת ל-50%. צהוב: משימה חסומה, יעד בתוך 7 ימים
    עם התקדמות מתחת ל-80%, או פרויקט בבנייה/סקירה בלי משימות.
    הסדר נשמר כסדר הקלט.
    """
    moment = _resolve_now(now)
    tasks_by_project: dict[Any, list[dict]] = {}
    for task in _rows(tasks):
        tasks_by_project.setdefault(task.get("project_id"), []).append(task)

    results: list[dict] = []
    for project in _rows(projects):
        project_tasks = tasks_by_project.get(project.get("id"), [])
        open_tasks = sum(1 for t in project_tasks if _status(t) in _OPEN_TASK_STATUSES)
        blocked_tasks = sum(1 for t in project_tasks if _status(t) == "blocked")
        status = _status(project)
        progress = min(100.0, max(0.0, _num(project.get("progress"))))
        due_at = _parse_dt(project.get("due_at"))

        reasons: list[str] = []
        health = "green"
        if status == "done":
            reasons.append("הפרויקט הסתיים")
        elif status == "cancelled":
            health = "yellow"
            reasons.append("הפרויקט בוטל")
        else:
            if due_at is not None and due_at < moment:
                health = "red"
                reasons.append(f"מועד היעד עבר ({due_at.date().isoformat()})")
            if blocked_tasks >= 2:
                health = "red"
                reasons.append(f"{blocked_tasks} משימות חסומות")
            elif blocked_tasks == 1:
                if health != "red":
                    health = "yellow"
                reasons.append("משימה אחת חסומה")
            if due_at is not None and due_at >= moment:
                days_left = (due_at - moment).total_seconds() / 86_400
                if days_left <= 3 and progress < 50:
                    health = "red"
                    reasons.append("היעד קרוב וההתקדמות מתחת ל-50%")
                elif days_left <= 7 and progress < 80:
                    if health != "red":
                        health = "yellow"
                    reasons.append("היעד בתוך שבוע וההתקדמות מתחת ל-80%")
            if status in ("build", "review") and not project_tasks:
                if health == "green":
                    health = "yellow"
                reasons.append("אין משימות מוגדרות לפרויקט פעיל")
            if not reasons:
                reasons.append("אין חסימות ידועות — הפרויקט מתקדם לפי התוכנית")

        results.append(
            {
                "id": project.get("id"),
                "title": project.get("title") or "",
                "health": health,
                "reasons": reasons,
                "open_tasks": open_tasks,
                "blocked_tasks": blocked_tasks,
            }
        )
    return results


# --------------------------------------------------------------------------
# התראות אוטומציות
# --------------------------------------------------------------------------

def automation_alerts(
    automations: Optional[Iterable[dict]],
    runs: Optional[Iterable[dict]],
    now: Optional[datetime] = None,
) -> list[dict]:
    """התראה אחת לכל אוטומציה בעייתית, חמורה קודם.

    ``critical``: סטטוס failed, הריצה האחרונה נכשלה, או שלא הייתה
    הצלחה מעבר ל-SLA. ``warning``: לא הייתה הצלחה מעבר למרווח
    הצפוי, או שמעולם לא נרשמה הצלחה באוטומציה פעילה.
    אוטומציה מושהית (paused) לא מייצרת התראה.
    """
    moment = _resolve_now(now)

    runs_by_automation: dict[Any, list[dict]] = {}
    for run in _rows(runs):
        runs_by_automation.setdefault(run.get("automation_id"), []).append(run)

    alerts: list[dict] = []
    for automation in _rows(automations):
        status = _status(automation)
        if status == "paused":
            continue
        automation_id = automation.get("id")
        own_runs = runs_by_automation.get(automation_id, [])

        def run_moment(run: dict) -> datetime:
            return (
                _parse_dt(run.get("started_at"))
                or _parse_dt(run.get("created_at"))
                or datetime.min.replace(tzinfo=timezone.utc)
            )

        latest_run = max(own_runs, key=run_moment) if own_runs else None

        # ההצלחה האחרונה היא המאוחרת מבין השדה על האוטומציה וריצות
        # ה-success בפועל — שדה ישן לא מסתיר ריצה מוצלחת חדשה יותר,
        # וריצה ישנה לא מסתירה שדה חדש יותר.
        success_candidates = [_parse_dt(automation.get("last_success_at"))]
        success_candidates += [
            _parse_dt(r.get("finished_at")) or _parse_dt(r.get("started_at"))
            for r in own_runs
            if _status(r) == "success"
        ]
        success_candidates = [m for m in success_candidates if m is not None]
        last_success = max(success_candidates) if success_candidates else None

        severity: Optional[str] = None
        reason = ""
        if status == "failed":
            severity, reason = "critical", "האוטומציה במצב כשל"
        elif latest_run is not None and _status(latest_run) == "failed":
            severity = "critical"
            error = str(latest_run.get("error") or "").strip()
            reason = "הריצה האחרונה נכשלה" + (f": {error}" if error else "")

        if status == "active":
            sla_hours = _num(automation.get("sla_hours"))
            interval_hours = _num(automation.get("expected_interval_hours"))
            if last_success is None:
                if severity is None:
                    severity, reason = "warning", "מעולם לא נרשמה ריצה מוצלחת"
            else:
                silent_hours = (moment - last_success).total_seconds() / 3600
                if sla_hours > 0 and silent_hours > sla_hours:
                    if severity != "critical":
                        severity = "critical"
                        reason = (
                            f"אין הצלחה כבר {silent_hours:.0f} שעות "
                            f"(SLA: {sla_hours:g} שעות)"
                        )
                elif interval_hours > 0 and silent_hours > interval_hours:
                    if severity is None:
                        severity = "warning"
                        reason = (
                            f"אין הצלחה כבר {silent_hours:.0f} שעות "
                            f"(מרווח צפוי: {interval_hours:g} שעות)"
                        )

        if severity is not None:
            alerts.append(
                {
                    "automation_id": automation_id,
                    "name": automation.get("name") or "",
                    "severity": severity,
                    "reason": reason,
                }
            )

    alerts.sort(
        key=lambda a: (_SEVERITY_RANK.get(a["severity"], 9), _num(a["automation_id"]))
    )
    return alerts


# --------------------------------------------------------------------------
# לוח תוכן
# --------------------------------------------------------------------------

def content_calendar(items: Optional[Iterable[dict]]) -> dict:
    """ספירת פריטי תוכן לפי סטטוס + רשימת מתוזמנים קרובים.

    ``upcoming`` הם פריטים בסטטוס scheduled, ממוינים לפי
    ``scheduled_at`` עולה (בלי תאריך — בסוף).
    """
    calendar: dict[str, Any] = {status: 0 for status in CONTENT_STATUSES}
    upcoming: list[dict] = []
    for item in _rows(items):
        status = _status(item)
        if status in calendar:
            calendar[status] += 1
        if status == "scheduled":
            upcoming.append(dict(item))

    def sort_key(item: dict) -> tuple:
        scheduled_at = _parse_dt(item.get("scheduled_at"))
        return (scheduled_at is None, scheduled_at or datetime.max.replace(tzinfo=timezone.utc),
                _num(item.get("id")))

    upcoming.sort(key=sort_key)
    calendar["upcoming"] = upcoming
    return calendar


# --------------------------------------------------------------------------
# סיכום שיעורים פרטיים
# --------------------------------------------------------------------------

def tutoring_summary(sessions: Optional[Iterable[dict]]) -> dict:
    """סיכום שיעורים: סך הכול, בוצעו, הכנסה ששולמה, חוב פתוח ואי-הגעה.

    ``revenue_ils`` — שיעורים שבוצעו ושולמו. ``unpaid_ils`` — שיעורים
    שבוצעו וטרם שולמו. ``no_show_rate`` הוא no_show / (done + no_show),
    שבר 0–1 (0 כשאין שיעורים שהסתיימו בהגעה או באי-הגעה).
    """
    rows = _rows(sessions)
    done = [s for s in rows if _status(s) == "done"]
    no_shows = sum(1 for s in rows if _status(s) == "no_show")
    revenue = sum(max(0.0, _num(s.get("price_ils"))) for s in done if _is_paid(s))
    unpaid = sum(max(0.0, _num(s.get("price_ils"))) for s in done if not _is_paid(s))
    settled = len(done) + no_shows
    return {
        "total": len(rows),
        "done": len(done),
        "revenue_ils": _money(revenue),
        "unpaid_ils": _money(unpaid),
        "no_show_rate": round(no_shows / settled, 4) if settled else 0.0,
    }


# --------------------------------------------------------------------------
# חפיפות בלוח הזמנים
# --------------------------------------------------------------------------

def schedule_conflicts(sessions: Optional[Iterable[dict]]) -> list[list]:
    """זוגות מזהי שיעורים שחופפים בזמן, כרשימות ``[id, id]`` ממוינות.

    נבדקים שיעורים מתוכננים ובוצעו (לא בוטלו/אי-הגעה). שיעור בלי
    משך תקין נחשב 60 דקות. מגע בקצה (אחד מסתיים בדיוק כשהשני
    מתחיל) אינו חפיפה.
    """
    intervals: list[tuple[Any, datetime, datetime]] = []
    for session in _rows(sessions):
        if _status(session) in ("cancelled", "no_show"):
            continue
        start = _parse_dt(session.get("starts_at"))
        if start is None:
            continue
        duration = _num(session.get("duration_min"), default=60.0)
        if duration <= 0:
            duration = 60.0
        intervals.append((session.get("id"), start, start + timedelta(minutes=duration)))

    intervals.sort(key=lambda entry: (entry[1], _num(entry[0])))
    conflicts: list[list] = []
    for i, (first_id, first_start, first_end) in enumerate(intervals):
        for second_id, second_start, second_end in intervals[i + 1:]:
            if second_start >= first_end:
                break  # ממוין לפי התחלה — אין עוד חפיפות עם הראשון
            if first_start < second_end and second_start < first_end:
                pair = sorted([first_id, second_id], key=lambda v: (_num(v), str(v)))
                conflicts.append(pair)
    conflicts.sort(key=lambda pair: (_num(pair[0]), _num(pair[1])))
    return conflicts


# --------------------------------------------------------------------------
# לוח משימות
# --------------------------------------------------------------------------

def task_board(tasks: Optional[Iterable[dict]]) -> dict:
    """משימות מקובצות לפי סטטוס (כל הסטטוסים, גם ריקים).

    בתוך כל עמודה: עדיפות גבוהה קודם, אחר כך מועד יעד קרוב קודם.
    """
    board: dict[str, list[dict]] = {status: [] for status in TASK_STATUSES}
    for task in _rows(tasks):
        status = _status(task)
        if status in board:
            board[status].append(dict(task))

    def sort_key(task: dict) -> tuple:
        due_at = _parse_dt(task.get("due_at"))
        priority = str(task.get("priority") or "normal").strip().lower()
        return (
            _PRIORITY_RANK.get(priority, 2),
            due_at is None,
            due_at or datetime.max.replace(tzinfo=timezone.utc),
            _num(task.get("id")),
        )

    for column in board.values():
        column.sort(key=sort_key)
    return board
