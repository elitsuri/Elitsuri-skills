# StockDesk Pro — Binding Specification (SPEC)

A TITAN product: inventory, supplier, and purchase-order management for a small/retail business. Hebrew RTL
interface, local only, Python 3.11+ stdlib only, SQLite. No external network, no sending of
messages, no personal details — demo data is marked only with the Hebrew prefix meaning "Demo —". Money is always
an integer in agorot (`*_agorot`), quantities are integers.

## Structure
```
src/stockdesk/{__init__,__main__,errors,domain,store,services,io_csv,reports,cli,web}.py
tests/test_*.py   docs/*.md   examples/demo-data.json
pyproject.toml  README.md  Makefile  Dockerfile  .gitignore  .github/workflows/ci.yml
```
Package `stockdesk`, CLI command: `stockdesk`, `python -m stockdesk`.

## errors.py
`StockDeskError(Exception)`, `ValidationError`, `NotFoundError`,
`ConflictError`, `InsufficientStockError` (all inherit from StockDeskError).

## domain.py (pure, no I/O)
- `PO_STATUSES = ("draft","sent","partially_received","received","cancelled")`
- `MOVEMENT_KINDS = ("purchase","sale","adjustment","return","damage","count")`
- `validate_sku(s)->str` (3–32 characters, A-Z0-9-_ , converted to uppercase, otherwise ValidationError)
- `require_text(value, field, max_len=200)->str` (strip, non-empty)
- `require_int(value, field, min_value=None, max_value=None)->int`
  (bool is rejected! numeric float/str are rejected unless actually an int)
- `validate_agorot(value, field="amount_agorot", allow_zero=True)->int`
- `format_ils(agorot:int)->str` e.g. `123456 -> "1,234.56 ₪"`, negative with a minus.
- `validate_date(s, field)->str` format YYYY-MM-DD, genuinely valid (datetime.date).
- `validate_email(s)->str` (empty allowed -> "", otherwise must contain @ and a dot after it, no spaces)
- `po_transition_allowed(old,new)->bool`:
  draft->sent/cancelled; sent->partially_received/received/cancelled;
  partially_received->received/cancelled; received/cancelled are terminal.
- `reorder_quantity(on_hand, reorder_point, reorder_qty)->int`
  (0 if on_hand>reorder_point, otherwise max(reorder_qty, reorder_point-on_hand+1))
- `margin_pct(cost_agorot, price_agorot)->float|None` (None if cost<=0)

## store.py (SQLite)
`class Store: def __init__(self, path="stockdesk.db")`, context manager,
`close()`, `init_schema()` idempotent, `conn` with row_factory=sqlite3.Row,
`PRAGMA foreign_keys=ON`.
Tables:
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
`created_at` = ISO UTC seconds, created in code.
Generic methods: `add_supplier(data:dict)->dict`, `add_product(data)->dict`
(validates via domain, ConflictError on UNIQUE), `get_supplier(id)`,
`get_product(id)`, `get_product_by_sku(sku)`, `list_suppliers()`,
`list_products(active_only=False)`, `update_product(id, data)->dict`
(allowed fields only), `deactivate_product(id)`, `on_hand(product_id)->int`
(SUM qty_delta, 0 if none), `list_movements(product_id=None, limit=100)`,
`add_movement(product_id, kind, qty_delta, unit_cost_agorot=0, ref='', note='')->dict`
(inside a transaction; if the result is negative -> InsufficientStockError and no write),
`create_po(supplier_id, items:list[dict], expected_date=None, note='')->dict`
(items: product_id, qty_ordered, unit_cost_agorot; at least one item; duplicate product rejected),
`get_po(id)->dict` (including `items` and `total_agorot`), `list_pos(status=None)`,
`set_po_status(id, status)` (enforces po_transition_allowed, ConflictError if forbidden).
Every returned dict is a plain Python dict. NotFoundError when there is no record.

## services.py (business logic over Store)
- `receive_po(store, po_id, receipts: dict[int,int]|None=None) -> dict`
  receipts: product_id->qty received now; None = the entire balance. Only a PO in
  sent/partially_received state. Does not receive more than the balance (ValidationError).
  Creates a purchase movement for each item, updates qty_received and status
  (received if everything, otherwise partially_received), received_at when closed.
  All in one transaction — a failure in the middle = full rollback.
- `record_sale(store, product_id, qty, ref='')->dict` (negative sale movement)
- `adjust_stock(store, product_id, new_on_hand, note='')->dict|None`
  (count movement for the difference; None if there is no difference)
