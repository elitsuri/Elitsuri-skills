# TutorDesk Pro — ארכיטקטורה

<div dir="rtl">

החוזה המחייב הוא [SPEC.md](SPEC.md); מסמך זה מסביר את המבנה והבחירות.
בכל סתירה — ה-SPEC גובר.

## תמונה כללית

```
            ┌─────────────┐   ┌─────────────┐
            │     CLI     │   │  Web (RTL)  │   ממשקים דקים
            │   cli.py    │   │   web.py    │
            └──────┬──────┘   └──────┬──────┘
                   │                 │
            ┌──────▼─────────────────▼──────┐
            │  services.py · reports.py     │   לוגיקה עסקית ודוחות
            │  io_csv.py                    │
            └──────────────┬────────────────┘
                           │
            ┌──────────────▼────────────────┐
            │  store.py  (SQLite, WAL, FK)  │   התמדה + audit
            └──────────────┬────────────────┘
                           │
            ┌──────────────▼────────────────┐
            │  domain.py · errors.py        │   ולידציה, כסף, זמן
            └───────────────────────────────┘
```

זרימת תלות חד-כיוונית: ממשקים ← שירותים ← אחסון ← דומיין. אין SQL מחוץ
ל-`store.py`, ואין לוגיקה עסקית ב-CLI/ווב מעבר לתרגום קלט/פלט ושגיאות.

## מודולים

| מודול | אחריות | לא עושה |
|---|---|---|
| `errors` | `TutorDeskError` ובנותיה: `ValidationError`, `NotFoundError`, `ConflictError` | — |
| `domain` | `STATUSES`, `TABLES`, `FIELDS`, `REQUIRED`, `validate_record`, `parse_dt`, `to_agorot`, `format_ils`, `now_iso` | לא נוגע בדיסק |
| `store` | חיבור SQLite, סכמה, CRUD, `counts/export_all/import_all/backup`, `audit_log` | לא מכיר כללי תזמון/כספים |
| `services` | חפיפות, תזמון/השלמה/ביטול, יתרות, איחורים, KPI, סיכום תלמיד, טיוטות תזכורת, `seed_demo` | לא כותב SQL ישיר; רק `store.list/get/update/add` |
| `io_csv` | ייצוא/ייבוא CSV, המרת מספרים, שגיאות לפי שורה, `dry_run` | לא עוקף ולידציה |
| `reports` | Markdown עברית RTL: דשבורד, דוח הורה, כספים; escape לשמות | לא ממציא נתונים |
| `web` | `http.server` + `ThreadingHTTPServer`, דשבורד HTML RTL, API JSON, טוקן, מגבלת 1MB | לא מאזין החוצה כברירת מחדל |
| `cli` | argparse, פלט JSON (`ensure_ascii=False`), שגיאת ולידציה ← stderr + יציאה 2 | לא מכיל לוגיקה עסקית |

## מודל נתונים

שש טבלאות — `students`, `tutors`, `packages`, `lessons`, `payments`,
`progress_notes` — כל אחת עם `id` (INTEGER PK AUTOINCREMENT), שדות
הכתיבה מ-`FIELDS`, וחותמות `created_at`/`updated_at`. מפתחות זרים:
חבילה←תלמיד; שיעור←תלמיד/מורה/חבילה; תשלום←תלמיד/חבילה;
הערת התקדמות←תלמיד/שיעור. אינדקסים על מפתחות זרים, סטטוס ותאריכים.

טבלה נוספת, `audit_log(id, table_name, record_id, action, fields, at)`,
רושמת **שמות שדות בלבד, בלי ערכים** — כך אפשר לעקוב "מה השתנה ומתי"
בלי לשכפל מידע אישי ליומן.

## החלטות מפתח

- **כסף באגורות שלמות** (`*_agorot`): האחסון תמיד `int` באגורות;
  קלט בשקלים (מחרוזת/מספר, כולל `float` אם ניתן) מומר מיד ב-`Decimal`
  (float דרך `Decimal(str(value))`) עם `ROUND_HALF_UP`, ורק ה-int נשמר;
  שלילי או לא-מספרי נדחה.
