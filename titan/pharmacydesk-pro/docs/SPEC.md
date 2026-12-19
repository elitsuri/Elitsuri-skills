# PharmacyDesk Pro — Interface Specification (build contract)

Local-first management for independent pharmacies. Python 3.11+ standard
library only. SQLite storage. Money is integer cents everywhere; no floats
for money. Dates are ISO `YYYY-MM-DD`. All documentation and code comments
in English only. Fictional demo data only; no personal details. This is an
operations tool, not medical advice and not a substitute for regulated
pharmacy systems where the law requires them.

Package: `src/pharmacydesk/` modules `errors`, `domain`, `store`,
`services`, `reports`, `io_csv`, `cli`, `web`, `__init__`, `__main__`.
Console script `pharmacydesk`. Env: `PHARMACYDESK_DB`, `PHARMACYDESK_TOKEN`.
Default web port 8771.

## errors.py
`PharmacyDeskError(Exception)` base; `ValidationError`, `NotFoundError`,
`ConflictError` subclasses.

## domain.py (pure, no DB)
Constants: `MAX_CENTS=10**12`, `MIN_YEAR=2000`, `MAX_YEAR=2100`,
`BATCH_STATUSES=("active","quarantined","recalled")`,
`PRESCRIPTION_STATUSES=("active","partially_dispensed","dispensed","expired","cancelled")`,
`SALE_STATUSES=("completed","voided")`,
`PO_STATUSES=("draft","ordered","partially_received","received","cancelled")`,
`PAYMENT_METHODS=("cash","card","transfer","insurance","other")`,
`MOVEMENT_TYPES=("receive","sale","dispense","adjustment","return","recall","quarantine","count")`,
`RECALL_STATUSES=("open","closed")`, `COUNT_STATUSES=("draft","completed")`,
`CATEGORIES=("otc","prescription","controlled","vitamin","personal_care","device","other")`.

Functions (raise ValidationError):
- `parse_money_to_cents(value, *, allow_negative=False) -> int` string only,
  max 2 decimals, reject bool/float/separators/exponent, cap MAX_CENTS.
- `format_cents(cents) -> str` int only (not bool).
- `validate_date(value, field="date") -> str` strict ISO real date, year range.
- `validate_text(value, field, *, required=True, max_len=200) -> str` stripped,
  reject control chars.
- `validate_email(value) -> str` empty allowed else simple shape.
- `validate_int(value, field, *, minimum, maximum) -> int` int or digit
  string (optional leading `-` only if minimum<0), reject bool/float.
- `validate_bool(value, field) -> int` accepts bool, 0/1, "0"/"1"/"true"/"false"/"yes"/"no".
- `validate_choice(value, choices, field) -> str`.
- `percent_of_cents(cents, bp) -> int` basis points, round half up, cents>=0, 0<=bp<=10000.
- `days_between(a,b) -> int` signed b-a.
- `add_days(date, days) -> str`.
- `expiry_state(expiry_date, on_date, warn_days=90) -> str` one of
  "expired" (expiry < on), "expiring" (on <= expiry <= on+warn), "ok".
  A batch expiring ON on_date is still sellable that day.
- `today_iso() -> str`.

## store.py
`Store(path)`: sqlite3 `isolation_level=None`, Row factory,
`check_same_thread=False`, re-entrant `lock`, `transaction()` context
manager (BEGIN IMMEDIATE outermost, savepoints nested, rollback on
exception), `close()`, context-manager protocol, `one/all/execute` helpers.
Foreign keys ON, WAL for file DBs. `SCHEMA_VERSION=2` (additive
migration adds `refill_cycle`/`rx_cycle` to older databases). Tables (id INTEGER
PK AUTOINCREMENT, created_at TEXT default datetime('now') unless noted):
- `settings(key TEXT PK, value TEXT NOT NULL)` seeded:
  pharmacy_name='My Pharmacy', currency='USD', tax_bp='0', expiry_warn_days='90'.
