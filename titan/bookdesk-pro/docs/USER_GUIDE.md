# BookDesk Pro — User Guide

This guide walks an operator through running a service business on
BookDesk Pro, from first setup to daily use. All examples use
fictional demo data. For installation options see the README; for the
security model see `SECURITY.md`.

## Concepts in one minute

- A **service** is what you sell: duration, price, a cleanup
  **buffer** after each appointment, and an optional **deposit**.
- A **resource** is what gets booked: a staff member, a room, or a
  piece of equipment.
- **Working hours** say when a resource can be booked each weekday;
  **blocks** carve out breaks and time off on specific dates.
- A **booking** ties customer + service + resource + date + start
  time. Its price/deposit are snapshotted, so later price changes do
  not rewrite existing bookings.
- The **waitlist** holds customers who want a slot; when a booking is
  cancelled, the first fitting waitlist entry is booked automatically.
- **Money** is always integer cents (`5000` = 50.00). The **ledger**
  records deposits, payments, refunds, and no-show fees; a customer's
  **balance** is what they owe (negative means credit).

Times are strict 24-hour `HH:MM` (`09:30`, not `9:30`). Dates are
`YYYY-MM-DD`. Weekdays are `mon`..`sun` or `0`..`6` (Monday=0).
Every command takes `--db PATH` (default `bookdesk.db`), before or
after the subcommand. Errors print `Error: ...` and exit with code 2;
nothing is changed by a failed command.

## First run: explore with demo data

```sh
bookdesk --db demo.db init
bookdesk --db demo.db seed-demo     # fictional, labelled; safe to re-run
bookdesk --db demo.db dashboard
bookdesk --db demo.db bookings
bookdesk --db demo.db customer list
```

`seed-demo` is idempotent: running it again creates nothing and says
so. Delete `demo.db` when you are done exploring.

## Setting up your business

```sh
bookdesk --db bookdesk.db init

# Services: 60 minutes, 50.00, 10-minute cleanup buffer, 10.00 deposit
bookdesk service add --name "Haircut" --duration-minutes 60 \
    --price-cents 5000 --buffer-minutes 10 --deposit-cents 1000
bookdesk service add --name "Consultation" --duration-minutes 30 \
    --price-cents 9000 --buffer-minutes 5 --deposit-cents 2000
bookdesk service list

# Resources
bookdesk resource add --name "Chair 1" --kind room
bookdesk resource add --name "Alex (stylist)" --kind staff
bookdesk resource list

# Weekly hours per resource (repeat per weekday; set replaces)
bookdesk hours set --resource 1 --weekday mon --start 09:00 --end 17:00
bookdesk hours set --resource 1 --weekday tue --start 09:00 --end 17:00
# ... and so on for each working day and resource
bookdesk hours list --resource 1

# One-off blocks: lunch, time off, maintenance (24:00 = midnight)
bookdesk block add --resource 1 --date 2027-03-02 \
    --start 12:00 --end 13:00 --reason "Lunch"
bookdesk block list --date 2027-03-02
bookdesk block delete 1

# Customers
bookdesk customer add --name "Dana Example" \
    --email dana@example.invalid --phone "+1 (555) 010-2030"
bookdesk customer list
```

Notes:

- The buffer must fit inside working hours: a 60-minute service with a
  10-minute buffer cannot start at 16:00 in a day ending 17:00,
  because cleanup would run past closing. The last start is 15:50.
- A resource with no hours on a weekday simply has no slots that day.
- Deactivating a service/resource is done via the API/store layer in
  v1; existing bookings are unaffected either way.

## Booking appointments

```sh
# What is free?
bookdesk slots --service 1 --date 2027-03-01
bookdesk slots --service 1 --date 2027-03-01 --resource 1 --step-minutes 30

# Book (start need not be on the slot grid)
bookdesk book --customer 1 --service 1 --resource 1 \
    --date 2027-03-01 --start 09:00 --notes "First visit"

# See the day / a range / one customer
bookdesk bookings --date 2027-03-01
bookdesk bookings --from 2027-03-01 --to 2027-03-07 --status confirmed
bookdesk bookings --customer 1

# Who to remind today?
bookdesk reminders --date 2027-03-01
```

Booking fails with a clear error if the time is outside hours, hits a
block, overlaps another booking *or its buffer*, or the customer
already holds an overlapping confirmed booking that day. Two people
booking the same slot at the same moment cannot both succeed.

## Changes: reschedule, cancel, complete, no-show

```sh
bookdesk reschedule 3 --date 2027-03-02 --start 13:00
bookdesk reschedule 3 --date 2027-03-02 --start 13:00 --resource 2
bookdesk cancel 3
bookdesk complete 4
bookdesk no-show 5                    # fee = booking deposit
bookdesk no-show 5 --fee-cents 2500   # explicit fee
```

Only confirmed bookings can change state; cancelling a completed
booking, for example, is an error and changes nothing. A failed
reschedule leaves the original booking exactly as it was.

### Waitlist

```sh
bookdesk waitlist add --customer 2 --service 1 --date 2027-03-01 \
    --earliest 09:00 --latest 11:00            # any resource
bookdesk waitlist add --customer 3 --service 1 --date 2027-03-01 \
    --earliest 09:00 --latest 11:00 --resource 1
bookdesk waitlist list --date 2027-03-01
bookdesk waitlist cancel 1
```

