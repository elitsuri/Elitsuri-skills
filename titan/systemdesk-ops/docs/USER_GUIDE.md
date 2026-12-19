# מדריך משתמש — SystemDesk Ops

מדריך מלא בעברית להפעלת המערכת המקומית: אתחול, הזנת נתונים, דשבורד ודוחות, פולואפים והתראות, גיבוי ושחזור, ושרת מקומי עם טוקן.

> המערכת לא שולחת הודעות ולא פונה לרשת חיצונית. היא ממליצה ומחשבת — אתם מחליטים ופונים ללקוחות בעצמכם. כל המספרים מחושבים מהנתונים שהזנתם בלבד; אין הבטחות הכנסה, והדוחות אינם ייעוץ מס/חשבונאות.

## 1. דרישות והתקנה

- Python **3.11+** (בדיקה: `python3 --version`). אין צורך להתקין חבילות.
- כל הפקודות רצות מתיקיית הפרויקט ומשתמשות ב-`PYTHONPATH=src`.
- קובץ הנתונים נקבע עם `--db PATH`; ברירת המחדל `systemdesk.db` בתיקייה הנוכחית.

```bash
PYTHONPATH=src python3 -m systemdesk --db systemdesk.db init
```

אפשרות נוחה: `make init`, `make demo`, `make test`, `make serve`, `make backup` (ראו `make help`).
אפשר גם להתקין פקודה גלובלית: `python3 -m pip install .` ואז `systemdesk --db systemdesk.db dashboard`.

## 2. התחלה מהירה עם נתוני דמו

```bash
PYTHONPATH=src python3 -m systemdesk --db demo.db init
PYTHONPATH=src python3 -m systemdesk --db demo.db seed-demo   # נתוני דמו מסומנים כדמו
PYTHONPATH=src python3 -m systemdesk --db demo.db dashboard
PYTHONPATH=src python3 -m systemdesk --db demo.db report --out report.md
PYTHONPATH=src python3 -m systemdesk --db demo.db due
PYTHONPATH=src python3 -m systemdesk --db demo.db alerts
```

השתמשו בקובץ נפרד (`demo.db`) לדמו, כדי לא לערבב עם נתונים אמיתיים. `seed-demo` יוצר נתוני דמו מסומנים המובנים בקוד (`cli.py`) — הוא **אינו טוען** את `examples/demo-data.json`; הקובץ ההוא הוא דוגמת מבנה נפרדת בלבד.

## 3. פקודות CLI

| פקודה | תיאור |
|---|---|
| `init` | יצירת סכמה (בטוח להריץ שוב) |
| `add TABLE --json '{...}'` | הוספת רשומה |
| `list TABLE` | רשימת רשומות (ממוין לפי `id`) |
| `get TABLE ID` | שליפת רשומה |
| `update TABLE ID --json '{...}'` | עדכון חלקי |
| `delete TABLE ID` | מחיקת רשומה |
| `dashboard` | דשבורד JSON מלא |
| `report [--out FILE]` | דוח KPI ב-Markdown בעברית |
| `due` | פולואפים שמגיע מועדם |
| `alerts` | התראות אוטומציה |
| `export [--out FILE]` | ייצוא JSON של כל הטבלאות |
| `import FILE [--replace]` | ייבוא JSON (עם `--replace`: מחליף הכול) |
| `backup DEST` | גיבוי קובץ DB |
| `seed-demo` | נתוני דמו מסומנים |
| `serve [--host --port --token-env]` | שרת HTTP מקומי |

קוד יציאה `0` = הצלחה, `2` = שגיאת ולידציה. מפתחות הפלט באנגלית. הודעות הוולידציה **אינן תמיד בעברית**: חלקן בעברית וחלקן באנגלית עם שם הטבלה והשדה (למשל `leads.interest must be <= 100`) — ההודעה מציינת את השדה הבעייתי בכל מקרה.

### כללי הזנה

- סכומים ב-ILS, מספר אי-שלילי (למשל `"budget_ils": 3500`).
- תאריכים ISO-8601 עם היסט מפורש: `"2026-12-20T10:00:00+02:00"` (שעון ישראל בחורף) או `"2026-12-20T08:00:00Z"` (UTC). **אזהרת אזור זמן:** תאריך/שעה בלי ציון אזור זמן (למשל `"2026-12-20T10:00:00"`, או תאריך בלבד `"2026-12-20"` = חצות) מתפרש כ-**UTC**, לא כשעון ישראל — הפרש של שעתיים בחורף ושלוש בקיץ. כדי לציין שעון ישראל כתבו היסט מפורש, למשל `"2026-12-20T10:00:00+02:00"` בחורף (`+03:00` בשעון קיץ), או `Z` ל-UTC.
- סטטוס חייב להיות מהרשימה של הטבלה; שדה לא מוכר יידחה.
- אל תזינו פרטים אישיים מיותרים; לתלמידים השתמשו בכינוי בלבד.
- יומן הביקורת (`audit_log`) רושם רק טבלה, מזהה רשומה, פעולה, זמן ושמות שדות — **הוא אינו שומר ערכים**: לא ערכים ישנים/חדשים ולא צילום (snapshot) של רשומה שנמחקה.

