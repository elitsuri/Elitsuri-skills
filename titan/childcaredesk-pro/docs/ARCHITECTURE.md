# ChildcareDesk Pro — Architecture

## Overview

ChildcareDesk Pro is a single-process, local-first Python application.
One SQLite file holds all state. Two thin interfaces — a CLI and a
local web server — sit on top of a shared service layer, so business
rules exist exactly once.

```text
CLI (cli.py) ──────┐
                   ├──> services.py ──> domain.py (pure validation/math)
Web (web.py) ──────┤         │
                   │         v
Reports (reports.py)     store.py ──> SQLite file (WAL, FK on)
CSV (io_csv.py) ───┘
```

- Python 3.11+ standard library only; zero runtime dependencies.
- Money is integer cents everywhere; floats never represent money.
- Dates `YYYY-MM-DD`, times 24-hour `HH:MM`, periods `YYYY-MM`.
- All documentation and code comments in English.

## Package layout

`src/childcaredesk/` (setuptools src layout, console script
`childcaredesk`):

| Module | Responsibility |
| --- | --- |
| `errors.py` | `ChildcareDeskError` base; `ValidationError`, `NotFoundError`, `ConflictError` |
| `domain.py` | Pure validation and arithmetic; no database access |
| `store.py` | SQLite connection, schema, transactions |
| `services.py` | All write operations and business rules |
| `reports.py` | Read-only aggregated reports |
| `io_csv.py` | CSV export/import for every table |
| `cli.py` | Argument parsing and terminal output |
| `web.py` | Token-protected local HTTP interface |
| `__init__.py`, `__main__.py` | Package marker; `python -m childcaredesk` entry |

## Domain layer (`domain.py`)

Pure functions that raise `ValidationError`: strict money parsing
(string only, at most 2 decimals, no separators/exponents/bools/
floats, capped at `MAX_CENTS = 10**12`), cent formatting, strict ISO
date/period/time validation, text/email/int/bool/choice validation,
basis-point percentages with round-half-up, date arithmetic,
completed-months age calculation, period bounds, and document expiry
state (`expired` / `expiring` / `ok`). Controlled vocabularies
(statuses, roles, charge kinds, payment methods, severities, etc.)
are module constants shared by services, reports, and interfaces.

Keeping this layer pure makes the trickiest rules — money parsing,
age in months, rounding — unit-testable without a database.

## Storage layer (`store.py`)

- `sqlite3` with `isolation_level=None` (explicit transaction
  control), `Row` factory, `check_same_thread=False`, and a re-entrant
  lock so the threaded web server can share one `Store` safely.
- `transaction()` context manager: `BEGIN IMMEDIATE` for the
  outermost block, savepoints for nesting, rollback on exception.
  `BEGIN IMMEDIATE` takes the write lock up front, which is what
  makes check-then-write rules (capacity, duplicate tuition,
  overpayment) race-safe.
- Foreign keys ON; WAL journal mode for file databases.
  `SCHEMA_VERSION = 1`.
- Tables: `settings`, `"groups"` (quoted everywhere), `staff`,
  `group_staff`, `guardians`, `children`, `child_guardians`,
  `tuition_plans`, `child_plans`, `attendance`, `charges`,
  `payments`, `waitlist`, `incidents`, `documents`, `daily_notes`.
- Defense in depth: CHECK constraints mirror domain rules (capacity
  > 0, paid <= total, end_date >= start_date, 0/1 flags), UNIQUE
  constraints cover names, child+date attendance, child+guardian
  links, and child+date daily notes, and a partial unique index
  allows only one non-voided tuition charge per child and period.

## Service layer (`services.py`)

Every function takes `store` first, validates through `domain`,
runs inside `store.transaction()`, returns plain dicts/lists, raises
`NotFoundError` for missing ids and `ConflictError` for rule
conflicts. Key invariants enforced here:

- Enrollment: status, active group, age-in-months window, capacity —
  all checked inside the transaction; waitlist rows auto-accepted.
- One primary guardian per child (setting a new one clears the old).
- No overlapping staff assignments or child tuition plans.
- Attendance shape rules (present needs check-in; absent/sick/
  vacation forbid it); check-out only to a pickup-authorized linked
  guardian, after check-in.
