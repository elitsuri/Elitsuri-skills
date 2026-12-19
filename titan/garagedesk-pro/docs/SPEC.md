# GarageDesk Pro - Interface Specification

Local-first management for small auto workshops (garages). Python 3.11+
standard library only, SQLite, integer cents for all money. All
documentation, code comments, UI text, and demo data in English only.
Fictional demo data only; no personal data anywhere.

Package: `garagedesk` under `src/garagedesk/`. Modules: `errors`,
`domain`, `store`, `services`, `reports`, `io_csv`, `cli`, `web`,
`__init__`, `__main__`.

## Errors (errors.py)

`GarageError(Exception)` base; subclasses `ValidationError`,
`NotFoundError`, `ConflictError`, `StateError`.

## Domain (domain.py)

- `parse_money(value, field="amount") -> int` cents. Accepts str/int/float
  decimal amounts in major units (e.g. "120.50" -> 12050). Rejects bool,
  NaN/inf, more than 2 decimal places, absurd magnitude (> 10**12 cents).
  Negative allowed here; callers enforce sign.
- `format_money(cents) -> str` e.g. 12050 -> "120.50", -500 -> "-5.00".
- `parse_date(value, field) -> str` ISO YYYY-MM-DD validated, returns ISO.
- `parse_datetime(value, field) -> str` "YYYY-MM-DD HH:MM" validated
  (accept "T" separator, normalize to space).
- `add_days(iso_date, days) -> str`, `days_between(a, b) -> int`.
- `validate_text(value, field, required=True, max_len=200) -> str` stripped;
  rejects control characters except none; rejects non-str.
- `validate_email(value, field="email") -> str` empty allowed -> "".
- `validate_phone(value, field="phone") -> str` empty allowed; digits,
  spaces, +, -, parentheses; 5-25 chars.
- `validate_plate(value) -> str` uppercase alphanumerics and hyphens,
  2-15 chars after stripping spaces; normalized uppercase, spaces removed.
- `validate_int(value, field, minimum=None, maximum=None) -> int` rejects
  bool and floats with fraction; accepts digit strings; defaults to
  a +/-10**12 bound so absurd magnitudes cannot overflow storage.
- Enum tuples: `CUSTOMER_KINDS=("private","business","fleet")`,
  `MECHANIC_ROLES=("mechanic","senior","electrician","diagnostician","apprentice")`,
  `BAY_KINDS=("lift","pit","flat","alignment","diagnostics")`,
  `APPOINTMENT_STATUSES=("booked","checked_in","cancelled","no_show","completed")`,
  `WORK_ORDER_STATUSES=("open","diagnosing","awaiting_approval","approved","in_progress","quality_check","ready","delivered","cancelled")`,
  `ESTIMATE_STATUSES=("draft","sent","approved","rejected","expired")`,
  `LINE_KINDS=("labor","part","service","other")`,
  `CHARGE_KINDS=("work_order","service","other")`,
  `CHARGE_STATUSES=("unpaid","partial","paid","void")`,
  `PAYMENT_METHODS=("cash","card","transfer","check","other")`,
  `WARRANTY_STATUSES=("active","claimed","expired","void")`,
  `SERVICE_KINDS=("oil","brakes","tires","battery","inspection","timing","coolant","other")`.
- `validate_choice(value, choices, field) -> str`.
- `tax_cents(taxable_cents, tax_rate_bps) -> int` round-half-up integer math.
- `WORK_ORDER_TRANSITIONS: dict[str, tuple[str,...]]`:
  open->(diagnosing, awaiting_approval, approved, cancelled);
  diagnosing->(awaiting_approval, approved, in_progress, cancelled);
  awaiting_approval->(approved, diagnosing, cancelled);
  approved->(in_progress, awaiting_approval, cancelled);
  in_progress->(quality_check, awaiting_approval, cancelled);
  quality_check->(ready, in_progress, cancelled);
  ready->(delivered, quality_check);
  delivered->(); cancelled->().
- `APPOINTMENT_TRANSITIONS`: booked->(checked_in, cancelled, no_show);
  checked_in->(completed, cancelled); others terminal.