## 4. דוגמאות לפי תחום

### לידים וצנרת

```bash
PYTHONPATH=src python3 -m systemdesk --db systemdesk.db add leads --json '{"name":"דמו — מרפאה","track":"business","source":"referral","status":"new","interest":70,"budget_ils":4000}'
PYTHONPATH=src python3 -m systemdesk --db systemdesk.db update leads 1 --json '{"status":"contacted","last_contact_at":"2026-12-18T09:00:00+02:00","followups":1,"next_followup_at":"2026-12-21T09:00:00+02:00"}'
PYTHONPATH=src python3 -m systemdesk --db systemdesk.db due
```

- סטטוסים: `new → contacted → qualified → proposal → negotiation → won/lost`, או `do_not_contact` בכל שלב.
- `due` מציג לידים שמועד הפולואף עבר (או שלא היה קשר), ממוינים לפי ציון, ועוצר אחרי 3 פולואפים. ליד `won`/`lost`/`do_not_contact` לא יופיע.
- אחרי פנייה בפועל, עדכנו `last_contact_at`, הגדילו `followups` וקבעו `next_followup_at` הבא.

### לקוחות, פרויקטים ומשימות

```bash
PYTHONPATH=src python3 -m systemdesk --db systemdesk.db add clients --json '{"name":"דמו — לקוח","track":"business","status":"active","monthly_value_ils":1500,"started_at":"2026-12-01"}'
PYTHONPATH=src python3 -m systemdesk --db systemdesk.db add projects --json '{"client_id":1,"title":"דמו — אוטומציית לידים","status":"build","value_ils":6000,"due_at":"2027-01-15","progress":40}'
PYTHONPATH=src python3 -m systemdesk --db systemdesk.db add tasks --json '{"title":"דמו — בדיקת חיבור","project_id":1,"status":"todo","priority":"high","due_at":"2026-12-22"}'
```

בריאות הפרויקט (ירוק/צהוב/אדום + סיבות) ולוח המשימות מופיעים בדשבורד.

### הצעות מחיר ותשלומים

```bash
PYTHONPATH=src python3 -m systemdesk --db systemdesk.db add quotes --json '{"client_id":1,"title":"דמו — חבילת אוטומציה","amount_ils":6000,"status":"sent","valid_until":"2026-12-31","probability":60}'
PYTHONPATH=src python3 -m systemdesk --db systemdesk.db add payments --json '{"client_id":1,"quote_id":1,"amount_ils":3000,"status":"pending","due_at":"2026-12-25","method":"bank_transfer"}'
PYTHONPATH=src python3 -m systemdesk --db systemdesk.db update payments 1 --json '{"status":"paid","paid_at":"2026-12-24"}'
```

הדשבורד מציג שולם/ממתין/באיחור, MRR/ARR מלקוחות פעילים, שיעור גבייה ותחזית צנרת משוקללת לפי הסתברות. תחזית היא חישוב על הצעות קיימות — לא הבטחת הכנסה.

### אוטומציות והתראות

```bash
PYTHONPATH=src python3 -m systemdesk --db systemdesk.db add automations --json '{"name":"דמו — סנכרון לידים","client_id":1,"platform":"make","status":"active","expected_interval_hours":24,"sla_hours":48,"last_success_at":"2026-12-18T08:00:00+02:00"}'
PYTHONPATH=src python3 -m systemdesk --db systemdesk.db add automation_runs --json '{"automation_id":1,"status":"success","started_at":"2026-12-18T08:00:00+02:00","finished_at":"2026-12-18T08:01:00+02:00"}'
PYTHONPATH=src python3 -m systemdesk --db systemdesk.db alerts
```

`alerts` מתריע כשאוטומציה חורגת מהמרווח הצפוי או מה-SLA, או כשהריצה האחרונה נכשלה. המערכת רק מתריעה — התיקון וההפעלה מחדש הם שלכם, במערכת האוטומציה עצמה.

### תוכן

```bash
PYTHONPATH=src python3 -m systemdesk --db systemdesk.db add content_items --json '{"title":"דמו — פוסט טיפ","channel":"instagram","status":"scheduled","scheduled_at":"2026-12-20T18:00:00+02:00"}'
PYTHONPATH=src python3 -m systemdesk --db systemdesk.db update content_items 1 --json '{"status":"published","published_at":"2026-12-20T18:05:00+02:00","leads_generated":2}'
```

### שיעורי תגבור

```bash
PYTHONPATH=src python3 -m systemdesk --db systemdesk.db add tutoring_sessions --json '{"student_alias":"תלמיד דמו א","subject":"Python","status":"scheduled","starts_at":"2026-12-21T17:00:00+02:00","duration_min":60,"price_ils":180,"paid":0}'
PYTHONPATH=src python3 -m systemdesk --db systemdesk.db update tutoring_sessions 1 --json '{"status":"done","paid":1}'
```

הדשבורד מסכם שיעורים שבוצעו, הכנסות, סכום לא-שולם, שיעור אי-הופעה וחפיפות שיעורים בזמן. השירות הוא תגבור והכוונה בלבד.

