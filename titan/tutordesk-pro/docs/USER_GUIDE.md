# TutorDesk Pro — מדריך משתמש

<div dir="rtl">

מדריך מעשי למפעיל מרכז תגבור. כל הדוגמאות משתמשות בנתוני דמו מסומנים;
החליפו אותם בנתונים שלכם. המערכת מקומית, לא שולחת הודעות, ולא עושה
מטלות עבור תלמידים — היא כלי ניהול להוראה ולליווי.

## התחלה מהירה

```bash
python3 -m pip install -e .     # התקנה חד-פעמית מתיקיית הפרויקט
tutordesk init                  # יוצר tutordesk.db
tutordesk seed-demo             # אופציונלי: נתוני דמו לסיור
tutordesk kpis                  # תמונת מצב
tutordesk serve                 # ממשק ווב: http://127.0.0.1:8000
```

למסד במקום אחר, או למסד דמו נפרד:

```bash
tutordesk --db demo.db seed-demo
tutordesk --db demo.db dashboard
```

## מושגים בשורה אחת

- **חבילה**: מכסת שיעורים שנקנתה מראש (למשל 4 שיעורים). כל שיעור
  שהושלם מוריד אחד מהיתרה; בסיום החבילה עוברת ל-`exhausted`.
- **אגורות**: כל סכום מוזן ונשמר באגורות שלמות. 650 ₪ = `65000`.
- **סטטוס**: לכל רשומה מצב מוגדר (פעיל/מושהה/הושלם/באיחור...).
  לא מוחקים היסטוריה — משנים סטטוס.
- **טיוטת תזכורת**: טקסט מוכן בעברית. אתם מעתיקים ושולחים ידנית,
  אם בכלל. המערכת לא שולחת כלום.

## תהליך עבודה יומי

### 1. קליטת תלמיד וחבילה

```bash
tutordesk add students --json '{"name":"דמו — תלמידה א","subject":"מתמטיקה","level":"כיתה י","guardian_name":"דמו — הורה"}'
tutordesk add tutors --json '{"name":"דמו — מורה א","subjects":"מתמטיקה","hourly_rate_agorot":18000}'
tutordesk add packages --json '{"student_id":1,"title":"דמו — 4 שיעורים","total_sessions":4,"price_agorot":65000,"valid_from":"2026-12-19","valid_until":"2027-02-19"}'
tutordesk add payments --json '{"student_id":1,"package_id":1,"amount_agorot":65000,"due_date":"2026-12-25"}'
```

המספרים (`student_id` וכו') הם ה-`id` שחוזר בפלט ה-JSON של כל הוספה.

### 2. תזמון שיעור

```bash
tutordesk schedule --json '{"student_id":1,"tutor_id":1,"package_id":1,"subject":"מתמטיקה","starts_at":"2026-12-21T16:00:00Z","duration_minutes":60}'
```

- חפיפת זמן עם שיעור אחר של אותו מורה תידחה (קונפליקט). לעקיפה
  מכוונת: הוסיפו `--allow-conflict`.
- חבילה לא פעילה או פגת-תוקף תידחה גם היא.
- זמנים הם ISO-8601 ב-UTC (`Z` בסוף). שימו לב להפרש מול שעון ישראל
  כשאתם מזינים שעה.

### 3. אחרי השיעור

```bash
tutordesk complete 1 --topic "משוואות ריבועיות" --homework "תרגול 3–7"
tutordesk add progress_notes --json '{"student_id":1,"lesson_id":1,"skill":"אלגברה","score":80,"note":"דמו — התקדמות יפה"}'
tutordesk balance 1
```

השלמה חוזרת של אותו שיעור לא תוריד שיעור נוסף מהחבילה.
לביטול/אי-הגעה/דחייה:

```bash
tutordesk cancel 2 --status no_show
```

### 4. כסף

```bash
tutordesk overdue                 # תשלומים שעבר תאריך היעד שלהם
tutordesk pay 1 --method "העברה בנקאית"
tutordesk finance --out finance.md
```

רישום תשלום הוא תיעוד פנימי בלבד — לא חשבונית מס ולא סליקה.

### 5. תזכורות ודוחות

```bash
tutordesk upcoming --days 7
tutordesk reminders --days 2      # טיוטות בלבד; שום דבר לא נשלח
tutordesk dashboard --out dashboard.md
tutordesk parent-report 1 --out parent-report.md
```

בדקו כל טיוטה וכל דוח לפני שליחה ידנית, וודאו שהנמען נכון.

## צפייה ועריכה

```bash
tutordesk list students
tutordesk list lessons --filter status=scheduled
tutordesk get students 1
tutordesk update students 1 --json '{"level":"כיתה יא"}'
tutordesk delete students 1       # זהירות: מחיקה סופית מהמסד
```

עדכון חלקי משנה רק את השדות שנתתם. שדה לא מוכר או סטטוס לא חוקי
יידחו עם הודעת שגיאה וקוד יציאה 2.

## ייבוא, ייצוא וגיבוי

```bash
tutordesk export --out export.json
tutordesk import export.json --replace
tutordesk export-csv payments --out payments.csv
tutordesk import-csv students students.csv --dry-run   # קודם בודקים
tutordesk import-csv students students.csv
tutordesk backup backup-2026-12-19.db
```

בייבוא CSV, שורה שגויה מדווחת ולא עוצרת שורות תקינות. תמיד הריצו
`--dry-run` על קובץ חדש, וגבו לפני `--replace`.

## ממשק ווב

```bash
tutordesk serve                              # http://127.0.0.1:8000
export TUTORDESK_TOKEN="סוד-ארוך-ואקראי"
tutordesk serve --token-env TUTORDESK_TOKEN  # API דורש טוקן
```

הדשבורד בעברית (RTL) מציג מדדים ושיעורים קרובים. ה-API זמין תחת
`/api/kpis`, `/api/reminders`, `/api/<table>` ו-`/api/<table>/<id>`.
אל תחשפו את השרת לרשת בלי טוקן — וגם אז, רק לרשת שאתם סומכים עליה
(ראו [SECURITY.md](SECURITY.md)).

## שאלות נפוצות

**איפה הנתונים?** בקובץ `tutordesk.db` (או מה שנתתם ב-`--db`).
העתקת הקובץ = העתקת כל המערכת.

**שכחתי אם שיעור כבר נספר בחבילה.** `tutordesk balance <id>` מראה
סך/נוצל/נותר, והשלמה כפולה לא נספרת פעמיים.

**טעיתי בהזנה.** `update` לתיקון, שינוי סטטוס לביטול, `delete` רק
כשאתם בטוחים. גיבוי לפני שינויים גדולים.

**האם אפשר לשלוח תזכורת אוטומטית?** לא. בכוונה. טיוטה בלבד,
שליחה ידנית, עם שורת יציאה בכל טיוטה.

**האם המערכת יכולה לפתור לתלמיד שיעורי בית?** לא. היא מנהלת
הוראה וליווי; את העבודה עושה התלמיד.

</div>
