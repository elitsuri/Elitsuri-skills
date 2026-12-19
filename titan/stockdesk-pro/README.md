<div dir="rtl">

# StockDesk Pro — ניהול מלאי, ספקים והזמנות רכש

מוצר TITAN לעסק קטן/קמעונאי: ניהול מוצרים וספקים, תנועות מלאי, הזמנות רכש
וקבלת סחורה, התראות מלאי נמוך ותוכנית הזמנה, שווי מלאי, מלאי מת, ייבוא/ייצוא
CSV, דשבורד Markdown ושרת אינטרנט מקומי — הכול בעברית RTL.

- **מקומי בלבד:** Python 3.11+ בספריית stdlib בלבד, SQLite. אין רשת חיצונית,
  אין שליחת הודעות, אין תלויות להתקין.
- **כסף תמיד באגורות** כמספר שלם (`cost_agorot`, `price_agorot`): למשל
  `500` = ‏5.00 ₪. כמויות הן מספרים שלמים.
- **נתוני דמו מסומנים "דמו —"** ואינם נתונים אמיתיים.

## התקנה והרצה מהירה

```bash
cd stockdesk-pro
export PYTHONPATH=src

python3 -m stockdesk --db stockdesk.db init
python3 -m stockdesk --db stockdesk.db seed-demo
python3 -m stockdesk --db stockdesk.db list products --json
python3 -m stockdesk --db stockdesk.db low-stock
python3 -m stockdesk --db stockdesk.db valuation
python3 -m stockdesk --db stockdesk.db dashboard
```

אפשר גם להתקין כפקודה (`pip install .`) ואז להשתמש ב־`stockdesk` במקום
`python3 -m stockdesk`. הדגל הגלובלי `--db PATH` בא לפני הפקודה; בלי `--db`
נוצר `stockdesk.db` בתיקייה הנוכחית (או לפי משתנה הסביבה `STOCKDESK_DB`).

## דוגמה מלאה שעובדת (מסד חדש)

```bash
export PYTHONPATH=src
DB="python3 -m stockdesk --db shop.db"

$DB init
$DB add-supplier --json '{"name":"ספק לדוגמה","lead_time_days":3}'
$DB add-product --json '{"sku":"PEN-01","name":"עט כחול","category":"כלי כתיבה","supplier_id":1,"cost_agorot":120,"price_agorot":290,"reorder_point":50,"reorder_qty":200}'

# מלאי פתיחה, מכירה והתאמת ספירה
$DB move --product 1 --kind purchase --qty 120 --unit-cost-agorot 120
$DB sale --product 1 --qty 5
$DB adjust --product 1 --to 110 --note "ספירת מדף"
$DB show product 1

# הזמנת רכש: יצירה -> שליחה -> קבלה חלקית -> קבלה מלאה
$DB create-po --json '{"supplier_id":1,"items":[{"product_id":1,"qty_ordered":200,"unit_cost_agorot":120}],"expected_date":"2026-12-31"}'
$DB send-po 1
$DB receive-po 1 --json '{"1": 80}'
$DB receive-po 1
$DB show po 1
$DB po-doc 1 --out po-1.md

# דוחות
$DB low-stock
$DB reorder-plan
$DB valuation
$DB dead-stock --days 90
$DB dashboard --out dashboard.md
```

## ייבוא וייצוא CSV

```bash
$DB export products --out products.csv
$DB export suppliers --out suppliers.csv
$DB export movements --out movements.csv
$DB import suppliers suppliers.csv
$DB import products products.csv
```

הייבוא הוא upsert (מוצרים לפי `sku`, ספקים לפי `name`); שורה שגויה מדווחת
ב־`errors` ולא מפילה את שאר הייבוא. כותרות הקבצים באנגלית, למשל:
`sku,name,category,supplier_name,cost_agorot,price_agorot,reorder_point,reorder_qty,active,on_hand`
(העמודה `on_hand` לייצוא בלבד ומתעלמים ממנה בייבוא).

## שרת אינטרנט מקומי

```bash
$DB serve --host 127.0.0.1 --port 8000
# פתחו בדפדפן: http://127.0.0.1:8000
```

