# TutorDesk Pro — חוזה טכני קבוע (SPEC)

מוצר TITAN: מערכת מקומית לניהול מרכז תגבור/הוראה פרטית. Python 3.11+ stdlib בלבד, SQLite מקומי.
אין רשת חיצונית, אין שליחת הודעות (טיוטות בלבד), אין פרטים אישיים אמיתיים — דמו מסומן כדמו.
הוראה/ליווי בלבד — המערכת לא עושה מטלות או מבחנים עבור תלמידים.

## עקרונות כסף וזמן
- כל סכום נשמר כמספר שלם של אגורות (`*_agorot`). קלט בשקלים (מחרוזת/מספר) מומר ב-Decimal, עיגול ROUND_HALF_UP.
- תאריכים ISO-8601. datetime בלי offset = UTC. `parse_dt` מחזיר datetime מודע-אזור (aware, UTC).
- שגיאות ולידציה: `ValidationError` (ב-errors.py). לא נמצא: `NotFoundError`. קונפליקט: `ConflictError`.

## מודולים וחתימות חובה

### errors.py
`TutorDeskError(Exception)`, `ValidationError`, `NotFoundError`, `ConflictError` (כולן יורשות מ-TutorDeskError).

### domain.py
- `STATUSES`: dict טבלה->set סטטוסים:
  - students: active, paused, graduated, archived
  - tutors: active, paused, archived
  - packages: active, exhausted, expired, refunded, cancelled
  - lessons: scheduled, completed, cancelled, no_show, rescheduled
  - payments: pending, paid, partial, overdue, refunded, cancelled
- `TABLES = ("students","tutors","packages","lessons","payments","progress_notes")`
- `FIELDS`: dict טבלה->tuple שדות כתיבים (בלי id/created_at/updated_at):
  - students: name, subject, level, guardian_name, contact, status, notes
  - tutors: name, subjects, contact, hourly_rate_agorot, status, notes
  - packages: student_id, title, total_sessions, used_sessions, price_agorot, valid_from, valid_until, status, notes
  - lessons: student_id, tutor_id, package_id, subject, starts_at, duration_minutes, status, topic, homework, notes
  - payments: student_id, package_id, amount_agorot, due_date, paid_at, method, status, notes
  - progress_notes: student_id, lesson_id, skill, score, note, created_for
- `REQUIRED`: students(name), tutors(name), packages(student_id,title,total_sessions), lessons(student_id,starts_at), payments(student_id,amount_agorot), progress_notes(student_id,skill)
- `validate_record(table, data, partial=False) -> dict` — מנקה (strip מחרוזות), בודק שדות לא מוכרים (שגיאה), חובה (אם לא partial), סטטוס חוקי, מספרים שלמים אי-שליליים (total_sessions>0, duration_minutes 5..480, score 0..100 או None, used_sessions<=total_sessions אם שניהם), תאריכים תקינים, valid_until>=valid_from אם שניהם. ברירות מחדל כשלא partial: status לפי טבלה (students/tutors/packages=active, lessons=scheduled, payments=pending), used_sessions=0, duration_minutes=60.
- `parse_dt(value) -> datetime` aware UTC; מקבל date בלבד (חצות UTC) ו-Z.
- `to_agorot(value) -> int` (שקלים→אגורות, Decimal, דוחה שלילי/לא מספרי), `format_ils(agorot) -> str` למשל `1,234.50 ₪`.
- `now_iso() -> str` UTC ISO עם Z.

