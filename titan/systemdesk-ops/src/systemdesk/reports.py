"""דוחות KPI ודשבורד ל-SystemDesk Ops.

המספרים בדוח מחושבים אך ורק מהנתונים שהועברו לפונקציות (``data``:
מילון שם-טבלה -> רשימת רשומות, כפי שמחזיר ``Store.all_data()``),
ובאמצעות מנועי pipeline/finance/ops עצמם — בלי חישובי גיבוי
מקומיים בנוסחאות שונות. אם מנוע זורק שגיאה, היא מתפשטת לקרוא
ואינה מוסתרת מאחורי מספר חלופי. אין כאן נתונים מומצאים, אין רשת
ואין פרטים אישיים.
"""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Any

from . import finance, ops, pipeline

TABLES = (
    "leads",
    "clients",
    "projects",
    "tasks",
    "quotes",
    "payments",
    "automations",
    "automation_runs",
    "content_items",
    "tutoring_sessions",
    "audit_log",
)

DISCLAIMER = (
    "הערה: דוח זה הוא סיכום תפעולי בלבד, המבוסס על הנתונים שהוזנו "
    "למערכת. הוא אינו ייעוץ מס, אינו ייעוץ חשבונאות ואינו תחליף "
    "לייעוץ מקצועי מוסמך."
)


def _rows(data: Any, table: str) -> list[dict]:
    if not isinstance(data, dict):
        return []
    rows = data.get(table) or []
    return [r for r in rows if isinstance(r, dict)]


def _num(value: Any) -> float:
    if isinstance(value, bool) or value is None:
        return 0.0
    try:
        result = float(value)
    except (TypeError, ValueError):
        return 0.0
    if result != result or result in (float("inf"), float("-inf")):
        return 0.0
    return result


def _now(now: datetime | None) -> datetime:
    return now if isinstance(now, datetime) else datetime.now(timezone.utc)


