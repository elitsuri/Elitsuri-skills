# StockDesk Pro — ארכיטקטורה

<div dir="rtl">

## עקרונות
- **מקומי תחילה:** קובץ SQLite אחד, בלי שרת חיצוני, בלי תלויות (stdlib בלבד).
- **מלאי = סכום תנועות:** אין שדה `on_hand` שניתן לדרוס; כל שינוי הוא
  תנועה עם סוג, כמות, עלות יחידה, אסמכתא והערה. ביקורת מלאה בחינם.
- **כסף באגורות (int):** אין float בכסף, אין שגיאות עיגול.
- **טרנזקציות:** קליטת הזמנת רכש (תנועות + עדכון פריטים + סטטוס) היא
  יחידה אחת — כשל באמצע מחזיר הכול אחורה.

## שכבות
| מודול | תפקיד |
|---|---|
| `errors` | חריגות תחום: Validation / NotFound / Conflict / InsufficientStock |
| `domain` | ולידציה טהורה, מעברי סטטוס PO, חישובי הזמנה מחדש ומרווח |
| `store` | SQLite: סכמה, CRUD, תנועות עם אכיפת מלאי לא-שלילי |
| `services` | לוגיקה עסקית: קליטת PO, מכירה, ספירה, מלאי נמוך, תוכנית הזמנה, שווי, מלאי מת, דמו |
| `io_csv` | ייבוא/ייצוא CSV עם הגנת formula injection |
| `reports` | דוחות Markdown בעברית (עם escape מנתוני משתמש) |
| `cli` | ממשק שורת פקודה, פלט JSON, קודי יציאה ברורים |
| `web` | ממשק ווב מקומי RTL (http.server), CSRF + token + Host check |

## מודל נתונים
`suppliers` ← `products` (supplier_id אופציונלי) ← `stock_movements`;
`purchase_orders` (supplier_id) ← `purchase_order_items` (product_id,
qty_ordered, qty_received, unit_cost_agorot). מפתחות זרים מופעלים
(`PRAGMA foreign_keys=ON`), UNIQUE על `products.sku` ו-`suppliers.name`.

## זרימות מרכזיות
1. **הזמנה:** `create-po` (draft) → `send-po` → `receive-po` (חלקי/מלא)
   → תנועות purchase + סטטוס מתעדכן אוטומטית.
2. **מכירה:** `sale` → תנועת sale שלילית; אם אין מספיק מלאי — נדחה בלי כתיבה.
3. **ספירת מלאי:** `adjust --to N` → תנועת count על ההפרש בלבד.
4. **תכנון:** `low-stock` / `reorder-plan` מקבץ לפי ספק עם אומדן עלות.

## החלטות
- בלי ORM ובלי framework: פחות משטח תקיפה, התקנה = Python בלבד.
- הווב הוא שכבת תצוגה דקה מעל אותם services כמו ה-CLI — אין לוגיקה כפולה.
- סטטוסי PO סופיים (received/cancelled) לא נפתחים מחדש; תיקון = PO חדשה.

</div>