- `ESTIMATE_TRANSITIONS`: draft->(sent, approved, rejected);
  sent->(approved, rejected, expired); others terminal.

## Store (store.py)

`Store(path)` - path may be ":memory:". sqlite3, `row_factory` dict-like:
`one(sql, params=()) -> dict|None`, `all(...) -> list[dict]`,
`execute(sql, params=()) -> cursor`, `executemany`, `transaction()`
context manager (BEGIN IMMEDIATE, nested savepoints), `read_snapshot()`
context manager, `close()`, context manager protocol. WAL for file DBs,
foreign_keys ON, busy_timeout. Schema created idempotently (DDL only when a table is missing;
newer columns are added to existing DBs via ALTER TABLE); settings
seeded. Reopening an existing DB must not wipe data. A newly
created DB file is chmod 0600. `read_snapshot()` is truly
read-only (rollback on exit; `transaction()` inside it raises
StateError).

Tables (all `id INTEGER PRIMARY KEY`, `created_at TEXT` default
datetime('now') where sensible):
- settings(key TEXT PRIMARY KEY, value TEXT NOT NULL) seeded:
  business_name="GarageDesk Workshop", currency="ILS",
  tax_rate_bps="1800" (18% VAT), labor_rate_cents="25000" (250.00/hour),
  warranty_days="90", warranty_km="5000", service_reminder_days="30",
  low_stock_threshold="5".
- customers(id, full_name, kind, email, phone, address, tax_id, notes, active INTEGER DEFAULT 1)
- vehicles(id, customer_id FK, plate UNIQUE normalized, make, model, year, vin, fuel, odometer_km, notes, active DEFAULT 1)
- mechanics(id, full_name, role, email, phone, hourly_rate_cents, active DEFAULT 1)
- bays(id, name UNIQUE, kind, active DEFAULT 1)
- parts(id, sku UNIQUE, name, category, unit_cost_cents, unit_price_cents, stock_qty, reorder_level, supplier, active DEFAULT 1)
- appointments(id, vehicle_id FK, mechanic_id FK nullable, bay_id FK nullable,
  starts_at, ends_at, service_kind, description, status DEFAULT 'booked', notes)
  CHECK ends_at > starts_at.
- work_orders(id, vehicle_id FK, appointment_id FK nullable, mechanic_id FK nullable,
  bay_id FK nullable, status DEFAULT 'open', complaint, diagnosis,
  odometer_in_km, odometer_out_km nullable, opened_on, promised_on nullable,
  completed_on nullable, delivered_on nullable,
  approved_discount_bps DEFAULT 0, notes)
- estimates(id, work_order_id FK, status DEFAULT 'draft', valid_until nullable,
  discount_bps DEFAULT 0, notes, decided_on nullable)
- estimate_lines(id, estimate_id FK, kind, description, qty_milli, unit_price_cents, part_id FK nullable, warranty_eligible DEFAULT 1)
  qty_milli = quantity * 1000 (integer) to allow fractional labor hours.
- work_order_lines(id, work_order_id FK, kind, description, qty_milli,
  unit_price_cents, part_id FK nullable, mechanic_id FK nullable, warranty_eligible INTEGER DEFAULT 1)
- stock_movements(id, part_id FK, delta_qty, reason, work_order_id FK nullable, moved_on, notes)
- charges(id, customer_id FK, work_order_id FK nullable UNIQUE partial
  (one non-void charge per work order), kind, description, subtotal_cents,
  discount_cents, tax_cents, total_cents, tax_rate_bps, due_date,
  status DEFAULT 'unpaid', period)
- payments(id, charge_id FK, payment_date, amount_cents, method, reference, voided INTEGER DEFAULT 0)
- warranties(id, work_order_id FK, vehicle_id FK, description, starts_on,
  expires_on, odometer_limit_km nullable, status DEFAULT 'active', claim_notes)
- service_records(id, vehicle_id FK, work_order_id FK nullable, service_kind,
  performed_on, odometer_km, next_due_on nullable, next_due_km nullable, notes)

