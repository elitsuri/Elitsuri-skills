# BookDesk Pro — Architecture

BookDesk Pro is a layered, standard-library-only Python application
backed by a single SQLite file. This document explains how the pieces
fit together and why. The binding interface contract between modules
is `SPEC.md`; if this document and the spec ever disagree, the spec
wins and this document is the bug.

## Layer map

```
            ┌─────────────┐   ┌─────────────┐
            │   cli.py    │   │   web.py    │   adapters (I/O, auth)
            └──────┬──────┘   └──────┬──────┘
                   │                 │
            ┌──────▼─────────────────▼──────┐
            │  reports.py    io_csv.py      │   presentation / interchange
            └──────┬────────────────────────┘
                   │
            ┌──────▼────────────────────────┐
            │          services.py          │   business rules
            └──────┬────────────────────────┘
                   │
            ┌──────▼────────────────────────┐
            │           store.py            │   SQLite persistence
            └──────┬────────────────────────┘
                   │
            ┌──────▼────────────────────────┐
            │     domain.py   errors.py     │   validated value objects
            └───────────────────────────────┘
```

Dependencies point downward only. Adapters never write SQL; the store
never decides business rules; the domain layer knows nothing about
persistence.

| Module | Responsibility |
| --- | --- |
| `errors.py` | `BookDeskError` hierarchy: validation, not-found, conflict, state, auth |
| `domain.py` | Frozen dataclasses that validate in `__post_init__`; date/time helpers |
| `store.py` | SQLite schema, parameterized CRUD, transactions, counts |
| `services.py` | Slot search, booking/cancel/complete/no-show/reschedule, waitlist promotion, ledger and balances, dashboard/utilization data, demo seeding |
| `reports.py` | Markdown builders with escaping of all user-controlled text |
| `io_csv.py` | CSV export/import, formula-injection guard, bounded parsing |
| `web.py` | HTTP server, token/session auth, CSRF, Host allowlist, HTML pages |
| `cli.py` | Argument parsing, strict `HH:MM`/date/cents parsing, output, exit codes |

## Domain model

All entities are frozen dataclasses (`Customer`, `Service`,
`Resource`, `WorkingHours`, `Block`, `Booking`, `WaitlistEntry`,
`LedgerEntry`, `Slot`) that validate every field on construction and
raise `ValidationError` on bad input. Validation is strict about
types: `bool` is not accepted as `int`, and strings are never coerced
to numbers. That single rule removes a whole class of adapter bugs —
the CLI and web layers must parse explicitly or fail loudly.

Conventions used across every layer:

- **Money** is integer cents, `0..100_000_000`. No float ever carries
  a money value; formatting to `123.45` happens only at display time.
- **Times** are minutes since midnight, `0..1440`; intervals are
  half-open `[start, end)`, so back-to-back appointments do not
  overlap. `24:00` exists only as an end time.
- **Dates** are ISO `YYYY-MM-DD` strings, validated as real calendar
  dates with year 2000..2100. Weekday is Monday=0.
- **Names** are 1..120 chars after stripping; notes/reasons at most
  500; email/phone have shape and length rules (see `SPEC.md`).

## Persistence (`store.py`)

- One SQLite file, WAL mode, foreign keys on.
- CHECK constraints mirror the domain rules, so even a hand-edited
  database cannot easily hold a row the domain layer would reject;
  rows are re-validated into domain objects on read.
- Parameterized SQL only — no string interpolation of values, ever.
- A `threading.RLock` serializes access from the web server's threads.
- `transaction()` issues `BEGIN IMMEDIATE` (nesting via depth counter)
  and rolls back on exception. `BEGIN IMMEDIATE` takes the write lock
  up front, which is what makes check-then-book race-free: the
  availability check and the insert happen under the same write lock.

## Booking rules (`services.py`)

Slot search and booking share one feasibility definition. A candidate
start `s` for a service with duration `d` and buffer `b` on a resource
is feasible when:

1. the service and resource are active;
2. the resource has working hours that weekday and
   `hours.start <= s` and `s + d + b <= hours.end`
   (the buffer must fit inside the working day — see `MEETING.md`);
3. `[s, s + d + b)` overlaps no block for that resource/date;
4. `[s, s + d + b)` overlaps no occupying booking's
   `[start, end + its buffer)` for that resource/date, where occupying
   means confirmed or completed;
5. for `book` only: the customer holds no other overlapping confirmed
   booking that date, on any resource.

`find_slots` enumerates starts on a step grid (5..120 minutes, default
15) and returns them sorted by start, then resource. `book` accepts
any exact start, revalidates everything, snapshots price/deposit from
the service onto the booking (later price changes never rewrite
history), and inserts — all in one transaction.

State machine: `confirmed -> completed | cancelled | no_show`.
Every other transition raises `StateError`. Reschedule is
validate-then-move in one transaction, excluding the booking itself
from overlap checks; failure leaves the original untouched.

### Waitlist promotion

Cancellation and promotion are one transaction. After the booking is
cancelled, waiting entries for the same date and service are scanned
in creation order (FIFO). The first entry whose resource matches the
freed resource (or is "any") and whose `[earliest, latest]` window
contains a feasible start at or after the freed start is booked on
the freed resource, marked `booked`, and returned to the caller so
the operator sees who was promoted. If booking the promoted entry
hits a conflict, the entry stays `waiting` — promotion failure never
fails the cancellation itself. Promotion queries hours, blocks,
occupying bookings, and the date's confirmed bookings once, then
scans candidates against in-memory intervals (jumping to interval
edges), so long infeasible waitlists stay cheap — no SQL per
candidate.

