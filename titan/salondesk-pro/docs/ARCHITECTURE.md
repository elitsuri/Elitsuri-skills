# SalonDesk Pro - Architecture

## Overview

SalonDesk Pro is a single Python package (`salondesk`, under `src/`)
using only the standard library, storing everything in one SQLite
file. The CLI and the web dashboard are two thin front ends over one
domain core, so a rule enforced for one is enforced for both.

```
salondesk --db salon.db <command>        Browser -> http://127.0.0.1:8765/
            |                                          |
          cli.py                                     web.py
            |                                          |
            +-----------> services / reports <-----------+
                            (rules, money, reports)
                                   |
                               store.py
                                   |
                            salon.db (SQLite)
```

## Modules

- `salondesk/__init__.py` and `salondesk/__main__.py` - package
  marker/version and `python -m salondesk` entry.
- `salondesk/domain.py` - pure validation and money helpers:
  integer cents, basis-point percentages (1800 bp = 18% VAT),
  round-half-up VAT computation, date/datetime parsing. No floats
  cross this module's boundary.
- `salondesk/errors.py` - the domain exception types front ends
  translate into error messages and exit codes.
- `salondesk/store.py` - the SQLite layer: schema creation
  (idempotent), foreign keys on, WAL journal mode, 5-second busy
  timeout, and the transaction context manager (`BEGIN IMMEDIATE`
  under a re-entrant lock).
- `salondesk/services.py` - the domain service (`SalonService`).
  Every operation from `docs/SPEC.md` - booking, completion,
  packages, stock, charges, payments, gift cards, waitlist,
  expenses, and the fictional idempotent demo seed (`seed_demo`) -
  is a method here that validates, writes inside one transaction,
  and returns plain data.
- `salondesk/reports.py` - read-only reports: dashboard, schedule,
  arrears with ageing, stylist commissions, monthly revenue,
  client statement, low stock, package balances.
- `salondesk/io_csv.py` - per-table CSV export/import and whole-
  database JSON snapshot export/import, with a table/column
  whitelist and spreadsheet-formula neutralisation on CSV export.
- `salondesk/cli.py` - argument parsing (`argparse`), the global
  `--db` option before the subcommand, one handler per subcommand,
  and text formatting. No business rules of its own. Entry point:
  `salondesk.cli:main`.
- `salondesk/web.py` - the local dashboard on `http.server`:
  token authentication (HMAC session cookie or Bearer header),
  HMAC-derived CSRF tokens, security headers, Host validation on
  loopback binds, and HTML rendering with escaping. It calls the
  same service and report functions as the CLI and never writes
  SQL directly.

Tests live under `tests/` and run with the standard-library
`unittest` runner (`make test`); they exercise the core invariants,
money math, transfer round-trips, and web auth/CSRF behaviour
against temporary databases.

## Data flow

1. A front end (CLI flags or a web form) collects raw input.
2. The service layer validates types, ranges, and references, then checks
   the invariants that apply (conflicts, stock, overpay, package
   sessions, gift-card balance).
3. All writes for one operation happen in a single SQLite
   transaction (`BEGIN IMMEDIATE` for mutations), so concurrent
   CLI and dashboard use cannot interleave halfway through a sale
   or a booking. A refused operation rolls back completely.
4. Reports are read-only queries over the same tables; derived
   figures (remaining sessions, outstanding amounts, arrears) are
   computed from source rows, never stored redundantly, so they
   cannot drift.

## Transactions and locking

- SQLite runs in WAL mode where available, with
  `PRAGMA foreign_keys = ON` and a busy timeout of several seconds,
  so the dashboard and a CLI command can share one database file
  safely for a single salon's workload.
- Every mutation uses `BEGIN IMMEDIATE`, taking the write lock
  before reading the rows it is about to check (for example the
  overlapping appointments or the current stock). This closes the
  classic check-then-write race: two simultaneous bookings for the
  same stylist cannot both pass the conflict check.
- Imports validate the entire payload first, then replace or load
  data in one transaction. A failed import leaves the database
  byte-for-byte as it was.

## SQLite schema summary

One table per entity in `docs/SPEC.md`: `clients`, `stylists`,
`services`, `stations`, `appointments`, `packages`, `products`,
`stock_movements`, `charges`, `payments`, `waitlist_entries`,
`gift_cards`, and `expenses`. Key points:

- Integer primary keys; `gift_cards.code` and `products.sku` are
  unique.
- Foreign keys between appointments, packages, charges, payments,
  and their owners; `ON DELETE` is restrictive by design - history
  is never cascade-deleted.
- Invariants that span rows (conflicts, stock, overpay, package
  sessions, gift-card balance) are enforced in the service layer
  inside `BEGIN IMMEDIATE` transactions, with guarded `UPDATE`
  statements (for example stock decrement only where stock
  suffices) as a second line of defence.
- Money columns are `INTEGER` cents; dates and datetimes are ISO
  text, which sorts correctly and stays human-readable in exports.
- Indexes on appointment start time, per stylist and per station
  (the conflict check), charges per client and status, payments
  per charge, and waitlist status/date.

## Why these choices

- **Standard library only** means installation is `pip install .`
  with nothing to download beyond Python itself, and the whole
  product can be audited by reading it - important for software
  that holds a client list.
- **One SQLite file** means backup is copying one file (or exporting
  a snapshot), migration is moving one file, and there is no server
  to administer.
- **Integer cents** removes an entire class of billing disputes:
  totals are exact, reproducible, and identical in the CLI, the
  dashboard, and exports.
- **A shared domain core** means the web dashboard cannot become a
  back door around conflict, stock, or overpay rules.
