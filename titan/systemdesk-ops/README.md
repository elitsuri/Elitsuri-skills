# SystemDesk Ops

מערכת הפעלה עסקית **מקומית** לניהול לידים, לקוחות, פרויקטים, משימות, הצעות מחיר, תשלומים, אוטומציות, תוכן ושיעורי תגבור — בממשק שורת פקודה, ב-API מקומי ובדשבורד HTML בעברית (RTL).

המוצר נבנה עבור **System Business** ומתאים לעסק קטן שרוצה תמונת מצב אחת בלי לשלוח נתונים לשירות חיצוני.

> **גבולות המוצר:** אין שליחת הודעות, אין פנייה לרשת חיצונית, אין איסוף פרטים אישיים מעבר למה שהמפעיל מזין בעצמו, ואין הבטחות הכנסה. כל מספר בדשבורד ובדוחות מחושב אך ורק מהנתונים שהוזנו. נתוני דמו מסומנים במפורש כדמו. הדוחות אינם ייעוץ מס או חשבונאות.

## טכנולוגיה

- Python **3.11+**, ספרייה סטנדרטית בלבד — **אין תלויות חיצוניות**.
- SQLite מקומי (WAL, `foreign_keys` פעיל), שאילתות עם פרמטרים בלבד.
- כל הסכומים בשקלים חדשים (ILS), תאריכים בפורמט ISO-8601 (ראו אזהרת אזור הזמן למטה: בלי היסט = UTC).
- כל כתיבה נרשמת ב-`audit_log` (קריאה בלבד ללקוח; לא ניתן לכתיבה ישירה). יומן הביקורת (`audit_log`) רושם רק טבלה, מזהה רשומה, פעולה, זמן ושמות שדות — **הוא אינו שומר ערכים**: לא ערכים ישנים/חדשים ולא צילום (snapshot) של רשומה שנמחקה.

## התקנה והרצה מהירה

לא נדרשת התקנת חבילות. מהתיקייה הראשית של הפרויקט:

```bash
# אתחול מסד נתונים (ברירת מחדל: systemdesk.db)
PYTHONPATH=src python3 -m systemdesk --db systemdesk.db init

# נתוני דמו מסומנים המובנים בקוד (אופציונלי, לבדיקה בלבד; לא נטען examples/demo-data.json)
PYTHONPATH=src python3 -m systemdesk --db systemdesk.db seed-demo

# דשבורד ודוח KPI בעברית
PYTHONPATH=src python3 -m systemdesk --db systemdesk.db dashboard
PYTHONPATH=src python3 -m systemdesk --db systemdesk.db report --out report.md

# שרת מקומי — ברירת מחדל מאזין רק ל-127.0.0.1
PYTHONPATH=src python3 -m systemdesk --db systemdesk.db serve --host 127.0.0.1 --port 8000
# פתיחה בדפדפן: http://127.0.0.1:8000/
```

אפשר גם להתקין כחבילה (אופציונלי):

```bash
python3 -m pip install .
systemdesk --db systemdesk.db dashboard
```

או דרך ה-Makefile:

```bash
make init     # אתחול DB
make demo     # נתוני דמו מסומנים
make test     # כל הבדיקות
make serve    # שרת מקומי על 127.0.0.1:8000
make report   # דוח ל-report.md
make backup   # גיבוי מתויג בזמן לתיקיית backups/
```

## שימוש יומיומי (CLI)

```bash
# הוספת ליד (שדות חובה מסומנים במפרט; track: business|student)
PYTHONPATH=src python3 -m systemdesk --db systemdesk.db add leads --json '{"name":"דמו — עסק לדוגמה","track":"business","source":"manual","status":"new","interest":60}'

# רשימה, שליפה, עדכון, מחיקה
PYTHONPATH=src python3 -m systemdesk --db systemdesk.db list leads
PYTHONPATH=src python3 -m systemdesk --db systemdesk.db get leads 1
PYTHONPATH=src python3 -m systemdesk --db systemdesk.db update leads 1 --json '{"status":"contacted"}'
PYTHONPATH=src python3 -m systemdesk --db systemdesk.db delete leads 1

# פולואפים שמגיע מועדם והתראות אוטומציה
PYTHONPATH=src python3 -m systemdesk --db systemdesk.db due
PYTHONPATH=src python3 -m systemdesk --db systemdesk.db alerts
```

פקודות מלאות: `init`, `add`, `list`, `get`, `update`, `delete`, `dashboard`, `report [--out FILE]`, `due`, `alerts`, `export [--out]`, `import FILE [--replace]`, `backup DEST`, `seed-demo`, `serve [--host --port --token-env]`.
קוד יציאה: `0` בהצלחה, `2` בשגיאת ולידציה. מפתחות הפלט באנגלית. הודעות הוולידציה **אינן תמיד בעברית**: חלקן בעברית וחלקן באנגלית עם שם הטבלה והשדה (למשל `leads.interest must be <= 100`) — ההודעה מציינת את השדה הבעייתי בכל מקרה.

