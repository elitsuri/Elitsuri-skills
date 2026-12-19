# HotelDesk Pro — Architecture

HotelDesk Pro is a layered, standard-library-only Python 3.11+
application over a single SQLite database file. The layers are strict:
pure domain rules at the bottom, storage and services in the middle,
and thin CLI/web adapters on top. Business logic lives in exactly one
place (`services.py`), so the CLI and the web dashboard can never
disagree about what is allowed.

## Module map

Package `src/hoteldesk/`:

| Module | Responsibility | Depends on |
| --- | --- | --- |
| `errors.py` | Exception hierarchy: `HotelDeskError`, `ValidationError`, `NotFoundError`, `ConflictError` | — |
| `domain.py` | Pure rules, no I/O: money parsing/formatting, date/text/email/int/choice validation, night math, overlap, cancellation fee, percent-of-cents | `errors` |
| `store.py` | SQLite connection, schema, transactions, query helpers | `domain` (status constants) |
| `services.py` | `HotelService`: every use case, transactional, returns plain dicts | `domain`, `store`, `errors` |
| `reports.py` | Read-only reporting functions over a service | `services`, `domain` |
| `io_csv.py` | CSV export (formula-injection guard) and atomic import | `services`, `store` |
| `cli.py` | argparse front end: `main(argv) -> int`, `main_entry()` | `services`, `reports`, `io_csv`, `web` |
| `web.py` | stdlib `ThreadingHTTPServer` dashboard: routing, forms, auth, security headers | `services`, `reports` |
| `__init__.py`, `__main__.py` | Package marker; `python -m hoteldesk` entry | `cli` |

## Core design decisions

### Money is integer cents

Every monetary value — rates, charges, payments, totals, balances — is
an integer number of cents from the database column to the report.
Floats never represent money. User input arrives as a decimal string
(`"120"`, `"120.50"`) and `domain.parse_money_to_cents` converts it
strictly: strings only, at most two decimal places, no thousands
separators, no bool/float inputs, capped at `MAX_CENTS = 10**12`.
Percentages (tax, the 50% cancellation tier) use basis points with
round-half-up via `percent_of_cents`, so results are deterministic and
explainable to a guest at the desk.

### Stays are half-open nights

A reservation occupies `[check_in, check_out)`. `nights_between`
requires a positive length, `date_range` enumerates each occupied
night, and `overlaps` implements half-open interval overlap. This one
convention makes same-day turnover (one guest out, next guest in)
legal everywhere: availability, booking conflicts, occupancy, and
per-night pricing all share it.

### Cancellation policy as a pure function

`domain.cancellation_fee_cents(total_room_cents, first_night_cents,
check_in, cancel_date)` encodes the policy with no database access:
7+ days before check-in → 0; 2–6 days → 50% of the room total
(round half up); 0–1 days or later → first night. No-show reuses the
first-night rule. Because it is pure, the policy is unit-tested at
every boundary day.

### Seasonal rates by priority

`HotelService.nightly_rate_cents(room_type_id, night_date)` resolves a
night's rate: among rate rules covering that date, the highest
`priority` wins; ties go to the highest rule id (most recently
created); if no rule covers the night, the room type's base rate
applies. Quotes price each night independently, so a stay spanning a
season boundary is priced night by night, and occupancy revenue
recomputes the same way.

### Local-first SQLite storage

`store.Store(path)` wraps one `sqlite3` connection:

- `isolation_level=None` (autocommit) with explicit transaction
  control; `check_same_thread=False` plus a re-entrant lock so the
  threaded web server can share the store safely.
- `transaction()` context manager: `BEGIN IMMEDIATE` at the outermost
  level, savepoints when nested, rollback on any exception. Every
  mutating service method runs inside it, making read-check-write
  sequences (e.g. "is the room free? then insert") atomic.
- Foreign keys on; schema version 1; indexes on foreign keys,
  `reservations(room_id, check_in, check_out)`, and status columns.
- Rows are returned to callers as plain dicts; no ORM, no lazy loading,
  nothing to leak across layers.

Tables: `settings`, `room_types`, `rooms`, `rate_rules`, `guests`,
`reservations`, `charges`, `payments`, `housekeeping_tasks`,
`maintenance_tickets`. Reservations store computed totals
(`total_room_cents`, `tax_cents`, `deposit_cents`,
`cancellation_fee_cents`); the money detail itself lives in `charges`
and `payments`, so the folio is always derivable and auditable.
Charges and payments carry a `voided` flag instead of being deleted.

Default settings are seeded on first open: `property_name='My Hotel'`,
`currency='USD'`, `tax_bp='0'`.

### Service layer as the only write path

