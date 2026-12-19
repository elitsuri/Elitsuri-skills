# TutorDesk Pro — ניהול מרכז תגבור והוראה פרטית

<div dir="rtl">

מערכת מקומית, בעברית, לניהול מרכז תגבור / הוראה פרטית: תלמידים, מורים,
חבילות שיעורים, לוח שיעורים, תשלומים, הערות התקדמות, דוחות וטיוטות תזכורת.

המערכת נועדה להוראה ולליווי בלבד. היא **לא** עושה מטלות או מבחנים עבור
תלמידים, **לא** שולחת הודעות (טיוטות בלבד, לשליחה ידנית), ו**לא** מתחברת
לשום שירות חיצוני. כל הנתונים נשארים בקובץ SQLite אחד על המחשב שלכם.

## דרישות

- Python 3.11 ומעלה.
- אין תלויות חיצוניות — ספריית התקן (stdlib) בלבד, כולל SQLite המובנה.
- אין צורך ברשת, בחשבון או במפתח API.

## התקנה והרצה

```bash
# מתוך תיקיית הפרויקט
python3 -m pip install -e .

# יצירת מסד נתונים (ברירת מחדל: tutordesk.db בתיקייה הנוכחית)
tutordesk init

# נתוני דמו מסומנים (אופציונלי, לבדיקה בלבד)
tutordesk seed-demo

# מדדים, שיעורים קרובים, תשלומים באיחור
tutordesk kpis
tutordesk upcoming --days 7
tutordesk overdue

# דשבורד עברית (Markdown)
tutordesk dashboard --out dashboard.md

# ממשק ווב מקומי (ברירת מחדל: 127.0.0.1:8000)
tutordesk serve
```

בלי התקנה, מתוך תיקיית הפרויקט:

```bash
PYTHONPATH=src python3 -m tutordesk --db tutordesk.db kpis
```

הדגל `--db PATH` הוא גלובלי ובא **לפני** שם הפקודה:

```bash
tutordesk --db /path/to/my-center.db list students
```

## דוגמאות שימוש

הוספת תלמיד ומורה (הפלט JSON, בעברית כפי שהוזן):

```bash
tutordesk add students --json '{"name":"דמו — תלמידה א","subject":"מתמטיקה","level":"כיתה י"}'
tutordesk add tutors   --json '{"name":"דמו — מורה א","subjects":"מתמטיקה, פיזיקה","hourly_rate_agorot":18000}'
```

> שימו לב: כל סכום כסף נשמר כמספר שלם של **אגורות** (`*_agorot`).
> 18000 אגורות = 180.00 ₪. כך אין שגיאות עיגול של נקודה צפה.

חבילה, שיעור והשלמה (השלמת שיעור מקדמת את מונה החבילה):

```bash
tutordesk add packages --json '{"student_id":1,"title":"דמו — חבילת 4 שיעורים","total_sessions":4,"price_agorot":65000}'
tutordesk schedule --json '{"student_id":1,"tutor_id":1,"package_id":1,"subject":"מתמטיקה","starts_at":"2026-12-21T16:00:00Z","duration_minutes":60}'
tutordesk complete 1 --topic "משוואות ריבועיות" --homework "תרגול 3–7"
tutordesk balance 1
```

תשלום, דוחות, תזכורות (טיוטות בלבד — שום דבר לא נשלח):

```bash
tutordesk add payments --json '{"student_id":1,"package_id":1,"amount_agorot":65000,"due_date":"2026-12-25"}'
tutordesk pay 1 --method "העברה בנקאית"
tutordesk parent-report 1 --out parent-report.md
tutordesk finance --out finance.md
tutordesk reminders --days 2
```

ייבוא/ייצוא וגיבוי:

```bash
tutordesk export --out export.json
tutordesk import export.json            # או: --replace להחלפה מלאה
tutordesk export-csv students --out students.csv
tutordesk import-csv students students.csv --dry-run   # בדיקה בלי לכתוב
tutordesk backup backup-2026-12-19.db
```