### store.py
`class Store:`
- `__init__(self, path)` — פותח SQLite, WAL, foreign_keys=ON, row_factory Row, יוצר סכמה אם צריך (`init_schema()`).
- טבלאות: לכל TABLE טבלה עם id INTEGER PK AUTOINCREMENT, שדות FIELDS (TEXT/INTEGER לפי סוג), created_at, updated_at. FK: packages.student_id→students, lessons.student_id/tutor_id/package_id, payments.student_id/package_id, progress_notes.student_id/lesson_id. אינדקסים על FK וסטטוס ותאריכים.
- `audit_log(id, table_name, record_id, action, fields, at)` — רק שמות שדות, בלי ערכים.
- `add(table, data) -> dict`, `get(table, id) -> dict` (NotFoundError), `list(table, filters=None, limit=1000) -> list[dict]` (filters: שוויון על שדות מוכרים בלבד), `update(table, id, data) -> dict`, `delete(table, id) -> None`.
- ולידציה דרך domain.validate_record; FK לא קיים → ValidationError (לא IntegrityError גולמי).
- `counts() -> dict[str,int]`, `export_all() -> dict[str,list[dict]]`, `import_all(data, replace=False) -> dict[str,int]` (טרנזקציה אחת; replace מוחק קודם; שומר ids אם ניתנו), `backup(dest) -> str` (sqlite backup API), `close()`, context manager.
- כל כתיבה בטרנזקציה + audit.

### services.py
פונקציות על Store (בלי SQL ישיר מעבר ל-store.list/get/update/add):
- `find_conflicts(store, tutor_id, starts_at, duration_minutes, exclude_lesson_id=None) -> list[dict]` — שיעורים scheduled של אותו מורה בחפיפת זמן.
- `schedule_lesson(store, data, allow_conflict=False) -> dict` — דוחה ConflictError בחפיפה (אם tutor_id נתון), בודק חבילה פעילה ותוקף אם package_id נתון.
- `complete_lesson(store, lesson_id, topic=None, homework=None) -> dict` — מסמן completed; אם יש חבילה: used_sessions+1 (לא מעבר ל-total; אם מלאה → ConflictError), סטטוס exhausted כשמגיע ל-total. Idempotent: שיעור שכבר completed לא נספר פעמיים.
- `cancel_lesson(store, lesson_id, status="cancelled")` — cancelled/no_show/rescheduled בלבד; לא מבטל completed.
- `package_balance(store, package_id) -> dict` {total, used, remaining, status, expired(bool לפי valid_until מול היום UTC)}.
- `record_payment(store, payment_id, paid_at=None, method=None) -> dict` — מסמן paid.
- `overdue_payments(store, as_of=None) -> list[dict]` — pending/partial עם due_date < as_of (ברירת מחדל היום UTC).
- `kpis(store, as_of=None) -> dict` — students_active, tutors_active, lessons_scheduled, lessons_completed, lessons_no_show, completion_rate (0..1, 4 ספרות; 0 כשאין), revenue_paid_agorot, revenue_pending_agorot, revenue_overdue_agorot, packages_active, sessions_remaining.
- `upcoming_lessons(store, days=7, as_of=None) -> list[dict]` ממוין לפי starts_at, scheduled בלבד, בחלון.
- `student_summary(store, student_id) -> dict` — תלמיד, חבילות עם יתרות, שיעורים אחרונים, ציוני התקדמות ממוצע לפי skill, תשלומים פתוחים.
- `reminder_drafts(store, days=2, as_of=None) -> list[dict]` — טיוטות תזכורת בעברית לשיעורים קרובים ולתשלומים באיחור; {kind, student_id, text}; טקסט כולל שורת יציאה, בלי הבטחות, חתימת "TutorDesk" בלבד. לא שולח כלום.
- `seed_demo(store) -> dict[str,int]` — נתוני דמו מסומנים "דמו —" בלבד, idempotent-ish (אם כבר יש דמו, לא כפיל).

### io_csv.py
- `export_csv(store, table) -> str`, `import_csv(store, table, text, dry_run=False) -> dict` {imported, errors:[{row,error}]} — שורת כותרת, שדות מוכרים בלבד, המרת מספרים, dry_run לא כותב. שגיאה בשורה לא עוצרת שורות תקינות (אלא אם dry_run? לא — מדווח).
- נטרול הזרקת נוסחאות בייצוא: תא טקסט שמתחיל ב-`= + - @` טאב או CR מקבל קידומת גרש בודד; בייבוא גרש כזה מוסר, כך שסבב ייצוא→ייבוא שומר את הערך.

