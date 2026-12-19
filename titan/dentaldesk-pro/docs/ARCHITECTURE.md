# DentalDesk Pro - Architecture

## 1. Overview

DentalDesk Pro is a single-process Python application with three layers
over one SQLite file. The CLI and the web dashboard are thin adapters;
all business rules live in one service layer so the two interfaces can
never disagree about conflicts, charges, or status transitions.

```
  CLI (dentaldesk)          Web dashboard (serve)
        |                          |
        +------------+-------------+
                     v
              Service layer
     (validation, transactions, reports)
                     |
                     v
              SQLite database
        (one file, DENTALDESK_DB)
```

Runtime dependencies: Python >= 3.11 standard library only
(`sqlite3`, `argparse`, `http.server`, `csv`, `json`, `secrets`,
`datetime`). Nothing to vendor, nothing phoning home.

## 2. Package layout

```
src/dentaldesk/
  __init__.py      version and public exports
  __main__.py      python -m dentaldesk entry point
  errors.py        ValidationError / NotFoundError / ConflictError
  domain.py        pure validation: money, FDI teeth, surfaces, dates
  store.py         SQLite connection, schema, migrations, transactions
  services.py      business operations (patients, appointments,
                   plans, lab, supplies, billing, recalls, demo seed)
  reports.py       dashboard, arrears, workload, revenue, recalls
  io_csv.py        CSV export/import (one file per table)
  cli.py           argparse command tree, main_entry()
  web.py           http.server dashboard, token auth, sessions
tests/             pytest suite mirroring the modules
examples/          fictional demo-data.json
docs/              this documentation set
```

The service layer is the only write path and the only layer that
enforces business invariants; the CLI and web layers validate shape
and format output.

## 3. Data model

Tables: `patients`, `dentists`, `appointments`, `treatment_plans`,
`plan_items`, `visits`, `lab_orders`, `supplies`, `supply_movements`,
`charges`, `payments`, `recalls`.

Key design choices:

- **Integer cents** for every money column (`price_cents`,
  `amount_cents`). No floats anywhere near money.
- **Foreign keys on** (`PRAGMA foreign_keys = ON`) and `CHECK`
  constraints for status enums and non-negative quantities, so the
  database itself rejects states the service layer should never write.
- **Append-only history** where audit matters: `supply_movements`
  (every stock change with reason) and voided charges (status flip
  with reason, never delete).
- **Link, do not copy**: a charge created from a plan item stores
  `plan_item_id`; the item stores `charge_id`. Either side can be
  traced to the other for audit.
- **Timestamps** stored as ISO-8601 text (`YYYY-MM-DDTHH:MM:SS`),
  dates as `YYYY-MM-DD`. Lexicographic order equals chronological
  order, which keeps range queries and reports simple and correct.
- Schema creation is idempotent (`CREATE TABLE IF NOT EXISTS`) so
  `init` is safe to re-run. Opening an older database migrates it in
  place: charge audit columns are added, an appointments table whose
  CHECK predates `confirmed` is rebuilt with a foreign-key check,
  and duplicate pending recalls are de-duplicated before the partial
  unique index is created. The database file is owner-only (0600).

## 4. Transaction and concurrency model

- Each mutating service operation runs in a single
  `BEGIN IMMEDIATE` transaction (`store.transaction()`; nested calls
  use savepoints), including multi-row effects such as completing a
  plan item (charge insert + item update + possible plan completion)
  and supply adjustment (quantity update + movement insert). Either
  all of it lands or none of it does.
- All reads and state checks for a mutation happen inside that
  transaction, and status transitions use conditional updates
  (`UPDATE ... WHERE status = <expected>`) with rowcount checks, so
  concurrent writers cannot double-charge, resurrect a terminal
  state, or overwrite each other's transition.
- Conflict checking for appointments happens inside the same
  transaction as the insert, closing the check-then-insert race for
  the single-machine deployment this product targets.
- SQLite is opened with a busy timeout so a CLI command and the web
  server can share the file for the light concurrency of one small
  practice. This is explicitly not a multi-site design; see PRD
  non-goals.

## 5. CLI design

`argparse` with one subparser per command (see README table).
`main_entry()` is the console-script target declared in
`pyproject.toml`; `python -m dentaldesk` works via `__main__`. The
CLI parses and formats only: it converts amount strings to cents via
`domain.py`, calls one service/report function, prints a compact
human-readable result (or JSON with `--json`, with control
characters sanitized), and maps every expected error - including
usage errors and refused `serve` binds - to exit code 2 with an
`error: ...` message on stderr.

