"""דוחות Markdown בעברית עבור TutorDesk Pro.

כל מספר בדוח מגיע מהנתונים בחנות (דרך ``services`` או קריאה ישירה
מהחנות) — אין ציונים, סכומים או הבטחות מומצאים. שמות וטקסט חופשי
עוברים escape מתווי Markdown בסיסיים כדי שלא ישברו את המבנה.
"""
from __future__ import annotations

from collections import defaultdict
from datetime import datetime, timezone

from . import services
from .domain import format_ils, parse_dt

_STATUS_HE = {
    "active": "פעיל",
    "paused": "מושהה",
    "graduated": "סיים",
    "archived": "בארכיון",
    "exhausted": "נגמרה",
    "expired": "פג תוקף",
    "refunded": "הוחזרה",
    "cancelled": "בוטל",
    "scheduled": "מתוכנן",
    "completed": "הושלם",
    "no_show": "לא הגיע",
    "rescheduled": "נדחה",
    "pending": "ממתין",
    "paid": "שולם",
    "partial": "שולם חלקית",
    "overdue": "באיחור",
}


def _esc(value) -> str:
    """Escape לתווי Markdown בסיסיים + נרמול שורות חדשות לרווח."""
    if value is None:
        return ""
    text = str(value).replace("\r\n", " ").replace("\n", " ").replace("\r", " ")
    for char in ("\\", "`", "*", "_", "[", "]", "|", "#", "<", ">"):
        text = text.replace(char, "\\" + char)
    return text.strip()


def _status_he(status) -> str:
    return _STATUS_HE.get(status, _esc(status))


def _fmt_dt(value) -> str:
    if not value:
        return "—"
    try:
        return parse_dt(value).strftime("%d/%m/%Y %H:%M")
    except Exception:
        return _esc(value)


def _fmt_date(value) -> str:
    if not value:
        return "—"
    try:
        return parse_dt(value).strftime("%d/%m/%Y")
    except Exception:
        return _esc(value)


def _name_map(store, table: str) -> dict:
    return {row["id"]: row.get("name") or f"#{row['id']}" for row in store.list(table, limit=100000)}


def _wrap(title: str, body_lines: list[str]) -> str:
    lines = ['<div dir="rtl" lang="he">', "", f"# {_esc(title)}", ""]
    lines.extend(body_lines)
    lines.extend(["", "</div>", ""])
    return "\n".join(lines)