- `suppliers(id,name,email,phone,lead_days INT>=0 DEFAULT 3,notes,active INT 0/1 DEFAULT 1,created_at)`
- `products(id,sku TEXT UNIQUE COLLATE NOCASE,name,category DEFAULT 'otc',
  manufacturer,unit DEFAULT 'unit',price_cents INT>=0,cost_cents INT>=0 DEFAULT 0,
  taxable INT 0/1 DEFAULT 1,requires_prescription INT 0/1 DEFAULT 0,
  controlled INT 0/1 DEFAULT 0,reorder_point INT>=0 DEFAULT 0,active INT 0/1 DEFAULT 1,notes,created_at,
  CHECK controlled=0 OR requires_prescription=1,
  CHECK category<>'controlled' OR (controlled=1 AND requires_prescription=1),
  CHECK category<>'prescription' OR requires_prescription=1)`
- `batches(id,product_id FK,supplier_id FK NULL,lot,expiry_date,received_date,
  quantity_received INT>0,quantity_on_hand INT>=0,cost_cents INT>=0 DEFAULT 0,
  status DEFAULT 'active',created_at, UNIQUE(product_id,lot,expiry_date))`
- `customers(id,full_name,email,phone,date_of_birth DEFAULT '',allergies,notes,created_at)`
- `prescriptions(id,customer_id FK,prescriber,issued_date,valid_until,
  status DEFAULT 'active',notes,created_at, CHECK valid_until>=issued_date)`
- `prescription_items(id,prescription_id FK,product_id FK,
  quantity_prescribed INT>0,quantity_dispensed INT>=0 DEFAULT 0,
  dosage_instructions,refills_allowed INT>=0 DEFAULT 0,refills_used INT>=0 DEFAULT 0,
  refill_cycle INT>=0 DEFAULT 0,created_at, UNIQUE(prescription_id,product_id))`
- `sales(id,customer_id FK NULL,prescription_id FK NULL,sale_date,
  status DEFAULT 'completed',subtotal_cents INT>=0,tax_cents INT>=0,total_cents INT>=0,notes,created_at)`
- `sale_items(id,sale_id FK,product_id FK,batch_id FK,quantity INT>0,
  unit_price_cents INT>=0,line_total_cents INT>=0,rx_cycle INT NULL,created_at)`
- `payments(id,sale_id FK,amount_cents INT>0,method,paid_date,reference,
  voided INT 0/1 DEFAULT 0,created_at)`
- `purchase_orders(id,supplier_id FK,order_date,expected_date DEFAULT '',
  status DEFAULT 'draft',total_cents INT>=0 DEFAULT 0,notes,created_at)`
- `po_items(id,po_id FK,product_id FK,quantity_ordered INT>0,
  quantity_received INT>=0 DEFAULT 0,unit_cost_cents INT>=0,created_at,
  UNIQUE(po_id,product_id))`
- `stock_movements(id,product_id FK,batch_id FK NULL,movement_type,
  quantity_delta INT,reason,ref_type DEFAULT '',ref_id INT NULL,movement_date,created_at)`
- `recalls(id,batch_id FK,reason,announced_date,status DEFAULT 'open',
  affected_quantity INT>=0 DEFAULT 0,closed_date DEFAULT '',created_at)`
- `stock_counts(id,count_date,status DEFAULT 'draft',notes,created_at)`
- `count_items(id,count_id FK,batch_id FK,expected_quantity INT>=0,
  counted_quantity INT>=0,variance INT,created_at,UNIQUE(count_id,batch_id))`
Indexes on FKs, batches(product_id,expiry_date,status), sales(sale_date,status),
prescriptions(customer_id,status), movements(product_id,movement_date).

## services.py
`PharmacyService(store)`; every mutating method in `store.transaction()`;
returns plain dicts. Money inputs are decimal strings; quantities ints.
- Settings: `get_settings()->dict` (tax_bp/expiry_warn_days as ints),
  `update_settings(pharmacy_name=None,currency=None,tax_bp=None,expiry_warn_days=None)`
  (currency 3 uppercase letters; tax_bp 0..10000; warn 0..3650).
- Suppliers: `add_supplier(name,email="",phone="",lead_days=3,notes="")`,
  `list_suppliers(active_only=False)`, `get_supplier(id)`,
  `set_supplier_active(id,active)`.