- Late fee = `ceil(late_minutes / 15) * fee_per_15min`, once per
  attendance date.
- Billing: tax on (amount − discount); discount ≤ amount; tuition
  requires a period and is unique per child+period; monthly
  generation is idempotent with sibling discounts ordered by child
  id among children sharing a primary guardian; payments cannot
  exceed the balance; void rules for charges and payments.
- Waitlist: one open row per child; offer/decline/expire/promote
  lifecycle reusing enrollment rules.
- `load_demo` refuses a non-empty database and inserts fictional
  data only.

## Reports (`reports.py`)

Pure read functions returning dicts/lists with money in cents:
dashboard, occupancy, ratio (required staff = ceil(enrolled / ratio),
counting only active staff with a covering assignment), attendance
rates in basis points, arrears with days overdue and primary-guardian
contact, billing totals by period/kind, waitlist aging, document and
certification expiry, incident counts, and the enrolled-children
roster. Reports never write.

## CSV exchange (`io_csv.py`)

`export_csv` emits header + rows ordered by id (settings by key) and
prefixes cells starting with `=`, `+`, `-`, `@`, tab, or CR with `'`
to neutralize spreadsheet formula injection. `import_csv` requires an
exact header match, inserts with explicit ids in one transaction,
and rolls back fully on any error (`ValidationError`).
`export_all` / `import_all` cover all tables in foreign-key-safe
order.

## CLI (`cli.py`)

`main(argv=None) -> int`. The global `--db` option comes **before**
the subcommand; default from `CHILDCAREDESK_DB`, else
`childcaredesk.db`. Subcommands: `init`, `demo`, `dashboard`,
`settings`, `set`, `group`, `staff`, `guardian`, `plan`, `child`,
`link-guardian`, `enroll`, `withdraw`, `assign-plan`, `assign-staff`,
`attendance`, `charge`, `bill-month`, `pay`, `waitlist`, `incident`,
`document`, `note`, `report`, `export`, `import`, `serve`. Errors
print `Error: ...` to stderr and return 1. Money prints via
`format_cents`. `serve` takes the token from `CHILDCAREDESK_TOKEN`
or generates one and prints the `?token=` URL once.

## Web layer (`web.py`)

`http.server.ThreadingHTTPServer`; default `127.0.0.1:8772`. Token
via `?token=` (sets an HttpOnly, SameSite=Strict cookie), cookie, or
`Authorization: Bearer`, compared in constant time. Host-header
allowlist for loopback binds. Strict security headers (CSP
`default-src 'none'`, nosniff, no-referrer, frame denial), HTML
escaping of all user data, HMAC-derived CSRF field on POST forms,
64 KiB request-body cap, no external resources. Pages: `/`,
`/groups`, `/children`, `/attendance`, `/charges`, `/waitlist`,
`/reports`. POST actions: check-out, record payment, generate
monthly tuition. See `SECURITY.md`.

## Packaging

- `pyproject.toml`: setuptools, src layout, console script, no
  runtime dependencies.
- Windows zip: `install.bat` (venv + install), `run.bat` (start web
  UI), `build-exe.bat` (PyInstaller executable), English README.
- `Dockerfile`: `python:3.11-slim`, non-root user, `/data` volume,
  token via `CHILDCAREDESK_TOKEN`.
- `Makefile`: install / test / demo / dashboard / serve / clean.

## Design decisions

1. **Stdlib only** — install never breaks because a package index is
   unreachable; the executable build stays small.
2. **Integer cents + basis points** — billing arithmetic is exact and
   auditable; percentages round half-up in one place.
3. **Rules in services, backstops in schema** — friendly errors from
   the service layer, hard guarantees from constraints even if a
   future interface forgets a check.
4. **Local-first** — child data is sensitive; the safest network
   posture is no network. The web UI is a convenience on loopback,
   not a hosted service.
5. **Operations tool, not advice** — ratio/capacity/expiry outputs
   reflect entered data and configured targets; regulatory compliance
   remains the center's responsibility.
