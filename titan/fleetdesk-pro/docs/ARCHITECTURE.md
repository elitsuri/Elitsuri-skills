# FleetDesk Pro — Architecture

FleetDesk Pro is a layered, standard-library-only Python package
backed by a single SQLite file. The frozen contract between layers
is [SPEC.md](SPEC.md); this document explains how the pieces fit.

## Layer map

```
            CLI (cli.py)            Web UI + JSON API (web.py)
                 \                        /
                  \                      /
             reports.py   io_csv.py     /        <- adapters / output
                       \   |           /
                        services.py               <- business rules
                            |
                         store.py                 <- SQLite persistence
                            |
                        domain.py                 <- validated value objects
                        errors.py                 <- exception hierarchy
```

Dependencies point downward. `domain` and `errors` depend on
nothing; `store` depends on `domain`; `services` depends on `store`
and `domain`; the adapters (`cli`, `web`, `reports`, `io_csv`)
depend on `services`/`store`. Two adapter-to-adapter edges exist
by design: `web` imports `reports.due_report_md` to serve
`/reports/due.md`, and `cli` imports `web`, `io_csv`, and
`reports` to wire the subcommands together. No other adapter
imports another.

## Modules

### `errors.py`
One hierarchy: `FleetDeskError` with `ValidationError`,
`NotFoundError`, `ConflictError`, `StateError`, and `AuthError`.
Adapters map these to their own conventions — CLI exit code 2, HTTP
400/404/409/401 — so error semantics are defined once.

### `domain.py`
Frozen dataclasses (`Vehicle`, `Driver`, `Assignment`,
`MaintenancePlan`, `MaintenanceRecord`, `FuelLog`, `Expense`) that
validate every field in `__post_init__`: types strictly (`bool` is
not an `int`, strings never coerced), ranges (money 0..100,000,000
cents, odometer 0..10,000,000 km, volume 1..1,000,000 ml, year
1950..2100), ISO dates in 2000..2100, plate normalization, and
rejection of control and bidirectional/format characters in text.
Helpers: `validate_date`, `add_days`, `days_between`,
`normalize_plate`, `format_cents`, `format_litres`. Because objects
cannot exist in an invalid state, every layer above can trust them.

### `store.py`
SQLite persistence. Foreign keys on, WAL journaling, CHECK
constraints mirroring the domain rules (defense in depth: even a
buggy caller cannot write an out-of-range row), parameterized SQL
values (dynamic fragments are fixed strings from closed sets,
never user input), a re-entrant lock for the threaded web server,
and a `transaction()` context manager (`BEGIN IMMEDIATE`,
savepoints when nested, rollback on exception). A new database
file is pre-created mode 0600 before SQLite opens it; an existing
file is tightened to 0600 where the OS allows.
`reconcile_odometer_for_import` is the one deliberate exception to
odometer monotonicity, used only by CSV history restore. An audit table records table/record/action
only — never values — so it cannot leak personal data. `get_*`
methods raise `NotFoundError`; list methods return domain objects.

### `services.py`
`FleetDeskService` owns every business rule that spans records:

- **Assignments**: vehicle and driver must be active; overlap with
  any existing assignment of the same vehicle or driver (open-ended
  counts as infinity) raises `ConflictError`; a driver whose
  licence expires before the start date (or before the end date,
  when given) raises `StateError`.
- **Odometer monotonicity**: any record carrying a reading below the
  vehicle's current odometer raises `StateError`; a higher reading
  advances it in the same transaction.
- **Maintenance due calculation**: baseline from last-done date/km,
  falling back to purchase date / 0 km; overdue past the due point,
  due-soon within 14 days or 500 km, unknown only when neither
  dimension can be computed. A computed due date may fall after
  year 2100 (the stored-date bound) without crashing the report.
- **Licence alerts, fuel efficiency** (full-tank to full-tank in
  odometer order, so backdated fills cannot invert the window;
  half-up rounding), **vehicle costs** (category breakdown,
  distance from odometer span, cost per km), **dashboard**
  aggregates.
- **Demo seeding**: idempotent, fictional, labelled.

Thin wrappers (`create_vehicle`, `create_driver`, `create_plan`,
`record_expense`) exist so adapters and CSV import share one entry
point per operation.