def dashboard_md(store, as_of=None) -> str:
    """דשבורד: KPI, שיעורים קרובים, תשלומים באיחור, חבילות שנגמרות."""
    k = services.kpis(store, as_of=as_of)
    students = _name_map(store, "students")
    tutors = _name_map(store, "tutors")
    body: list[str] = []

    body += ["## מדדים מרכזיים", ""]
    body += [
        "| מדד | ערך |",
        "|---|---|",
        f"| תלמידים פעילים | {k.get('students_active', 0)} |",
        f"| מורים פעילים | {k.get('tutors_active', 0)} |",
        f"| שיעורים מתוכננים | {k.get('lessons_scheduled', 0)} |",
        f"| שיעורים שהושלמו | {k.get('lessons_completed', 0)} |",
        f"| אי־הגעות | {k.get('lessons_no_show', 0)} |",
        f"| שיעור השלמה | {round(float(k.get('completion_rate', 0)) * 100, 1)}% |",
        f"| חבילות פעילות | {k.get('packages_active', 0)} |",
        f"| מפגשים שנותרו בחבילות | {k.get('sessions_remaining', 0)} |",
        f"| הכנסות ששולמו | {format_ils(k.get('revenue_paid_agorot', 0))} |",
        f"| הכנסות ממתינות | {format_ils(k.get('revenue_pending_agorot', 0))} |",
        f"| הכנסות באיחור | {format_ils(k.get('revenue_overdue_agorot', 0))} |",
        "",
    ]

    body += ["## שיעורים קרובים (7 ימים)", ""]
    upcoming = services.upcoming_lessons(store, days=7, as_of=as_of)
    if upcoming:
        body += ["| מועד | תלמיד | מורה | נושא |", "|---|---|---|---|"]
        for lesson in upcoming:
            body.append(
                "| {when} | {student} | {tutor} | {subject} |".format(
                    when=_fmt_dt(lesson.get("starts_at")),
                    student=_esc(students.get(lesson.get("student_id"), lesson.get("student_id"))),
                    tutor=_esc(tutors.get(lesson.get("tutor_id"), "—" if not lesson.get("tutor_id") else lesson.get("tutor_id"))),
                    subject=_esc(lesson.get("subject") or lesson.get("topic") or "—"),
                )
            )
    else:
        body.append("אין שיעורים מתוכננים בשבעת הימים הקרובים.")
    body.append("")

    body += ["## תשלומים באיחור", ""]
    overdue = services.overdue_payments(store, as_of=as_of)
    if overdue:
        body += ["| תלמיד | סכום | מועד אחרון | סטטוס |", "|---|---|---|---|"]
        for payment in overdue:
            body.append(
                "| {student} | {amount} | {due} | {status} |".format(
                    student=_esc(students.get(payment.get("student_id"), payment.get("student_id"))),
                    amount=format_ils(payment.get("amount_agorot") or 0),
                    due=_fmt_date(payment.get("due_date")),
                    status=_status_he(payment.get("status")),
                )
            )
    else:
        body.append("אין תשלומים באיחור.")
    body.append("")

    body += ["## חבילות שנגמרות (נותר מפגש אחד לכל היותר)", ""]
    ending = []
    for package in store.list("packages", limit=100000):
        if package.get("status") not in ("active", "exhausted"):
            continue
        remaining = (package.get("total_sessions") or 0) - (package.get("used_sessions") or 0)
        if remaining <= 1:
            ending.append((package, remaining))
    if ending:
        body += ["| תלמיד | חבילה | נותרו | סטטוס |", "|---|---|---|---|"]
        for package, remaining in ending:
            body.append(
                "| {student} | {title} | {remaining} | {status} |".format(
                    student=_esc(students.get(package.get("student_id"), package.get("student_id"))),
                    title=_esc(package.get("title") or "—"),
                    remaining=remaining,
                    status=_status_he(package.get("status")),
                )
            )
    else:
        body.append("אין חבילות שעומדות להיגמר.")

    return _wrap("דשבורד TutorDesk", body)


def parent_report_md(store, student_id) -> str:
    """דוח התקדמות להורה: נושאים, ממוצעי מיומנות, יתרת חבילה, שיעור הבא.

    מבוסס אך ורק על רשומות קיימות; כשאין נתון — נאמר במפורש שאין.
    """
    student = store.get("students", student_id)  # NotFoundError אם לא קיים
    body: list[str] = []
    body.append(f"**תלמיד/ה:** {_esc(student.get('name'))}")
    if student.get("subject"):
        body.append(f"**מקצוע:** {_esc(student.get('subject'))}")
    if student.get("level"):
        body.append(f"**רמה:** {_esc(student.get('level'))}")
    body.append(f"**סטטוס:** {_status_he(student.get('status'))}")
    body.append("")

    lessons = [
        lesson
        for lesson in store.list("lessons", filters={"student_id": student_id}, limit=100000)
    ]
    completed = [l for l in lessons if l.get("status") == "completed"]
    completed.sort(key=lambda l: str(l.get("starts_at") or ""))

    body += ["## נושאים שנלמדו", ""]
    topics = []
    for lesson in completed:
        topic = (lesson.get("topic") or lesson.get("subject") or "").strip()
        if topic and topic not in topics:
            topics.append(topic)
    if topics:
        body += [f"- {_esc(topic)}" for topic in topics]
    else:
        body.append("עדיין לא תועדו שיעורים שהושלמו.")
    body.append(f"\nסך שיעורים שהושלמו: {len(completed)}")
    body.append("")

    body += ["## ממוצעי מיומנויות", ""]
    scores: dict[str, list[float]] = defaultdict(list)
    for note in store.list("progress_notes", filters={"student_id": student_id}, limit=100000):
        if note.get("score") is not None and note.get("skill"):
            scores[str(note["skill"])].append(float(note["score"]))
    if scores:
        body += ["| מיומנות | ממוצע | מספר הערכות |", "|---|---|---|"]
        for skill in sorted(scores):
            values = scores[skill]
            body.append(
                f"| {_esc(skill)} | {round(sum(values) / len(values), 1)} | {len(values)} |"
            )
    else:
        body.append("עדיין לא תועדו הערכות התקדמות עם ציון.")
    body.append("")

    body += ["## יתרת חבילות", ""]
    packages = store.list("packages", filters={"student_id": student_id}, limit=100000)
    if packages:
        body += ["| חבילה | נוצלו | נותרו | סטטוס | תוקף עד |", "|---|---|---|---|---|"]
        for package in packages:
            total = package.get("total_sessions") or 0
            used = package.get("used_sessions") or 0
            body.append(
                "| {title} | {used}/{total} | {remaining} | {status} | {until} |".format(
                    title=_esc(package.get("title") or "—"),
                    used=used,
                    total=total,
                    remaining=total - used,
                    status=_status_he(package.get("status")),
                    until=_fmt_date(package.get("valid_until")),
                )
            )
    else:
        body.append("לא רשומה חבילה לתלמיד/ה.")
    body.append("")

    body += ["## השיעור הבא", ""]
    scheduled = [l for l in lessons if l.get("status") == "scheduled"]
    scheduled.sort(key=lambda l: str(l.get("starts_at") or ""))
    now = datetime.now(timezone.utc)
    upcoming = []
    for lesson in scheduled:
        try:
            if parse_dt(lesson.get("starts_at")) >= now:
                upcoming.append(lesson)
        except Exception:
            continue
    # רק שיעור scheduled עתידי הוא "השיעור הבא" — שיעור עבר לא מוצג כבא.
    nxt = upcoming[0] if upcoming else None
    if nxt:
        subject = nxt.get("subject") or nxt.get("topic")
        line = f"{_fmt_dt(nxt.get('starts_at'))}"
        if subject:
            line += f" — {_esc(subject)}"
        if nxt.get("duration_minutes"):
            line += f" ({nxt['duration_minutes']} דקות)"
        body.append(line)
    else:
        body.append("אין שיעור עתידי מתוכנן.")

    return _wrap(f"דוח התקדמות — {student.get('name') or ''}", body)


