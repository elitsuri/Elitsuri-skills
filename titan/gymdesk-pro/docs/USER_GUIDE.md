# GymDesk Pro — User Guide

## Conventions

- The global `--db PATH` flag comes **before** the subcommand:
  `gymdesk --db gym.db dashboard`. The default database is
  `gymdesk.db` in the current folder. Every command creates the
  schema if needed, so `init` is a safe first step, not a required
  one.
- Money flags are integer **cents**: `--price-cents 5000` means
  `50.00`. Output shows both forms, e.g. `price=50.00
  price_cents=5000`. No currency symbol is assumed.
- Dates are `YYYY-MM-DD`, periods are `YYYY-MM`, times are 24-hour
  `HH:MM`. `--as-of` pins the evaluation date (default: today),
  which makes reports reproducible.
- Output is one `key=value` line per record. Errors print
  `error: ...` to stderr and exit 1; usage errors exit 2; success
  exits 0. Nothing ever prints a Python traceback.
- `python -m gymdesk ...` works everywhere `gymdesk ...` does.

## Getting started

```bash
gymdesk --db gym.db init     # create/open the database, show counts
gymdesk --db gym.db demo     # seed fictional DEMO data (empty DB only)
gymdesk --db gym.db dashboard
```

The demo seed is clearly fictional (`DEMO`-prefixed names, fixed
2026 dates): 3 plans, 2 trainers, 6 members, subscriptions including
one in arrears, one expiring soon, and one frozen, 4 class sessions
including one full class with a waitlist, plus bookings, check-ins,
and payments. It refuses to run if members already exist, so it can
never pollute a real database. `examples/demo-data.json` documents
the shape of the demo set.

## Members, plans, trainers

```bash
gymdesk member-add --name "Sam Member" --email sam@example.invalid \
    --phone "+1 555 0100" --joined-on 2026-01-01   # --joined-on defaults to today
gymdesk member-list [--status active|archived]
gymdesk member-archive --id 1

gymdesk plan-add --name Monthly --duration-days 30 --price-cents 5000 \
    [--max-checkins 12]          # 0 (default) means unlimited check-ins
gymdesk plan-list [--status active|archived]
gymdesk plan-archive --id 1

gymdesk trainer-add --name "Alex Coach" --specialty Spin
gymdesk trainer-list [--status active|archived]
gymdesk trainer-archive --id 1
```

Plan names are unique. Plan duration is 1–730 days; price must be
positive. Email and phone are optional; if given, they are
format-checked. Archiving retires an existing member, plan or
trainer without deleting history: archived members cannot book,
check in or subscribe, archived plans cannot be subscribed to, and
archived trainers cannot run new sessions. Archiving an
already-archived record is a safe no-op; use the `--status archived`
list filter to see retired records. There is no unarchive command
in v1.

## Subscriptions

```bash
gymdesk subscription-add --member-id 1 --plan-id 1 --start-on 2026-01-01
gymdesk subscription-list [--member-id 1] [--status active|frozen|expired|cancelled]
gymdesk subscription-freeze --id 1 --days 14
gymdesk subscription-unfreeze --id 1
gymdesk subscription-cancel --id 1
gymdesk expire [--as-of 2026-02-15]
```

Starting a subscription snapshots the plan price (later plan changes
never rewrite history) and sets `end_on = start_on + duration_days
- 1`. The member and plan must be active, and the new term may not
overlap another active/frozen subscription of the same member.

Freezing moves an active subscription to frozen and extends
`end_on` by the freeze length (1–90 days at a time, 180 frozen days
total per subscription). The extension is re-checked against the
member's other subscriptions; if it would overlap, nothing changes.
Frozen subscriptions do not auto-expire; `expire` moves active
subscriptions whose `end_on` is before `--as-of` to expired and
prints how many changed. Cancelling works from active or frozen.

## Class sessions and bookings

```bash
gymdesk session-add --trainer-id 1 --title Spin --session-on 2026-01-05 \
    --start-time 18:30 --duration-min 45 --capacity 12 --room Studio
gymdesk session-list [--trainer-id 1] [--on 2026-01-05]

gymdesk book --session-id 1 --member-id 1 [--booked-on 2026-01-04]
gymdesk booking-list [--session-id 1] [--member-id 1] [--status booked]
gymdesk booking-cancel --id 1
gymdesk booking-attend --id 2 [--no-show]
```

The trainer must be active and cannot have another session
overlapping in absolute time — a late session running past
midnight conflicts with early sessions the next day. Booking
requires an active member with an active subscription covering the
session date, and one non-cancelled booking per member per session.
If the class is full the booking is `waitlisted`. A seat freed by
`booking-cancel` or by a `--no-show` promotes the earliest
waitlisted member who is still eligible (active member with an
active subscription covering the session date) automatically;
members who are no longer eligible are skipped and stay waitlisted,
and a new booking never jumps ahead of an eligible waitlisted
member. `booking-attend` marks a booked member `attended`, or
`no_show` with the flag.

## Check-ins

