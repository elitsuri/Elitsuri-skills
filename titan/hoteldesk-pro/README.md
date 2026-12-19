# HotelDesk Pro

Local-first hotel and guesthouse management for small properties: room
types, rooms, seasonal rates, guests, reservations, folios (charges and
payments), housekeeping, maintenance, occupancy and revenue reports, CSV
import/export, and a token-protected local web dashboard — all in one
SQLite file on your own machine.

HotelDesk Pro is written in Python 3.11+ using **only the standard
library**. There is nothing to download from a package registry, no
account, no subscription, and no telemetry. Money is handled as integer
cents everywhere, so balances never drift from floating-point rounding,
and stays use half-open nights: a guest who checks out on Friday frees
the room for a guest checking in that same Friday.

## Features

- **Rooms and room types** — capacity, base nightly rate, floor, and a
  room status lifecycle (`clean`, `dirty`, `cleaning`, `out_of_order`).
- **Seasonal rate rules** — date-ranged nightly rates per room type.
  When rules overlap, the highest-priority rule wins; ties go to the
  most recently created rule; otherwise the base rate applies.
- **Guests** — name, email, phone, country, and notes, with search.
- **Quotes and availability** — per-night price breakdown including tax,
  and availability that respects capacity, out-of-order rooms, and
  existing bookings (no double-booking a room).
- **Reservations** — full lifecycle: `reserved -> checked_in ->
  checked_out`, plus `cancelled` and `no_show`. Channels (`direct`,
  `phone`, `walk_in`, `ota`, `other`), adults/children with capacity
  checks, deposits, and notes.
- **Cancellation policy, built in** — cancel 7+ days before check-in:
  free. Cancel 2–6 days before: 50% of the room total. Cancel 0–1 days
  before (or after check-in date), or no-show: the first night, at the
  rate snapshotted when the reservation was booked and never more
  than the booked room total.
- **Folios** — itemized charges (room, breakfast, minibar, laundry,
  parking, tax, cancellation fee, other adjustments) and payments
  (cash, card, transfer, other), with voiding instead of deletion so
  the audit trail survives. Balance is always charges minus payments.
- **Housekeeping** — tasks per room and date; completing a task marks a
  dirty/cleaning room clean (never a room with a guest in house).
  Check-out automatically creates a task and marks the room dirty.
  Check-in requires a clean room and a date inside the stay.
- **Maintenance** — tickets with priority (`low` to `urgent`) and an
  open/in-progress/resolved lifecycle with resolved dates.
- **Reports** — dashboard (occupied tonight, arrivals, departures,
  dirty rooms, open maintenance, pending housekeeping, month-to-date
  revenue, arrears), per-day occupancy with ADR and RevPAR, revenue by
  room type, channel mix, arrears list, and a housekeeping board.
- **CSV import/export** — every table moves in and out as CSV. Exports
  guard against spreadsheet formula injection; imports are atomic (any
  error rolls the whole import back) and re-check reservation overlaps
  and capacity.
