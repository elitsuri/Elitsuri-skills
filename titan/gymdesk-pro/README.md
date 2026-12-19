# GymDesk Pro

Gym and fitness-studio management for small operators — in a single
Python package with **no third-party dependencies** (Python 3.11+
standard library only) and a single SQLite database file you own.

Track members, membership plans, and trainers; sell subscriptions
with freeze, cancel, and expiry handling; schedule class sessions
with bookings and automatic waitlist promotion; check members in at
the door; record payments and see who is in arrears, whose
subscription expires soon, which classes fill up, and which members
have stopped showing up. Use it from the command line or through a
local token-authenticated web UI. Your data never leaves your
machine: there is no account, no cloud sync, and no telemetry.

## Features

- **Members, plans, trainers** — name plus optional email/phone for
  members, plan duration and price with an optional check-in cap
  (0 means unlimited), trainer specialties; all three can be
  archived instead of deleted (`member-archive`, `plan-archive`,
  `trainer-archive`).
- **Subscriptions** — starting a subscription snapshots the plan
  price and computes the end date from the plan duration. A member
  cannot hold two overlapping active/frozen subscriptions. Freeze
  (1–90 days at a time, 180 days total cap) extends the end date;
  cancel and bulk-expire are built in.
- **Class sessions and bookings** — a trainer cannot be double-booked
  into overlapping sessions, including spill-over past midnight.
  Booking requires an active subscription covering the session
  date; when a class is full, members are waitlisted, and a seat
  freed by a cancellation or a no-show promotes the earliest
  waitlisted member who is still eligible (active member, active
  subscription covering the session) automatically — ineligible
  members are skipped, stay waitlisted, and a newcomer can never
  queue-jump an eligible waitlisted member. Attendance can be
  marked attended or no-show.
- **Check-ins** — one per member per day, only with an active
  subscription covering that day, respecting the plan's check-in cap
  when one is set.
- **Payments, balances, arrears** — the full subscription price is
  due at the start date (there is no installment schedule in v1;
  partial payments simply reduce the arrears). Overpayment is
  allowed and shows as a credit. The arrears list shows every
  subscription that owes money, largest first.
- **Retention and utilization** — expiring-soon list for renewals,
  per-class fill rates with booked/waitlisted/attended/no-show
  counts, and an inactive-members call list (live subscription but
  no recent check-in).
- **Revenue** — collected payments and contracted subscription value
  over a `YYYY-MM` period range.
- **Dashboard and Markdown reports** — counts, active/frozen
  subscriptions, expiring count, arrears total, recent check-ins,
  today's sessions, and waitlist size; reports for dashboard,
  arrears, expiring, utilization, and inactive members.
- **CSV import/export** — members, plans, trainers, and payments,
  with spreadsheet formula-injection guards, row-level error
  reporting, and exact-duplicate payment detection so re-importing
  cannot silently double the money.
- **Web UI and JSON API** — local, token-authenticated, with a login
  page, session cookies, CSRF protection, security headers, and
  per-IP throttling of failed login and Bearer-token attempts.
- **Demo data** — one command seeds clearly fictional `DEMO`-prefixed
  data so you can explore safely.

## Quick start

No installation is required to try it; run from the project folder:

```bash
export PYTHONPATH=src
python3 -m gymdesk --db gym.db init
python3 -m gymdesk --db gym.db demo
python3 -m gymdesk --db gym.db dashboard
python3 -m gymdesk --db gym.db member-list
python3 -m gymdesk --db gym.db arrears
python3 -m gymdesk --db gym.db utilization
```

Or install the console script:

```bash
pip install .
gymdesk --db gym.db dashboard
```

A first real gym, end to end (money flags are integer **cents**:
`5000` means `50.00`; no currency symbol is assumed):

```bash
gymdesk --db gym.db plan-add --name Monthly --duration-days 30 --price-cents 5000
gymdesk --db gym.db trainer-add --name "Alex Coach" --specialty Spin
gymdesk --db gym.db member-add --name "Sam Member" --email sam@example.invalid
gymdesk --db gym.db subscription-add --member-id 1 --plan-id 1 --start-on 2026-01-01
gymdesk --db gym.db payment-add --subscription-id 1 --amount-cents 5000 --paid-on 2026-01-01
gymdesk --db gym.db session-add --trainer-id 1 --title Spin --session-on 2026-01-05 \
    --start-time 18:30 --duration-min 45 --capacity 12 --room Studio
gymdesk --db gym.db book --session-id 1 --member-id 1
gymdesk --db gym.db checkin --member-id 1 --on 2026-01-05 --method card
gymdesk --db gym.db balance --subscription-id 1
gymdesk --db gym.db report arrears --as-of 2026-01-15
```

## Web UI

```bash
GYMDESK_TOKEN=<your-token> gymdesk --db gym.db serve --host 127.0.0.1 --port 8765
```

Then open `http://127.0.0.1:8765/` and log in with the token. The
token is read from the environment only (select the variable with
`--token-env VAR`); it is never accepted on the command line. On a
loopback bind with no token set, one is generated and printed once
to stderr; a non-loopback bind without a token refuses to start.
Generate a token with:

```bash
python3 -c "import secrets; print(secrets.token_urlsafe(32))"
```

See [docs/SECURITY.md](docs/SECURITY.md) before exposing the web UI
beyond localhost, and [docs/USER_GUIDE.md](docs/USER_GUIDE.md) for
the full command reference.

## Docker

```bash
docker build -t gymdesk-pro .
docker run --rm -p 127.0.0.1:8765:8765 \
  -e GYMDESK_TOKEN=<your-token> \
  -v gymdesk-data:/data gymdesk-pro
```

The container runs as a non-root user and keeps the database on the
`/data` volume. `GYMDESK_ALLOW_ANY_HOST=1` and
`GYMDESK_COOKIE_SECURE=1` exist for deployment behind a trusted
TLS-terminating reverse proxy only; never publish the port directly
with `GYMDESK_ALLOW_ANY_HOST=1` set.

## Data and backups

Everything lives in one SQLite file (WAL mode). Back up by copying
the `.db` file while the app is stopped, or use SQLite's online
backup. CSV exports of members, plans, trainers, and payments are
available for interchange; they are not a full backup (subscriptions,
sessions, bookings, and check-ins are not in CSV scope).

## Development

```bash
make test    # full unittest suite, standard library only
make demo    # throwaway demo database
make serve   # local web UI on 127.0.0.1:8765
```

## Documentation

- [docs/PRD.md](docs/PRD.md) — product requirements and scope
- [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md) — module map and data model
- [docs/USER_GUIDE.md](docs/USER_GUIDE.md) — command and API reference
- [docs/SECURITY.md](docs/SECURITY.md) — security model and deployment
- [docs/SPEC.md](docs/SPEC.md) — the frozen integration contract
- [docs/MEETING.md](docs/MEETING.md) — team decision log
- [examples/demo-data.json](examples/demo-data.json) — fictional demo set shape

## License

MIT. See [LICENSE](LICENSE).
