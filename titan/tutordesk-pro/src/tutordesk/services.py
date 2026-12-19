"""לוגיקה עסקית של TutorDesk Pro.

כל הפונקציות עובדות מול ממשק ה-Store הציבורי בלבד
(``list``/``get``/``add``/``update``), בלי SQL ישיר.

כללי עצירה קשיחים:
- אין שליחת הודעות בשום צורה. ``reminder_drafts`` מייצרת טיוטות טקסט
  בלבד, עם שורת יציאה (opt-out) וחתימת "TutorDesk" בלבד.
- אין הבטחות תוצאה בטיוטות, ואין פרטים אישיים מעבר לשם התלמיד/ה
  שהטיוטה מיועדת אליו/ה.
- כסף תמיד באגורות שלמות, זמן תמיד UTC מודע-אזור.
"""

from __future__ import annotations

from datetime import date, datetime, time, timedelta, timezone
from typing import Any, Optional

from .domain import format_ils, now_iso, parse_dt
from .errors import ConflictError, NotFoundError, ValidationError

__all__ = [
    "find_conflicts",
    "schedule_lesson",
    "complete_lesson",
    "cancel_lesson",
    "package_balance",
    "record_payment",
    "overdue_payments",
    "kpis",
    "upcoming_lessons",
    "student_summary",
    "reminder_drafts",
    "seed_demo",
]

# גודל עמוד גדול כדי שספירות/KPI לא ייחתכו בברירת המחדל של store.list.
_LIST_LIMIT = 100_000

_CANCEL_STATUSES = ("cancelled", "no_show", "rescheduled")
_OPEN_PAYMENT_STATUSES = ("pending", "partial")
_DEMO_PREFIX = "דמו —"
_OPT_OUT_LINE = "להפסקת קבלת תזכורות, השיבו 'הסרה'."


# ---------------------------------------------------------------------------
# עזרי זמן וטיפוסים
# ---------------------------------------------------------------------------

def _utc_now() -> datetime:
    return datetime.now(timezone.utc)


def _as_dt(value: Any, *, field: str = "datetime") -> datetime:
    """ממיר date/datetime/מחרוזת ISO ל-datetime מודע-אזור ב-UTC."""
    if isinstance(value, datetime):
        if value.tzinfo is None:
            return value.replace(tzinfo=timezone.utc)
        return value.astimezone(timezone.utc)
    if isinstance(value, date):
        return datetime.combine(value, time.min, tzinfo=timezone.utc)
    if isinstance(value, str) and value.strip():
        try:
            parsed = parse_dt(value.strip())
        except ValidationError:
            raise
        except Exception as exc:  # parse_dt אמור לזרוק ValidationError
            raise ValidationError(f"{field} אינו תאריך תקין: {value!r}") from exc
        if parsed.tzinfo is None:  # הגנה אם domain החזיר naive בניגוד לחוזה
            return parsed.replace(tzinfo=timezone.utc)
        return parsed.astimezone(timezone.utc)
    raise ValidationError(f"{field} חסר או אינו תאריך תקין: {value!r}")


def _as_date(value: Any, *, field: str = "date") -> date:
    return _as_dt(value, field=field).date()


def _resolve_as_of(as_of: Any) -> datetime:
    """as_of=None פירושו עכשיו (UTC); אחרת ממיר לפי אותם כללים."""
    if as_of is None:
        return _utc_now()
    return _as_dt(as_of, field="as_of")


def _iso_z(moment: datetime) -> str:
    return moment.astimezone(timezone.utc).isoformat().replace("+00:00", "Z")


def _int_or(value: Any, default: int = 0) -> int:
    if value is None:
        return default
    try:
        return int(value)
    except (TypeError, ValueError):
        return default


def _list(store: Any, table: str, filters: Optional[dict] = None) -> list[dict]:
    return list(store.list(table, filters or None, limit=_LIST_LIMIT))


def _lesson_window(lesson: dict) -> tuple[datetime, datetime]:
    start = _as_dt(lesson.get("starts_at"), field="starts_at")
    duration = _int_or(lesson.get("duration_minutes"), 60) or 60
    return start, start + timedelta(minutes=duration)


# ---------------------------------------------------------------------------
# שיעורים: קונפליקטים, קביעה, השלמה, ביטול
# ---------------------------------------------------------------------------

