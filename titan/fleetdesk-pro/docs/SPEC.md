# FleetDesk Pro — Specification and Integration Contract

Version: 1.0.0. Python 3.11+, standard library only, SQLite single file.
All documentation, comments, and user-facing strings in English only.
No personal data anywhere; demo data is fictional and labelled as such.

## Product

Fleet management for small businesses (delivery, trades, field service):
vehicles, drivers with licence-expiry tracking, vehicle/driver
assignments with overlap protection, recurring maintenance plans
(distance- and/or time-based) with due/overdue detection, maintenance
records, fuel logs with consumption calculation, generic vehicle
expenses, cost-per-kilometre and total-cost-of-ownership reporting,
CSV interchange, CLI, and a local token-authenticated web UI.

## Conventions

- Money: integer cents, `0 <= cents <= 100_000_000` (expense/record
  amounts `1..100_000_000`). No floats for money.
- Odometer: integer kilometres, `0..10_000_000`. Fuel volume: integer
  millilitres, `1..1_000_000` (1000 litres). Year: `1950..2100`.
- Dates: ISO `YYYY-MM-DD`, real calendar dates, year 2000..2100.
- IDs: positive integers assigned by SQLite. Names: 1..120 chars after
  stripping. Notes/reasons: at most 500 chars. Email: optional, at most
  254 chars, exactly one `@`, non-empty sides, no whitespace/control.
  Phone: optional, at most 32 chars, digits and `+()- ` only.
  Plate: 2..20 chars, letters/digits/`-` only, stored upper-case
  stripped; unique across vehicles (case-insensitive by construction).
- All text fields reject C0/C1 control characters and bidirectional /
  format characters (U+202A..U+202E, U+2066..U+2069, U+200E, U+200F,
  U+FEFF); notes may contain newline/tab, escaped in reports/CLI.
- Every public function validates types strictly: `bool` is not an
  `int`; strings are never coerced to numbers.
- Odometer monotonicity: a vehicle's odometer never decreases. Any
  record carrying an odometer reading below the vehicle's current
  odometer raises `StateError`; a higher reading advances it, inside
  the same transaction.

## Modules and contract

### `errors.py`
`FleetDeskError(Exception)`, subclasses `ValidationError`,
`NotFoundError`, `ConflictError`, `StateError`, `AuthError`.

### `domain.py`
Frozen dataclasses, each validating in `__post_init__`:
- `Vehicle(id, plate, make, model, year, fuel_type="petrol",
  status="active", odometer_km=0, purchase_date="", purchase_cents=0,
  notes="", created_at="")`; fuel_type in
  {"petrol","diesel","electric","hybrid","lpg","other"}; status in
  {"active","maintenance","retired"}.
- `Driver(id, name, licence_number="", licence_category="",
  licence_expiry="", email="", phone="", active=True, notes="",
  created_at="")`; licence_number at most 32 chars alnum/`-`;
  licence_category at most 10 chars.
- `Assignment(id, vehicle_id, driver_id, start_date, end_date="",
  odometer_start_km=0, odometer_end_km=None, notes="",
  created_at="")`; end_date empty means open-ended; if set,
  end_date >= start_date; odometer_end_km if set >= odometer_start_km.
- `MaintenancePlan(id, vehicle_id, kind, interval_km=None,
  interval_days=None, last_done_date="", last_done_km=None,
  active=True, notes="", created_at="")`; kind 1..60 chars; at least
  one of interval_km (1..1_000_000) / interval_days (1..3650) set.
- `MaintenanceRecord(id, vehicle_id, plan_id, date, odometer_km, kind,
  cost_cents, vendor="", notes="", created_at="")`; plan_id may be
  None; cost 0..100_000_000.
- `FuelLog(id, vehicle_id, driver_id, date, odometer_km, volume_ml,
  cost_cents, full_tank=False, notes="", created_at="")`; driver_id
  may be None; cost 1..100_000_000.
- `Expense(id, vehicle_id, date, category, amount_cents, vendor="",
  notes="", created_at="")`; category in {"insurance","tax","toll",
  "parking","repair","tyres","cleaning","fine","other"}; amount
  1..100_000_000.
- Helpers: `validate_date(value) -> str`, `add_days(date, n) -> str`,
  `days_between(a, b) -> int` (b - a), `normalize_plate(value) -> str`,
  `format_cents(cents) -> str` (e.g. `1234 -> "12.34"`, no symbol),
  `format_litres(ml) -> str` (3 decimals trimmed to at least 1).

### `store.py`
`Store(path)` — SQLite, foreign keys on, CHECK constraints mirroring
domain rules, parameterized SQL only, WAL, `threading.RLock`,
`transaction()` context manager using `BEGIN IMMEDIATE` with nesting
depth (savepoints when nested), rollback on exception. DB file mode
0600 where the OS allows. `close()`, context-manager protocol.
Audit log table records table/record/action only, never values.
Methods (returning domain objects; `get_*` raises `NotFoundError`):
- `add_vehicle(plate, make, model, year, fuel_type="petrol",
  odometer_km=0, purchase_date="", purchase_cents=0, notes="")`,
  `get_vehicle(id)`, `get_vehicle_by_plate(plate)`,
  `list_vehicles(status=None)`, `set_vehicle_status(id, status)`,
  `advance_odometer(id, km) -> Vehicle` (StateError if km < current).
