# PRD — SystemDesk Ops

## 1. מטרה

לתת לעסק קטן (System Business) מערכת הפעלה עסקית אחת, מקומית ופשוטה, שמרכזת לידים, לקוחות, פרויקטים, משימות, הצעות מחיר, תשלומים, אוטומציות, תוכן ושיעורי תגבור — ומפיקה מהם דשבורד, דוח KPI, רשימת פולואפים והתראות תפעוליות.

המערכת היא כלי ניהול ומדידה בלבד: היא אינה שולחת הודעות, אינה פונה לרשת חיצונית, אינה מבטיחה הכנסה ואינה מחליפה ייעוץ מס/חשבונאות. כל מדד מחושב אך ורק מהנתונים שהמפעיל הזין.

## 2. משתמש וערך

- **משתמש:** מפעיל יחיד של עסק שירותים (מסלול עסקים B2B + מסלול תלמידים), שעובד מהמחשב האישי.
- **ערך:** תמונת מצב יומית אחת במקום גיליונות מפוזרים; פולואפים שלא נופלים; מעקב גבייה; התראה כשאוטומציה מפסיקה לרוץ; סיכום שיעורים וחפיפות — הכול בלי להעלות נתונים לענן.

## 3. היקף

### בתוך ההיקף

| תחום | יכולות |
|---|---|
| לידים וצנרת | CRUD, ציון ליד 0–100, פולואפים שמגיע מועדם, פעולה הבאה מומלצת בעברית, סטטיסטיקת המרה, תחזית צנרת משוקללת |
| לקוחות ופרויקטים | CRUD, בריאות פרויקט (ירוק/צהוב/אדום + סיבות), לוח משימות לפי סטטוס |
| כספים | סיכום שולם/ממתין/באיחור, MRR/ARR, שיעור גבייה, הצעות שאושרו, סדרה חודשית, רשימת תשלומים באיחור |
| אוטומציות | רישום אוטומציות וריצות, התראות לפי מרווח צפוי ו-SLA |
| תוכן | לוח תוכן לפי סטטוס + פריטים קרובים, ספירת לידים שנוצרו מתוכן |
| תגבור | שיעורים, סיכום הכנסות/לא-שולם/אי-הופעה, זיהוי חפיפות שיעורים |
| ממשקים | CLI מלא, API HTTP מקומי, דשבורד HTML בעברית RTL, דוח KPI ב-Markdown |
| נתונים | SQLite מקומי, ייצוא/ייבוא JSON, ייצוא/ייבוא CSV, גיבוי קובץ, יומן ביקורת (`audit_log`) |

### מחוץ להיקף (במפורש)

- שליחת הודעות (מייל/וואטסאפ/SMS), חיוג, או כל פנייה יזומה ללקוחות.
- חיבורים לשירותים חיצוניים, סנכרון ענן, משתמשים מרובים והרשאות מורכבות.
- סליקה, חשבוניות מס, הנהלת חשבונות, ייעוץ מס.
- הבטחות או תחזיות הכנסה: תחזית הצנרת היא חישוב משוקלל של הצעות קיימות בלבד, לא הבטחה.
- ביצוע מטלות/מבחנים עבור תלמידים — מסלול התלמידים הוא תגבור והכוונה בלבד.

## 4. מודל נתונים

כל הסכומים ב-ILS (מספר אי-שלילי), תאריכים ISO-8601, שדות חובה מסומנים ב-`*`.

| טבלה | שדות עיקריים | סטטוסים / ערכים |
|---|---|---|
| `leads` | `name*`, `business_type`, `track`, `source`, `status`, `interest` (0–100), `budget_ils`, `last_contact_at`, `followups`, `next_followup_at`, `notes` | track: `business\|student`; status: `new\|contacted\|qualified\|proposal\|negotiation\|won\|lost\|do_not_contact` |
| `clients` | `name*`, `track`, `status`, `monthly_value_ils`, `started_at`, `notes` | `active\|paused\|churned` |
| `projects` | `client_id`, `title*`, `status`, `value_ils`, `due_at`, `progress` (0–100) | `discovery\|build\|review\|live\|maintenance\|done\|cancelled` |
| `tasks` | `title*`, `project_id`, `assignee`, `status`, `priority`, `due_at` | status: `todo\|doing\|blocked\|done`; priority: `low\|normal\|high\|critical` |
| `quotes` | `client_id`, `lead_id`, `title*`, `amount_ils`, `status`, `valid_until`, `probability` (0–100) | `draft\|sent\|accepted\|rejected\|expired` |
| `payments` | `client_id`, `quote_id`, `amount_ils`, `status`, `due_at`, `paid_at`, `method` | `pending\|paid\|overdue\|refunded\|cancelled` |
| `automations` | `name*`, `client_id`, `platform`, `status`, `last_run_at`, `last_success_at`, `expected_interval_hours` (>0), `sla_hours` (>0) | `active\|paused\|failed` |
| `automation_runs` | `automation_id*`, `status`, `started_at`, `finished_at`, `error` | `success\|failed\|running` |
| `content_items` | `title*`, `channel`, `status`, `scheduled_at`, `published_at`, `leads_generated` | `idea\|draft\|review\|scheduled\|published` |
| `tutoring_sessions` | `student_alias*`, `subject*`, `status`, `starts_at*`, `duration_min` (>0), `price_ils`, `paid` (0\|1) | `scheduled\|done\|cancelled\|no_show` |
| `audit_log` | `table_name`, `record_id`, `action`, `at`, `details` | קריאה בלבד; נכתב אוטומטית בכל כתיבה |