def find_conflicts(
    store: Any,
    tutor_id: Any,
    starts_at: Any,
    duration_minutes: Any,
    exclude_lesson_id: Any = None,
) -> list[dict]:
    """שיעורים מתוכננים (scheduled) של אותו מורה החופפים לחלון המבוקש.

    החפיפה היא חצי-פתוחה [התחלה, סיום): שיעור שמסתיים בדיוק כשהבא
    מתחיל אינו קונפליקט. בלי tutor_id אין עם מי להתנגש — מוחזר [].
    """
    if tutor_id is None:
        return []
    duration = _int_or(duration_minutes, 0)
    if duration <= 0:
        raise ValidationError("duration_minutes חייב להיות מספר חיובי")
    start = _as_dt(starts_at, field="starts_at")
    end = start + timedelta(minutes=duration)

    conflicts: list[dict] = []
    for lesson in _list(store, "lessons", {"tutor_id": tutor_id, "status": "scheduled"}):
        if exclude_lesson_id is not None and lesson.get("id") == exclude_lesson_id:
            continue
        try:
            other_start, other_end = _lesson_window(lesson)
        except ValidationError:
            continue  # רשומה פגומה לא תפיל בדיקת קונפליקט
        if other_start < end and start < other_end:
            conflicts.append(lesson)
    conflicts.sort(key=lambda item: _as_dt(item.get("starts_at"), field="starts_at"))
    return conflicts


def _check_package_for_lesson(store: Any, package_id: Any, student_id: Any, starts_at: Any) -> dict:
    """בודק שחבילה פעילה, בתוקף בתאריך השיעור, ויש בה יתרה."""
    package = store.get("packages", package_id)  # NotFoundError אם לא קיימת
    if student_id is not None and package.get("student_id") != student_id:
        raise ValidationError("החבילה אינה שייכת לתלמיד/ה של השיעור")
    if package.get("status") != "active":
        raise ConflictError(f"החבילה אינה פעילה (סטטוס: {package.get('status')})")
    lesson_day = _as_date(starts_at, field="starts_at")
    if package.get("valid_from"):
        if lesson_day < _as_date(package["valid_from"], field="valid_from"):
            raise ConflictError("השיעור לפני תחילת תוקף החבילה")
    if package.get("valid_until"):
        if lesson_day > _as_date(package["valid_until"], field="valid_until"):
            raise ConflictError("השיעור אחרי סוף תוקף החבילה")
    total = _int_or(package.get("total_sessions"))
    used = _int_or(package.get("used_sessions"))
    if used >= total:
        raise ConflictError("בחבילה לא נותרו שיעורים")
    return package


def schedule_lesson(store: Any, data: dict, allow_conflict: bool = False) -> dict:
    """קובע שיעור חדש אחרי בדיקת קונפליקט מורה ובדיקת חבילה."""
    if not isinstance(data, dict):
        raise ValidationError("data חייב להיות dict")
    payload = dict(data)  # לא משנים את ה-dict של הקורא
    if payload.get("starts_at") is None:
        raise ValidationError("starts_at הוא שדה חובה לשיעור")
    # מאמת תאריך מוקדם, לפני כל כתיבה.
    _as_dt(payload["starts_at"], field="starts_at")
    duration = _int_or(payload.get("duration_minutes"), 60) or 60
    payload.setdefault("status", "scheduled")
    payload.setdefault("duration_minutes", duration)

    if payload.get("package_id") is not None:
        _check_package_for_lesson(
            store, payload["package_id"], payload.get("student_id"), payload["starts_at"]
        )
    if payload.get("tutor_id") is not None and not allow_conflict:
        conflicts = find_conflicts(
            store, payload["tutor_id"], payload["starts_at"], duration
        )
        if conflicts:
            raise ConflictError(
                f"למורה כבר יש שיעור מתוכנן בחלון הזה (שיעור {conflicts[0].get('id')})"
            )
    return store.add("lessons", payload)


