# HotelDesk Pro — User Guide

This guide is the complete command reference for the `hoteldesk` CLI,
plus the web dashboard and CSV formats. For a five-minute tour, start
with the README quickstart.

## Conventions

- Every command is `hoteldesk [--db PATH] <command> ...`. `--db`
  defaults to the `HOTELDESK_DB` environment variable, or
  `hoteldesk.db` in the current folder. The database file is created
  on first use.
- Dates are ISO format: `YYYY-MM-DD` (for example `2027-07-10`).
- Money amounts are decimal strings: `120`, `120.5`, `120.50`. At most
  two decimal places; no thousands separators or currency symbols.
- A stay occupies the nights from check-in up to — but not including —
  check-out. Checking out on Friday and another guest checking in on
  Friday is fine.
- Errors print a message to stderr and exit with code 1. Nothing is
  half-saved: each operation either completes fully or not at all.
- `hoteldesk <command> --help` shows the exact flags for any command.

## Getting started

### `init`

Create (or open) the database and seed default settings
(property name "My Hotel", currency USD, tax 0%).

```bash
hoteldesk --db hoteldesk.db init
```

### `demo`

Seed fictional demo data: 3 room types, 8 rooms, 1 seasonal rate rule,
5 guests, and sample reservations (one checked in, one upcoming, one
completed with payment), plus a housekeeping task and a maintenance
ticket. Dates are relative to today. Refused if room types already
exist — use a fresh database file to reseed.

```bash
hoteldesk --db demo.db demo
hoteldesk --db demo.db dashboard
```

## Settings

### `settings show`

Show property name, currency, and tax rate.

### `settings set [--property-name NAME] [--currency CODE] [--tax-bp N]`

Update any subset of settings. `--tax-bp` is the tax rate in basis
points applied to the room total: `1000` = 10%, `750` = 7.5%,
`0` = no tax. Tax is charged on new reservations only; existing folios
are not recalculated.

```bash
hoteldesk settings set --property-name "Harbor View Guesthouse" --currency USD --tax-bp 1000
hoteldesk settings show
```

## Room types

### `room-type add --name NAME --capacity N --base-rate AMOUNT [--description TEXT]`

Names are unique ignoring case. Capacity is the maximum guests
(adults + children). Base rate is the nightly price when no seasonal
rule applies.

### `room-type list`

```bash
hoteldesk room-type add --name "Double" --capacity 2 --base-rate 120.00 --description "Sea view"
hoteldesk room-type add --name "Family" --capacity 4 --base-rate 180.00
hoteldesk room-type list
```

## Rooms

### `room add --room-type-id ID --number NUMBER [--floor N] [--status STATUS] [--notes TEXT]`

Room numbers are unique ignoring case (`101`, `1A`, `Garden-2` all
work). Status defaults to `clean`; valid values: `clean`, `dirty`,
`cleaning`, `out_of_order`. Out-of-order rooms cannot be booked and
are excluded from availability.

### `room list [--status STATUS]`

### `room status ID STATUS`

Set a room's status, for example after cleaning or when taking a room
out of service.

```bash
hoteldesk room add --room-type-id 1 --number 101 --floor 1
hoteldesk room list --status dirty
hoteldesk room status 1 clean
```

## Seasonal rates

### `rate add --room-type-id ID --name NAME --start-date DATE --end-date DATE --nightly-rate AMOUNT [--priority N]`

A rule covers every night from start to end date inclusive. When
several rules cover a night, the highest `--priority` wins; on a tie,
the most recently added rule wins; if none cover it, the base rate
applies. Use priority to layer a holiday rule (priority 20) over a
summer rule (priority 10) over the base rate.

### `rate list [--room-type-id ID]`

### `rate delete ID`

Deleting a rule affects future quotes and bookings only; existing
reservations keep the charges they were booked with.

```bash
hoteldesk rate add --room-type-id 1 --name "Summer" --start-date 2027-07-01 \
  --end-date 2027-08-31 --nightly-rate 160.00 --priority 10
hoteldesk rate list --room-type-id 1
hoteldesk rate delete 1
```

## Guests

### `guest add --full-name NAME [--email EMAIL] [--phone PHONE] [--country COUNTRY] [--notes TEXT]`