- Products: `add_product(sku,name,price,category="otc",manufacturer="",unit="unit",
  cost="0",taxable=True,requires_prescription=False,controlled=False,
  reorder_point=0,notes="")` — category derives flags: controlled category
  implies controlled+requires_prescription, prescription category implies
  requires_prescription, controlled flag implies requires_prescription;
  duplicate SKU (case-insensitive) -> ConflictError.
  `list_products(search=None,category=None,active_only=False)`,
  `get_product(id)`, `get_product_by_sku(sku)`,
  `update_product_price(id,price)`, `set_product_active(id,active)`,
  `stock_on_hand(product_id, on_date=None) -> int` sellable only: active
  batches, expiry >= on_date and received_date <= on_date (default today).
- Batches: `receive_batch(product_id,lot,expiry_date,quantity,supplier_id=None,
  cost=None,received_date=None)` — expiry must be >= received_date; same
  product+lot+expiry merges (quantity_received/on_hand increase) unless the
  batch is quarantined/recalled or in a draft count (ConflictError); writes
  movement 'receive'. `list_batches(product_id=None,status=None)`,
  `get_batch(id)`, `quarantine_batch(id,reason="")` (active->quarantined,
  movement delta 0 type quarantine), `release_batch(id)` (quarantined->active).
- Customers: `add_customer(full_name,email="",phone="",date_of_birth="",
  allergies="",notes="")` (DOB if given valid and not future),
  `list_customers(search=None)`, `get_customer(id)`.
- Prescriptions: `create_prescription(customer_id,prescriber,issued_date,
  valid_until,items,notes="")` items = list of dicts {product_id,quantity,
  dosage_instructions="",refills_allowed=0}; at least one item; no duplicate
  product. `get_prescription(id)` includes `items` list.
  `list_prescriptions(customer_id=None,status=None)`.
  `cancel_prescription(id)` only active/partially_dispensed with nothing
  dispensed in current cycle? Rule: only if total dispensed==0 else Conflict.
  `expire_prescriptions(on_date=None) -> int` active/partially with
  valid_until < on_date -> expired; returns count.
- FEFO allocation helper (internal): sellable batches ordered expiry ASC,
  id ASC; expired/quarantined/recalled/not-yet-received never allocated.
  Sale/refill/payment dates are bounded: at most 1 day future, 366 days past.
- Sales: `create_sale(items, customer_id=None, prescription_id=None,
  sale_date=None, payment=None, notes="")` items list of {product_id,quantity}
  (duplicates merged). Rules: product active; if any item
  requires_prescription or controlled, prescription_id required, prescription
  must belong to customer (customer required), be active/partially_dispensed,
  valid on sale_date, contain the product, and quantity <= remaining
  (prescribed - dispensed) for that item; controlled also requires customer.
  Every product named on the prescription (including non-Rx items) is
  limited by remaining quantity. Batches in a draft count cannot be sold.
  Line/subtotal/tax/total cents are capped at MAX_CENTS (ValidationError).
  Allergy guard: whole-word match ignoring case, diacritics (NFKD), and
  zero-width characters -> ConflictError naming product.
  FEFO deduct batches, sale_items per batch, movements type 'sale' (or
  'dispense' when prescription_id), prescription item dispensed += qty,
  prescription status recomputed (all full -> dispensed; any >0 -> partially).
  Tax = percent_of_cents(taxable_subtotal, tax_bp); total=subtotal+tax.
  `payment` optional dict {amount,method="cash",reference=""} amount<=total,
  creates payment dated sale_date. Insufficient sellable stock -> ConflictError,
  whole sale rolls back. Returns sale dict with `items`.
  `get_sale(id)` with items+payments, `list_sales(status=None,from_date=None,to_date=None)`,
  `add_payment(sale_id,amount,method="cash",paid_date=None,reference="")`
  (completed sales only; sum of non-voided + amount <= total),
  `void_payment(id)`, `sale_balance_cents(sale_id) -> int` (voided sale -> 0? NO:
  balance = total - nonvoided payments; for voided sale return
  -(nonvoided payments) i.e. refund owed; document it),
  `void_sale(id, reason="", return_to_stock=True)` completed->voided; restores
  batch quantities only if batch still active and not expired on void date
  (today), else quantity is written off (movement adjustment with reason);
  prescription dispensed decremented (floor 0) only for items dispensed in
  the current refill_cycle (sale_items.rx_cycle snapshot; legacy NULL = 0),
  status recomputed unless cancelled/expired; movements 'return'. Void
  returns to draft-count batches are refused. Payments stay (refund owed).
  `refill_prescription(id, refill_date=None)` — only dispensed status, at
  least one item with refills left, refill_date bounded and <= valid_until;
  increments refills_used and refill_cycle for items with refills left,
  resets their quantity_dispensed=0, status -> active (or partially if some
  item had no refill and stays full). Items without refills stay dispensed.