- **Local web dashboard** — server-rendered pages for the dashboard,
  rooms, reservations, guests, housekeeping, and reports, with forms
  for the day-to-day operations. Token authentication, CSRF protection,
  and security headers included (see [Security](#security)).
- **Demo data** — one command seeds a fictional property (3 room types,
  8 rooms, 5 guests, sample reservations) so you can explore safely.

## Install

Requires Python 3.11 or newer. No third-party packages.

### Windows (packaged zip)

1. Unzip the package anywhere, for example `C:\HotelDeskPro`.
2. Double-click **`install.bat`** — it checks for Python 3.11+ and
   installs the `hoteldesk` command into a local virtual environment.
3. Double-click **`run.bat`** — it starts the web dashboard on your
   machine and opens it in your browser.
4. Optional: double-click **`build-exe.bat`** to produce a standalone
   single-file `dist\hoteldesk-pro.exe` (via PyInstaller) that runs
   without a Python install.

Your data lives in a single `hoteldesk.db` file next to the program —
back it up by copying that file.

### pip (Windows, macOS, Linux)

```bash
pip install .
hoteldesk --help
```

### Run from the source tree (no install)

```bash
PYTHONPATH=src python3 -m hoteldesk --help
```

## Quickstart

Every command takes `--db PATH` before the subcommand (default:
`hoteldesk.db`, or the `HOTELDESK_DB` environment variable). Money
amounts are decimal strings such as `120` or `120.50`; dates are ISO
`YYYY-MM-DD`.

```bash
# 1. Create the database and load fictional demo data
hoteldesk --db hoteldesk.db init
hoteldesk --db hoteldesk.db demo
hoteldesk --db hoteldesk.db dashboard

# 2. Or start from scratch: settings, a room type, and a room
hoteldesk --db hoteldesk.db settings set --property-name "Harbor View Guesthouse" --currency USD --tax-bp 1000
hoteldesk --db hoteldesk.db room-type add --name "Double" --capacity 2 --base-rate 120.00
hoteldesk --db hoteldesk.db room add --room-type-id 1 --number 101 --floor 1

# 3. A seasonal rate: summer weekends cost more
hoteldesk --db hoteldesk.db rate add --room-type-id 1 --name "Summer" \
  --start-date 2027-07-01 --end-date 2027-08-31 --nightly-rate 160.00 --priority 10

# 4. A guest, a quote, and an availability check
hoteldesk --db hoteldesk.db guest add --full-name "Alex Example" --email alex@example.com
hoteldesk --db hoteldesk.db quote --room-type-id 1 --check-in 2027-07-10 --check-out 2027-07-12
hoteldesk --db hoteldesk.db availability --check-in 2027-07-10 --check-out 2027-07-12 --guests 2

# 5. Book, check in, add a charge, take payment, check out
hoteldesk --db hoteldesk.db reservation create --guest-id 1 --room-id 1 \
  --check-in 2027-07-10 --check-out 2027-07-12 --adults 2 --channel direct --deposit 50.00
hoteldesk --db hoteldesk.db reservation check-in 1 --date 2027-07-10
hoteldesk --db hoteldesk.db charge add --reservation-id 1 --kind breakfast --amount 18.00
hoteldesk --db hoteldesk.db folio 1
hoteldesk --db hoteldesk.db payment add --reservation-id 1 --amount 100.00 --method card
hoteldesk --db hoteldesk.db reservation check-out 1 --date 2027-07-12

# 6. Reports
hoteldesk --db hoteldesk.db occupancy --start 2027-07-01 --end 2027-07-31
hoteldesk --db hoteldesk.db arrears
```

The demo seed only runs on an empty database; if `hoteldesk.db` already
has room types, delete the file (and any `-wal`/`-shm` sidecars) and
re-run to reseed. Full command reference: [docs/USER_GUIDE.md](docs/USER_GUIDE.md).

## Web dashboard

```bash
hoteldesk --db hoteldesk.db serve                 # http://127.0.0.1:8765
HOTELDESK_TOKEN=choose-a-long-random-token \
  hoteldesk --db hoteldesk.db serve --host 0.0.0.0 --port 8765
```

Pages: `/` (dashboard), `/rooms`, `/reservations`, `/guests`,
`/housekeeping`, `/reports`. Forms cover room status, reservation
create/cancel/check-in/check-out, charges, payments, housekeeping and
maintenance status, and adding guests and rooms.

By default the server binds to localhost only. Binding to a
non-localhost address **requires** a token (via the `HOTELDESK_TOKEN`
environment variable); the server refuses to start exposed without
one. With a token set, open `http://<host>:8765/?token=<token>` once —
it sets an HttpOnly cookie — or send an `Authorization: Bearer <token>`
header.

## CSV import/export

```bash
hoteldesk --db hoteldesk.db export guests --out guests.csv
hoteldesk --db hoteldesk.db export reservations            # to stdout
hoteldesk --db hoteldesk.db import guests guests.csv
```

Exportable tables: `settings`, `room_types`, `rooms`, `rate_rules`,
`guests`, `reservations`, `charges`, `payments`, `housekeeping_tasks`,
`maintenance_tickets`. Import headers must match the table columns
(`id`, `created_at`, and the reservations `first_night_cents` snapshot
are optional). Imports are all-or-nothing, validated and inserted in
one transaction: any invalid row rolls everything back and lists the
errors. Importing reservations does not create folio charges — import
the matching `charges`/`payments` rows too for complete folios.

## Security

- **Local-first**: data never leaves your machine unless you expose the
  web dashboard yourself. No telemetry, no external calls.
- **Token auth** for the web UI with constant-time comparison and an
  HttpOnly cookie; a CSRF token is verified on every form submission
  (including tokenless localhost mode; only Bearer-header API calls
  are exempt).
- **Host-header allowlist** (`localhost` and loopback IP literals
  only — `127.evil.example` does not pass — plus the configured
  host), security headers (CSP `default-src 'self'`,
  `X-Content-Type-Options`, `X-Frame-Options: DENY`), HTML escaping of
  all rendered values, a 1 MB request-body cap, and no stack traces
  sent to the client.
- **No exposed-without-token mode**: binding beyond localhost without
  `HOTELDESK_TOKEN` is refused.
- Money, dates, and text inputs are strictly validated; CSV exports
  neutralize spreadsheet formula injection.

Details and operator guidance: [docs/SECURITY.md](docs/SECURITY.md).

## Pricing

HotelDesk Pro is a one-time **$49** purchase — no subscription, no
per-room fees, no booking commissions. It is priced for independent
hotels and guesthouses that want full control of their data without a
monthly property-management-system bill. The MIT license (see
[LICENSE](LICENSE)) lets you run, modify, and self-host it freely.

## Documentation

- [docs/PRD.md](docs/PRD.md) — product requirements and scope
- [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md) — module map and design
- [docs/USER_GUIDE.md](docs/USER_GUIDE.md) — full command reference
- [docs/SECURITY.md](docs/SECURITY.md) — security model and hardening
- [docs/MEETING.md](docs/MEETING.md) — team decision transcript
- [examples/demo-data.json](examples/demo-data.json) — fictional demo data

## Development

```bash
pip install ".[dev]"   # pytest only; the app itself needs nothing
make test              # run the test suite
make demo              # seed demo.db and print the dashboard
make serve             # web dashboard on 127.0.0.1:8765
```

## License

MIT — see [LICENSE](LICENSE). Copyright TITAN Software Labs.
