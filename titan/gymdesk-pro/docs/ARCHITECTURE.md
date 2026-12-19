# GymDesk Pro — Architecture

Python 3.11+ standard library only. One SQLite file. The frozen
integration contract is `docs/SPEC.md`; this document describes how
the pieces fit together.

## Module map

| Module | Responsibility |
| --- | --- |
| `gymdesk.errors` | `GymDeskError` hierarchy: `ValidationError`, `NotFoundError`, `StateError`, `ConflictError`. Every domain/service failure raises one of these; sqlite errors are translated, never leaked. |
| `gymdesk.domain` | Frozen dataclasses (`Member`, `Plan`, `Trainer`, `Subscription`, `ClassSession`, `Booking`, `CheckIn`, `Payment`) that validate on construction, plus shared validators and date/period/money helpers. |
| `gymdesk.store` | SQLite persistence: WAL, foreign keys on, busy timeout, parameterized SQL only, re-entrant `BEGIN IMMEDIATE` transactions, row counts. |
| `gymdesk.services` | `GymService`: all business rules (subscription lifecycle, booking/waitlist, check-in gating, payments, arrears, expiring, utilization, inactive, revenue, dashboard, demo seed). |
| `gymdesk.reports` | Pure functions rendering Markdown reports from a service; user text is escaped inside tables. |
| `gymdesk.io_csv` | CSV export/import for members, plans, trainers, payments, with formula-injection guards and row-level errors. |
| `gymdesk.web` | Token-authenticated local web UI and JSON API on `http.server`, with session cookies, CSRF protection, and security headers. |
| `gymdesk.cli` | Argument parsing, human-readable `key=value` output, exit codes (0 success, 1 domain error, 2 usage error). |

Dependency direction is one-way: `cli`/`web`/`io_csv` adapt input and
call `services`/`store`; `services` calls `store`; `store` and
`services` depend on `domain` and `errors`; `domain` depends on
nothing but `errors`. No layer reaches around the service layer for
a write that has business rules.

## Data model

Tables: `members`, `plans`, `trainers`, `subscriptions`,
`class_sessions`, `bookings`, `checkins`, `payments`.

- `plans.name` is unique. `checkins(member_id, checked_on)` is
  unique (one check-in per member per day, enforced by the database
  as well as the service).
- `bookings(session_id, member_id)` is deliberately **not** unique in
  SQL, because cancelled rows may repeat; the service enforces one
  non-cancelled booking per member per session.
- Indexes cover foreign keys plus the hot lookups:
  `subscriptions(member_id, status)`, `bookings(session_id, status)`,
  `checkins(member_id)`, `payments(subscription_id)`.
- Money columns are integer cents. Dates are ISO `YYYY-MM-DD` text,
  periods `YYYY-MM`, times `HH:MM`; all are validated in the domain
  layer before they reach SQL, so text ordering is chronological
  ordering.

## Transactions and concurrency

Every check-then-write sequence in the service layer (subscription
creation, freeze/unfreeze, booking plus waitlist promotion,
check-in, demo seed, CSV/web create-plus-status) runs inside one
`Store.transaction()` — a re-entrant `BEGIN IMMEDIATE` block. That
serializes writers across connections, so two terminals cannot both
take the last seat in a class, both start overlapping subscriptions
for one member, or both check the same member in. Reads do not take
the write lock.

## Validation posture

Validation lives in the domain layer and is shared by CLI, web, and
CSV, so the three front doors cannot drift apart:

- Strings are stripped, length-bounded (200 chars, 1000 for notes),
  and control characters and lone surrogates are rejected with a
  clean validation error — never an encoding crash.
- Integers are strictly typed (`type(x) is int`; booleans are not
  ints) and range-bounded; money is bounded to `0..10**12` cents
  and must be positive where the contract says so.
- Dates must be real calendar dates in years 2000–2100; times are
  validated 24-hour `HH:MM`.

The CLI adds its own strict integer parsing (digit-count bounded, so
absurd inputs cannot trip Python's int-parsing limit) and escapes
user text to one line on output, so stored text cannot forge extra
output lines. The web layer applies strict JSON typing (unknown
fields, booleans-as-ints, and lone surrogates are HTTP 400). CSV
import collects per-row errors and imports the valid rows through
the same service rules.

## Interfaces

- **CLI** (`gymdesk`, or `python -m gymdesk`): global `--db PATH`
  before the subcommand; money flags are integer cents; `--as-of`
  pins "today" for deterministic output. See `docs/USER_GUIDE.md`.
- **Web**: `serve` binds loopback by default; token from the
  environment only. JSON API under `/api/...`, dashboard page at
  `/`, login at `/login`. See `docs/SECURITY.md`.
- **CSV**: exact headers per entity; ids in the file are ignored on
  import (new ids are assigned) except `payments.subscription_id`,
  which refers to existing database ids. Exact-duplicate payments
  are row errors, so re-import is safe.
- **Python**: `gymdesk.GymService` plus the domain dataclasses and
  helpers are exported from the package root for embedding.

## Packaging

`pyproject.toml` (setuptools, `src` layout, console script
`gymdesk = gymdesk.cli:main`, no dependencies), a `Dockerfile`
(`python:3.12-slim`, non-root, `/data` volume, token via
environment), a `Makefile` (`test`, `demo`, `serve`, `clean`), and
CI running the unittest suite on Python 3.11 and 3.12.

## Testing

`unittest`, standard library only, temporary directories, no network
except loopback web tests on ephemeral ports. Each builder owns
tests for their area, including boundary and security cases:
`tests/test_domain_store.py`, `tests/test_services_reports.py`,
`tests/test_csv_web.py`, `tests/test_cli.py`. Full suite:
`PYTHONPATH=src python3 -m unittest discover -s tests`.
