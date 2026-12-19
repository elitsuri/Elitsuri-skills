# PropertyDesk Pro — Integration Contract (SPEC)

Version 1.0.0. Python 3.11+ standard library only. Single SQLite file.
All documentation, comments, and user-facing strings in English only.
No personal data anywhere; demo data is clearly fictional (DEMO prefix).

## Global rules

- Money is integer cents (`*_cents`), bounded `0..10**12` unless stated;
  rent/deposit/payment/expense amounts must be `> 0` where stated.
  Floats never carry money. Display formatting only at the edge,
  no currency symbol assumed (format as `1234.56`).
- Dates are ISO `YYYY-MM-DD` strings, validated as real calendar dates,
  year 2000..2100. Periods are `YYYY-MM`, month 01..12.
- Strings are stripped, non-empty where required, max length 200
  (notes/description/address max 1000). Control characters rejected.
- IDs are positive ints. Booleans are not accepted as ints anywhere
  (strict type checks: `type(x) is int`).
- Errors: `propertydesk.errors` defines `PropertyDeskError` (base),
  `ValidationError`, `NotFoundError`, `StateError`, `ConflictError`
  (subclass of StateError). All domain/service failures raise these,
  never bare ValueError/KeyError/sqlite errors leaking upward
  (sqlite IntegrityError must be translated).

## Modules and ownership

- Builder A: `errors.py`, `domain.py`, `store.py`,
  `tests/test_domain_store.py`
- Builder B: `services.py`, `reports.py`,
  `tests/test_services_reports.py`
- Builder C: `io_csv.py`, `web.py`, `tests/test_csv_web.py`
- Builder D: `cli.py`, `__init__.py`, `__main__.py`, `pyproject.toml`,
  `Dockerfile`, `Makefile`, `.gitignore`, `.dockerignore`,
  `.github/workflows/ci.yml`, `README.md`, `docs/PRD.md`,
  `docs/ARCHITECTURE.md`, `docs/USER_GUIDE.md`, `docs/SECURITY.md`,
  `docs/MEETING.md`, `examples/demo-data.json`, `tests/test_cli.py`
- Lead: this SPEC, integration, `docs/REPORT.md`, release.

Builders may read `~/workspace/titan/fleetdesk-pro/` as a reference for
established patterns (security posture, CSV guards, web auth, CLI style)
and adapt them; they must not edit files outside their ownership.

## domain.py

Frozen dataclasses (all fields typed):

- `Property(id, name, address, city, kind, status, created_on)`
  kind in {residential, commercial, mixed}; status in {active, archived}
- `Unit(id, property_id, label, bedrooms, bathrooms, area_sqm,
  monthly_rent_cents, status)` bedrooms 0..50, bathrooms 0..50,
  area_sqm 0..100000, rent >= 0, status in {vacant, occupied, maintenance}
- `Tenant(id, name, email, phone, status)` status in {active, archived};
  email may be empty, else must match a conservative pattern
  (one `@`, non-empty local/domain, dot in domain, no spaces);
  phone may be empty, max 40 chars, chars `[0-9+()\- ]` only.
- `Lease(id, unit_id, tenant_id, start_on, end_on, monthly_rent_cents,
  deposit_cents, rent_due_day, status)` end_on >= start_on,
  rent > 0, deposit >= 0, rent_due_day 1..28,
  status in {draft, active, ended, terminated}
- `Payment(id, lease_id, amount_cents, paid_on, period, method, reference)`
  amount > 0, method in {bank, cash, card, cheque, other},
  reference may be empty max 200.
- `MaintenanceRequest(id, unit_id, title, description, priority, status,
  reported_on, resolved_on, cost_cents, vendor)`
  priority in {low, normal, high, urgent};
  status in {open, in_progress, resolved, closed};
  resolved_on empty or >= reported_on; cost >= 0.
- `Expense(id, property_id, unit_id, category, amount_cents, incurred_on,
  vendor, note)` property_id required, unit_id may be None,
  category in {tax, insurance, utilities, repairs, management, mortgage,
  other}, amount > 0.

