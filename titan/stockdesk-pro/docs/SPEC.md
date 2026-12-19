# StockDesk Pro — מפרט מחייב (SPEC)

מוצר TITAN: ניהול מלאי, ספקים והזמנות רכש לעסק קטן/קמעונאי. עברית RTL,
מקומי בלבד, Python 3.11+ stdlib בלבד, SQLite. אין רשת חיצונית, אין שליחת
הודעות, אין פרטים אישיים — נתוני דמו מסומנים "דמו —" בלבד. כסף תמיד
מספר שלם באגורות (`*_agorot`), כמויות מספרים שלמים.

## מבנה
```
src/stockdesk/{__init__,__main__,errors,domain,store,services,io_csv,reports,cli,web}.py
tests/test_*.py   docs/*.md   examples/demo-data.json
pyproject.toml  README.md  Makefile  Dockerfile  .gitignore  .github/workflows/ci.yml
```
חבילה `stockdesk`, פקודת CLI: `stockdesk`, `python -m stockdesk`.

## errors.py
`StockDeskError(Exception)`, `ValidationError`, `NotFoundError`,
`ConflictError`, `InsufficientStockError` (כולן יורשות מ-StockDeskError).

## domain.py (טהור, בלי I/O)
- `PO_STATUSES = ("draft","sent","partially_received","received","cancelled")`
- `MOVEMENT_KINDS = ("purchase","sale","adjustment","return","damage","count")`
- `validate_sku(s)->str` (3–32 תווים, A-Z0-9-_ , הופך ל-uppercase, אחרת ValidationError)
- `require_text(value, field, max_len=200)->str` (strip, לא ריק)
- `require_int(value, field, min_value=None, max_value=None)->int`
  (bool נדחה! float/str מספרי נדחים אלא אם int ממש)
- `validate_agorot(value, field="amount_agorot", allow_zero=True)->int`
- `format_ils(agorot:int)->str` למשל `123456 -> "1,234.56 ₪"`, שלילי עם מינוס.
- `validate_date(s, field)->str` פורמט YYYY-MM-DD תקף באמת (datetime.date).
- `validate_email(s)->str` (ריק מותר -> "", אחרת חייב @ ונקודה אחריו, בלי רווחים)
- `po_transition_allowed(old,new)->bool`:
  draft->sent/cancelled; sent->partially_received/received/cancelled;
  partially_received->received/cancelled; received/cancelled סופיים.
- `reorder_quantity(on_hand, reorder_point, reorder_qty)->int`
  (0 אם on_hand>reorder_point, אחרת max(reorder_qty, reorder_point-on_hand+1))
- `margin_pct(cost_agorot, price_agorot)->float|None` (None אם cost<=0)

## store.py (SQLite)
`class Store: def __init__(self, path="stockdesk.db")`, context manager,
`close()`, `init_schema()` אידמפוטנטי, `conn` עם row_factory=sqlite3.Row,
`PRAGMA foreign_keys=ON`.
טבלאות:
- suppliers(id, name UNIQUE NOT NULL, contact_name='', email='', phone='',
  lead_time_days INT DEFAULT 7 CHECK>=0, notes='', created_at)
- products(id, sku UNIQUE NOT NULL, name NOT NULL, category='',
  supplier_id FK NULL, cost_agorot INT>=0 DEFAULT 0, price_agorot INT>=0 DEFAULT 0,
  reorder_point INT>=0 DEFAULT 0, reorder_qty INT>=0 DEFAULT 0,
  active INT 0/1 DEFAULT 1, created_at)
- stock_movements(id, product_id FK, kind, qty_delta INT !=0,
  unit_cost_agorot INT>=0 DEFAULT 0, ref='', note='', created_at)
- purchase_orders(id, supplier_id FK NOT NULL, status DEFAULT 'draft',
  expected_date NULL, note='', created_at, received_at NULL)