### reports.py
- `dashboard_md(store, as_of=None) -> str` — דשבורד עברית RTL markdown: KPI, שיעורים קרובים, תשלומים באיחור, חבילות שנגמרות (remaining<=1).
- `parent_report_md(store, student_id) -> str` — דוח התקדמות להורה: נושאים שנלמדו, ממוצעי skill, יתרת חבילה, שיעור הבא. "השיעור הבא" הוא רק שיעור scheduled עתידי; אם אין — נכתב שאין שיעור עתידי מתוכנן (שיעור עבר לא מוצג כבא). בלי ציונים מומצאים — רק מהנתונים.
- `finance_md(store, as_of=None) -> str` — הכנסות ששולמו/ממתינות/באיחור, לפי חודש paid_at.
- כל הפלט בורח (escape) מתווי markdown בסיסיים בשמות.

### web.py
- `make_handler(store, token=None)` / `serve(store, host="127.0.0.1", port=8000, token=None)` — http.server, ThreadingHTTPServer.
- GET `/` דשבורד HTML עברית dir=rtl (מ-KPI ושיעורים קרובים, escape מלא), GET `/api/kpis`, GET `/api/<table>`, GET `/api/<table>/<id>`, POST `/api/<table>` (JSON), PATCH `/api/<table>/<id>`, DELETE `/api/<table>/<id>`, GET `/api/reminders`, GET `/health`.
- אם token נתון: דורש header `X-TutorDesk-Token` גם ל-GET `/` (דשבורד עם שמות) וגם לכל /api (401 אחרת); `/health` נשאר פתוח. השוואת token על bytes (utf-8) — token לא-ASCII מחזיר 401, לא 500.
- הגנת CSRF/DNS-rebinding: POST/PATCH דורשים `Content-Type: application/json` (אחרת 415); בקשה עם Host לא-מקומי (לא localhost/127.0.0.1/::1) נדחית (403) אם לא סופק token תקין.
- גוף בקשה מוגבל 1MB. שגיאות JSON {error} עם 400/404/409 לפי סוג.
- `render_dashboard(store) -> str` נפרד לבדיקות.

### cli.py
- `main(argv=None) -> int`; argparse: `--db PATH` גלובלי (ברירת מחדל tutordesk.db).
- פקודות: init, seed-demo, add TABLE --json, list TABLE [--filter k=v]..., get TABLE ID, update TABLE ID --json, delete TABLE ID, schedule --json [--allow-conflict], complete ID [--topic --homework], cancel ID [--status], balance PACKAGE_ID, pay PAYMENT_ID [--method], overdue, upcoming [--days], kpis, dashboard [--out], parent-report STUDENT_ID [--out], finance [--out], reminders [--days], export [--out], import FILE [--replace], export-csv TABLE [--out], import-csv TABLE FILE [--dry-run], backup DEST, serve [--host --port --token-env].
- פלט JSON (ensure_ascii=False) לפקודות נתונים; שגיאת ולידציה → stderr + יציאה 2.
- `serve` על host לא-מקומי בלי token מסרב לעלות (שגיאה בעברית, יציאה 2). Dockerfile: ה-CMD מחייב `TUTORDESK_TOKEN` לא-ריק (אחרת יציאה עם הודעה) ומעביר `--token-env TUTORDESK_TOKEN`.
- `if __name__ == "__main__": raise SystemExit(main())`

### __init__.py / __main__.py
__init__: __version__="1.0.0". __main__: מריץ cli.main.

## בדיקות
unittest, בלי רשת (web נבדק דרך render + handler עם שרת על פורט 0 ב-thread, או mock). כיסוי: domain, store CRUD/FK/audit/import-export/backup, services (קונפליקט, השלמה+חבילה, KPI, overdue, reminders, seed), csv, reports, cli E2E, web API.