- **זמן ב-UTC**: תאריכים ISO-8601; datetime בלי offset מתפרש כ-UTC;
  `parse_dt` תמיד מחזיר datetime מודע-אזור. תאריך בלבד = חצות UTC.
- **ולידציה בשכבה אחת**: `validate_record` מנקה מחרוזות, דוחה שדות לא
  מוכרים, בודק חובה/סטטוס/טווחים (משך 5–480 דקות, ציון 0–100,
  `used_sessions <= total_sessions`, תוקף חבילה) וממלא ברירות מחדל.
  גם CLI, גם ווב, גם CSV עוברים דרכה — אין דלת אחורית.
- **שגיאות מדורגות**: ולידציה (400 / יציאה 2), לא-נמצא (404),
  קונפליקט עסקי כמו חפיפת שיעור או חבילה מלאה (409). מפתח זר חסר הוא
  `ValidationError`, לא `IntegrityError` גולמי של SQLite.
- **טרנזקציות**: כל כתיבה בטרנזקציה אחת יחד עם רשומת ה-audit;
  `import_all` כולו טרנזקציה אחת, עם אפשרות `replace` ושמירת ids.
- **השלמת שיעור idempotent**: שיעור שכבר `completed` לא מקדם את החבילה
  שוב — לחיצה כפולה לא שורפת שיעור מהמכסה.
- **SQLite במצב WAL** עם `foreign_keys=ON`: קריאות לא חוסמות כתיבה;
  מתאים למשתמש יחיד עם ממשק ווב מקומי במקביל ל-CLI.
- **אפס תלויות**: stdlib בלבד (`sqlite3`, `http.server`, `argparse`,
  `csv`, `json`, `decimal`). אין שרשרת אספקה, אין עדכוני אבטחה של
  צד שלישי, התקנה היא העתקת קבצים.
- **escape בכל פלט**: שמות וטקסט חופשי עוברים escape ב-HTML וב-Markdown,
  כדי ששם עם `<` או `|` לא ישבור דוח ולא יזריק תוכן.

## ממשק ווב

`GET /` דשבורד HTML עברית `dir=rtl`; `GET /health`;
`GET /api/kpis`, `GET /api/reminders`;
`GET/POST /api/<table>`, `GET/PATCH/DELETE /api/<table>/<id>`.
אם הוגדר טוקן, גם הדשבורד (`GET /`, שמציג שמות) וגם כל `/api` דורשים
כותרת `X-TutorDesk-Token` (אחרת 401); `/health` נשאר פתוח.
הגנת CSRF/DNS-rebinding: `POST`/`PATCH` דורשים
`Content-Type: application/json` (אחרת 415), ובקשה עם `Host` לא-מקומי
(לא `localhost`/`127.0.0.1`/`::1`) נדחית (403) בלי טוקן תקין.
גוף בקשה מוגבל ל-1MB; שגיאות חוזרות כ-JSON `{"error": ...}`.
ברירת המחדל `127.0.0.1:8000`; `serve` על host לא-מקומי בלי טוקן מסרב
לעלות (יציאה 2), וב-Docker חובה `TUTORDESK_TOKEN` לא-ריק.

## בדיקות

`unittest` בלבד, בלי רשת חיצונית (הווב נבדק דרך `render_dashboard`
ושרת על פורט 0 ב-thread או mock). כיסוי נדרש לפי SPEC: domain,
store (CRUD/FK/audit/import-export/backup), services (קונפליקט,
השלמה+חבילה, KPI, איחורים, תזכורות, seed), CSV, דוחות, CLI מקצה לקצה,
ו-API של הווב. CI מריץ את הסוויטה על Python 3.11–3.13.

## הרחבה עתידית (לא בגרסה 1)

נקודות ההרחבה הטבעיות הן שכבת `services` (כללים חדשים) ו-`reports`
(דוחות נוספים), בלי לגעת בסכמה. ריבוי משתמשים, סנכרון או שליחת הודעות
אינם הרחבה קטנה — הם משנים את מודל הפרטיות ודורשים PRD חדש.

</div>