- purchase_order_items(id, po_id FK, product_id FK, qty_ordered INT>0,
  qty_received INT>=0 DEFAULT 0, unit_cost_agorot INT>=0,
  UNIQUE(po_id,product_id))
`created_at` = ISO UTC שניות, נוצר בקוד.
מתודות גנריות: `add_supplier(data:dict)->dict`, `add_product(data)->dict`
(מאמת דרך domain, ConflictError על UNIQUE), `get_supplier(id)`,
`get_product(id)`, `get_product_by_sku(sku)`, `list_suppliers()`,
`list_products(active_only=False)`, `update_product(id, data)->dict`
(רק שדות מותרים), `deactivate_product(id)`, `on_hand(product_id)->int`
(SUM qty_delta, 0 אם אין), `list_movements(product_id=None, limit=100)`,
`add_movement(product_id, kind, qty_delta, unit_cost_agorot=0, ref='', note='')->dict`
(בתוך transaction; אם התוצאה שלילית -> InsufficientStockError ואין כתיבה),
`create_po(supplier_id, items:list[dict], expected_date=None, note='')->dict`
(items: product_id, qty_ordered, unit_cost_agorot; לפחות פריט אחד; כפילות מוצר נדחית),
`get_po(id)->dict` (כולל `items` ו-`total_agorot`), `list_pos(status=None)`,
`set_po_status(id, status)` (אוכף po_transition_allowed, ConflictError אם אסור).
כל dict מוחזר הוא dict רגיל של Python. NotFoundError כשאין רשומה.

## services.py (לוגיקה עסקית מעל Store)
- `receive_po(store, po_id, receipts: dict[int,int]|None=None) -> dict`
  receipts: product_id->qty שהתקבל כעת; None = כל היתרה. רק PO במצב
  sent/partially_received. לא מקבל יותר מהיתרה (ValidationError).
  יוצר תנועת purchase לכל פריט, מעדכן qty_received וסטטוס
  (received אם הכל, אחרת partially_received), received_at כשנסגר.
  הכל transaction אחד — כשל באמצע = rollback מלא.
- `record_sale(store, product_id, qty, ref='')->dict` (תנועת sale שלילית)
- `adjust_stock(store, product_id, new_on_hand, note='')->dict|None`
  (תנועת count על ההפרש; None אם אין הפרש)
- `low_stock(store)->list[dict]` מוצרים פעילים on_hand<=reorder_point,
  עם on_hand ו-suggested_qty (reorder_quantity), ממוין לפי חומרה (on_hand-reorder_point).
- `reorder_plan(store)->list[dict]` מקבץ low_stock לפי ספק:
  {supplier_id, supplier_name, lead_time_days, items:[...], est_total_agorot}
  (מוצר בלי ספק תחת supplier_id=None, שם "ללא ספק").
- `valuation(store)->dict` {total_cost_agorot, total_retail_agorot,
  product_count, units, by_category:{cat:{units,cost_agorot,retail_agorot}}}
  רק מוצרים פעילים עם on_hand>0.
- `dead_stock(store, days=90, today=None)->list[dict]` מוצרים פעילים עם
  מלאי>0 בלי תנועת sale ב-`days` הימים האחרונים (או מעולם), עם last_sale_at.
- `po_totals(store)->dict` ספירה וסכום לפי סטטוס.
- `seed_demo(store)->dict` נתוני "דמו —" בלבד (2 ספקים, 6 מוצרים, תנועות,
  PO אחד sent), אידמפוטנטי: אם כבר יש מוצרים מחזיר {"seeded": False,...}.

## io_csv.py
- `export_products_csv(store)->str`, `export_suppliers_csv(store)->str`,
  `export_movements_csv(store)->str`
- `import_products_csv(store, text)->dict` {created, updated, errors:[{row,error}]}
  upsert לפי sku; שורה שגויה לא מפילה את כל הייבוא.
