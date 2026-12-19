# GarageDesk Pro - Architecture

Python 3.11+ standard library only. SQLite storage in a single file.
No runtime dependencies, no network calls, no telemetry.

## Modules

- `errors` - exception hierarchy (Validation/NotFound/Conflict/State).
- `domain` - pure validators and math: money parsing to integer
  cents, dates/datetimes, plates, enums, state-transition tables,
  tax rounding (round-half-up on integer cents).
- `store` - SQLite wrapper: schema with CHECK constraints mirroring
  the domain enums, foreign keys, WAL, `BEGIN IMMEDIATE`
  transactions with nested savepoints, dict rows.
- `services` - all business rules: customers, vehicles, mechanics,
  bays, parts/stock, appointments, work orders, estimates, billing,
  payments, warranties, service records, demo data. Conflict and
  stock checks run inside the write transaction.
- `reports` - read-only aggregations (dashboard, pipeline, workload,
  bay utilization, revenue, arrears, parts, statements, history).
- `io_csv` - CSV export/import for every table; formula-injection
  guard on export is reversible on import; import is atomic.
- `cli` - argparse command line; global `--db` before the subcommand.
- `web` - local HTTP interface (http.server), token auth, CSRF,
  security headers; see SECURITY.md.

## Key invariants

- Money is integer cents; quantities are integer milli-units
  (1.5 labor hours = 1500). Line totals round half-up once.
- One non-void charge per work order (partial unique index).
- Part stock never goes negative; every change writes a
  stock_movements audit row in the same transaction.
- Appointment overlap uses half-open intervals per mechanic, bay,
  and vehicle; back-to-back bookings are allowed.
- Work-order, appointment, and estimate status changes follow the
  transition tables in `domain`; terminal states are final.
- Vehicle odometer never decreases through the service layer.
- Payments never exceed the charge balance; charge status is always
  derived from non-void payments.

## Data flow

CLI/web -> services (validation + transactions) -> store (SQLite).
Reports and CSV read through the same store. The web layer holds no
business rules of its own; it calls services and escapes all output.