## 6. Web design

- `http.server.ThreadingHTTPServer` with a single request handler;
  no framework. Routing is a small explicit table of GET pages and
  POST actions.
- Auth: `DENTALDESK_TOKEN` (used exactly as set, never stripped)
  compared in constant time; successful login creates a random
  server-side session with a 24-hour expiry, sent as an `HttpOnly`,
  `SameSite=Strict` cookie holding only the session id. Logout
  revokes the session server-side; restart drops all sessions.
  Bearer-token auth is also accepted.
- Non-loopback bind without a token - or with a token shorter than
  16 characters - is refused before the socket opens (see
  SECURITY.md). Loopback without a token is allowed for
  single-machine convenience.
- Every POST requires a CSRF token: per-session for cookie
  sessions, a server-level token fetched from a form page for
  bearer/no-token requests, and a pre-login cookie-plus-token pair
  for the login POST. Host headers are allow-listed (loopback, bind
  host, IP literals when a token is set, `DENTALDESK_ALLOWED_HOSTS`);
  duplicate/malformed Content-Length is rejected and responses sent
  before the body is consumed close the connection.
- Pages are dashboard, patients, appointments, arrears, and recalls
  (lists capped at 200 rows with a truncation note). Actions are add
  patient, book appointment (never creates a charge; no fee field),
  record payment, and logout. Database work is funnelled through one
  bounded-queue worker thread so the SQLite connection stays on its
  creating thread; timed-out jobs are cancelled, never run late.
- Output escaping via `html.escape` on every interpolated value.
  Templates are plain string building in `web.py`; there is no
  template engine dependency.
- The web layer holds no business rules of its own. It renders
  `reports.py` results and posts to `services.py`.

## 7. Reports

Reports are read-only aggregations in `reports.py` (dashboard,
arrears, recalls due, dentist workload, monthly revenue, lab due,
plan progress). They fetch whole tables and aggregate in Python -
deliberate and documented at single-practice scale - over the same
tables the service layer writes, so reports reconcile with the
underlying records by construction. Revenue groups non-voided
charges by charge month and payments by payment month, reporting
charged, paid, and net per month.

## 8. CSV import/export

`io_csv.py` exports one CSV per table (all twelve, including
`supply_movements`) into a directory, read in one snapshot
transaction and written atomically per file, refusing symlinked
targets. Import reads a directory, validates headers and every cell
against the domain rules plus cross-row checks, and inserts
parents-first inside one transaction with a final foreign-key
check; any bad row rolls everything back and reports the file and
row. Without `--replace`, target tables must be empty (checked
inside the transaction) and missing files are skipped; with
`--replace`, all files are required and existing data is cleared
and reloaded in the same transaction. Import never merges or
updates individual existing rows.

## 9. Demo data

`DentalService.seed_demo` seeds a fictional clinic through the same
service functions
used in production (so demo data obeys every rule, including
conflict checks and auto-charges) and refuses to run if patients
already exist. `examples/demo-data.json` mirrors the seed shape for
documentation and external tooling.

## 10. Testing strategy

Pytest, `pythonpath = src`, `testpaths = tests` (see pyproject).
Tests use temporary database files and cover: appointment conflicts
(including touching intervals, cancelled slots, and confirmed
appointments), FDI/surface validation (including deciduous teeth),
plan gating and item completion creating exactly one charge
(including a concurrent double-completion race), void protection
and audit reasons, lab status order and cancellation, supply
movement logging and negative-stock rejection, recall replacement
and completion intervals, balance/arrears/credit arithmetic in
cents, CSV round-trip, domain validation, symlink refusal and
rollback, old-schema migration, demo seeding guard, and the web
token/bind/Host/session/CSRF rules. Business-rule tests call the
service layer directly; CLI tests assert exit codes and output;
`tests/test_regressions.py` pins the review findings.

## 11. Deployment shapes

1. **pip install .** on the clinic machine; CLI plus optional
   loopback/LAN dashboard. Database file wherever `DENTALDESK_DB`
   points; back it up with the rest of the machine.
2. **Docker**: `python:3.12-slim`, non-root user, `/data` volume for
   the database, port 8765, token supplied by environment. See
   Dockerfile and SECURITY.md.

## 12. Deliberate limitations

Single machine, single database file, English UI, no patient-facing
messaging, no insurance workflows, no imaging. Each limitation keeps
the install, audit, and backup story trivial for the target practice;
the PRD lists them so buyers can judge fit before adopting.