- `import_suppliers_csv(store, text)->dict` upsert לפי name.
- הגנת formula injection: תא שמתחיל ב-=,+,-,@,tab,CR מקבל קידומת `'`.
  (גם בייצוא וגם לא לשנות בייבוא ערכים לגיטימיים מעבר לכך.)
- כותרות קבועות באנגלית (sku,name,category,supplier_name,cost_agorot,
  price_agorot,reorder_point,reorder_qty,active,on_hand) — on_hand לייצוא בלבד, מתעלמים בייבוא.

## reports.py
- `dashboard_md(store)->str` עברית RTL markdown: מדדים, מלאי נמוך,
  תוכנית הזמנה, שווי מלאי, PO פתוחות. בלי HTML גולמי מנתוני משתמש (escape של | ו-< >).
- `low_stock_md(store)->str`, `valuation_md(store)->str`,
  `purchase_order_md(store, po_id)->str` (מסמך הזמנה מוכן להדפסה/שליחה ידנית).

## cli.py
`main(argv=None)->int`. דגל גלובלי `--db PATH` לפני הפקודה.
פקודות: `init`, `seed-demo`, `add-supplier --json`, `add-product --json`,
`list suppliers|products|pos|movements [--json]`, `show product|po ID`,
`move --product ID --kind K --qty N [--note]`, `sale --product ID --qty N`,
`adjust --product ID --to N`, `create-po --json`, `send-po ID`,
`receive-po ID [--json '{"<product_id>":qty}']`, `cancel-po ID`,
`low-stock`, `reorder-plan`, `valuation`, `dead-stock [--days N]`,
`dashboard [--out FILE]`, `po-doc ID [--out FILE]`,
`export products|suppliers|movements [--out FILE]`,
`import products|suppliers FILE`, `serve [--host 127.0.0.1] [--port 8000]`.
פלט JSON (ensure_ascii=False) לפקודות נתונים; שגיאות StockDeskError ->
הודעה ל-stderr וקוד יציאה 1; JSON לא תקף -> קוד 2. בלי traceback למשתמש.

## web.py
`make_server(store_path, host="127.0.0.1", port=8000, token=None)` +
`serve(...)`. stdlib http.server. עברית RTL, escape לכל נתון משתמש.
- ברירת מחדל bind ל-127.0.0.1 בלבד. אם host אינו loopback ו-אין token ->
  ValueError (לא חושפים דשבורד לרשת בלי טוקן).
- אם token הוגדר: כל בקשה חייבת `?token=` או כותרת `X-StockDesk-Token`
  תואמת (hmac.compare_digest), אחרת 401.
- בדיקת Host header מול host:port המותרים (נגד DNS rebinding) -> 403.
- POST רק עם CSRF token של session (נוצר בשרת, מוטמע בטפסים, compare_digest).
- GET / דשבורד, GET /products, GET /low-stock, GET /pos,
  POST /sale (product_id, qty), POST /adjust (product_id, to).
  תשובות עם CSP `default-src 'none'; style-src 'unsafe-inline'`,
  X-Content-Type-Options: nosniff. בלי JS חיצוני, בלי inline script.
- שגיאת ולידציה ב-POST -> 400 עם הודעה בעברית, לא 500.

## איכות
- כל מודול עם docstring, type hints סבירים, בלי תלויות חיצוניות.
- בדיקות unittest (לא pytest כתלות): `PYTHONPATH=src python3 -m unittest discover -s tests -v`
- README בעברית RTL עם דוגמאות שעובדות באמת, docs: PRD, ARCHITECTURE,
  SECURITY, USER_GUIDE, MEETING (תמלול אמיתי של החלטות הצוות), REPORT.
- Dockerfile: python:3.12-slim, משתמש לא-root, CMD serve עם token מה-env
  (אם STOCKDESK_TOKEN לא הוגדר ב-Docker — השרת מסרב לעלות על 0.0.0.0).