- Purchase orders: `create_po(supplier_id,items,order_date=None,expected_date="",
  notes="")` items {product_id,quantity,unit_cost}; supplier active;
  line and total cents capped at MAX_CENTS.
  `get_po(id)` with items, `list_pos(status=None)`,
  `order_po(id)` draft->ordered, `cancel_po(id)` draft/ordered with nothing
  received, `receive_po_item(po_id,product_id,quantity,lot,expiry_date,
  received_date=None)` only ordered/partially_received; quantity <= remaining;
  creates/merges batch via receive logic (supplier from PO, cost=unit_cost),
  updates po item + status (all full -> received else partially_received).
- Recalls: `create_recall(batch_id,reason,announced_date=None)` batch
  active/quarantined -> recalled; affected_quantity = quantity_on_hand;
  movement 'recall' delta 0; duplicate open recall for batch -> Conflict.
  `close_recall(id,closed_date=None)`, `list_recalls(status=None)`.
  Recalled stock is never sellable and never returns to active.
- Stock counts: `start_count(count_date=None,notes="")` snapshots every batch
  with quantity_on_hand>0 OR status active (expected=on_hand) into count_items;
  only one draft at a time -> Conflict if draft exists.
  `record_count(count_id,batch_id,counted_quantity)` (count increase into
  quarantined/recalled batch -> Conflict),
  `complete_count(count_id)` draft->completed; applies variance to batch
  on_hand (never below 0), movements 'count' for nonzero variance;
  unrecorded items count as expected (variance 0). While a draft count is
  open, counted batches cannot be sold, received into, adjusted, or
  returned to by a void.
  `get_count(id)` with items.
- Adjustments: `adjust_stock(batch_id,delta,reason,movement_date=None)` delta
  nonzero int, on_hand+delta>=0, movement 'adjustment'; positive delta on
  quarantined/recalled batch -> Conflict.
- Demo: `seed_demo() -> dict` only on empty DB (no products) else Conflict;
  fictional pharmacy, 2 suppliers, 8 products, batches incl. one expiring
  soon and one expired, 3 customers, 1 prescription, 1 sale with payment,
  1 PO ordered. Dates relative to today so expiry demo always works.

## reports.py
`Reports(store)` read-only, returns dicts/lists of dicts:
- `dashboard(on_date=None)` keys: products_active, sellable_units,
  inventory_value_cents (sellable on_hand * batch cost; cost 0 -> product cost),
  low_stock_count, expiring_soon_count (batches), expired_batches,
  open_recalls, prescriptions_active, sales_today_cents, sales_month_cents,
  arrears_cents (completed sales balance>0 sum), open_pos.
- `low_stock(on_date=None)` products where sellable <= reorder_point
  (reorder_point>0), with sellable, reorder_point, suggested_order
  (= max(reorder_point*2 - sellable, reorder_point)).
- `expiry_report(on_date=None,warn_days=None)` batches on_hand>0 with state
  expired/expiring, product sku/name, lot, expiry, qty, value_cents.
- `sales_report(from_date,to_date)` completed sales: count, subtotal_cents,
  tax_cents, total_cents, payments_collected_cents in range, by_category
  list, top_products list (qty, revenue_cents). All report money keys end
  in `_cents`; there are no bare-name money aliases.
- `arrears(on_date=None)` completed sales balance>0: sale_id, customer, date,
  total_cents, paid_cents, balance_cents, age_days.
- `prescription_report(on_date=None)` counts by status, expiring within 30
  days list, refillable list (dispensed with refills left).