### Ledger and balances

Money movement is append-only ledger entries: `deposit_paid`,
`deposit_refunded`, `no_show_fee`, `payment`, `refund` (amounts
1..100,000,000 cents). Nothing is edited or deleted; corrections are
new entries. Balance is computed, never stored:

```
balance = completed booking prices
        + no-show fees
        - payments
        - deposits paid
        + deposits refunded
        + refunds
```

Confirmed future bookings do not count until completed. No-show
charges its fee (default: the booking deposit, never more than the
booking price) in the same transaction as the status change, so a
booking can never be marked no-show without its fee, or charged
without being marked. Ledger-integrity caps are enforced in the
service layer: cumulative deposits per booking never exceed its
deposit snapshot, and refunds plus deposit refunds per customer
never exceed money actually received (payments + deposits) minus
amounts already refunded. `record_deposit_refund` returns a
cancelled/completed booking's held deposit.

### Reporting data

`dashboard(today)` aggregates counts, today's bookings, the next
7 days, all-time completed revenue, no-show rate over
completed+no-show, and the waiting count. `utilization(start, end)`
reports per resource: working minutes (weekly hours expanded over the
range, minus blocks), booked minutes (confirmed+completed),
utilization ratio, completed revenue, and booking count. Ranges are
capped at 366 days to keep the expansion bounded.

### Demo seeding

`seed_demo(today)` inserts fictional, labelled demo records
(customers, services, resources with Monday–Saturday hours, bookings
around `today`, one waitlist entry, ledger entries) in one
transaction. It is idempotent: if demo customers already exist it
creates nothing and reports `{"seeded": False, ...}`.

## Presentation and interchange

`reports.py` builds Markdown strings and escapes all user-controlled
text (`|`, backticks, `[ ] ( ) ! < > * _ ~`, newlines, leading
`#`/`>`/`-`) so a customer named like a table row — or a Markdown
link/image — cannot break, or inject into, a report.
Money is formatted as a plain decimal from cents, with no assumed
currency symbol.

`io_csv.py` exports/imports customers and services with exact
headers. Parsing is bounded and streamed (at most 5000 rows, 1000
chars per cell, ~10M chars input; the scan aborts past 5000 data
rows without materialising the file); a wrong header is a hard
`ValidationError`, while bad data rows are reported individually and
good rows still import. On export, cells starting with `=`, `+`,
`-`, `@`, `|`, `%`, tab, or CR are prefixed with `'`
(spreadsheet formula-injection guard); import removes that prefix, so
the round trip is lossless.

## Adapters

### CLI (`cli.py`)

Thin adapter: parses arguments, converts strings to domain values with
strict parsers (zero-padded `HH:MM`, real `YYYY-MM-DD` dates,
decimal-only integer cents — `49.99` and `5_000` are rejected, not
rounded), calls the service/store, prints human-readable lines with
ids, and maps every expected error to `Error: ...` on stderr with
exit code 2. Success is 0. `--db` is global and accepted before or
after the subcommand. The web token comes only from the
`BOOKDESK_TOKEN` environment variable.

### Web (`web.py`)

`http.server`-based, GET/POST only, 256 KiB body cap. Authentication
is a mandatory token (minimum 16 chars; the server refuses to start
without one) presented as `Authorization: Bearer` or via a login form
that sets an HttpOnly, SameSite=Strict session cookie (`Max-Age`
matching the 12-hour session; `Secure` with `--secure-cookies` for
TLS-proxy use); comparisons are constant-time and the session id
rotates on login. Failed logins are throttled per client IP
(exponential delay after a small budget, reset on success) and
concurrent handler threads are capped by a semaphore (excess
connections get 503). Every POST needs a CSRF token. A Host-header
allowlist (bind host plus loopback variants including `::1`,
extensible via `--allowed-host`) blocks DNS rebinding; binding a
wildcard address does not widen it. Output is HTML-escaped, security headers
are restrictive (CSP `default-src 'none'` with inline styles only,
`X-Content-Type-Options`, `Referrer-Policy`, `X-Frame-Options: DENY`),
errors are plain messages, and the token never appears in URLs, links,
or logs. Full analysis in `SECURITY.md`.

## Packaging

- `pyproject.toml`: setuptools src layout, zero dependencies,
  Python >= 3.11, `bookdesk` console script.
- `Dockerfile`: `python:3.12-slim`, non-root user, `/data` volume for
  the database, token required at runtime via environment.
- `Makefile`: `test` / `demo` / `serve` / `clean` with no third-party
  tools.
- CI: byte-compile + full unittest suite on Python 3.11 and 3.12.

## Testing strategy

Each layer is tested at its own level plus end-to-end: domain
validation bounds, store transactions and constraint mirroring,
service rules (buffers, blocks, promotion order, balance arithmetic),
CSV round trips and injection guarding, web auth/CSRF/Host checks, and
CLI integration tests that drive `cli.main` against temporary
databases and assert exit codes and output. Tests use fictional data
only and need no network.