Email is optional; if given it must look like an email address.

### `guest list [--search TEXT]`

Search matches name, email, and phone substrings.

```bash
hoteldesk guest add --full-name "Alex Example" --email alex@example.com --country "Exampleland"
hoteldesk guest list --search alex
```

## Quotes and availability

### `quote --room-type-id ID --check-in DATE --check-out DATE`

Per-night breakdown with the rate applied to each night, room total,
tax, and grand total. No room is held by a quote. Quotes (and therefore
reservations) are capped at 366 nights.

### `availability --check-in DATE --check-out DATE [--guests N] [--room-type-id ID]`

Rooms that fit the party size, are not out of order, and have no
overlapping active reservation (`reserved` or `checked_in`) for those
nights.

```bash
hoteldesk quote --room-type-id 1 --check-in 2027-07-10 --check-out 2027-07-12
hoteldesk availability --check-in 2027-07-10 --check-out 2027-07-12 --guests 2
```

## Reservations

### `reservation create --guest-id ID --room-id ID --check-in DATE --check-out DATE [--adults N] [--children N] [--channel CHANNEL] [--deposit AMOUNT] [--notes TEXT]`

Defaults: 1 adult, 0 children, channel `direct`, no deposit.
Channels: `direct`, `phone`, `walk_in`, `ota`, `other`.
Fails if the party exceeds the room type's capacity, the room is out
of order, an active reservation overlaps those nights, the stay is
longer than 366 nights, or the deposit exceeds the grand total
(room total plus tax). On success, the room charge and tax charge are
posted to the folio (a zero-rate stay posts no room charge), a deposit
(if given) is recorded as a payment, and the booked first-night rate
is snapshotted on the reservation for cancellation-fee purposes.

### `reservation list [--status STATUS] [--from-date DATE] [--to-date DATE]`

Statuses: `reserved`, `checked_in`, `checked_out`, `cancelled`,
`no_show`. Date filters match reservations overlapping the range.

### `reservation show ID`

Reservation details with guest, room, dates, totals, and status.

### `reservation cancel ID [--cancel-date DATE]`

Only a `reserved` reservation can be cancelled. The fee depends on how
far ahead of check-in the cancellation happens (default: today):

| When cancelled | Fee |
| --- | --- |
| 7+ days before check-in | none |
| 2–6 days before check-in | 50% of the room total |
| 0–1 days before, or after check-in date | first night's rate |

Room and tax charges are voided; the fee (if any) appears on the folio
as a `cancellation_fee` charge, so a deposit can be refunded or kept
against it by recording payments/adjustments. The "first night" is the
rate snapshotted when the reservation was booked — later rate-rule
changes do not change the fee — and the fee never exceeds the booked
room total. The cancel date must not be before the reservation was
created or after check-out. (`--date` is accepted as an alias for
`--cancel-date`.)

### `reservation no-show ID [--date DATE]`

Only from `reserved`, and only on or after the check-in date
(default: today). Fee is the booked first night's rate, capped at the
room total; charge handling matches cancellation.

### `reservation check-in ID [--date DATE]`

Only from `reserved`. The date (default: today) must fall inside the
stay — on or after check-in and before check-out. The room must be
`clean`: check-in is refused for `dirty`, `cleaning`, or
`out_of_order` rooms, and when another guest is already checked in to
the room. (`--on-date` is accepted as an alias for `--date` here and
on the other `--date` flags below.)

### `reservation check-out ID [--date DATE]`

Only from `checked_in`. Marks the room `dirty` (unless it is
`out_of_order`, which is preserved) and creates a housekeeping task
for the date (default today). Settle the folio before or after
check-out — any unpaid balance shows up in `arrears`.

```bash
hoteldesk reservation create --guest-id 1 --room-id 1 \
  --check-in 2027-07-10 --check-out 2027-07-12 --adults 2 --channel phone --deposit 50.00
hoteldesk reservation list --status reserved
hoteldesk reservation show 1
hoteldesk reservation check-in 1 --date 2027-07-10
hoteldesk reservation check-out 1 --date 2027-07-12
hoteldesk reservation cancel 2 --cancel-date 2027-07-01
hoteldesk reservation no-show 3 --date 2027-07-10
```