def complete_lesson(
    store: Any,
    lesson_id: Any,
    topic: Optional[str] = None,
    homework: Optional[str] = None,
) -> dict:
    """מסמן שיעור כהושלם ומנכה שיעור אחד מהחבילה, אם יש.

    Idempotent: שיעור שכבר completed לא מנוכה שוב מהחבילה; רק
    topic/homework שסופקו במפורש מתעדכנים. חבילה מלאה -> ConflictError
    לפני כל כתיבה, כך שהשיעור לא מסומן כהושלם בלי ניכוי.
    """
    lesson = store.get("lessons", lesson_id)
    status = lesson.get("status")

    extra: dict[str, Any] = {}
    if topic is not None:
        extra["topic"] = topic
    if homework is not None:
        extra["homework"] = homework

    if status == "completed":
        if extra:
            return store.update("lessons", lesson_id, extra)
        return lesson
    if status != "scheduled":
        raise ConflictError(f"אי אפשר להשלים שיעור בסטטוס {status}")

    package = None
    if lesson.get("package_id") is not None:
        package = store.get("packages", lesson["package_id"])
        total = _int_or(package.get("total_sessions"))
        used = _int_or(package.get("used_sessions"))
        if used >= total:
            raise ConflictError("החבילה מלאה — אי אפשר לנכות שיעור נוסף")

    if package is not None:
        total = _int_or(package.get("total_sessions"))
        new_used = _int_or(package.get("used_sessions")) + 1
        package_update: dict[str, Any] = {"used_sessions": new_used}
        if new_used >= total and package.get("status") == "active":
            package_update["status"] = "exhausted"
        store.update("packages", package["id"], package_update)

    return store.update("lessons", lesson_id, {"status": "completed", **extra})


def cancel_lesson(store: Any, lesson_id: Any, status: str = "cancelled") -> dict:
    """מבטל/מסמן אי-הגעה/דחייה. שיעור שהושלם לא ניתן לביטול."""
    if status not in _CANCEL_STATUSES:
        raise ValidationError(
            f"סטטוס ביטול חייב להיות אחד מ: {', '.join(_CANCEL_STATUSES)}"
        )
    lesson = store.get("lessons", lesson_id)
    if lesson.get("status") == "completed":
        raise ConflictError("אי אפשר לבטל שיעור שכבר הושלם")
    if lesson.get("status") == status:
        return lesson
    return store.update("lessons", lesson_id, {"status": status})


# ---------------------------------------------------------------------------
# חבילות ותשלומים
# ---------------------------------------------------------------------------

def package_balance(store: Any, package_id: Any) -> dict:
    """יתרת חבילה: {total, used, remaining, status, expired}.

    expired נקבע לפי valid_until מול היום (UTC): תוקף עד היום כולל
    אינו פג; אתמול ומטה — פג.
    """
    package = store.get("packages", package_id)
    total = _int_or(package.get("total_sessions"))
    used = _int_or(package.get("used_sessions"))
    expired = False
    if package.get("valid_until"):
        expired = _as_date(package["valid_until"], field="valid_until") < _utc_now().date()
    return {
        "total": total,
        "used": used,
        "remaining": max(0, total - used),
        "status": package.get("status"),
        "expired": expired,
    }


def record_payment(
    store: Any,
    payment_id: Any,
    paid_at: Any = None,
    method: Optional[str] = None,
) -> dict:
    """מסמן תשלום כ-paid. ברירת מחדל ל-paid_at: עכשיו (UTC).

    תשלום שכבר שולם נשאר כמות שהוא (רק שדות שסופקו במפורש מתעדכנים);
    תשלום מבוטל/מוחזר אי אפשר לסמן כשולם.
    """
    payment = store.get("payments", payment_id)
    if payment.get("status") in ("cancelled", "refunded"):
        raise ConflictError(f"אי אפשר לסמן כשולם תשלום בסטטוס {payment.get('status')}")

    update: dict[str, Any] = {"status": "paid"}
    if paid_at is not None:
        update["paid_at"] = _iso_z(_as_dt(paid_at, field="paid_at"))
    elif payment.get("status") != "paid" or not payment.get("paid_at"):
        update["paid_at"] = now_iso()
    if method is not None and str(method).strip():
        update["method"] = str(method).strip()

    if payment.get("status") == "paid" and set(update) == {"status"}:
        return payment
    return store.update("payments", payment_id, update)


