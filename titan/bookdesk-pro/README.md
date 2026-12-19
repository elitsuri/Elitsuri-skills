# BookDesk Pro

Appointment booking for service businesses — salons, clinics, repair
shops, studios. BookDesk Pro manages services, bookable resources
(staff, rooms, equipment), weekly working hours, date blocks for breaks
and time off, conflict-safe bookings with buffer times, a waitlist that
backfills automatically on cancellation, and a deposit / payment /
no-show-fee ledger — from a CLI or a local token-authenticated web UI.

It is a single Python package with **zero third-party dependencies**
(standard library only, Python 3.11+) and a **single SQLite file** for
storage. Copy the database file and you have copied the business.

## Highlights

- **Conflict-safe booking.** A booking must fit inside working hours
  (including its cleanup buffer), avoid blocks, avoid overlapping other
  bookings *and their buffers*, and a customer cannot hold two
  overlapping confirmed bookings. Booking runs in one `BEGIN IMMEDIATE`
  transaction, so two simultaneous requests cannot both win a slot.
- **Waitlist auto-backfill.** When a booking is cancelled, the
  earliest-created waiting entry for the same date and service whose
  window fits the freed slot is booked automatically (FIFO) and the
  CLI/web UI tells you who was promoted.
- **Money in integer cents.** Prices, deposits, payments, refunds, and
  no-show fees are exact integer cents end to end — no floats, no
  rounding drift. Balances are derived from completed bookings,
  no-show fees, and ledger entries. Ledger integrity caps mean
  deposits never exceed the booking deposit and refunds never exceed
  money actually received.
- **Reporting.** Markdown dashboard, day schedule, per-resource
  utilization and revenue, customer statements, and a waitlist report.
- **CSV interchange.** Export/import customers and services with strict
  headers, bounded parsing, per-row error reporting, and a spreadsheet
  formula-injection guard.
- **Local web UI, locked down.** Mandatory access token (environment
  variable only), session cookie + CSRF tokens, Host-header allowlist
  against DNS rebinding, restrictive security headers, no token in URLs
  or logs. See [docs/SECURITY.md](docs/SECURITY.md).
- **Fictional demo data.** `seed-demo` creates clearly labelled
  fictional records so you can explore safely; it is idempotent.

## Quickstart

No installation is required to try it — just Python 3.11+:

```sh
cd bookdesk-pro
export PYTHONPATH=src

python3 -m bookdesk --db bookdesk.db init
python3 -m bookdesk --db bookdesk.db seed-demo
python3 -m bookdesk --db bookdesk.db dashboard
python3 -m bookdesk --db bookdesk.db bookings
```

Or install the `bookdesk` console script:

```sh
pip install .
bookdesk --db bookdesk.db init
```

Or with Docker (token required at runtime, data on a volume):

```sh
docker build -t bookdesk-pro .
docker run --rm -p 8000:8000 \
  -e BOOKDESK_TOKEN="$(python3 -c 'import secrets; print(secrets.token_urlsafe(32))')" \
  -v bookdesk-data:/data bookdesk-pro
```

## CLI examples

`--db PATH` is global (default `bookdesk.db`) and may appear before or
after the subcommand. Times are strict `HH:MM`; money flags are integer
cents. Exit code is 0 on success and 2 on user error, with
`Error: ...` on stderr and no traceback.