Validation helpers (used by every layer):
`validate_text(value, field, max_len=200, required=True)`,
`validate_cents(value, field, allow_zero=True)`,
`validate_date(value, field) -> str` (normalized ISO),
`validate_period(value, field='period')`,
`validate_choice(value, field, choices)`,
`validate_id(value, field)`,
`format_cents(cents) -> str` (e.g. 123456 -> "1234.56", negative ok),
`parse_money_to_cents(text) -> int` for CLI (accepts "1234", "1234.5",
"1234.56"; rejects negatives, >2 decimals, junk) — hmm: CLI takes cents
integers like sibling products; keep parse helper anyway for CSV? No:
CSV also uses integer cents. Drop parse helper. Instead:
`add_months(period, n) -> str`, `iter_periods(start_period, end_period)
-> list[str]`, `period_of(date_str) -> str`,
`days_between(a, b) -> int`.

Each dataclass has `validate()` called on construction via
`__post_init__` raising ValidationError. `id` may be 0 for unsaved
(validate_id only when id != 0; store assigns real ids).

## store.py

`Store(path)` — SQLite, WAL, `foreign_keys=ON`, `busy_timeout`.
Context manager + `close()`. `init_schema()` idempotent.
All writes in transactions (`with self._conn:`). Parameterized SQL only.

Tables: properties, units, tenants, leases, payments,
maintenance_requests, expenses. Unique: units(property_id, label).
Indexes on foreign keys and leases(unit_id, status), payments(lease_id).

Methods (return dataclasses / lists):
- `add_property(name, address, city, kind, created_on) -> Property`
- `get_property(id)`, `list_properties(status=None)`,
  `set_property_status(id, status)`
- `add_unit(property_id, label, bedrooms, bathrooms, area_sqm,
  monthly_rent_cents, status='vacant') -> Unit`
- `get_unit(id)`, `list_units(property_id=None, status=None)`,
  `set_unit_status(id, status)`
- `add_tenant(name, email='', phone='') -> Tenant`, `get_tenant(id)`,
  `list_tenants(status=None)`, `set_tenant_status(id, status)`
- `add_lease(unit_id, tenant_id, start_on, end_on, monthly_rent_cents,
  deposit_cents=0, rent_due_day=1, status='draft') -> Lease`
- `get_lease(id)`, `list_leases(unit_id=None, tenant_id=None, status=None)`,
  `set_lease_status(id, status)`
- `add_payment(lease_id, amount_cents, paid_on, period, method='bank',
  reference='') -> Payment`, `list_payments(lease_id=None, period=None)`,
  `get_payment(id)`
- `add_maintenance(unit_id, title, description='', priority='normal',
  reported_on, vendor='') -> MaintenanceRequest`,
  `get_maintenance(id)`, `list_maintenance(unit_id=None, status=None)`,
  `update_maintenance(id, status=None, resolved_on=None, cost_cents=None,
  vendor=None) -> MaintenanceRequest`
- `add_expense(property_id, category, amount_cents, incurred_on,
  unit_id=None, vendor='', note='') -> Expense`,
  `list_expenses(property_id=None, unit_id=None)`, `get_expense(id)`
- `counts() -> dict` table row counts.

Missing rows raise NotFoundError; unique violations raise ConflictError;
FK violations raise ValidationError/NotFoundError (check parents first).

## services.py

`PropertyService(store)` with business rules; CLI/web/CSV go through it
for writes that have rules. Methods:

- `create_property(...)`, `create_unit(...)`, `create_tenant(...)`
  (thin, validated passthroughs)
- Lease creation/activation/ending, maintenance transitions, and
  demo seeding are atomic: the checks, writes, and unit-status
  updates run in one `BEGIN IMMEDIATE` store transaction
  (`Store.transaction()`, re-entrant), so concurrent writers on
  other connections cannot double-let a unit or leave partial
  state. CSV/web create-plus-status application is likewise one
  transaction, with the status validated before creation.
- `create_lease(unit_id, tenant_id, start_on, end_on,
  monthly_rent_cents, deposit_cents=0, rent_due_day=1, activate=True)
  -> Lease`: unit and tenant must exist; tenant must be active;
  property must be active; if activate: no other ACTIVE lease on the
  same unit may overlap [start_on, end_on] inclusive (ConflictError);
  unit must not be in maintenance status; on activation set unit
  status occupied. Draft leases skip overlap/status checks.