- `supplier_report()` per supplier: pos count, ordered_value_cents, received units.
- `movement_report(from_date,to_date)` totals by movement_type.

## io_csv.py
`TABLES` tuple: settings,suppliers,products,batches,customers,prescriptions,
prescription_items,sales,sale_items,payments,purchase_orders,po_items,
stock_movements,recalls,stock_counts,count_items.
`export_csv(store,table) -> str`, `import_csv(store,table,text) -> int`.
Export guards formula injection (prefix `'` when cell starts with =,+,-,@,tab,CR,|
including after leading spaces/BOM; negative numbers stay numeric). Import:
header must match columns (id/created_at/refill_cycle/rx_cycle optional),
atomic all-or-nothing in one transaction, validates types/enums/dates/FKs
exist, rejects duplicate unique keys, lists row errors in ValidationError.
Import also derives category safety flags, rejects batch on_hand>received,
payments above the sale total, and duplicate prescription products; an
imported open recall marks its batch recalled; created_at must be exactly
YYYY-MM-DD HH:MM:SS with ASCII digits. Settings import updates keys.
Importing sales does not deduct stock (documented). Cap 100000 rows / 10MB.

## cli.py
`main(argv=None) -> int`. Global `--db` before subcommand (default env or
pharmacydesk.db). Commands (argparse, help in English):
init, demo, dashboard [--date], settings show|set, supplier add|list,
product add|list|show, batch receive|list|quarantine|release,
customer add|list, prescription create|list|show|cancel|refill|expire,
sale create|list|show|void, payment add|void, po create|list|show|order|cancel|receive,
recall create|list|close, count start|record|complete|show,
adjust, report low-stock|expiry|sales|arrears|prescriptions|suppliers|movements,
export TABLE [--out [--force]], import TABLE FILE, serve [--host --port].
Export refuses to overwrite without --force and never overwrites the
database file; import files are size-checked before reading.
Item syntax for sale/prescription/po: repeatable `--item PRODUCT_ID:QTY`
(prescription `--item PRODUCT_ID:QTY:REFILLS`, po `--item PRODUCT_ID:QTY:COST`).
Money fields print as raw cents plus formatted amount, e.g.
`total_cents: 2000 (20.00)`. Errors: print `Error: ...` to stderr, return 1.
No tracebacks for PharmacyDeskError, sqlite3.Error, or OverflowError.

## web.py
`make_server(store,host,port,token=None)`, `serve(store,host,port,token=None)`.
Stdlib http.server ThreadingHTTPServer. Pages: `/` dashboard, `/products`,
`/batches`, `/prescriptions`, `/sales`, `/reports`. Forms (POST, CSRF):
add product, receive batch, add customer, create sale (single item),
add payment, quarantine batch. Security: token via `?token=` sets HttpOnly
SameSite=Strict cookie, or Bearer header; constant-time compare; CSRF token
on every form POST (Bearer exempt); Host allowlist localhost/loopback/configured
host; CSP default-src 'self', X-Content-Type-Options nosniff,
X-Frame-Options DENY; HTML-escape everything; body cap 1MB; no stack traces;
non-localhost bind without token, or with a token under 16 characters,
refused (ValueError). Query-token login sets a 12-hour Max-Age cookie and
303-redirects to the token-stripped URL. POST success -> 303 redirect.

## Tests
Each builder writes tests for their modules under tests/ using unittest
(runnable by pytest and unittest). Target: core 60+, services 80+,
reports/csv 50+, cli/web 50+. No network except loopback web tests.

## Docs (English only)
README.md (features, Windows install/run/build-exe, quickstart with exact CLI
commands that work, security, pricing $49, license MIT), docs/PRD.md,
ARCHITECTURE.md, USER_GUIDE.md (every command), SECURITY.md, MEETING.md
(team transcript with roles Lead/Core/Services/Reports-CSV/CLI-Web/Docs),
REPORT.md (build report, updated at end), examples/demo-data.json (fictional),
pyproject.toml, Makefile, Dockerfile, LICENSE (MIT, TITAN Software Labs),
.gitignore, .github/workflows/ci.yml.