def _jsonable(value: Any) -> Any:
    if isinstance(value, dict):
        return {str(k): _jsonable(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [_jsonable(v) for v in value]
    if isinstance(value, datetime):
        return value.isoformat()
    if isinstance(value, float) and (
        value != value or value in (float("inf"), float("-inf"))
    ):
        return 0.0
    return value


def dashboard_dict(data: dict, now: datetime | None = None) -> dict:
    """מחזיר מילון דשבורד מלא מהנתונים, ישירות ממנועי pipeline/finance/ops.

    שגיאת מנוע מתפשטת החוצה כמו שהיא; אין fallback שקט שמחליף
    אותה במספרים שחושבו בנוסחה אחרת.
    """
    moment = _now(now)
    leads = _rows(data, "leads")
    clients = _rows(data, "clients")
    projects = _rows(data, "projects")
    tasks = _rows(data, "tasks")
    quotes = _rows(data, "quotes")
    payments = _rows(data, "payments")
    automations = _rows(data, "automations")
    runs = _rows(data, "automation_runs")
    content = _rows(data, "content_items")
    sessions = _rows(data, "tutoring_sessions")

    conversion = pipeline.conversion_stats(leads)
    forecast = pipeline.pipeline_forecast(quotes, now=moment)
    due = pipeline.due_followups(leads, now=moment)
    finance_summary = finance.finance_summary(payments, clients, quotes, now=moment)
    overdue = finance.overdue_payments(payments, now=moment)
    monthly = finance.monthly_series(payments)
    health = ops.project_health(projects, tasks, now=moment)
    alerts = ops.automation_alerts(automations, runs, now=moment)
    calendar = ops.content_calendar(content)
    tutoring = ops.tutoring_summary(sessions)
    conflicts = ops.schedule_conflicts(sessions)
    board = ops.task_board(tasks)

    counts = {table: len(_rows(data, table)) for table in TABLES}
    task_counts = (
        {str(k): len(v) for k, v in board.items() if isinstance(v, (list, tuple))}
        if isinstance(board, dict)
        else {}
    )

    result = {
        "generated_at": moment.isoformat(),
        "counts": counts,
        "leads": conversion,
        "conversion": conversion,
        "pipeline": forecast,
        "forecast": forecast,
        "due_followups": due,
        "due_followups_count": len(due) if isinstance(due, list) else 0,
        "finance": finance_summary,
        "overdue_payments": overdue,
        "overdue_payments_count": len(overdue) if isinstance(overdue, list) else 0,
        "monthly_series": monthly,
        "project_health": health,
        "projects_health": health,
        "automation_alerts": alerts,
        "automation_alerts_count": len(alerts) if isinstance(alerts, list) else 0,
        "content_calendar": calendar,
        "content": calendar,
        "tutoring": tutoring,
        "schedule_conflicts": conflicts,
        "task_board": board,
        "task_counts": task_counts,
    }
    return _jsonable(result)


def _money(value: Any) -> str:
    return f"{_num(value):.2f} ₪"


def _percent(value: Any) -> str:
    """שיעור כחלק (0-1) או כאחוז (0-100) -> תצוגת אחוזים אחידה."""
    rate = _num(value)
    if rate <= 1.0:
        rate *= 100.0
    return f"{rate:.1f}%"


def _int(value: Any) -> int:
    return int(_num(value))


def kpi_report(data: dict, now: datetime | None = None) -> str:
    """דוח KPI בעברית (Markdown) ממספרים אמיתיים בלבד מהנתונים."""
    moment = _now(now)
    dash = dashboard_dict(data, now=moment)
    counts = dash["counts"]
    finance = dash["finance"] if isinstance(dash["finance"], dict) else {}
    forecast = dash["pipeline"] if isinstance(dash["pipeline"], dict) else {}
    conversion = dash["conversion"] if isinstance(dash["conversion"], dict) else {}
    tutoring = dash["tutoring"] if isinstance(dash["tutoring"], dict) else {}
    calendar = (
        dash["content_calendar"] if isinstance(dash["content_calendar"], dict) else {}
    )
    health = dash["project_health"] if isinstance(dash["project_health"], list) else []
    health_counts = {"green": 0, "yellow": 0, "red": 0}
    for item in health:
        if isinstance(item, dict) and item.get("health") in health_counts:
            health_counts[item["health"]] += 1

    lines: list[str] = []
    lines.append("# דוח KPI — SystemDesk Ops")
    lines.append("")
    lines.append(f"נוצר בתאריך: {moment.date().isoformat()}")
    lines.append("")
    if sum(counts.values()) == 0:
        lines.append("אין נתונים במערכת עדיין; כל המספרים בדוח הם אפס.")
        lines.append("")

    lines.append("## סיכום כללי")
    lines.append("")
    lines.append("| מדד | ערך |")
    lines.append("| --- | ---: |")
    lines.append(f"| לידים | {counts['leads']} |")
    lines.append(f"| לקוחות | {counts['clients']} |")
    lines.append(f"| לקוחות פעילים | {_int(finance.get('active_clients'))} |")
    lines.append(f"| פרויקטים | {counts['projects']} |")
    lines.append(f"| משימות | {counts['tasks']} |")
    lines.append(f"| הצעות מחיר | {counts['quotes']} |")
    lines.append(f"| תשלומים | {counts['payments']} |")
    lines.append(f"| אוטומציות | {counts['automations']} |")
    lines.append(f"| פריטי תוכן | {counts['content_items']} |")
    lines.append(f"| שיעורי תגבור | {counts['tutoring_sessions']} |")
    lines.append("")

    lines.append("## כספים")
    lines.append("")
    lines.append("| מדד | ערך |")
    lines.append("| --- | ---: |")
    lines.append(f"| שולם בפועל | {_money(finance.get('paid_total'))} |")
    lines.append(f"| ממתין לתשלום | {_money(finance.get('pending_total'))} |")
    lines.append(f"| באיחור | {_money(finance.get('overdue_total'))} |")
    lines.append(f"| תשלומים באיחור (מספר) | {dash['overdue_payments_count']} |")
    lines.append(f"| הכנסה חודשית חוזרת (MRR) | {_money(finance.get('mrr'))} |")
    lines.append(f"| הכנסה שנתית חוזרת (ARR) | {_money(finance.get('arr'))} |")
    lines.append(f"| שיעור גבייה | {_percent(finance.get('collection_rate'))} |")
    lines.append(
        f"| הצעות מחיר שאושרו (סכום) | {_money(finance.get('accepted_quotes_total'))} |"
    )
    lines.append("")

    lines.append("## צינור מכירות ולידים")
    lines.append("")
    lines.append("| מדד | ערך |")
    lines.append("| --- | ---: |")
    lines.append(f"| לידים סך הכול | {_int(conversion.get('total', counts['leads']))} |")
    lines.append(f"| שיעור סגירה | {_percent(conversion.get('win_rate'))} |")
    lines.append(f"| פולואפים שמגיע מועדם | {dash['due_followups_count']} |")
    lines.append(f"| הצעות פתוחות (סכום) | {_money(forecast.get('open_ils'))} |")
    lines.append(
        f"| תחזית משוקללת לפי הסתברות | {_money(forecast.get('weighted_ils'))} |"
    )
    by_status = conversion.get("by_status")
    if isinstance(by_status, dict) and by_status:
        lines.append("")
        lines.append("לידים לפי סטטוס:")
        lines.append("")
        for status in sorted(by_status):
            lines.append(f"- {status}: {_int(by_status[status])}")
    lines.append("")

    lines.append("## תפעול")
    lines.append("")
    lines.append("| מדד | ערך |")
    lines.append("| --- | ---: |")
    lines.append(f"| פרויקטים תקינים (ירוק) | {health_counts['green']} |")
    lines.append(f"| פרויקטים בסיכון (צהוב) | {health_counts['yellow']} |")
    lines.append(f"| פרויקטים בבעיה (אדום) | {health_counts['red']} |")
    lines.append(f"| התראות אוטומציה | {dash['automation_alerts_count']} |")
    for status in ("todo", "doing", "blocked", "done"):
        if status in dash["task_counts"]:
            lines.append(f"| משימות בסטטוס {status} | {dash['task_counts'][status]} |")
    lines.append("")

    lines.append("## תוכן")
    lines.append("")
    content_statuses = {
        k: v for k, v in calendar.items() if isinstance(v, (int, float))
    }
    if content_statuses:
        lines.append("| סטטוס | מספר |")
        lines.append("| --- | ---: |")
        for status in sorted(content_statuses):
            lines.append(f"| {status} | {_int(content_statuses[status])} |")
    else:
        lines.append("אין פריטי תוכן.")
    lines.append("")

    lines.append("## תגבור")
    lines.append("")
    lines.append("| מדד | ערך |")
    lines.append("| --- | ---: |")
    lines.append(f"| שיעורים סך הכול | {_int(tutoring.get('total'))} |")
    lines.append(f"| שיעורים שהתקיימו | {_int(tutoring.get('done'))} |")
    lines.append(f"| הכנסות תגבור ששולמו | {_money(tutoring.get('revenue_ils'))} |")
    lines.append(f"| תגבור שטרם שולם | {_money(tutoring.get('unpaid_ils'))} |")
    lines.append(f"| שיעור אי-הגעה | {_percent(tutoring.get('no_show_rate'))} |")
    conflicts = dash["schedule_conflicts"]
    lines.append(
        f"| התנגשויות בלוח השיעורים | {len(conflicts) if isinstance(conflicts, list) else 0} |"
    )
    lines.append("")
    lines.append("---")
    lines.append("")
    lines.append(DISCLAIMER)
    lines.append("")
    return "\n".join(lines)


__all__ = ["dashboard_dict", "kpi_report", "DISCLAIMER", "TABLES"]