CHECK constraints mirror enums and non-negative money/qty where applicable.
Indexes on foreign keys, plate, appointment starts_at, charge due_date/status.

## Services (services.py)

All functions take `store` first, return plain dicts/lists, raise the
errors above. Money inputs are major-unit values parsed via parse_money;
returned dicts expose `*_cents` ints plus `*_display` strings for main
money fields where natural. Every multi-row write runs inside
`store.transaction()`; conflict checks happen inside the transaction.

Settings: `get_settings(store) -> dict`, `update_setting(store, key, value)`
with validation per key (tax_rate_bps 0..10000, labor_rate_cents >=0,
warranty_days/km >=0, service_reminder_days 0..365, low_stock_threshold >=0,
currency 3 letters, business_name non-empty).

Customers: `create_customer(store, full_name, kind="private", email="", phone="", address="", tax_id="", notes="")`,
`list_customers(store, active_only=False, kind=None)`, `get_customer`,
`set_customer_active(store, customer_id, active)`.
Vehicles: `create_vehicle(store, customer_id, plate, make="", model="", year=None, vin="", fuel="", odometer_km=0, notes="")`
(plate normalized, duplicate plate -> ConflictError; year 1950..2100),
`list_vehicles(store, customer_id=None, active_only=False)`, `get_vehicle`,
`get_vehicle_by_plate(store, plate)`, `update_odometer(store, vehicle_id, odometer_km)`
(rejects decreasing odometer), `set_vehicle_active`.
Mechanics/bays: create/list/get/set_active analogously
(`create_mechanic(store, full_name, role="mechanic", email="", phone="", hourly_rate=None)`
default rate from settings; `create_bay(store, name, kind="lift")` unique name).
Parts: `create_part(store, sku, name, category="", unit_cost="0", unit_price="0", stock_qty=0, reorder_level=None, supplier="")`
(unique sku; initial stock recorded as a stock movement when >0),
`list_parts(store, active_only=False, low_stock_only=False)`, `get_part`,
`get_part_by_sku`, `adjust_stock(store, part_id, delta_qty, reason, moved_on=None, notes="")`
(never negative stock; writes movement), `set_part_active`.

Appointments: `create_appointment(store, vehicle_id, starts_at, ends_at, mechanic_id=None, bay_id=None, service_kind="other", description="", notes="")`
- conflict if overlapping non-cancelled/no_show appointment shares mechanic,
bay, or vehicle (half-open intervals: back-to-back allowed).
`list_appointments(store, on_date=None, status=None, mechanic_id=None, bay_id=None, vehicle_id=None)`,
`get_appointment`, `set_appointment_status(store, appointment_id, status)`
via APPOINTMENT_TRANSITIONS.

Work orders: `create_work_order(store, vehicle_id, complaint="", mechanic_id=None, bay_id=None, appointment_id=None, odometer_in_km=None, promised_on=None, opened_on=None, notes="")`
(opened_on defaults today; odometer defaults to vehicle odometer and
updates vehicle odometer if higher; appointment must belong to same vehicle).
`list_work_orders(store, status=None, vehicle_id=None, mechanic_id=None)`,
`get_work_order` (includes lines, totals: subtotal_cents, labor_cents,
parts_cents), `set_work_order_status(store, work_order_id, status, on_date=None)`
via transitions; entering ready sets completed_on; delivered sets
delivered_on, requires odometer_out_km >= odometer_in_km if provided via
`deliver_work_order(store, work_order_id, odometer_out_km=None, on_date=None)`
which also updates vehicle odometer and creates warranties for
warranty-eligible lines when warranty_days > 0 (one warranty per work
order summarizing eligible lines, expires_on = delivered + warranty_days,
odometer_limit = odometer_out + warranty_km when both known).
`assign_work_order(store, work_order_id, mechanic_id=None, bay_id=None)`
(rejects delivered/cancelled).