def overdue_payments(store: Any, as_of: Any = None) -> list[dict]:
    """תשלומים פתוחים (pending/partial) שמועד הפירעון שלהם עבר.

    ההשוואה לפי תאריך: due_date לפני תאריך as_of (ברירת מחדל היום UTC).
    תשלום שמועדו היום אינו באיחור עדיין.
    """
    cutoff = _resolve_as_of(as_of).date()
    overdue: list[dict] = []
    for payment in _list(store, "payments"):
        if payment.get("status") not in _OPEN_PAYMENT_STATUSES:
            continue
        if not payment.get("due_date"):
            continue
        try:
            due = _as_date(payment["due_date"], field="due_date")
        except ValidationError:
            continue
        if due < cutoff:
            overdue.append(payment)
    overdue.sort(key=lambda item: (_as_date(item["due_date"], field="due_date"),
                                   _int_or(item.get("id"))))
    return overdue


# ---------------------------------------------------------------------------
# מדדים, שיעורים קרובים, סיכום תלמיד
# ---------------------------------------------------------------------------

def kpis(store: Any, as_of: Any = None) -> dict:
    """מדדי מפתח של המרכז.

    - completion_rate = completed / (completed+no_show+cancelled),
      כלומר מתוך שיעורים שהגיעו להכרעה; 0 כשאין כאלה. מעוגל ל-4 ספרות.
    - revenue_pending כולל pending+partial; revenue_overdue הוא החלק
      מהם שמועדו עבר נכון ל-as_of.
    - sessions_remaining סוכם רק חבילות active.
    """
    students = _list(store, "students")
    tutors = _list(store, "tutors")
    packages = _list(store, "packages")
    lessons = _list(store, "lessons")
    payments = _list(store, "payments")

    def count(rows: list[dict], status: str) -> int:
        return sum(1 for row in rows if row.get("status") == status)

    completed = count(lessons, "completed")
    no_show = count(lessons, "no_show")
    cancelled = count(lessons, "cancelled")
    resolved = completed + no_show + cancelled
    completion_rate = round(completed / resolved, 4) if resolved else 0

    overdue_ids = {payment.get("id") for payment in overdue_payments(store, as_of=as_of)}
    revenue_paid = sum(
        _int_or(p.get("amount_agorot")) for p in payments if p.get("status") == "paid"
    )
    revenue_pending = sum(
        _int_or(p.get("amount_agorot"))
        for p in payments if p.get("status") in _OPEN_PAYMENT_STATUSES
    )
    revenue_overdue = sum(
        _int_or(p.get("amount_agorot")) for p in payments if p.get("id") in overdue_ids
    )

    active_packages = [p for p in packages if p.get("status") == "active"]
    sessions_remaining = sum(
        max(0, _int_or(p.get("total_sessions")) - _int_or(p.get("used_sessions")))
        for p in active_packages
    )

    return {
        "students_active": count(students, "active"),
        "tutors_active": count(tutors, "active"),
        "lessons_scheduled": count(lessons, "scheduled"),
        "lessons_completed": completed,
        "lessons_no_show": no_show,
        "completion_rate": completion_rate,
        "revenue_paid_agorot": revenue_paid,
        "revenue_pending_agorot": revenue_pending,
        "revenue_overdue_agorot": revenue_overdue,
        "packages_active": len(active_packages),
        "sessions_remaining": sessions_remaining,
    }


def upcoming_lessons(store: Any, days: Any = 7, as_of: Any = None) -> list[dict]:
    """שיעורים מתוכננים בחלון [as_of, as_of+days], ממוינים לפי התחלה."""
    try:
        window_days = float(days)
    except (TypeError, ValueError) as exc:
        raise ValidationError("days חייב להיות מספר") from exc
    if window_days < 0:
        raise ValidationError("days לא יכול להיות שלילי")
    start = _resolve_as_of(as_of)
    end = start + timedelta(days=window_days)

    upcoming: list[dict] = []
    for lesson in _list(store, "lessons", {"status": "scheduled"}):
        try:
            starts = _as_dt(lesson.get("starts_at"), field="starts_at")
        except ValidationError:
            continue
        if start <= starts <= end:
            upcoming.append(lesson)
    upcoming.sort(key=lambda item: (_as_dt(item.get("starts_at"), field="starts_at"),
                                    _int_or(item.get("id"))))
    return upcoming