## Folio: charges and payments

### `charge add --reservation-id ID --kind KIND --amount AMOUNT [--description TEXT] [--charge-date DATE]`

Kinds: `room`, `breakfast`, `minibar`, `laundry`, `parking`, `tax`,
`cancellation_fee`, `other`. Amount must be non-zero; a negative
amount is an adjustment (for example a goodwill discount under
`other`), except `cancellation_fee`, which must be positive. Charges
cannot be added to cancelled/no-show reservations (except a positive
cancellation fee).

### `charge void ID`

Void a charge: excluded from totals, kept for audit. Use this instead
of deleting mistakes. `room`, `tax`, and `cancellation_fee` charges
cannot be voided — they are the booked price and fee; record an
`other` adjustment instead. Payments can be voided with
`payment void`.

### `payment add --reservation-id ID --amount AMOUNT [--method METHOD] [--paid-date DATE] [--reference TEXT]`

Amount must be positive. Methods: `cash`, `card` (default),
`transfer`, `other`. Reference is free text (card slip number,
transfer ID, "deposit", ...).

### `payment void ID`

Void a payment (for example a bounced transfer).

### `folio RESERVATION_ID`

The full bill: reservation summary, active charges, active payments,
charges total, payments total, and balance due (negative means the
guest has overpaid / is owed a refund).

```bash
hoteldesk charge add --reservation-id 1 --kind breakfast --amount 18.00 --description "2x breakfast"
hoteldesk charge add --reservation-id 1 --kind other --amount -10.00 --description "Goodwill discount"
hoteldesk payment add --reservation-id 1 --amount 100.00 --method card --reference "slip-42"
hoteldesk folio 1
hoteldesk charge void 5
hoteldesk payment void 3
```

## Housekeeping

### `housekeeping add --room-id ID --task-date DATE [--assignee NAME] [--notes TEXT]`

### `housekeeping list [--status STATUS] [--task-date DATE]`

Statuses: `pending`, `in_progress`, `done`.

### `housekeeping status ID STATUS`

Marking a task `done` returns the room to `clean` if it was `dirty` or
`cleaning` — unless a guest is currently checked in to the room, in
which case the room status is left unchanged.

```bash
hoteldesk housekeeping list --task-date 2027-07-12
hoteldesk housekeeping status 1 done
```

## Maintenance

### `maintenance add --room-id ID --title TEXT [--priority PRIORITY] [--reported-date DATE] [--notes TEXT]`

Priorities: `low`, `normal` (default), `high`, `urgent`.

### `maintenance list [--status STATUS]`

Statuses: `open`, `in_progress`, `resolved`.

### `maintenance status ID STATUS [--date DATE]`

Resolving stamps the resolved date; reopening clears it. To stop
selling a room while it is repaired, also set `room status ID
out_of_order`.

```bash
hoteldesk maintenance add --room-id 1 --title "Shower head leaking" --priority high
hoteldesk maintenance list --status open
hoteldesk maintenance status 1 resolved
```

## Reports

### `dashboard [--date DATE]`

The day at a glance (default today): total rooms, occupied tonight,
arrivals, departures, dirty rooms, open maintenance, pending
housekeeping, month-to-date revenue (payments received), arrears
total, and the arrival/departure lists.

### `occupancy --start DATE --end DATE`

Per-day rooms sold, occupancy %, and room revenue, plus totals:
room-nights sold/available, occupancy, ADR (average daily rate), and
RevPAR (revenue per available room). Range is at most 366 days. Rooms
sold counts distinct rooms per night and revenue is counted once per
room-night, so overlapping sold stays in imported data can never push
occupancy above 100% or double-count revenue (a checked-in stay is
preferred over a reserved one, which is preferred over a checked-out
one, when they overlap).

### `arrears`

Checked-out reservations that still owe money, largest balance first,
with guest name, room number, and check-out date.

```bash
hoteldesk dashboard
hoteldesk occupancy --start 2027-07-01 --end 2027-07-31
hoteldesk arrears
```

Revenue by room type, channel mix, and the housekeeping board are
available on the web dashboard's `/reports` and `/housekeeping` pages.