`HotelService` exposes one method per use case (room types, rooms,
rate rules, guests, pricing/quote, availability, reservation
lifecycle, folio, housekeeping, maintenance, settings, demo seed).
Each method validates through `domain`, checks state transitions
(e.g. only a `reserved` reservation can check in; only `checked_in`
can check out), and raises `ValidationError` / `NotFoundError` /
`ConflictError` with user-readable messages. CLI and web are adapters
that translate input and render output; they contain no rules.

Notable cross-entity effects, all inside the service transaction:

- Creating a reservation posts the room charge, the tax charge (if
  any), and the deposit payment (if any).
- Cancelling / no-show voids room and tax charges and posts the
  cancellation-fee charge if the fee is positive.
- Check-out sets the room `dirty` and creates a housekeeping task.
- Completing a housekeeping task sets a dirty/cleaning room `clean`.
- Resolving maintenance stamps `resolved_date`; reopening clears it.

### Reports are pure reads

`reports.py` functions take a service and return dicts/lists:
`dashboard`, `occupancy_report` (per-day rooms sold, occupancy,
revenue, ADR, RevPAR; range capped at 366 days),
`revenue_by_room_type`, `channel_mix`, `arrears`,
`housekeeping_board`. They never mutate, so they are safe to run from
any adapter at any time.

### CSV as the integration surface

`io_csv.export_table` renders any table to CSV text, prefixing cells
that start with `=`, `+`, `-`, `@`, tab, or CR with an apostrophe to
neutralize spreadsheet formula injection. `import_table` validates the
header against the table columns (`id`/`created_at` optional) and
imports atomically: any row error rolls back the entire import and
returns `{inserted: 0, skipped, errors}`. Reservation imports re-check
overlap and capacity through the same rules as interactive booking.

### Web dashboard: stdlib, token-authenticated

`web.make_server(service, host, port, token=None)` builds a
`ThreadingHTTPServer`; `web.serve` runs it. Routes: `GET /`, `/rooms`,
`/reservations`, `/guests`, `/housekeeping`, `/reports`, plus POST
forms for the operational actions. Security posture (details in
SECURITY.md):

- Binding a non-localhost host without a token raises
  `ValidationError` — exposed-and-open is not a supported state.
- Token accepted via `hoteldesk_token` HttpOnly cookie,
  `Authorization: Bearer`, or a one-time `?token=` that sets the
  cookie; comparison is constant-time.
- CSRF token field on forms when cookie auth is in use; Host-header
  allowlist; CSP `default-src 'self'`, `X-Content-Type-Options`,
  `X-Frame-Options: DENY`; all output HTML-escaped; 1 MB body cap; no
  stack traces to clients.

### CLI: scriptable and explicit

`cli.main(argv=None) -> int` with argparse subcommands mirroring the
service surface (`init`, `demo`, `settings`, `room-type`, `room`,
`rate`, `guest`, `quote`, `availability`, `reservation`, `charge`,
`payment`, `folio`, `housekeeping`, `maintenance`, `dashboard`,
`occupancy`, `arrears`, `export`, `import`, `serve`). `--db` selects
the database (default `HOTELDESK_DB` or `hoteldesk.db`); `serve` reads
the token from `HOTELDESK_TOKEN`. Errors go to stderr with exit code 1;
success output is human-readable with formatted money.

## Data flow example: creating a reservation

1. CLI/web collects guest, room, dates, party size, channel, deposit.
2. `HotelService.create_reservation` opens `store.transaction()`.
3. Domain validation: dates strict ISO, stay length positive, channel
   a known choice, deposit parses to cents.
4. Capacity check against the room type; `out_of_order` room and
   overlapping active reservation raise `ConflictError`.
5. `quote` prices each night (rate rules by priority), adds tax from
   `tax_bp`; reservation row stores the totals.
6. Room charge (+ tax charge, + deposit payment) inserted; commit.
7. Adapter renders the reservation and its folio balance.

## Testing strategy

Tests use `tmp_path` databases; domain rules are tested as pure
functions (money parsing edges, cancellation boundary days, overlap
truth table), services against real SQLite files (conflicts,
lifecycle transitions, folio arithmetic), reports against seeded
scenarios, CSV round-trips and injection guard, CLI via `main(argv)`,
and web via a localhost ephemeral port. No network beyond localhost.
Target: 120+ cases across the suite.

## Packaging

- `pyproject.toml`: setuptools, src layout, console script
  `hoteldesk = hoteldesk.cli:main_entry`, pytest configuration.
- Windows zip: `install.bat` / `run.bat` / `build-exe.bat`
  (PyInstaller) alongside the source.
- `Dockerfile`: slim Python image, non-root user, `/data` volume for
  the database, token required for exposure.
- `Makefile`: `test`, `run`, `demo`, `serve` convenience targets.