- `low_stock(store)->list[dict]` active products with on_hand<=reorder_point,
  with on_hand and suggested_qty (reorder_quantity), sorted by severity (on_hand-reorder_point).
- `reorder_plan(store)->list[dict]` groups low_stock by supplier:
  {supplier_id, supplier_name, lead_time_days, items:[...], est_total_agorot}
  (a product with no supplier under supplier_id=None, with the Hebrew name meaning "No supplier").
- `valuation(store)->dict` {total_cost_agorot, total_retail_agorot,
  product_count, units, by_category:{cat:{units,cost_agorot,retail_agorot}}}
  only active products with on_hand>0.
- `dead_stock(store, days=90, today=None)->list[dict]` active products with
  stock>0 and no sale movement in the last `days` days (or ever), with last_sale_at.
- `po_totals(store)->dict` count and sum by status.
- `seed_demo(store)->dict` data marked only with the Hebrew prefix meaning "Demo —" (2 suppliers, 6 products, movements,
  one sent PO), idempotent: if products already exist it returns {"seeded": False,...}.

## io_csv.py
- `export_products_csv(store)->str`, `export_suppliers_csv(store)->str`,
  `export_movements_csv(store)->str`
- `import_products_csv(store, text)->dict` {created, updated, errors:[{row,error}]}
  upsert by sku; an erroneous row does not crash the whole import.
- `import_suppliers_csv(store, text)->dict` upsert by name.
- Formula-injection protection: a cell starting with =,+,-,@,tab,CR gets a `'` prefix.
  (Also on export, and on import legitimate values are not changed beyond that.)
- Fixed headers in English (sku,name,category,supplier_name,cost_agorot,
  price_agorot,reorder_point,reorder_qty,active,on_hand) — on_hand is export-only, ignored on import.

## reports.py
- `dashboard_md(store)->str` Hebrew RTL markdown: metrics, low stock,
  reorder plan, inventory valuation, open POs. No raw HTML from user data (escaping of | and < >).
- `low_stock_md(store)->str`, `valuation_md(store)->str`,
  `purchase_order_md(store, po_id)->str` (order document ready for printing/manual sending).

## cli.py
`main(argv=None)->int`. Global `--db PATH` flag before the command.
Commands: `init`, `seed-demo`, `add-supplier --json`, `add-product --json`,
`list suppliers|products|pos|movements [--json]`, `show product|po ID`,
`move --product ID --kind K --qty N [--note]`, `sale --product ID --qty N`,
`adjust --product ID --to N`, `create-po --json`, `send-po ID`,
`receive-po ID [--json '{"<product_id>":qty}']`, `cancel-po ID`,
`low-stock`, `reorder-plan`, `valuation`, `dead-stock [--days N]`,
`dashboard [--out FILE]`, `po-doc ID [--out FILE]`,
`export products|suppliers|movements [--out FILE]`,
`import products|suppliers FILE`, `serve [--host 127.0.0.1] [--port 8000]`.
JSON output (ensure_ascii=False) for data commands; StockDeskError errors ->
a message to stderr and exit code 1; invalid JSON -> code 2. No traceback for the user.

## web.py
`make_server(store_path, host="127.0.0.1", port=8000, token=None)` +
`serve(...)`. stdlib http.server. Hebrew RTL, escaping for all user data.
- Default bind to 127.0.0.1 only. If host is not loopback and there is no token ->
  ValueError (do not expose a dashboard to a network without a token).
- If a token is set: every request must carry a matching `?token=` or `X-StockDesk-Token`
  header (hmac.compare_digest), otherwise 401.
- Host header check against the allowed host:port (against DNS rebinding) -> 403.
- POST only with a session CSRF token (created on the server, embedded in forms, compare_digest).
- GET / dashboard, GET /products, GET /low-stock, GET /pos,
  POST /sale (product_id, qty), POST /adjust (product_id, to).
  Responses with CSP `default-src 'none'; style-src 'unsafe-inline'`,
  X-Content-Type-Options: nosniff. No external JS, no inline script.
- A validation error on POST -> 400 with a message in Hebrew, not 500.

## Quality
- Every module with a docstring, reasonable type hints, no external dependencies.
- unittest tests (not pytest as a dependency): `PYTHONPATH=src python3 -m unittest discover -s tests -v`
- README in Hebrew RTL with examples that actually work, docs: PRD, ARCHITECTURE,
  SECURITY, USER_GUIDE, MEETING (a real transcript of the team's decisions), REPORT.
- Dockerfile: python:3.12-slim, non-root user, CMD serve with token from the env
  (if STOCKDESK_TOKEN is not set in Docker — the server refuses to start on 0.0.0.0).