ממשק ווב עם טוקן (מומלץ אם חושפים מעבר למחשב עצמו; על host לא-מקומי
הטוקן חובה — בלעדיו `serve` מסרב לעלות):

```bash
export TUTORDESK_TOKEN="בחרו-סוד-ארוך-ואקראי"
tutordesk serve --host 127.0.0.1 --port 8000 --token-env TUTORDESK_TOKEN
# הדשבורד ובקשות ה-API דורשים כותרת: X-TutorDesk-Token: <הסוד>
# (/health נשאר פתוח)
```

ב-Docker הטוקן חובה: ה-CMD מחייב `TUTORDESK_TOKEN` לא-ריק ומעביר
`--token-env TUTORDESK_TOKEN`; בלי טוקן הקונטיינר יוצא מיד עם הודעה.

## מה יש בפנים

| רכיב | תפקיד |
|---|---|
| `domain` | ולידציה, סטטוסים, המרת כסף (אגורות), תאריכים ISO-8601 |
| `store` | SQLite מקומי: CRUD, מפתחות זרים, יומן ביקורת (שמות שדות בלבד), גיבוי, ייבוא/ייצוא |
| `services` | תזמון וזיהוי חפיפות, השלמת שיעור וקידום חבילה, KPI, איחורים, טיוטות תזכורת, נתוני דמו |
| `io_csv` | ייבוא/ייצוא CSV עם דיווח שגיאות לפי שורה ומצב `--dry-run` |
| `reports` | דשבורד, דוח הורה ודוח כספים ב-Markdown בעברית (RTL) |
| `web` | דשבורד HTML עברית RTL + API JSON מקומי, עם טוקן אופציונלי |
| `cli` | כל הפקודות שלמעלה; פלט JSON, שגיאת ולידציה יוצאת בקוד 2 |

מסמכים נוספים: [PRD](docs/PRD.md) · [ארכיטקטורה](docs/ARCHITECTURE.md) ·
[אבטחה ופרטיות](docs/SECURITY.md) · [מדריך משתמש](docs/USER_GUIDE.md) ·
[חוזה טכני](docs/SPEC.md)

## גבולות — מה המערכת לא עושה

- **לא שולחת הודעות.** `reminders` מייצר טיוטות בעברית בלבד; השליחה,
  אם בכלל, היא ידנית ובאחריותכם, בכפוף להסכמת הנמענים ולחוק.
- **לא עושה מטלות או מבחנים** עבור תלמידים, ולא ממציאה ציונים או תוצאות —
  כל דוח נבנה רק מהנתונים שהוזנו.
- **לא מתחברת לרשת חיצונית**: אין ענן, אין אנליטיקה, אין טלמטריה.
  שרת הווב מאזין כברירת מחדל ל-`127.0.0.1` בלבד.
- **אינה מערכת חשבונאות או סליקה**: רישום תשלום הוא תיעוד פנימי, לא
  חשבונית מס ולא גבייה. להפקת חשבוניות יש להשתמש במערכת מורשית.
- **משתמש יחיד, מחשב יחיד**: אין הרשאות מרובות-משתמשים, אין סנכרון בין
  מכשירים. גיבוי הקובץ באחריותכם (יש פקודת `backup`).
- **אין הצפנה מובנית** של קובץ המסד: הגנו על המחשב ועל הגיבויים
  (ראו [SECURITY](docs/SECURITY.md)).
- נתוני הדמו (`seed-demo`, `examples/demo-data.json`) מסומנים "דמו —"
  ואינם אנשים אמיתיים. אל תערבבו אותם עם נתונים אמיתיים במסד ייצור.

## פיתוח ובדיקות

```bash
make test     # unittest, בלי רשת
make run      # דשבורד מהיר על tutordesk.db
make docker   # בניית תמונת Docker (אופציונלי)
```

רישיון: ראו את תנאי ההפצה של הפרויקט כפי שנמסרו לכם; בהיעדר קובץ רישיון,
אין היתר הפצה מחדש.

</div>