לכל טבלה תפעולית גם `id`, `created_at`, `updated_at`. שמות תלמידים נשמרים ככינוי (`student_alias`) בלבד.

## 5. כללי מנוע מחייבים

### לידים ופולואפים (`pipeline`)

- `lead_score` מחזיר 0–100; סטטוס `lost` או `do_not_contact` ⇒ ציון **0** תמיד.
- `due_followups`: רק לידים שמועד הפולואף עבר, או שלא היה קשר קודם; ממוין לפי ציון יורד; **עוצר אחרי 3 פולואפים**; מחריג `won`/`lost`/`do_not_contact`. המערכת ממליצה — המפעיל מחליט ופונה בעצמו, בערוץ שהלקוח הסכים לו.
- `pipeline_forecast`: סכום פתוח וסכום משוקלל לפי הסתברות, וספירה לפי סטטוס.
- `conversion_stats`: סך הכול, פילוח לפי סטטוס, שיעור זכייה.
- `next_action`: המלצת פעולה הבאה בעברית, לפי סטטוס ומועדים.

### כספים (`finance`)

- `finance_summary`: שולם, ממתין, באיחור, MRR (לקוחות פעילים), ARR (= MRR×12), שיעור גבייה, סך הצעות שאושרו, לקוחות פעילים.
- `overdue_payments`: תשלומים שמועדם עבר ולא שולמו.
- `monthly_series`: שולם לפי חודש (סכום וספירה).
- כל מספר נגזר מהנתונים; אין עיגול שמסתיר חוסר, ואין הצגת תחזית כהכנסה מובטחת.

### תפעול (`ops`)

- `project_health`: ירוק/צהוב/אדום + סיבות, משימות פתוחות וחסומות.
- `automation_alerts`: חריגה ממרווח ריצה צפוי או מ-SLA, כשל אחרון — עם חומרה וסיבה.
- `content_calendar`: ספירה לפי סטטוס + פריטים קרובים.
- `tutoring_summary`: סך שיעורים, בוצעו, הכנסות, לא-שולם, שיעור אי-הופעה.
- `schedule_conflicts`: זוגות שיעורים חופפים בזמן.
- `task_board`: משימות מקובצות לפי סטטוס.

### דוחות (`reports`)

- `dashboard_dict` מרכיב את כל המנועים למבנה אחד.
- `kpi_report` מפיק Markdown בעברית עם מספרים מהנתונים בלבד ועם אזהרה מפורשת: לא ייעוץ מס/חשבונאות.

## 6. ממשקים

- **CLI:** `init/add/list/get/update/delete/dashboard/report/due/alerts/export/import/backup/seed-demo/serve`, עם `--db PATH` (ברירת מחדל `systemdesk.db`). קוד יציאה 0/2 (ולידציה).
- **HTTP מקומי:** דשבורד RTL ב-`/`, `GET /api/health|dashboard|report`, CRUD על `/api/<table>[/<id>]`. טוקן אופציונלי, שגיאות JSON, גוף עד 1MB.
- **ייבוא/ייצוא:** JSON מלא של כל הטבלאות; CSV לרשומות טבלה עם המרת טיפוסים וולידציה.

## 7. דרישות לא-פונקציונליות

- Python 3.11+ stdlib בלבד; SQLite עם WAL ו-`foreign_keys`; שאילתות פרמטריות בלבד.
- ולידציה קפדנית: שדות לא מוכרים נדחים, `bool` אינו מספר, NaN/inf נדחים, סטטוסים וטווחים נאכפים.
- דטרמיניזם בבדיקות: כל מנוע מקבל `now` אופציונלי.
- פרטיות: נתונים נשארים במחשב; שרת מאזין ל-`127.0.0.1` כברירת מחדל; נתוני דמו מסומנים.
- לפחות 60 בדיקות אוטומטיות; CI על Python 3.11/3.12/3.13.

## 8. קריטריוני קבלה

1. אתחול, `seed-demo`, דשבורד ודוח עובדים מהפקודות ב-README בלי התקנת תלויות.
2. CRUD מלא דרך CLI ו-API, עם שגיאות ולידציה ברורות וקודי יציאה נכונים.
3. פולואפים מכבדים את כלל ה-3 ואת החרגות הסטטוס; ציון `do_not_contact`/`lost` הוא 0.
4. גיבוי → שינוי → שחזור מחזיר את המצב; ייצוא → ייבוא `--replace` משחזר ספירות זהות.
5. כל הבדיקות עוברות ב-CI; אין פרטים אישיים ואין הבטחות הכנסה בשום פלט או תיעוד.
