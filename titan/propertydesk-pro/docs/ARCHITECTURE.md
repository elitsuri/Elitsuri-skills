# PropertyDesk Pro — Architecture

Version 1.0.0. Python 3.11+ standard library only; one SQLite file.

## Overview

PropertyDesk Pro is a layered, local-first application. Interfaces
(CLI, web, CSV) are thin adapters; all business rules live in one
service layer; all persistence lives in one store layer; all value
validation lives in the domain layer. Every layer depends only on
the layers below it:

```
cli.py ──────┐
web.py ──────┼──> services.py ──> store.py ──> SQLite file
io_csv.py ───┘         │              │
reports.py ────────────┘              │
                       domain.py <────┘   (validation, value objects)
                       errors.py          (typed failures)
```

## Modules

| Module | Responsibility |
| --- | --- |
| `errors.py` | Typed exception hierarchy: `PropertyDeskError` base; `ValidationError`, `NotFoundError`, `StateError`, `ConflictError` (subclass of `StateError`). Every domain/service failure raises one of these. |
| `domain.py` | Frozen dataclasses (`Property`, `Unit`, `Tenant`, `Lease`, `Payment`, `MaintenanceRequest`, `Expense`) that validate on construction, plus shared validators (`validate_text`, `validate_cents`, `validate_date`, `validate_period`, `validate_choice`, `validate_id`), `format_cents`, and period arithmetic (`add_months`, `iter_periods`, `period_of`, `days_between`). |
| `store.py` | SQLite persistence: schema, transactions, parameterized SQL only, row-to-dataclass mapping, uniqueness/FK error translation. |
| `services.py` | `PropertyService`: every business rule (lease activation/overlap, payment period rules, balances, arrears, expiry, vacancy, maintenance transitions, expense ownership, P&L, dashboard, demo seed). |
| `reports.py` | Pure functions from service results to Markdown strings, with table-cell escaping. |
| `io_csv.py` | CSV export/import for properties, units, tenants, payments: exact headers, formula-injection guards, bounds, row-level errors. |
| `web.py` | Token-authenticated HTTP server: dashboard page, login, JSON API, CSRF and security headers. |
| `cli.py` | Argument parsing, `key=value` output, exit codes; no business rules. |
| `__init__.py` | Public API re-exports and `__version__`. |
| `__main__.py` | `python -m propertydesk` entry point. |

## Data model

Tables: `properties`, `units`, `tenants`, `leases`, `payments`,
`maintenance_requests`, `expenses`. Foreign keys reference parent
rows; `units(property_id, label)` is unique; indexes cover foreign
keys plus `leases(unit_id, status)` and `payments(lease_id)`.

Conventions enforced at every boundary:

- **Money is integer cents** (`*_cents`), bounded `0..10**12`;
  rent, payment, and expense amounts must be positive where the
  contract states. Floats never carry money. Formatting
  (`123456 -> "1234.56"`, no currency symbol) happens only when
  displaying.
- **Dates** are ISO `YYYY-MM-DD` strings validated as real calendar
  dates, years 2000–2100. **Periods** are `YYYY-MM`, month 01–12.
  ISO strings sort chronologically, so range checks are string
  comparisons after validation.
- **Strings** are stripped, length-bounded (200 chars; 1000 for
  notes/descriptions/addresses), and control characters are
  rejected, which keeps terminal and Markdown output unforgeable.
- **IDs** are positive ints; booleans are never accepted as ints
  (`type(x) is int` checks), which matters at the JSON boundary.
- Unsaved dataclasses carry `id=0`; the store assigns real ids.

## Store layer

`Store(path)` opens SQLite in WAL mode with `foreign_keys=ON` and a
busy timeout, and is a context manager. `init_schema()` is
idempotent. All writes run inside transactions; all SQL is
parameterized. `Store.transaction()` is a re-entrant
`BEGIN IMMEDIATE` block: service rules that check then write
(lease overlap + insert + unit status, maintenance transitions,
demo seeding, CSV/web create + status) run inside it, so they are
atomic against other connections and processes, not just threads
sharing one store. Missing rows raise `NotFoundError`, unique
violations raise `ConflictError`, and parent-existence checks turn
foreign-key failures into `ValidationError`/`NotFoundError` — raw
`sqlite3` errors never leak upward.

## Service layer rules

- **Lease creation/activation:** unit and tenant must exist; tenant
  and the unit's property must be active. When activating, no other
  active lease on the unit may overlap `[start_on, end_on]`
  inclusive (`ConflictError`), and the unit must not be in
  maintenance; activation sets the unit occupied. Drafts skip the
  overlap and unit-status checks.