```sh
# Set up the catalogue
bookdesk customer add --name "Demo Dana" --email dana@example.invalid
bookdesk service add --name "Demo Haircut" --duration-minutes 60 \
    --price-cents 5000 --buffer-minutes 10 --deposit-cents 1000
bookdesk resource add --name "Demo Chair 1" --kind room
bookdesk hours set --resource 1 --weekday mon --start 09:00 --end 17:00
bookdesk block add --resource 1 --date 2027-03-02 \
    --start 12:00 --end 13:00 --reason "Demo lunch break"

# Find a slot and book it
bookdesk slots --service 1 --date 2027-03-01
bookdesk book --customer 1 --service 1 --resource 1 \
    --date 2027-03-01 --start 09:00
bookdesk bookings --date 2027-03-01
bookdesk reminders --date 2027-03-01

# Waitlist, cancellation with automatic promotion
bookdesk waitlist add --customer 2 --service 1 --date 2027-03-01 \
    --earliest 09:00 --latest 11:00
bookdesk cancel 1          # promotes the waitlist entry, prints who

# Money: deposit, completion, payment, balance, no-show fee
bookdesk deposit 2                       # defaults to booking deposit
bookdesk complete 2
bookdesk pay --customer 2 --amount-cents 5000 --booking 2
bookdesk balance 2
bookdesk no-show 3                       # fee defaults to the deposit
# Refund the deposit of a cancelled/completed booking (default: the
# amount still held); refunds never exceed money actually received:
# bookdesk deposit-refund 1

# Reports and CSV
bookdesk report day --date 2027-03-01
bookdesk report utilization --from 2027-03-01 --to 2027-03-31
bookdesk report statement --customer 1
bookdesk export customers --out customers.csv
bookdesk import customers customers.csv
```

Run `bookdesk --help` or `bookdesk <command> --help` for the full
reference. The complete walkthrough is in
[docs/USER_GUIDE.md](docs/USER_GUIDE.md).

## Web UI

```sh
BOOKDESK_TOKEN="$(python3 -c 'import secrets; print(secrets.token_urlsafe(32))')" \
  bookdesk --db bookdesk.db serve --host 127.0.0.1 --port 8000
```

Then open `http://127.0.0.1:8000/` and log in with the token. The
server refuses to start without a token of at least 16 characters; the
token is read from the `BOOKDESK_TOKEN` environment variable only —
never from a flag, URL, or config file. Pages: dashboard, bookings by
date, customers, services, resources, waitlist, reports. Actions:
book, cancel (with waitlist promotion), complete, no-show, waitlist
join/cancel, and customer/service/resource creation.

If the UI is reached under another hostname (reverse proxy, custom
DNS, container port publishing with a custom name), allow that Host
explicitly: `bookdesk serve --allowed-host bookings.example.com`
(repeatable; it extends the loopback defaults). Binding to `0.0.0.0`
does not widen the Host allowlist. Behind a TLS reverse proxy, add
`--secure-cookies` so the session cookie carries the `Secure`
attribute. Failed logins are throttled per client IP, and concurrent
handler threads are capped. Use a generated 32+ character token.

## Architecture

Layered, standard-library-only design; details in
[docs/ARCHITECTURE.md](docs/ARCHITECTURE.md) and the integration
contract in [docs/SPEC.md](docs/SPEC.md):

| Module | Responsibility |
| --- | --- |
| `domain.py` | Frozen, self-validating dataclasses and time/date helpers |
| `store.py` | SQLite persistence, transactions, CHECK constraints |
| `services.py` | Booking rules, waitlist promotion, ledger, reporting data |
| `reports.py` | Markdown reports with escaped user text |
| `io_csv.py` | CSV export/import with formula-injection guarding |
| `web.py` | Token-authenticated local web UI |
| `cli.py` | Command-line adapter, strict parsing, clean errors |

## Development

```sh
make test    # full unittest suite (no third-party tools needed)
make demo    # throwaway demo database with fictional seed data
make serve   # web UI on 127.0.0.1:8000 (needs BOOKDESK_TOKEN)
make clean   # remove local databases and bytecode caches
```

## Documentation

- [docs/PRD.md](docs/PRD.md) — product requirements
- [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md) — design and data model
- [docs/SECURITY.md](docs/SECURITY.md) — threat model and controls
- [docs/USER_GUIDE.md](docs/USER_GUIDE.md) — operator walkthrough
- [docs/MEETING.md](docs/MEETING.md) — team decision log
- [docs/SPEC.md](docs/SPEC.md) — specification and integration contract
- [examples/demo-data.json](examples/demo-data.json) — fictional example dataset

## License

MIT. All demo/example data in this repository is fictional and
labelled as such; no real personal data is included.