- `activate_lease(lease_id)`: draft -> active with same checks.
- `end_lease(lease_id, terminated=False)`: active/draft ->
  ended/terminated; ending an active lease frees the unit to
  vacant if no other active lease covers it (unless maintenance);
  ending a draft never changes unit status. Vacancy counts units
  by stored status.
- `record_payment(lease_id, amount_cents, paid_on, period=None,
  method='bank', reference='')`: lease must exist and not be draft;
  period defaults to period_of(paid_on); period must be within
  [period_of(start_on), period_of(end_on)] (ValidationError otherwise).
  Overpayment allowed (credit balance).
- `rent_schedule(lease_id) -> list[dict]`: one row per period from
  start period to end period: {period, due_on, amount_cents}.
  due_on is rent_due_day in that month (due_day<=28 so always a
  real date), clamped into the lease term [start_on, end_on]: no
  charge is due before the lease starts or after it ends.
  First/last partial months are NOT prorated (full month charged) —
  documented decision. Ended/terminated leases accrue charges up
  to the contractual end_on; the operator ends a lease at the
  tenant's actual departure and records final payments.
- `lease_balance(lease_id, as_of) -> dict`: {lease_id, expected_cents
  (schedule rows with due_on <= as_of), paid_cents (payments with
  paid_on <= as_of), balance_cents = paid - expected,
  arrears_cents = max(0, expected - paid), periods_due,
  periods_paid_equivalent not required}.
- `arrears(as_of) -> list[dict]`: active/ended/terminated leases with
  arrears > 0, sorted by arrears desc, with unit label, tenant name.
- `expiring_leases(as_of, within_days=60) -> list[dict]`: active leases
  with end_on in [as_of, as_of+within_days], sorted by end_on.
- `vacancy() -> dict`: units total/vacant/occupied/maintenance,
  vacancy_rate_pct (float rounded 1dp, 0.0 when no units),
  potential_monthly_rent_cents (sum unit rents),
  contracted_monthly_rent_cents (sum active lease rents).
- `open_maintenance() -> list[MaintenanceRequest]` open+in_progress
  sorted urgent first then reported_on.
- `report_maintenance(unit_id, title, ...)`, 
  `resolve_maintenance(id, resolved_on, cost_cents=0, vendor=None)`:
  status transitions open->in_progress->resolved->closed, also
  open->resolved allowed; closed is terminal (StateError);
  resolved_on required when resolving, >= reported_on.
- `record_expense(...)`: property exists; if unit_id given it must
  belong to that property.
- `property_pnl(property_id, start_period, end_period) -> dict`:
  rent_collected_cents (payments on leases of units in property with
  period in range), expenses_cents (incurred period in range),
  maintenance_cost_cents (resolved_on period in range, units of
  property), net_cents = rent - expenses - maintenance.
- `dashboard(as_of) -> dict`: counts, vacancy, arrears total + count,
  expiring count (60d), open maintenance count + urgent count,
  contracted monthly rent, deposits held (active leases).
- `seed_demo() -> dict`: fictional DEMO data: 2 properties, 4 units,
  3 tenants, 3 active leases (one in arrears relative to a fixed
  demo as-of), payments, 2 maintenance requests, expenses.
  Idempotent guard: if properties already exist raise StateError.
  Demo dates fixed relative to 2026-01-01..2026-12-31 so tests are
  deterministic; names prefixed DEMO.

## reports.py

Pure functions returning Markdown strings (English):
`dashboard_report(service, as_of)`, `arrears_report(service, as_of)`,
`expiring_report(service, as_of, within_days=60)`,
`vacancy_report(service)`, `maintenance_report(service)`,
`pnl_report(service, property_id, start_period, end_period)`,
`lease_report(service, lease_id, as_of)`.
Escape `|` and newlines in user text inside tables (markdown injection
guard). Money via format_cents.

## io_csv.py