ברירת המחדל היא האזנה ל־`127.0.0.1` בלבד. חשיפה לרשת (`--host 0.0.0.0`)
מחייבת טוקן, אחרת השרת מסרב לעלות:

```bash
STOCKDESK_TOKEN='טוקן-חזק-משלכם' STOCKDESK_ALLOWED_HOSTS='<כתובת-או-שם-המחשב>' \
  $DB serve --host 0.0.0.0 --port 8000
# כניסה ראשונה: http://<כתובת>:8000/?token=<הטוקן>
```

אחרי הכניסה הראשונה הדפדפן מקבל cookie (`HttpOnly; SameSite=Strict`)
וממשיך איתו — הטוקן לא מופיע בקישורים ובטפסים. הטוקן נקרא ממשתנה
הסביבה `STOCKDESK_TOKEN` (לא מועבר ב־argv). ב־bind לרשת מומלץ להגדיר
גם `STOCKDESK_ALLOWED_HOSTS` (או `--allowed-hosts`) להגנת DNS
rebinding; בלעדיו, ב־`0.0.0.0` אין בדיקת Host ורק הטוקן וה־CSRF
מגנים (פירוט ב־`docs/SECURITY.md`).

## Docker

```bash
docker build -t stockdesk-pro .
docker run --rm -p 8000:8000 \
  -e STOCKDESK_TOKEN='טוקן-חזק-משלכם' \
  -v stockdesk-data:/data \
  stockdesk-pro
```

הקונטיינר רץ כמשתמש לא־root, הנתונים נשמרים ב־`/data`, והטוקן מגיע ממשתנה
סביבה בלבד — בלי `STOCKDESK_TOKEN` השרת לא עולה על `0.0.0.0`.

## פקודות CLI

| פקודה | תיאור |
|---|---|
| `init` | יצירת מסד וסכמה (אידמפוטנטי) |
| `seed-demo` | נתוני "דמו —" (אידמפוטנטי) |
| `add-supplier --json '{...}'` | הוספת ספק |
| `add-product --json '{...}'` | הוספת מוצר (מחירים באגורות) |
| `list suppliers\|products\|pos\|movements [--json]` | רשימות |
| `show product\|po ID` | הצגת רשומה (כולל `on_hand` / פריטי הזמנה וסך) |
| `move --product ID --kind K --qty N` | תנועת מלאי (סימן לפי סוג: purchase/return חיובי, sale/damage שלילי) |
| `sale --product ID --qty N` | רישום מכירה |
| `adjust --product ID --to N` | התאמה לכמות בספירה |
| `create-po --json '{...}'` | הזמנת רכש בטיוטה |
| `send-po ID` / `cancel-po ID` | שליחה / ביטול הזמנה |
| `receive-po ID [--json '{"<product_id>":qty}']` | קבלת סחורה (בלי JSON = כל היתרה) |
| `low-stock` / `reorder-plan` / `valuation` / `dead-stock [--days N]` | דוחות JSON |
| `dashboard [--out FILE]` / `po-doc ID [--out FILE]` | מסמכי Markdown בעברית |
| `export products\|suppliers\|movements [--out FILE]` | ייצוא CSV |
| `import products\|suppliers FILE` | ייבוא CSV (upsert) |
| `serve [--host 127.0.0.1] [--port 8000] [--allowed-hosts a,b]` | שרת מקומי (טוקן מ־`STOCKDESK_TOKEN`) |

פקודות נתונים מדפיסות JSON. שגיאת תחום (למשל מלאי לא מספיק) מודפסת בעברית
ל־stderr עם קוד יציאה `1`; JSON לא תקף — קוד יציאה `2`. בלי traceback.

## בדיקות ומבנה

```bash
PYTHONPATH=src python3 -m unittest discover -s tests -v
# או: make test
```

```
src/stockdesk/   errors · domain · store (SQLite) · services · io_csv · reports · cli · web
tests/           בדיקות unittest
docs/            PRD · ARCHITECTURE · SECURITY · USER_GUIDE · MEETING · REPORT · SPEC
examples/        demo-data.json (דמו —)
```

דוגמת נתונים: [`examples/demo-data.json`](examples/demo-data.json).

</div>