## 5. דשבורד ודוח

```bash
PYTHONPATH=src python3 -m systemdesk --db systemdesk.db dashboard          # JSON
PYTHONPATH=src python3 -m systemdesk --db systemdesk.db report             # Markdown למסך
PYTHONPATH=src python3 -m systemdesk --db systemdesk.db report --out report.md
```

הדוח בעברית וכולל את מספרי הצנרת, הכספים, הפרויקטים, האוטומציות, התוכן והשיעורים — מהנתונים בלבד, עם אזהרה שאינו ייעוץ מס/חשבונאות.

## 6. שרת מקומי ו-API

```bash
PYTHONPATH=src python3 -m systemdesk --db systemdesk.db serve --host 127.0.0.1 --port 8000
# דפדפן: http://127.0.0.1:8000/   (דשבורד עברית RTL)
curl http://127.0.0.1:8000/api/health
curl http://127.0.0.1:8000/api/dashboard
curl http://127.0.0.1:8000/api/leads
curl -X POST http://127.0.0.1:8000/api/leads -H 'Content-Type: application/json' \
  -d '{"name":"דמו — ליד מה-API","track":"student","status":"new"}'
curl -X PATCH http://127.0.0.1:8000/api/leads/1 -d '{"status":"contacted"}'
curl -X DELETE http://127.0.0.1:8000/api/leads/1
```

עם טוקן (מומלץ אם הפורט נגיש מעבר למחשב שלכם):

```bash
export SYSTEMDESK_TOKEN="$(python3 -c 'import secrets; print(secrets.token_urlsafe(32))')"
PYTHONPATH=src python3 -m systemdesk --db systemdesk.db serve --host 127.0.0.1 --port 8000 --token-env SYSTEMDESK_TOKEN
curl http://127.0.0.1:8000/api/dashboard -H "X-Token: $SYSTEMDESK_TOKEN"
```

בלי טוקן תקף מוחזר `401` (חוץ מ-`/api/health`). אל תחשפו את השרת לאינטרנט; פירוט ב-[SECURITY.md](SECURITY.md).

## 7. גיבוי ושחזור

```bash
# גיבוי ידני או מתויג בזמן
PYTHONPATH=src python3 -m systemdesk --db systemdesk.db backup backups/systemdesk-2026-12-18.db
make backup

# ייצוא וייבוא JSON
PYTHONPATH=src python3 -m systemdesk --db systemdesk.db export --out export.json
PYTHONPATH=src python3 -m systemdesk --db systemdesk.db import export.json            # הוספה
PYTHONPATH=src python3 -m systemdesk --db systemdesk.db import export.json --replace  # החלפה מלאה
```

- **לפני `import --replace` תמיד לגבות.** ההחלפה מוחקת את הנתונים הקיימים.
- **שחזור מגיבוי:** עצרו את השרת, העתיקו את קובץ הגיבוי מעל `systemdesk.db`, והריצו `dashboard` לאימות.
- **בדיקת שחזור:** `cp backups/<גיבוי> /tmp/restore-test.db` ואז `dashboard --db /tmp/restore-test.db` — בלי לגעת בנתונים החיים.
- שמרו גיבויים במקום נפרד, מוצפנים אם הם עוזבים את המחשב, ומחקו גיבויים ישנים. קבצי DB/גיבוי/ייצוא לא נכנסים לגיט.

## 8. בדיקות (למפתחים)

```bash
make test
PYTHONPATH=src python3 -m unittest discover -s tests -v
```

## 9. פתרון תקלות

| תסמין | סיבה סבירה וטיפול |
|---|---|
| קוד יציאה 2 והודעת ולידציה | שדה חסר/לא מוכר, סטטוס לא תקין או ערך מחוץ לטווח — תקנו לפי ההודעה ורשימות הסטטוסים ב-[PRD.md](PRD.md) |
| `ModuleNotFoundError: systemdesk` | חסר `PYTHONPATH=src` או שלא מריצים מתיקיית הפרויקט |
| רשומה לא נמצאה | בדקו טבלה ו-`id` עם `list TABLE` |
| `401` מה-API | הוגדר טוקן; שלחו `X-Token` או `Authorization: Bearer` |
| הדשבורד ריק | ה-DB חדש — הזינו נתונים או הריצו `seed-demo` על קובץ דמו נפרד |
| פולואף לא מופיע ב-`due` | הגיע ל-3 פולואפים, הסטטוס סגור (`won/lost/do_not_contact`), או שמועד הפולואף עדיין לא הגיע |

## 10. שגרת עבודה מומלצת

1. **בוקר:** `due` + `alerts` — למי חוזרים ומה נשבר.
2. **במהלך היום:** עדכון סטטוסים מיד אחרי שיחה/שיעור/תשלום, כולל `last_contact_at` ו-`next_followup_at`.
3. **סוף שבוע:** `report --out report.md`, בדיקת תשלומים באיחור, ו-`make backup`.
4. **חודשי:** בדיקת שחזור מגיבוי על עותק, מחיקת גיבויים ישנים, סקירת `do_not_contact` ורשומות מיותרות.
