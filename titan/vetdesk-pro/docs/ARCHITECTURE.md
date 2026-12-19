# VetDesk Pro — Architecture

## Overview

VetDesk Pro is a layered, standard-library-only Python package backed by a
single SQLite file. There is no build step, no dependency installation and
no network service of its own; the optional web UI is a loopback HTTP server
from `http.server`.

```
CLI (cli.py) ──┐
Web (web.py) ──┼──> services.py ──> store.py ──> SQLite file
CSV (io_csv) ──┘    reports.py ───┘        ▲
                    domain.py (validation, money, dates)
                    errors.py (VetDeskError hierarchy)
```

## Modules

| Module | Responsibility |
|---|---|
| `errors.py` | `VetDeskError`, `ValidationError`, `NotFoundError`, `ConflictError`. |
| `domain.py` | Pure validation and value logic: choices (species, roles, statuses, vaccines, payment methods), text/money/date/datetime validators, `format_cents`, `parse_money_to_cents`, appointment transition table, overlap test, CSV formula guard. No I/O. |
| `store.py` | `Store(path)` context manager owning the SQLite connection: schema creation/migration, parameterized queries, list/get/insert/update primitives, `pet_balance_cents`. |
| `services.py` | Business operations used by every interface: `add_owner`, `add_pet`, `book_appointment`, `set_appointment_status`, `record_payment`, `pet_detail`, `seed_demo`, etc. Enforces cross-entity rules (vet/nurse booking, double-booking, transitions). |
| `reports.py` | Read-only aggregations: `dashboard`, `schedule`, `vaccination_due`, `arrears`, `low_stock`. |
| `io_csv.py` | CSV import/export with validation and formula-injection guard. |
| `cli.py` | Argument parsing and terminal output; thin wrapper over services/reports. Entry points `main` / `main_entry`. |
| `web.py` | Token-authenticated server-rendered HTML + JSON API. Imports services/reports/store lazily inside handlers, so the module imports standalone. |
| `__main__.py` | `python -m vetdesk` support. |

## Data flow

1. An interface (CLI/web/CSV) collects raw input.
2. `services` validates it through `domain` validators (types, choices,
   ranges, formats) before anything touches the database.
3. `store` executes parameterized SQL inside a transaction; a failure rolls
   back, so a rejected booking or payment never leaves partial rows.
4. Reports read through `store` and return plain dicts/lists that both the
   CLI and web layers render without further queries.

## Transactions and concurrency

- Writes run in SQLite transactions. Seeding demo data is
  all-or-nothing (one transaction). CSV import is per-row: each row
  runs in its own transaction, bad rows are collected as errors, and
  good rows stay imported (a seekable oversized file is pre-checked
  and imports nothing). Uniqueness and state checks (microchip,
  supply name, appointment transitions, charge voiding, booking)
  re-read inside the same transaction as the write, backed by unique
  indexes where applicable, so concurrent writers cannot both win.
- The web server is threaded (`ThreadingHTTPServer`) but opens a **fresh
  `Store` per request** and closes it afterwards, so no connection is shared
  across threads. SQLite's own locking serializes writers; the workload is a
  single front desk, so this is deliberately simple.
- Foreign keys are enforced; referencing a missing owner/pet/vet is a
  `NotFoundError`, not a dangling row.

## Money and dates

Money is integer cents in the database, in services and in the JSON API;
formatting happens only at display time (`format_cents`). Dates/datetimes
are stored as ISO strings, which sort correctly and stay human-readable in
the raw database — the clinic's data remains inspectable with any SQLite
tool, by design.

## Testing

`pytest` (declared as the `dev` optional dependency in
`pyproject.toml`; `pip install ".[dev]"`, then `make test`) with
`pythonpath = src`. Tests cover domain
validation, store persistence, service rules (conflicts, transitions,
balances), reports, CSV round-trips and the web layer over real HTTP on an
ephemeral port (auth, CSRF, host check, escaping, limits, headers).
