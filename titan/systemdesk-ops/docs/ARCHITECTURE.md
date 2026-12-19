# ארכיטקטורה — SystemDesk Ops

## עקרונות

1. **מקומי תחילה:** תהליך אחד, קובץ SQLite אחד, בלי רשת חיצונית ובלי תלויות מחוץ לספרייה הסטנדרטית של Python 3.11+.
2. **שכבות ברורות:** דומיין וולידציה → אחסון → מנועי חישוב טהורים → ממשקים (CLI/HTTP/דוחות). המנועים אינם נוגעים במסד; הם מקבלים רשומות ומחזירים מבנים.
3. **דטרמיניזם:** כל חישוב תלוי-זמן מקבל פרמטר `now` אופציונלי (`datetime`), כדי שבדיקות לא יהיו תלויות בשעון.
4. **בטוח כברירת מחדל:** ולידציה קפדנית בכל כניסה, SQL פרמטרי בלבד, escaping בפלט HTML, שרת על `127.0.0.1`, טוקן אופציונלי.

## מבנה הפרויקט

```text
systemdesk-ops/
├── README.md / pyproject.toml / Makefile / Dockerfile
├── .github/workflows/ci.yml
├── docs/            SPEC.md, PRD.md, ARCHITECTURE.md, SECURITY.md, USER_GUIDE.md
├── examples/        demo-data.json (דוגמת מבנה בלבד; seed-demo אינו טוען אותו)
├── src/systemdesk/
│   ├── __init__.py
│   ├── errors.py    ValidationError(ValueError), NotFoundError(KeyError)
│   ├── domain.py    TABLES, validate(), parse_dt()
│   ├── store.py     Store — SQLite, CRUD, audit, import/export, backup
│   ├── pipeline.py  ציון ליד, פולואפים, תחזית, המרה, פעולה הבאה
│   ├── finance.py   סיכום כספי, איחורים, סדרה חודשית
│   ├── ops.py       בריאות פרויקט, התראות אוטומציה, תוכן, שיעורים, משימות
│   ├── reports.py   dashboard_dict(), kpi_report()
│   ├── io_csv.py    export_csv(), import_csv()
│   ├── web.py       create_server(), serve() — HTTP מקומי + דשבורד RTL
│   ├── cli.py       main(argv=None) -> int
│   └── __main__.py  python -m systemdesk
└── tests/           test_core.py, test_engines.py, test_web_cli.py
```

## שכבות וזרימת נתונים

```text
CLI (cli.py) ──┐
               ├──> Store (store.py) ──> SQLite (WAL, foreign_keys)
HTTP (web.py) ─┘        │  ▲
                        │  └── domain.validate() בכל כתיבה; audit_log בכל כתיבה
                        ▼
              all_data() -> dict[str, list[dict]]
                        │
        ┌───────────────┼────────────────┐
        ▼               ▼                ▼
   pipeline.py     finance.py        ops.py        (פונקציות טהורות, now אופציונלי)
        └───────────────┼────────────────┘
                        ▼
              reports.py: dashboard_dict() / kpi_report()
                        │
              CLI dashboard/report · GET / · GET /api/dashboard|report
```

### דומיין (`domain.py`, `errors.py`)