```bash
gymdesk checkin --member-id 1 [--on 2026-01-05] [--method manual|card|app|other]
```

One check-in per member per day. The member must be active with an
active subscription covering the check-in date; if the plan sets
`--max-checkins`, check-ins inside the subscription term may not
exceed it.

## Payments, balance, arrears

```bash
gymdesk payment-add --subscription-id 1 --amount-cents 5000 \
    [--paid-on 2026-01-01] [--method bank|cash|card|cheque|other] \
    [--reference "front desk"]
gymdesk payment-list [--subscription-id 1] [--period 2026-01]
gymdesk balance --subscription-id 1
gymdesk arrears [--as-of 2026-01-15]
```

The full subscription price is due at `start_on` — v1 has no
installment schedule, so a partial payment leaves the remainder in
arrears until it is paid. Overpayment is allowed and shows as a
credit (`balance_cents` positive, `arrears_cents` zero). Payments
cannot be recorded against a cancelled subscription. `arrears`
lists active/frozen/expired subscriptions started on or before
`--as-of` that still owe money, largest first, with member and plan
names — the call list for chasing payment.

## Retention, utilization, revenue

```bash
gymdesk expiring [--as-of 2026-01-15] [--within-days 30]
gymdesk utilization [--on 2026-01-05]
gymdesk inactive [--as-of 2026-01-15] [--days 30]
gymdesk revenue --from 2026-01 --to 2026-03
gymdesk dashboard [--as-of 2026-01-15]
```

- `expiring`: active subscriptions ending inside the window,
  earliest first — the renewal call list.
- `utilization`: per session, capacity, booked, waitlisted,
  attended, no-show, and fill percentage.
- `inactive`: active members whose subscription covers `--as-of`
  but who have no check-in in the look-back window, with their last
  check-in date — the retention call list.
- `revenue`: payments collected in the period range plus
  subscriptions started in the range and their contracted value,
  printed as totals plus one `key=value` line per period.
- `dashboard`: table counts, active/frozen subscriptions, expiring
  in 30 days, arrears total and count, check-ins in the last 7 days,
  sessions on `--as-of`, and current waitlist size.

## Reports

```bash
gymdesk report dashboard [--as-of 2026-01-15]
gymdesk report arrears [--as-of 2026-01-15]
gymdesk report expiring [--as-of 2026-01-15] [--within-days 30]
gymdesk report utilization [--on 2026-01-05]
gymdesk report inactive [--as-of 2026-01-15] [--days 30]
```

Reports are Markdown on stdout, ready to paste into a document or
redirect to a file: `gymdesk report arrears > arrears.md`.

## CSV import/export

```bash
gymdesk export members [--out members.csv]
gymdesk export plans
gymdesk export trainers
gymdesk export payments
gymdesk import members members.csv
gymdesk import payments - < payments.csv
```

Headers are exact: `id,name,email,phone,status,joined_on` (members),
`id,name,duration_days,price_cents,max_checkins,status` (plans),
`id,name,specialty,status` (trainers),
`id,subscription_id,amount_cents,paid_on,method,reference`
(payments). On import, file ids are ignored and new ids assigned,
except `payments.subscription_id`, which must refer to an existing
subscription. Valid rows import even if other rows fail; each bad
row is reported as `error: row N: ...` and the command exits 1 if
any row failed. A payment row that exactly duplicates an existing
payment is a row error, so re-importing the same file cannot double
the money. Exports guard against spreadsheet formula injection, and
`--out` files are created owner-only (mode 0600) because they
contain member and payment data.

## Web UI and JSON API

```bash
GYMDESK_TOKEN=<your-token> gymdesk --db gym.db serve \
    --host 127.0.0.1 --port 8765
```

Open `http://127.0.0.1:8765/`, log in with the token, and the
dashboard page is shown. The token comes from the environment only
(`--token-env VAR` selects the variable); it is never a command-line
value. On loopback with no token set, one is generated and printed
once to stderr; on a non-loopback host without a token, `serve`
refuses to start.

JSON API (send `Authorization: Bearer <your-token>`, or use the
login cookie):

- `GET /api/dashboard?as_of=YYYY-MM-DD`
- `GET /api/members`, `GET /api/plans`, `GET /api/trainers`,
  `GET /api/subscriptions`, `GET /api/sessions`
- `GET /api/arrears?as_of=YYYY-MM-DD`, `GET /api/expiring?as_of=YYYY-MM-DD`
- `POST /api/members`, `POST /api/plans`, `POST /api/trainers`,
  `POST /api/subscriptions`, `POST /api/sessions`,
  `POST /api/bookings`, `POST /api/checkins`, `POST /api/payments`

Errors are JSON `{"error": "..."}` with 400/401/403/404/409 status
codes (429 when failed login or Bearer-token attempts are
throttled). See `docs/SECURITY.md` for the full web security model
and reverse-proxy deployment.

## Backups

Copy the `.db` file while the app is stopped (or use SQLite online
backup). That single file is the whole gym. CSV exports are for
interchange, not a complete backup.
