# FleetDesk Pro — Release Report

Version: 1.0.0
Date: 2026-12-19
Status: **Released 2026-12-19 after QA, independent review, and fixes.**
Values below are verified results from the final run, not placeholders.

| Item | Value |
| --- | --- |
| Total tests run | 418 |
| Tests passed / failed | 418 passed / 0 failed |
| Source lines (src/fleetdesk) | 5,920 |
| Test lines (tests) | 4,262 |
| Files shipped | 30 |
| Python versions verified | 3.12 locally (CI targets 3.11 and 3.12) |
| QA outcome | Initial FAIL on one major defect (CSV export-to-import lost fuel/maintenance history below the final odometer); hand-checked money/fuel math, overlap boundaries, odometer monotonicity, and web auth/CSRF all passed |
| Independent review outcome | Initial NO-GO (2 high, 5 medium, 6 low findings); all fixed with 41 regression tests, suite green |
| Commit | Recorded in the TITAN ledger after push (this file ships inside that commit) |
| Repository | elitsuri/Elitsuri-skills, path titan/fleetdesk-pro |

## What was built

FleetDesk Pro is fleet management for small businesses, implemented
in Python 3.11+ using **only the standard library**, with SQLite
persistence in a single file.

- **Domain model** (`domain.py`, `errors.py`): validated frozen
  dataclasses for Vehicle, Driver, Assignment, MaintenancePlan,
  MaintenanceRecord, FuelLog, and Expense; integer conventions
  (cents, millilitres, kilometres, ISO dates); strict type validation
  (bool is not an int, no string coercion); control and bidi/format
  character rejection; plate normalization and uniqueness.
- **Store** (`store.py`): SQLite schema with foreign keys and CHECK
  constraints, parameterized values only, `BEGIN IMMEDIATE`
  transactions with savepoint nesting, WAL journaling, thread-safe
  sharing, audit log recording table/record/action only (never
  values), database file created mode 0600 where the OS allows.
- **Fleet service** (`services.py`): assignments with inclusive
  two-sided overlap protection (same vehicle or same driver,
  open-ended counts as infinity) and expired-licence rejection;
  odometer monotonicity enforced transactionally on every record;
  maintenance plans due by distance and/or time with
  overdue/due-soon/unknown status; licence-expiry alerts; fuel
  efficiency by the full-tank method; per-vehicle cost and
  cost-per-kilometre reporting; dashboard aggregates; fictional,
  labelled, idempotent demo seed.
- **Markdown reports** (`reports.py`): dashboard, maintenance due
  list, per-vehicle report, fleet costs, licence alerts, with full
  Markdown escaping of user-controlled text including autolinks and
  HTML entities.
- **CSV interchange** (`io_csv.py`): vehicle/driver/fuel/maintenance
  export and import with exact headers, bounded parsing, row-level
  error reporting, spreadsheet formula-injection guarding with exact
  round-trip, and history restore that reproduces fuel/maintenance
  data, totals, and efficiency in a fresh database.
- **Web UI** (`web.py`): local token-authenticated dashboard and JSON
  API; bearer token or derived expiring session cookie (never the
  raw token, never in a URL, never logged), CSRF on cookie POSTs,
  Host allowlist, login throttling, strict JSON, security headers.
  Non-loopback serving fails closed without an environment token.
- **CLI** (`cli.py`): full command surface for vehicles, drivers,
  assignments, plans, maintenance, fuel, expenses, due/licence
  reports, CSV export/import, demo seed, and serving; exit 0/2 with
  no tracebacks on user error.

## Release gate

The product shipped only after: the full test suite passed (418/418),
an independent QA pass hand-checked the money and fuel arithmetic
and exercised the CLI and web UI end to end, and an independent
reviewer's NO-GO findings (lossy CSV restore, network-exposed
generated token, plan-due crash near year 2100, CLI tracebacks, raw
token session cookie, expired-licence assignment, and low-severity
hardening/documentation items) were all fixed with regression tests
and the suite re-verified green by the product lead.