### `reports.py`
Markdown rendering of dashboard, due list, licence alerts, vehicle
detail, and fleet costs. All user text is escaped (pipe, backslash,
newline, leading `#`/`>`/`-`, angle brackets, `&`, and the
autolink triggers `://`, `www.`, `@`) so stored text cannot break
or forge report structure, render as an entity, or autolink. Money and volumes go through the
domain formatters. Reports state they were generated locally.

### `io_csv.py`
CSV export/import for vehicles, drivers, fuel, and maintenance
(assignments, plans, and expenses are out of scope) with exact
headers from the spec. Export applies a spreadsheet
formula-injection guard (prefix `'` when a cell starts with
`= + - @`, tab, or CR); import strips that prefix for exact
round-trips, bounds input (5 MB, 10,000 rows), checks the header
exactly, collects row-level errors while importing good rows, and
routes every row through the service layer so all rules apply.
History rows are applied in odometer order per vehicle; when the
vehicle has no records of that kind yet, its odometer is
temporarily reconciled to the first imported reading and restored
afterwards, so an exported history restores into a fresh database
exactly while live appends keep strict monotonicity.

### `web.py`
`http.server.ThreadingHTTPServer` with token authentication
(master token via Bearer header; login exchanges it for a derived,
expiring session cookie that never contains the token; never in
the URL; constant-time comparison; a non-loopback bind without an
explicit token fails closed), per-IP login throttling, Host-header
allowlist, CSRF tokens for cookie-authenticated POSTs (Bearer
requests exempt), 64 KB JSON body bound, strict field types,
error-to-status mapping, an empty `Server` header, and security
headers on every response (`nosniff`, `no-store`, restrictive
CSP). All HTML is escaped; the due Markdown report is rendered by
`reports.due_report_md`. See [SECURITY.md](SECURITY.md).

### `cli.py`
`argparse` front end: global `--db`, one subcommand per operation,
`--today` wherever output depends on the current date. Success exits
0; `FleetDeskError`, OS, SQLite, UTF-8 decode, and value-validation
errors print `Error: ...` to stderr and exit 2 — never a traceback.
Stored text is escaped to a single line so notes cannot forge
output lines. CSV export files are created mode 0600. The `serve`
subcommand takes its token from `FLEETDESK_TOKEN` (validated for
charset/length, port 1-65535), generates one and prints it once to
stderr on a loopback bind only, and refuses a non-loopback bind
without the environment token; tokens are never CLI arguments.

### `__init__.py` / `__main__.py`
The package exports the domain objects, helpers, error hierarchy,
and `FleetDeskService` as its public API, plus `__version__`.
`python -m fleetdesk` is an alias for the `fleetdesk` command.

## Data flow examples

**Recording fuel** (`fleetdesk fuel-add ...` or `POST /api/fuel`):
adapter parses strictly typed inputs → `service.record_fuel`
checks the vehicle (and driver, if given) exists and the odometer
does not go backwards → `store.add_fuel` inserts and advances the
vehicle odometer in one transaction → adapter prints/returns the
stored record. A failure at any step leaves the database unchanged.

**Due report** (`fleetdesk due --today 2026-03-01`):
`service.due_report` loads active plans on non-retired vehicles,
computes `plan_due` per plan against the reference date, sorts
overdue → due soon → ok → unknown with nearest-first tie-breaking,
and the CLI (or `reports.due_report_md`) renders it.

## Concurrency and storage

One process owns the database at a time in normal use. Within the
process, a re-entrant lock serializes store access, so the threaded
web server is safe. SQLite WAL plus `BEGIN IMMEDIATE` transactions
keep multi-statement operations (record + odometer advance, plan
baseline advance) atomic. There is no connection pooling and no
background job: every computation happens on request, against the
reference date supplied by the caller, which keeps results
deterministic and testable.

## Packaging

`pyproject.toml` (setuptools, src layout, `fleetdesk` console
script, zero dependencies), a non-root `Dockerfile` with the
database on a `/data` volume, a `Makefile` (`test`/`demo`/`serve`/
`clean`), and GitHub Actions CI running the unittest suite on
Python 3.11 and 3.12 with no installs.