def student_summary(store: Any, student_id: Any) -> dict:
    """תמונת מצב של תלמיד/ה: חבילות עם יתרות, שיעורים אחרונים,
    ממוצע ציוני התקדמות לפי skill, ותשלומים פתוחים.

    ממוצעים מחושבים רק מציונים קיימים (score שאינו None); skill בלי
    אף ציון לא מופיע בממוצעים — אין ציונים מומצאים.
    """
    student = store.get("students", student_id)  # NotFoundError אם לא קיים

    packages: list[dict] = []
    for package in _list(store, "packages", {"student_id": student_id}):
        balance = package_balance(store, package["id"])
        packages.append({**package, "balance": balance, **balance})
    packages.sort(key=lambda item: _int_or(item.get("id")))

    lessons = _list(store, "lessons", {"student_id": student_id})
    lessons.sort(
        key=lambda item: (_as_dt(item.get("starts_at"), field="starts_at")
                          if item.get("starts_at") else datetime.min.replace(tzinfo=timezone.utc),
                          _int_or(item.get("id"))),
        reverse=True,
    )
    recent_lessons = lessons[:10]

    notes = _list(store, "progress_notes", {"student_id": student_id})
    scores: dict[str, list[float]] = {}
    for note in notes:
        skill = note.get("skill")
        score = note.get("score")
        if skill is None or score is None:
            continue
        try:
            scores.setdefault(str(skill), []).append(float(score))
        except (TypeError, ValueError):
            continue
    progress_by_skill = {
        skill: round(sum(values) / len(values), 2)
        for skill, values in sorted(scores.items())
    }

    open_payments = [
        payment for payment in _list(store, "payments", {"student_id": student_id})
        if payment.get("status") in _OPEN_PAYMENT_STATUSES
    ]
    open_payments.sort(key=lambda item: (str(item.get("due_date") or ""),
                                         _int_or(item.get("id"))))

    return {
        "student": student,
        "packages": packages,
        "lessons": recent_lessons,
        "recent_lessons": recent_lessons,
        "progress_notes": notes,
        "progress_by_skill": progress_by_skill,
        "skill_averages": progress_by_skill,
        "open_payments": open_payments,
        "open_payments_agorot": sum(
            _int_or(p.get("amount_agorot")) for p in open_payments
        ),
    }


# ---------------------------------------------------------------------------
# טיוטות תזכורת — טקסט בלבד, שום דבר לא נשלח
# ---------------------------------------------------------------------------

def _student_name(store: Any, student_id: Any) -> str:
    try:
        student = store.get("students", student_id)
    except (NotFoundError, ValidationError):
        return "תלמיד/ה"
    return str(student.get("name") or "תלמיד/ה")


def reminder_drafts(store: Any, days: Any = 2, as_of: Any = None) -> list[dict]:
    """טיוטות תזכורת בעברית לשיעורים קרובים ולתשלומים באיחור.

    מחזיר [{kind, student_id, text}] בלבד. הפונקציה לא שולחת כלום —
    אין כאן שום ערוץ שליחה. כל טקסט כולל שורת יציאה, בלי הבטחות
    תוצאה, וחתום "TutorDesk" בלבד.
    """
    drafts: list[dict] = []

    for lesson in upcoming_lessons(store, days=days, as_of=as_of):
        student_id = lesson.get("student_id")
        name = _student_name(store, student_id)
        starts = _as_dt(lesson.get("starts_at"), field="starts_at")
        when = starts.strftime("%d/%m/%Y בשעה %H:%M")
        subject = str(lesson.get("subject") or "").strip()
        subject_part = f" בנושא {subject}" if subject else ""
        text = (
            f"שלום {name}, תזכורת: נקבע שיעור{subject_part} בתאריך {when}. "
            f"אם המועד אינו מתאים, נא לעדכן אותנו מראש.\n"
            f"{_OPT_OUT_LINE}\n"
            f"— TutorDesk"
        )
        drafts.append({
            "kind": "upcoming_lesson",
            "student_id": student_id,
            "text": text,
        })

    for payment in overdue_payments(store, as_of=as_of):
        student_id = payment.get("student_id")
        name = _student_name(store, student_id)
        amount = format_ils(_int_or(payment.get("amount_agorot")))
        due = _as_date(payment["due_date"], field="due_date").strftime("%d/%m/%Y")
        text = (
            f"שלום {name}, תזכורת: קיים תשלום פתוח על סך {amount} "
            f"שמועד הפירעון שלו היה {due}. "
            f"אם התשלום כבר בוצע, נא להתעלם מהודעה זו.\n"
            f"{_OPT_OUT_LINE}\n"
            f"— TutorDesk"
        )
        drafts.append({
            "kind": "overdue_payment",
            "student_id": student_id,
            "text": text,
        })

    return drafts