- `TABLES: dict[str, dict]` — לכל טבלה: `fields`, `statuses`, `required`, `numeric`, `int_fields`. זו מקור האמת היחיד לסכמה ולוולידציה.
- `validate(table, data, partial=False) -> dict` נקי. דוחה: שדות לא מוכרים, חסר שדה חובה (ביצירה מלאה), סטטוס לא תקין, `bool` כמספר, NaN/inf, ערכים שליליים היכן שאסור, חריגה מטווחים (למשל `interest`/`probability`/`progress` מחוץ ל-0–100, `expected_interval_hours`/`sla_hours`/`duration_min` לא חיוביים).
- `parse_dt(s) -> datetime | None` — ISO-8601 כולל סיומת `Z` והיסט מפורש (למשל `+02:00`). **אזהרת אזור זמן:** תאריך/שעה בלי ציון אזור זמן (למשל `"2026-12-20T10:00:00"`, או תאריך בלבד `"2026-12-20"` = חצות) מתפרש כ-**UTC**, לא כשעון ישראל — הפרש של שעתיים בחורף ושלוש בקיץ. כדי לציין שעון ישראל כתבו היסט מפורש, למשל `"2026-12-20T10:00:00+02:00"` בחורף (`+03:00` בשעון קיץ), או `Z` ל-UTC.
- שגיאות: `ValidationError(ValueError)` לקלט לא תקין, `NotFoundError(KeyError)` לרשומה חסרה.

### אחסון (`store.py`)

- `Store(path)`: יוצר סכמה אם חסרה; תומך ב-context manager וב-`close()`.
- CRUD: `add/get/list(filters, limit)/update/delete/count`, רשימות ממוינות לפי `id`.
- `all_data()`, `export_json()`, `import_json(text, replace=False)` (מחזיר ספירות), `backup(dest)` (מחזיר נתיב).
- כל כתיבה (add/update/delete/import) רושמת שורה ב-`audit_log`; `audit_log` עצמו לא ניתן לכתיבה ישירה דרך ה-API. יומן הביקורת (`audit_log`) רושם רק טבלה, מזהה רשומה, פעולה, זמן ושמות שדות — **הוא אינו שומר ערכים**: לא ערכים ישנים/חדשים ולא צילום (snapshot) של רשומה שנמחקה.
- SQLite במצב WAL עם `foreign_keys=ON`; כל הערכים עוברים כפרמטרים (`?`) — אין הרכבת SQL מקלט משתמש. שמות טבלאות/שדות נלקחים רק מרשימת ההיתר ב-`domain.TABLES`.

### מנועים (`pipeline.py`, `finance.py`, `ops.py`)

פונקציות טהורות על רשומות (`list[dict]`) עם `now=None` אופציונלי — קלות לבדיקה, בלי גישה למסד או לרשת:

- **pipeline:** `lead_score`, `due_followups`, `pipeline_forecast`, `conversion_stats`, `next_action`.
- **finance:** `finance_summary`, `overdue_payments`, `monthly_series`.
- **ops:** `project_health`, `automation_alerts`, `content_calendar`, `tutoring_summary`, `schedule_conflicts`, `task_board`.