## CSV import and export

### `export TABLE [--out FILE]`

Without `--out`, CSV is written to stdout. Cells that could be
interpreted as spreadsheet formulas are neutralized with a leading
apostrophe.

### `import TABLE FILE`

The file's header must match the table's columns (`id`, `created_at`,
and the reservations `first_night_cents` snapshot column may be
omitted; omitted snapshots default to 0). Import is all-or-nothing:
validation and insertion run in a single transaction, so if any row
is invalid — or a concurrent booking got there first — nothing is
inserted and every error is listed. Reservation rows are re-checked
for overlaps and capacity, exactly like bookings made interactively,
and deposits must not exceed the room total plus tax. Settings rows
accept only `property_name`, `currency`, and `tax_bp` with the same
value rules as `settings set`. Live charges other than a positive
`cancellation_fee` are rejected on cancelled/no-show reservations
(voided historical charges import fine). Explicit `id` values are
capped at 1,000,000,000; rows without an `id` are assigned ids that
skip explicit ids elsewhere in the file, so mixed files import
cleanly. Money columns in CSV are integer cents (`base_rate_cents`,
`amount_cents`, ...), dates are `YYYY-MM-DD`.

Importing reservations does not create folio charges: the stored
`total_room_cents` / `tax_cents` are taken as given, so import the
matching `charges` (and `payments`) rows too if you want folios and
balances to reflect the stay.

Tables: `settings`, `room_types`, `rooms`, `rate_rules`, `guests`,
`reservations`, `charges`, `payments`, `housekeeping_tasks`,
`maintenance_tickets`.

Recommended order when importing into a fresh database (foreign keys):
`settings`, `room_types`, `rooms`, `rate_rules`, `guests`,
`reservations`, `charges`, `payments`, `housekeeping_tasks`,
`maintenance_tickets`.

```bash
hoteldesk export guests --out guests.csv
hoteldesk export reservations --out reservations.csv
hoteldesk --db new.db import guests guests.csv
```

## Web dashboard

### `serve [--host HOST] [--port PORT]`

Starts the local web dashboard (default `127.0.0.1:8765`). Pages:
`/` dashboard, `/rooms`, `/reservations`, `/guests`, `/housekeeping`,
`/reports`. Forms cover room status, reservation
create/cancel/check-in/check-out, charge and payment entry,
housekeeping and maintenance status, and adding guests and rooms —
the same rules as the CLI, because both use the same service layer.

To reach it from another computer on your network, set a token and
bind beyond localhost:

```bash
HOTELDESK_TOKEN=choose-a-long-random-token hoteldesk serve --host 0.0.0.0 --port 8765
```

Then open `http://<computer-address>:8765/?token=<token>` once in the
browser; it sets a cookie for subsequent visits. Starting with a
non-localhost `--host` and no `HOTELDESK_TOKEN` is refused. Every
form carries a CSRF token that is verified on submit — including in
tokenless localhost mode — so other websites open in your browser
cannot submit bookings or payments to your dashboard. List pages show
at most the first 500 records, with a note when more exist. See
SECURITY.md before exposing the dashboard beyond your own machine.

## Backup and moving data

- **Backup**: copy the `.db` file (stop the server first, or copy
  while idle). That single file is the entire property database.
- **Move to a new computer**: install HotelDesk Pro there and copy the
  `.db` file across; point `--db` at it.
- **Extract for accounting**: `export` the tables you need as CSV.

## Troubleshooting

| Message | Meaning / fix |
| --- | --- |
| `... overlaps ...` / conflict on create | The room already has an active reservation for some of those nights. Check `availability` or pick another room. |
| Capacity error | Adults + children exceed the room type's capacity. Choose a larger room type. |
| Room out of order | Set the room back with `room status ID clean` once repaired. |
| Invalid transition | For example checking out a reservation that was never checked in, or cancelling after check-in. Follow `reserved -> checked_in -> checked_out`. |
| `demo data already seeded` | The database already has room types. Use a new `--db` file for the demo. |
| Serve refuses non-localhost host | Set `HOTELDESK_TOKEN` in the environment first. |
| Import rolled back | Read the listed row errors, fix the CSV, re-import. Nothing was partially inserted. |