# ---------------------------------------------------------------------------
# נתוני דמו
# ---------------------------------------------------------------------------

def seed_demo(store: Any) -> dict[str, int]:
    """יוצר נתוני דמו מסומנים "דמו —" בלבד; לא מכפיל אם כבר יש דמו.

    מחזיר ספירת רשומות שנוצרו בכל טבלה (אפסים אם הדמו כבר קיים).
    כל השמות/הכותרות מסומנים כדמו — אין פרטים אישיים אמיתיים.
    """
    created = {
        "students": 0, "tutors": 0, "packages": 0,
        "lessons": 0, "payments": 0, "progress_notes": 0,
    }
    existing_students = _list(store, "students")
    existing_tutors = _list(store, "tutors")
    if any(str(s.get("name") or "").startswith(_DEMO_PREFIX) for s in existing_students) or \
            any(str(t.get("name") or "").startswith(_DEMO_PREFIX) for t in existing_tutors):
        return created

    today = _utc_now().date()
    tutor = store.add("tutors", {
        "name": f"{_DEMO_PREFIX} מורה לדוגמה",
        "subjects": "מתמטיקה",
        "hourly_rate_agorot": 12000,
        "status": "active",
        "notes": "נתוני דמו בלבד",
    })
    created["tutors"] += 1

    student = store.add("students", {
        "name": f"{_DEMO_PREFIX} תלמיד לדוגמה",
        "subject": "מתמטיקה",
        "level": "חטיבת ביניים",
        "status": "active",
        "notes": "נתוני דמו בלבד",
    })
    created["students"] += 1

    package = store.add("packages", {
        "student_id": student["id"],
        "title": f"{_DEMO_PREFIX} חבילת 4 שיעורי מתמטיקה",
        "total_sessions": 4,
        "used_sessions": 1,
        "price_agorot": 65000,
        "valid_from": (today - timedelta(days=7)).isoformat(),
        "valid_until": (today + timedelta(days=90)).isoformat(),
        "status": "active",
        "notes": "נתוני דמו בלבד",
    })
    created["packages"] += 1

    done_lesson = store.add("lessons", {
        "student_id": student["id"],
        "tutor_id": tutor["id"],
        "package_id": package["id"],
        "subject": "מתמטיקה",
        "starts_at": _iso_z(datetime.combine(
            today - timedelta(days=1), time(16, 0), tzinfo=timezone.utc)),
        "duration_minutes": 60,
        "status": "completed",
        "topic": f"{_DEMO_PREFIX} משוואות ליניאריות",
        "notes": "נתוני דמו בלבד",
    })
    created["lessons"] += 1

    store.add("lessons", {
        "student_id": student["id"],
        "tutor_id": tutor["id"],
        "package_id": package["id"],
        "subject": "מתמטיקה",
        "starts_at": _iso_z(datetime.combine(
            today + timedelta(days=1), time(16, 0), tzinfo=timezone.utc)),
        "duration_minutes": 60,
        "status": "scheduled",
        "topic": f"{_DEMO_PREFIX} מערכת משוואות",
        "notes": "נתוני דמו בלבד",
    })
    created["lessons"] += 1

    store.add("payments", {
        "student_id": student["id"],
        "package_id": package["id"],
        "amount_agorot": 32500,
        "due_date": (today - timedelta(days=7)).isoformat(),
        "paid_at": _iso_z(datetime.combine(
            today - timedelta(days=7), time(10, 0), tzinfo=timezone.utc)),
        "method": "העברה",
        "status": "paid",
        "notes": "נתוני דמו בלבד",
    })
    created["payments"] += 1

    store.add("payments", {
        "student_id": student["id"],
        "package_id": package["id"],
        "amount_agorot": 32500,
        "due_date": (today + timedelta(days=7)).isoformat(),
        "status": "pending",
        "notes": "נתוני דמו בלבד",
    })
    created["payments"] += 1

    store.add("progress_notes", {
        "student_id": student["id"],
        "lesson_id": done_lesson["id"],
        "skill": "משוואות ליניאריות",
        "score": 85,
        "note": f"{_DEMO_PREFIX} התקדמות טובה בפתרון משוואות",
        "created_for": today.isoformat(),
    })
    created["progress_notes"] += 1

    return created