When a booking is cancelled, the earliest-created waiting entry for
that date and service whose window fits the freed time is booked
automatically, and the cancel output names the promoted booking:

```
Cancelled booking 3.
Waitlist promotion: Booking 7: 2027-03-01 09:00-10:00 [confirmed] ...
```

Entries that do not fit stay waiting for the next cancellation.

## Money: deposits, payments, balances

```sh
bookdesk deposit 7                    # record the booking's deposit
bookdesk deposit 7 --amount-cents 500 # or a partial amount
bookdesk complete 7
bookdesk pay --customer 2 --amount-cents 5000 --booking 7
bookdesk refund --customer 2 --amount-cents 1000 --note "Goodwill"
bookdesk balance 2

# Refund a deposit after cancelling (or completing) a booking:
bookdesk deposit-refund 8             # default: deposit still held
bookdesk deposit-refund 8 --amount-cents 500   # or a partial refund
```

Ledger integrity rules (violations are clean errors, nothing is
recorded):

- Deposits for a booking add up to at most its deposit amount —
  partial deposits are fine, overpaying the deposit is not.
- Refunds and deposit refunds together never exceed what the
  customer actually paid in (payments + deposits) minus what was
  already refunded. You cannot refund money you never received.
- `deposit-refund` only works for a cancelled or completed booking.
  A confirmed booking still holds its deposit; a no-show's deposit
  is settled through the no-show fee instead.
- An explicit no-show fee (`no-show --fee-cents N`) cannot exceed
  the booking price.

Balance = completed prices + no-show fees − payments − deposits paid
+ deposits refunded + refunds. A future confirmed booking does not
count until it is completed. `balance` prints the amount as a decimal
and in cents, and says whether it is owed, credit, or settled.

## Reports

```sh
bookdesk dashboard
bookdesk report day --date 2027-03-01
bookdesk report utilization --from 2027-03-01 --to 2027-03-31
bookdesk report statement --customer 1
bookdesk report waitlist
```

Reports are Markdown, ready to paste into notes or tickets.
Utilization shows, per resource, working minutes (hours minus
blocks), booked minutes, utilization percentage, completed revenue,
and booking count for the range (at most 366 days).

## CSV import/export

```sh
bookdesk export customers --out customers.csv
bookdesk export services > services.csv
bookdesk import customers customers.csv
bookdesk import services - < services.csv    # "-" reads stdin
```

Headers must match exactly (`id,name,email,phone,notes` for
customers; `id,name,duration_minutes,price_cents,buffer_minutes,
deposit_cents,active` for services; the leading `id` column may be
omitted on import, and imported rows always get fresh ids). Valid rows
import even if others fail; each bad row is reported as
`Row error: ...` and the command exits 2 if any row failed. Exported
cells that could be read as spreadsheet formulas are guarded with a
leading apostrophe, which import removes again. Imports are capped
at 5000 rows and about 10M characters of input; split larger files.

## Web UI

```sh
BOOKDESK_TOKEN="$(python3 -c 'import secrets; print(secrets.token_urlsafe(32))')" \
  bookdesk --db bookdesk.db serve --host 127.0.0.1 --port 8000
```

Open `http://127.0.0.1:8000/`, log in with the token, and use the
dashboard, bookings-by-date, customers, services, resources,
waitlist, and reports pages. You can book, cancel (with waitlist
promotion shown), complete, mark no-show, join/cancel the waitlist,
and create customers/services/resources from the browser.

The server refuses to start without a token of at least 16 characters
(use a generated 32+ character token), and the token is only ever read
from the environment. Repeated failed logins from one address are
slowed down automatically. If the UI is reached under another
hostname, add `--allowed-host <hostname>` (repeatable). If it sits
behind a TLS reverse proxy, also add `--secure-cookies` so the
session cookie is only sent over HTTPS; see `SECURITY.md` before
exposing it beyond your own machine or trusted network.

## Backups and moving machines

Your whole business is the database file. Stop the server (or just
copy while idle), then copy `bookdesk.db` (plus `bookdesk.db-wal` /
`bookdesk.db-shm` if present) to your backup location. To move,
install BookDesk Pro on the new machine and point `--db` at the
copied file. Keep backups encrypted — they contain customer contact
details.

## Troubleshooting

- **`Error: ... conflict ...`** — the requested time overlaps another
  booking, its buffer, or a block. Run `slots` for the date to see
  what is actually free; remember buffers block the minutes after an
  appointment.
- **`Error: invalid time '9:00'`** — times need zero-padded `HH:MM`;
  `24:00` is allowed only as an end time.
- **`Error: BOOKDESK_TOKEN ... is not set`** — set the environment
  variable before `serve`; there is deliberately no `--token` flag.
- **Web UI returns 403 for your hostname** — the Host allowlist is
  loopback-only by default; restart with
  `--allowed-host <your-hostname>`.
- **A waitlist entry was not promoted** — promotion needs the same
  date and service, a matching (or "any") resource, and a feasible
  start inside the entry's window at or after the freed start.
  Check `waitlist list` and the day's `slots`.