Lines: `add_work_order_line(store, work_order_id, kind, description, qty="1", unit_price=None, part_id=None, mechanic_id=None, warranty_eligible=True)`
- qty parsed as decimal -> qty_milli (max 3 dp, >0). For kind="part" with
part_id: unit_price defaults to part price, stock is consumed
(ceil(qty) units; insufficient stock -> ConflictError) with a movement.
For kind="labor": unit_price defaults to mechanic rate or settings labor
rate. Lines cannot be added to delivered/cancelled work orders.
`remove_work_order_line(store, line_id)` restores part stock; same status guard.
`list_work_order_lines(store, work_order_id)`. Line dicts include
`line_total_cents` = round-half-up(qty_milli * unit_price_cents / 1000).

Estimates: `create_estimate(store, work_order_id, valid_until=None, discount_bps=0, notes="")`,
`add_estimate_line(...)` same shape as work-order lines but NO stock
consumption, `list_estimates(store, work_order_id=None, status=None)`,
`get_estimate` (lines + subtotal/discount/tax/total using current tax rate),
`set_estimate_status(store, estimate_id, status, on_date=None)`,
`approve_estimate(store, estimate_id, on_date=None)` - approves and copies
lines into the work order (consuming part stock; atomic: if any part is
short, nothing is copied and estimate stays unapproved), moves work order
to approved when its status allows.

Billing: `bill_work_order(store, work_order_id, due_date, discount_bps=None, on_date=None)`
- `discount_bps=None` applies the approved estimate's discount
  stored on the work order; an explicit value overrides it. A
  zero-total charge is born `paid`. Once a non-void charge exists
  the work order is frozen (no line add/remove, no estimate
  approval, no cancellation) until the charge is voided.
- requires status ready or delivered, at least one line, no existing
non-void charge for the work order (partial unique index backs this);
subtotal = sum lines, discount, tax on (subtotal-discount) at settings
rate, total; customer from vehicle. `create_charge(store, customer_id, kind, description, amount, due_date, taxable=True, on_date=None)`
manual charge (kinds `service`/`other` only; zero amount allowed
and born `paid`). `list_charges(store, customer_id=None, status=None)`,
`get_charge` (includes paid_cents, balance_cents), `void_charge`
(rejects when non-void payments exist), `record_payment(store, charge_id, payment_date, amount, method="cash", reference="")`
(never overpay; void charge rejects), `void_payment(store, payment_id)`,
`list_payments(store, charge_id=None)`. Charge status recomputed from
payments: unpaid/partial/paid.

Warranties: `list_warranties(store, vehicle_id=None, status=None)`,
`get_warranty`, `claim_warranty(store, warranty_id, claim_notes, on_date=None, odometer_km=None)`
- rejects if expired by date (on_date > expires_on) or odometer over limit;
sets status claimed. `expire_warranties(store, on_date)` flips active past
expiry to expired, returns count.
Service records: `record_service(store, vehicle_id, service_kind, performed_on, odometer_km=None, next_due_on=None, next_due_km=None, work_order_id=None, notes="")`,
`list_service_records(store, vehicle_id=None)`,
`service_due(store, on_date, within_days=None)` - latest record per
vehicle+kind whose next_due_on <= on_date+within (default settings
service_reminder_days) or next_due_km <= vehicle odometer + 500; each row
includes days_until / km_until and overdue flags.

Demo: `load_demo(store)` - idempotent-ish (raises ConflictError if
customers already exist), fictional data: 3 customers, 4 vehicles,
3 mechanics, 3 bays, 8 parts, appointments, work orders in several
statuses, an approved estimate, a billed+partially-paid work order,
an overdue charge, a warranty, service records with one due soon.
Dates relative to today so reports always show content.

## Reports (reports.py)

Read-only, accept store, return dicts/lists with cents ints + display.
- `dashboard(store, on_date=None)`: counts (customers, vehicles, open work
  orders by status, appointments today), revenue billed/collected/outstanding
  cents, overdue count+cents, low-stock count, warranties active, service due count.
- `work_order_pipeline(store)`: per-status count and value cents.
- `mechanic_workload(store, on_date=None)`: open work orders and labor
  hours (qty_milli sum) per mechanic.