def finance_md(store, as_of=None) -> str:
    """דוח כספי: שולם/ממתין/באיחור, ופירוט הכנסות ששולמו לפי חודש."""
    k = services.kpis(store, as_of=as_of)
    body: list[str] = [
        "## סיכום",
        "",
        "| קטגוריה | סכום |",
        "|---|---|",
        f"| שולם | {format_ils(k.get('revenue_paid_agorot', 0))} |",
        f"| ממתין | {format_ils(k.get('revenue_pending_agorot', 0))} |",
        f"| באיחור (מתוך הממתין) | {format_ils(k.get('revenue_overdue_agorot', 0))} |",
        "",
        "## הכנסות ששולמו לפי חודש",
        "",
    ]

    by_month: dict[str, dict] = {}
    for payment in store.list("payments", limit=100000):
        # רק "שולם" במלואו נספר כהכנסה; לתשלום חלקי אין שדה סכום-ששולם,
        # וספירת מלוא הסכום הייתה ממציאה הכנסה.
        if payment.get("status") != "paid":
            continue
        paid_at = payment.get("paid_at")
        if paid_at:
            try:
                month = parse_dt(paid_at).strftime("%Y-%m")
            except Exception:
                month = "ללא תאריך תשלום"
        else:
            month = "ללא תאריך תשלום"
        bucket = by_month.setdefault(month, {"total": 0, "count": 0})
        bucket["total"] += payment.get("amount_agorot") or 0
        bucket["count"] += 1

    if by_month:
        body += ["| חודש | סכום ששולם | מספר תשלומים |", "|---|---|---|"]
        for month in sorted(by_month, key=lambda m: (m == "ללא תאריך תשלום", m)):
            bucket = by_month[month]
            body.append(
                f"| {_esc(month)} | {format_ils(bucket['total'])} | {bucket['count']} |"
            )
    else:
        body.append("עדיין לא תועדו תשלומים ששולמו.")
    body.append("")

    body += ["## תשלומים באיחור", ""]
    overdue = services.overdue_payments(store, as_of=as_of)
    students = _name_map(store, "students")
    if overdue:
        body += ["| תלמיד | סכום | מועד אחרון |", "|---|---|---|"]
        for payment in overdue:
            body.append(
                "| {student} | {amount} | {due} |".format(
                    student=_esc(students.get(payment.get("student_id"), payment.get("student_id"))),
                    amount=format_ils(payment.get("amount_agorot") or 0),
                    due=_fmt_date(payment.get("due_date")),
                )
            )
    else:
        body.append("אין תשלומים באיחור.")

    return _wrap("דוח כספי TutorDesk", body)