- `add_driver(name, licence_number="", licence_category="",
  licence_expiry="", email="", phone="", notes="")`, `get_driver(id)`,
  `list_drivers(active_only=False)`, `set_driver_active(id, active)`.
- `add_assignment(vehicle_id, driver_id, start_date, end_date="",
  odometer_start_km=0, notes="")`, `get_assignment(id)`,
  `list_assignments(vehicle_id=None, driver_id=None)`,
  `close_assignment(id, end_date, odometer_end_km)`.
- `add_plan(vehicle_id, kind, interval_km=None, interval_days=None,
  last_done_date="", last_done_km=None, notes="")`, `get_plan(id)`,
  `list_plans(vehicle_id=None, active_only=False)`,
  `set_plan_active(id, active)`,
  `update_plan_done(id, date, km)`.
- `add_maintenance(vehicle_id, plan_id, date, odometer_km, kind,
  cost_cents, vendor="", notes="")`, `list_maintenance(vehicle_id=None)`.
- `add_fuel(vehicle_id, driver_id, date, odometer_km, volume_ml,
  cost_cents, full_tank=False, notes="")`,
  `list_fuel(vehicle_id=None, driver_id=None)`.
- `add_expense(vehicle_id, date, category, amount_cents, vendor="",
  notes="")`, `list_expenses(vehicle_id=None, category=None)`.
- `counts() -> dict[str,int]` keys: vehicles, vehicles_active,
  drivers, drivers_active, assignments_open, plans_active.

### `services.py`
`FleetDeskService(store)`:
- Thin validated wrappers: `create_vehicle(...)`, `create_driver(...)`,
  `create_plan(...)`, `record_expense(...)`.
- `assign(vehicle_id, driver_id, start_date, end_date="",
  odometer_start_km=0, notes="") -> Assignment`: vehicle must be
  active, driver active; rejects overlap with any existing assignment
  of the same vehicle OR same driver (open-ended counts as infinity)
  with `ConflictError`; odometer_start_km must be >= vehicle odometer
  minus 0 (monotonic: raises StateError if below), advances odometer.
- `unassign(assignment_id, end_date, odometer_end_km) -> Assignment`:
  only open assignments; end >= start; odometer_end >= start and
  >= vehicle odometer (StateError otherwise); advances odometer.
- `record_maintenance(vehicle_id, date, odometer_km, kind, cost_cents,
  plan_id=None, vendor="", notes="") -> MaintenanceRecord`: monotonic
  odometer; if plan_id given it must belong to the vehicle and its
  last_done_date/km advance to this record (never backwards).
- `record_fuel(vehicle_id, date, odometer_km, volume_ml, cost_cents,
  driver_id=None, full_tank=False, notes="") -> FuelLog`: monotonic
  odometer; driver if given must exist.
- `plan_due(plan, vehicle, today) -> dict` with keys `due_date`
  (str or ""), `due_km` (int or None), `status` in
  {"ok","due_soon","overdue","unknown"}, `days_left` (int or None),
  `km_left` (int or None). Baseline: last_done_date/km, falling back
  to vehicle purchase_date / 0 km when unset; if no baseline for a
  dimension, that dimension is unknown. overdue: today > due_date or
  odometer > due_km. due_soon: within 14 days or 500 km. unknown only
  when neither dimension can be computed.
- `due_report(today) -> list[dict]`: every active plan on a
  non-retired vehicle with plan_due fields plus vehicle plate and
  kind, sorted overdue first, then due_soon, ok, unknown; ties by
  days_left/km_left ascending (None last).
- `licence_alerts(today, within_days=60) -> list[dict]`: active
  drivers whose licence_expiry is set and <= today+within_days,
  with days_left (negative = expired), sorted by expiry.
- `fuel_efficiency(vehicle_id) -> dict`: full-tank to full-tank
  method: sum volume of fills after the first full tank up to and
  including the last full tank, over odometer distance between those
  full tanks. Keys: `fills`, `distance_km`, `volume_ml`,
  `ml_per_100km` (int, rounded half-up, or None when distance 0 or
  fewer than 2 full tanks), `cost_cents` (fuel cost in window).
- `vehicle_costs(vehicle_id, start_date="", end_date="") -> dict`:
  keys fuel_cents, maintenance_cents, expenses_cents, total_cents,
  expense_by_category (dict), distance_km (max-min odometer across
  fuel+maintenance in range, 0 if fewer than 2 readings),
  cents_per_km (int half-up or None).