**אזהרת אזור זמן:** תאריך/שעה בלי ציון אזור זמן (למשל `"2026-12-20T10:00:00"`, או תאריך בלבד `"2026-12-20"` = חצות) מתפרש כ-**UTC**, לא כשעון ישראל — הפרש של שעתיים בחורף ושלוש בקיץ. כדי לציין שעון ישראל כתבו היסט מפורש, למשל `"2026-12-20T10:00:00+02:00"` בחורף (`+03:00` בשעון קיץ), או `Z` ל-UTC.

מדריך מלא עם דוגמאות לכל טבלה: [docs/USER_GUIDE.md](docs/USER_GUIDE.md).

## API מקומי

| נתיב | תיאור |
|---|---|
| `GET /` | דשבורד HTML בעברית, RTL, עם escaping של כל פלט |
| `GET /api/health` | בדיקת חיות (פתוח גם כשמוגדר טוקן) |
| `GET /api/dashboard` | דשבורד כ-JSON |
| `GET /api/report` | דוח KPI (Markdown בעברית) |
| `GET /api/<table>` / `GET /api/<table>/<id>` | קריאת רשומות |
| `POST /api/<table>` | יצירת רשומה |
| `PATCH /api/<table>/<id>` | עדכון רשומה |
| `DELETE /api/<table>/<id>` | מחיקת רשומה |

שגיאות מוחזרות כ-JSON במבנה `{"error": "..."}`. גוף בקשה מוגבל ל-1MB. פרטי אבטחה וטוקן: [docs/SECURITY.md](docs/SECURITY.md).

## מבנה הנתונים

טבלאות: `leads`, `clients`, `projects`, `tasks`, `quotes`, `payments`, `automations`, `automation_runs`, `content_items`, `tutoring_sessions`, `audit_log`.

כללי מנוע מרכזיים (מפורטים ב-[docs/PRD.md](docs/PRD.md)):

- ציון ליד 0–100; ליד בסטטוס `lost` או `do_not_contact` מקבל ציון 0 ולא יופיע בפולואפים.
- פולואפים עוצרים אחרי 3 ניסיונות; לידים `won`/`lost`/`do_not_contact` מוחרגים.
- תחזית צנרת משוקללת לפי הסתברות ההצעה; מדדי כספים (שולם/ממתין/באיחור, MRR/ARR, שיעור גבייה) מחושבים מהנתונים בלבד.
- בריאות פרויקט (ירוק/צהוב/אדום), התראות אוטומציה לפי SLA, לוח תוכן, סיכום שיעורים וזיהוי חפיפות שיעורים.

## בדיקות

```bash
make test
# שקול ל:
PYTHONPATH=src python3 -m unittest discover -s tests -v
```

הבדיקות משתמשות בפרמטר `now` דטרמיניסטי, כך שתוצאותיהן אינן תלויות בשעון המערכת. CI מריץ את הבדיקות על Python 3.11, 3.12 ו-3.13 (ראו `.github/workflows/ci.yml`).

## גיבוי, ייצוא וייבוא

```bash
# גיבוי קובץ DB (מומלץ לפני import --replace ולפני שדרוג)
PYTHONPATH=src python3 -m systemdesk --db systemdesk.db backup backups/systemdesk-2026-12-18.db

# ייצוא JSON וייבוא חזרה
PYTHONPATH=src python3 -m systemdesk --db systemdesk.db export --out export.json
PYTHONPATH=src python3 -m systemdesk --db systemdesk.db import export.json            # מוסיף
PYTHONPATH=src python3 -m systemdesk --db systemdesk.db import export.json --replace  # מחליף הכול — לגבות קודם!
```

שחזור מגיבוי = עצירת השרת והעתקת קובץ הגיבוי מעל קובץ ה-DB. פירוט: [docs/USER_GUIDE.md](docs/USER_GUIDE.md#גיבוי-ושחזור).

## Docker

```bash
docker build -t systemdesk-ops .
docker run --rm -p 127.0.0.1:8000:8000 -v systemdesk-data:/data systemdesk-ops
# http://127.0.0.1:8000/
```

הקונטיינר רץ כמשתמש לא-root, הנתונים נשמרים ב-volume ‏`/data`, והפרסום מוגבל ל-`127.0.0.1` של המארח. אל תחשפו את הפורט לרשת בלי טוקן ובלי הבנת הסיכון — ראו [docs/SECURITY.md](docs/SECURITY.md).

## תיעוד

- [docs/PRD.md](docs/PRD.md) — דרישות מוצר, היקף וכללי מנוע.
- [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md) — ארכיטקטורה, מודולים וזרימת נתונים.
- [docs/SECURITY.md](docs/SECURITY.md) — מודל אבטחה, טוקן, גיבוי ופרטיות.
- [docs/USER_GUIDE.md](docs/USER_GUIDE.md) — מדריך משתמש מלא בעברית.
- [docs/SPEC.md](docs/SPEC.md) — המפרט המחייב לצוות הפיתוח.

## רישיון ושימוש

פרויקט פנימי של System Business. אין להזין למסד פרטים אישיים של צדדים שלישיים מעבר לנדרש לתפעול, ואין לשתף קבצי DB, גיבויים או ייצואים מחוץ לעסק בלי בדיקה.