- `bay_utilization(store, start_date, end_date)`: booked minutes per bay
  from appointments in range, utilization bps vs 10h/day * days.
- `revenue_report(store, start_date, end_date)`: billed subtotal/discount/
  tax/total, collected, outstanding, by charge kind. Billed charges
  are selected by billing period (`charges.period` YYYY-MM
  overlapping the range; legacy empty period falls back to
  due_date), collected by payment_date; result includes `basis`.
- `arrears_report(store, on_date=None)`: unpaid/partial charges past due
  with days_overdue, totals, grouped by customer.
- `parts_report(store)`: stock value at cost and price, low-stock list,
  movements summary.
- `customer_statement(store, customer_id)`: charges, payments, balance.
- `vehicle_history(store, vehicle_id)`: work orders, service records,
  warranties for the vehicle.
- `service_due_report(store, on_date=None)` wraps services.service_due.
- `warranty_report(store, on_date=None)`: counts by status, expiring within 30 days.

## CSV (io_csv.py)

`TABLES` tuple of all table names in FK-safe order (settings first).
`export_csv(store, table) -> str`, `export_all(store) -> dict[str,str]`,
`import_csv(store, table, text) -> int` (atomic, validates columns,
formula-injection guard reversible: export prefixes `'` to cells starting
with = + - @ tab CR; import strips exactly one such prefix),
`import_all(store, mapping) -> dict[str,int]` atomic across tables,
restoring into a fresh DB reproduces data. Import validates enum/range
values through domain validators where practical and rejects unknown
columns, ragged rows, duplicate unique keys with ValidationError/ConflictError.
Empty string <-> NULL for nullable columns.

## CLI (cli.py) and Web (web.py)

CLI: `main(argv=None) -> int`, global `--db PATH` before subcommand
(default `garagedesk.db`), subcommands: init, demo, settings, set-setting,
add-customer, customers, add-vehicle, vehicles, add-mechanic, mechanics,
add-bay, bays, add-part, parts, adjust-stock, add-appointment, appointments,
appointment-status, add-work-order, work-orders, work-order, wo-status,
assign, add-line, remove-line, lines, add-estimate, estimate-line, estimates,
estimate, estimate-status, approve-estimate, bill, add-charge, charges,
charge, pay, void-payment, void-charge, payments, warranties, claim-warranty,
expire-warranties, record-service, service-records, service-due, dashboard,
reports (pipeline|workload|bays|revenue|arrears|parts|statement|vehicle-history|warranty),
export-csv, import-csv, serve. Errors print `Error: ...` to stderr, exit 1.
Money shown via format_money. `--help` works for every subcommand.

Web: `serve(store_path, host="127.0.0.1", port=8765, token=None)`,
`make_server(store_path, host, port, token)` returning HTTPServer for tests.
Token from `GARAGEDESK_TOKEN` env or generated and printed by serve.
Auth: `?token=` sets HttpOnly SameSite=Strict cookie; Bearer header also
accepted; constant-time compare; explicit tokens must be >= 16
chars. Host allowlist on loopback and wildcard binds (bypass only
for an explicit non-loopback bind plus GARAGEDESK_ALLOW_ANY_HOST=1).
IPv6 binds supported; 10s socket timeout; capped handler threads;
chunked/duplicate Content-Length rejected with 400.
CSRF HMAC token required on POST forms. Security headers
(X-Content-Type-Options, X-Frame-Options DENY, Referrer-Policy no-referrer,
CSP default-src 'self'). 64 KiB body cap. All output HTML-escaped.
Pages: `/` dashboard, `/customers`, `/vehicles`, `/work-orders`,
`/appointments`, `/parts`, `/charges`, `/service-due`, plus POST forms to
add customer, add vehicle, create work order, advance work-order status,
record payment. English UI.

`__init__.py` exposes `__version__ = "1.0.0"`. `__main__.py` runs cli.main.

## Tests

unittest, in `tests/`: test_domain_store.py, test_services.py,
test_reports_csv.py, test_cli_web.py. Each builder writes tests for their
modules. Run: `PYTHONPATH=src python3 -m unittest discover -s tests`.