Entities: properties, units, tenants, payments.
`export_csv(store, entity) -> str`, `import_csv(service, entity, text)
-> dict {imported, errors: [{row, message}]}`.
Exact headers:
- properties: id,name,address,city,kind,status,created_on
- units: id,property_id,label,bedrooms,bathrooms,area_sqm,monthly_rent_cents,status
- tenants: id,name,email,phone,status
- payments: id,lease_id,amount_cents,paid_on,period,method,reference
Export guards spreadsheet formula injection: cells starting with
`= + - @ \t \r` get a leading apostrophe. Import strips that apostrophe
only when it guards such a cell, so round-trip is exact.
Import: header must match exactly; size bound 5 MiB, row bound 10000;
ids in file are ignored for properties/tenants (new ids assigned) but
units.property_id and payments.lease_id refer to existing DB ids;
row errors collected, valid rows imported (through service/store rules);
integer fields strictly parsed (no floats, no bool, bounded).
Payments import goes through record_payment rules (period-range
check applies). A payment row exactly duplicating an existing
payment (same lease, amount, paid_on, period, method, reference)
is a row error, so re-importing a payments file cannot silently
double the money; properties/units/tenants have no duplicate
guard. Lone-surrogate text is a per-row error on import and a
ValidationError/400 everywhere else, never an encoding crash.

## web.py

`serve(store_path, host='127.0.0.1', port=8765, token=None)` and a
testable `make_server(store_path, host, port, token) -> HTTPServer`.
Token: required; if None generate `secrets.token_urlsafe(32)` and print
once to stderr. Auth: `Authorization: Bearer <token>` header or login
cookie (POST /login with token form field sets HttpOnly SameSite=Strict
cookie holding a session id mapped server-side, never the token itself).
Token never accepted in URL query, never logged.
Host header allowlist (loopback names + bound host;
PROPERTYDESK_ALLOW_ANY_HOST=1 behind a trusted reverse proxy,
PROPERTYDESK_COOKIE_SECURE=1 for the Secure cookie attribute behind
TLS), CSRF token required on cookie-authenticated POSTs, security
headers on every response including framework errors (CSP
default-src 'self', X-Content-Type-Options nosniff, X-Frame-Options
DENY, Referrer-Policy no-referrer), request body bound 1 MiB,
per-connection socket timeout and a concurrent-connection cap
(slow-loris resistance; excess connections get 503), early error
responses close the connection when the request body was not
consumed, strict JSON types (reject bool for ints, reject unknown
fields, reject lone surrogates with 400), JSON API:
GET /api/dashboard?as_of=, GET /api/properties, GET /api/units,
GET /api/tenants, GET /api/leases, GET /api/arrears?as_of=,
GET /api/maintenance, POST /api/properties, POST /api/units,
POST /api/tenants, POST /api/leases, POST /api/payments,
POST /api/maintenance, POST /api/expenses.
HTML: GET / dashboard page (escaped), GET /login.
Errors as JSON {error: message} with 400/401/403/404/409 mapping
(Validation 400, NotFound 404, Conflict/State 409).
Follow fleetdesk web.py security patterns closely.

## cli.py

`main(argv=None) -> int`. Global `--db PATH` (default propertydesk.db).
Subcommands: init, demo, dashboard [--as-of], property-add, property-list,
unit-add, unit-list, tenant-add, tenant-list, lease-add [--draft],
lease-list, lease-activate, lease-end [--terminated], payment-add,
payment-list, balance --lease-id [--as-of], arrears [--as-of],
expiring [--as-of] [--within-days], vacancy, maintenance-add,
maintenance-list, maintenance-resolve, expense-add, pnl --property-id
--from --to, report {dashboard,arrears,expiring,vacancy,maintenance}
[--as-of], export ENTITY [--out FILE], import ENTITY FILE,
serve [--host] [--port] [--token-env VAR] (token from env var only,
never argv value; default env PROPERTYDESK_TOKEN).
Money args are integer cents (`--rent-cents` etc.), documented in help.
Exit 0 success, 1 domain error (message to stderr, prefix "error: "),
2 argparse errors. Lists print simple aligned tables or `key=value`
lines; reports print Markdown.

## Packaging

pyproject: name propertydesk-pro, version 1.0.0, requires-python >=3.11,
src layout, console script `propertydesk = propertydesk.cli:main`,
no dependencies. Dockerfile: python:3.12-slim, non-root user, token via
env, binds 0.0.0.0 inside container only with token required, volume
/data. Makefile: test, demo, serve targets. CI: python 3.11/3.12,
unittest discover.

## Tests

unittest, stdlib only, temp dirs, no network except loopback web tests
on ephemeral ports. Each builder writes thorough tests for their area
including edge/boundary/security cases. Full suite must pass:
`PYTHONPATH=src python3 -m unittest discover -s tests`.