הכללים העסקיים (ציון 0 ל-`lost`/`do_not_contact`, עצירת פולואפים אחרי 3, SLA לאוטומציות וכו') מוגדרים ב-[PRD.md](PRD.md#5-כללי-מנוע-מחייבים).

### דוחות ו-CSV (`reports.py`, `io_csv.py`)

- `dashboard_dict(data, now=None)` מרכיב את שלושת המנועים למבנה JSON אחד, בקריאה ישירה אליהם — בלי חישובי fallback בנוסחאות שונות; שגיאת מנוע מתפשטת לקרוא ואינה מוסתרת.
- `kpi_report(data, now=None)` מפיק Markdown בעברית מהנתונים בלבד, כולל אזהרת "לא ייעוץ מס/חשבונאות".
- `export_csv(rows) -> str` — תא טקסט שמתחיל ב-`=`/`+`/`-`/`@` מקבל קידומת `'` נגד formula injection. `import_csv(text, table) -> list[dict]` עם המרת טיפוסים ואז `domain.validate` לכל שורה; ערך לא-שלם בשדה שלם (למשל `1.9`), `id` לא תקין או חותמת זמן לא תקינה נדחים ואינם מושמטים בשקט.

### ממשק HTTP (`web.py`)

- `create_server(db_path, host="127.0.0.1", port=0, token=None) -> HTTPServer`; `serve(...)` מריץ בלולאה.
- נתיבים: `GET /` (דשבורד HTML עברית RTL, כל פלט עובר escaping), `GET /api/health`, `GET /api/dashboard`, `GET /api/report`, `GET /api/<table>`, `GET /api/<table>/<id>`, `POST /api/<table>`, `PATCH /api/<table>/<id>`, `DELETE /api/<table>/<id>`.
- טוקן (אם הוגדר): כותרת `X-Token` או `Authorization: Bearer`, אחרת `401`; `/api/health` נשאר פתוח.
- שגיאות כ-JSON `{"error": "..."}`; גוף בקשה עד 1MB; כותרות אבטחה בכל תשובה. פירוט ב-[SECURITY.md](SECURITY.md).

### CLI (`cli.py`, `__main__.py`)

- `main(argv=None) -> int`; `--db PATH` גלובלי (ברירת מחדל `systemdesk.db`).
- פקודות: `init`, `add TABLE --json`, `list`, `get`, `update --json`, `delete`, `dashboard`, `report [--out]`, `due`, `alerts`, `export [--out]`, `import FILE [--replace]`, `backup DEST`, `seed-demo`, `serve [--host --port --token-env]`.
- פלט JSON; קוד יציאה `0` בהצלחה ו-`2` בשגיאת ולידציה. מפתחות הפלט באנגלית. הודעות הוולידציה **אינן תמיד בעברית**: חלקן בעברית וחלקן באנגלית עם שם הטבלה והשדה (למשל `leads.interest must be <= 100`) — ההודעה מציינת את השדה הבעייתי בכל מקרה.
- `seed-demo` יוצר נתוני דמו מסומנים המובנים בקוד (`cli.py`) — הוא **אינו טוען** את `examples/demo-data.json`; הקובץ ההוא הוא דוגמת מבנה נפרדת בלבד.

## החלטות מרכזיות

| החלטה | נימוק |
|---|---|
| stdlib בלבד, בלי framework | התקנה אפסית, משטח תקיפה קטן, עובד בכל מחשב עם Python 3.11+ |
| SQLite + WAL | קובץ אחד לגיבוי/העתקה, קריאות מקבילות לדשבורד בזמן כתיבה |
| מנועים טהורים + `now` | בדיקות דטרמיניסטיות ומהירות; אותם חישובים ל-CLI, API ודוח |
| `domain.TABLES` כמקור אמת | סכמה, ולידציה ורשימת היתר ל-SQL במקום אחד — אין סטייה בין שכבות |
| שרת `http.server` מקומי | בלי תלות חיצונית; ברירת מחדל `127.0.0.1` בלבד |
| אין שליחה/רשת חיצונית | פרטיות ופשטות; המפעיל הוא מי שפונה ללקוחות |

## בדיקות ו-CI

- `tests/test_core.py` — דומיין, ולידציה, Store, audit, import/export/backup.
- `tests/test_engines.py` — pipeline/finance/ops/reports/CSV עם `now` קבוע.
- `tests/test_web_cli.py` — נתיבי HTTP (כולל טוקן ושגיאות) ופקודות CLI וקודי יציאה.
- הרצה: `make test` או `PYTHONPATH=src python3 -m unittest discover -s tests -v`.
- CI (`.github/workflows/ci.yml`): push ו-PR, מטריצה Python 3.11/3.12/3.13, `compileall` + unittest, הרשאות קריאה בלבד.

## פריסה

- **מקומי:** `PYTHONPATH=src python3 -m systemdesk --db systemdesk.db serve` (או `make serve`).
- **חבילה:** `pip install .` חושף פקודת `systemdesk` (מוגדר ב-`pyproject.toml`, פריסת `src/`).
- **Docker:** תמונת `python:3.12-slim`, משתמש לא-root, נתונים ב-volume ‏`/data`, פרסום מוגבל ל-`127.0.0.1` במארח. ראו README ו-[SECURITY.md](SECURITY.md).