- `dashboard(today) -> dict`: counts, overdue_plans, due_soon_plans,
  licence_alerts count, total_fuel_cents, total_maintenance_cents,
  total_expenses_cents, vehicles_in_maintenance.
- `seed_demo() -> dict`: fictional labelled demo data (plates like
  "DEMO-101"), idempotent: if any vehicle exists, returns
  {"seeded": False, ...counts}; else creates 3 vehicles, 3 drivers,
  assignments, plans (one overdue, one due soon), fuel logs with two
  full tanks, maintenance and expenses; returns {"seeded": True, ...}.

### `reports.py`
Markdown reports, all user text escaped (pipe, backslash, newline,
leading `#`/`>`/`-`, HTML angle brackets):
`dashboard_report(service, today)`, `due_report_md(service, today)`,
`vehicle_report(service, vehicle_id, today)`,
`fleet_costs_report(service, start_date="", end_date="")`,
`licence_report(service, today)`. Money via format_cents, volumes via
format_litres. Reports state "generated locally" and never send data.

### `io_csv.py`
CSV export/import for vehicles, drivers, fuel logs, maintenance
records. Exact headers:
- vehicles: `plate,make,model,year,fuel_type,status,odometer_km,purchase_date,purchase_cents,notes`
- drivers: `name,licence_number,licence_category,licence_expiry,email,phone,active,notes`
- fuel: `plate,date,odometer_km,volume_ml,cost_cents,full_tank,notes`
- maintenance: `plate,date,odometer_km,kind,cost_cents,vendor,notes`
Export: formula-injection guard (prefix `'` when cell starts with
`= + - @ \t \r`), proper quoting. Import: bounded (max 5 MB input,
max 10_000 rows), exact header check, row-level errors collected,
good rows import, returns `{"imported": n, "errors": [{"row": i,
"error": msg}]}`; import goes through the service layer so all rules
(monotonic odometer, uniqueness) apply; guard prefix stripped on
import for exact round-trip. Functions:
`export_vehicles_csv(store) -> str`, `import_vehicles_csv(service, text)`,
and the same pattern for drivers/fuel/maintenance.

### `web.py`
`make_server(service, host="127.0.0.1", port=8765, token=None)` and
`serve(...)`. stdlib http.server, ThreadingHTTPServer.
- Token: if None, generate `secrets.token_urlsafe(24)`; required via
  `Authorization: Bearer <token>` header or `fleetdesk_token` cookie
  set by POST /login with the token; never accepted in URL query,
  never logged, compared with `hmac.compare_digest`.
- Host header allowlist: 127.0.0.1/localhost (with optional port)
  unless host is not loopback, in which case token is mandatory and
  Host check still applies to loopback names only... simpler: always
  require token; reject Host not in {127.0.0.1, localhost, [::1]}
  unless env `FLEETDESK_ALLOW_ANY_HOST=1`.
- CSRF: cookie-authenticated POSTs require `X-CSRF-Token` header or
  form field equal to HMAC of session token; Bearer-authenticated
  POSTs exempt. All responses: `X-Content-Type-Options: nosniff`,
  `Cache-Control: no-store`, CSP `default-src 'none'; style-src
  'unsafe-inline'; form-action 'self'`.
- Routes: GET `/` dashboard HTML, GET `/api/dashboard` JSON,
  GET `/api/vehicles`, GET `/api/due`, POST `/api/vehicles`,
  POST `/api/fuel`, POST `/api/maintenance`, POST `/api/expenses`,
  GET `/reports/due.md`, POST `/login`, POST `/logout`.
  JSON bodies bounded to 64 KB, strict field types, errors as
  `{"error": msg}` with 400/401/403/404/409 mapping
  (Validation 400, Auth 401, CSRF 403, NotFound 404, Conflict/State 409).
- All HTML output escaped with html.escape.

### `cli.py`
`main(argv=None) -> int`, argparse, `--db PATH` global (default
`fleetdesk.db`), subcommands: `init`, `demo`, `vehicle-add`,
`vehicle-list`, `vehicle-status`, `driver-add`, `driver-list`,
`assign`, `unassign`, `plan-add`, `plan-list`, `maintenance-add`,
`fuel-add`, `expense-add`, `due`, `licences`, `dashboard`,
`report` (kinds: dashboard/due/costs/licences/vehicle),
`export`/`import` (kind + file), `serve` (`--host --port`, token from
env `FLEETDESK_TOKEN` or generated and printed once to stderr).
Exit 0 success, 2 on FleetDeskError with message to stderr.
`--today YYYY-MM-DD` where relevant for deterministic reports.

## Packaging
pyproject (setuptools, src layout, script `fleetdesk`), Dockerfile
(non-root, token required via env for non-loopback), Makefile
(test/demo/serve), GitHub Actions CI (3.11/3.12), .gitignore,
.dockerignore, examples/demo-data.json (fictional), README.md,
docs/PRD.md, ARCHITECTURE.md, SECURITY.md, USER_GUIDE.md, MEETING.md,
REPORT.md. English only everywhere.