- **Lease end/terminate:** from active or draft; ending an active
  lease returns the unit to vacant unless another active lease
  covers it or it is in maintenance; ending a draft never touches
  unit status. Vacancy counts units by stored status.
- **Payments:** lease must exist and not be draft; the period
  defaults to the paid month and must lie within the lease's
  start..end periods. Overpayment is allowed (credit balance).
- **Rent schedule:** one full monthly charge per period from start
  month to end month, due on `rent_due_day` (1–28, valid in every
  month), clamped into `[start_on, end_on]` so no charge is due
  outside the term. Partial months are not prorated, and
  ended/terminated leases accrue to the contractual `end_on`.
- **Balance:** expected = charges due on or before `as_of`; paid =
  payments made on or before `as_of`; arrears =
  `max(0, expected - paid)`.
- **Arrears / expiring / vacancy / dashboard:** aggregations over
  the same primitives, sorted deterministically (arrears descending;
  expiry by end date; open maintenance urgent first, then oldest).
  Balances are recomputed per request by scanning leases and their
  payments — fine for small-landlord portfolios (hundreds to a few
  thousand leases), not aimed at tens of thousands of leases.
- **Maintenance transitions:** open → in progress → resolved →
  closed, plus open → resolved; closed is terminal; resolving
  requires a resolution date on/after the reported date.
- **Expenses:** property must exist; a unit-tagged expense must
  belong to that property.
- **P&L:** rent collected by payment period, expenses by incurred
  period, maintenance by resolved period, all inclusive ranges.
- **Demo seed:** fictional DEMO-prefixed data with fixed 2026 dates
  (2 properties, 4 units, 3 tenants, 3 active leases — one in
  arrears as of the fixed demo date — payments, maintenance,
  expenses). Refuses (`StateError`) if any property already exists.

## Interfaces

### CLI

`main(argv=None) -> int`. Global `--db` (default `propertydesk.db`)
precedes the subcommand. Money flags are integer cents; date flags
are `YYYY-MM-DD`; `--as-of` makes date-dependent commands
deterministic. Lists and summaries print `key=value` lines (money
shown formatted and as raw cents); reports print Markdown. Exit
codes: 0 success, 1 domain/file error (`error: ...` on stderr),
2 argparse usage error. Stored text is escaped to one line on
output so it cannot forge extra lines.

### CSV

Entities: properties, units, tenants, payments, each with an exact
header. Export prefixes cells starting with `= + - @`, tab, or CR
with an apostrophe (spreadsheet formula-injection guard); import
strips that apostrophe only where it guards such a cell, so
round-trips are exact. Import bounds input size (5 MiB) and rows
(10,000), parses integers strictly, collects per-row errors while
importing valid rows, ignores file ids for properties/tenants
(new ids assigned), and treats `units.property_id` /
`payments.lease_id` as references to existing database rows.
Payments import through the same service rules as the CLI, and an
exact-duplicate payment row (same lease, amount, paid date,
period, method, reference) is a row error so re-importing a file
cannot double the money.

### Web

`serve(store_path, host='127.0.0.1', port=8765, token=None)` with a
testable `make_server(...)`. A token is required: if none is
supplied the server generates one and prints it once to stderr (the
CLI only allows that fallback on loopback binds). Authentication is
`Authorization: Bearer <token>` or a login cookie holding a
server-side session id (never the token), HttpOnly and
SameSite=Strict. The token is never accepted in a URL query and
never logged. Additional guards: Host-header allowlist, CSRF token
on cookie-authenticated POSTs, security headers (CSP
`default-src 'self'`, nosniff, frame denial, no-referrer), 1 MiB
request-body bound, strict JSON typing (booleans rejected for ints,
unknown fields rejected). Errors are JSON `{error: message}` with
400/401/403/404/409 mapping. See `docs/SECURITY.md`.

## Packaging

- `pyproject.toml`: setuptools, src layout, console script
  `propertydesk = propertydesk.cli:main`, no dependencies,
  `requires-python >=3.11`.
- `Dockerfile`: `python:3.12-slim`, non-root user, `/data` volume,
  binds `0.0.0.0` inside the container with the token required via
  `PROPERTYDESK_TOKEN`.
- `Makefile`: `test`, `demo`, `serve`, `clean` targets.
- CI: Python 3.11/3.12 matrix, byte-compile, `unittest discover`.

## Testing

`unittest`, standard library only, temporary directories, no network
except loopback web tests on ephemeral ports:

```bash
PYTHONPATH=src python3 -m unittest discover -s tests
```

Each layer has a dedicated test module (`test_domain_store.py`,
`test_services_reports.py`, `test_csv_web.py`, `test_cli.py`)
covering edge, boundary, and security cases for its area.
