# FleetDesk Pro — User Guide

This guide walks through day-to-day use from the command line. The
web UI shows the dashboard, vehicles, and due list in the browser
(plus login/logout forms); creating vehicles, fuel, maintenance,
and expenses over HTTP is done through its JSON API, not HTML entry
forms. Start it with `fleetdesk serve`.

## Conventions

- Every command takes a global `--db PATH` **before** the
  subcommand. Default: `fleetdesk.db` in the current directory.
  Use one database file per fleet.
- Money is **integer cents**: `--cost-cents 8075` means 80.75 in
  your currency. Fuel is **integer millilitres**:
  `--volume-ml 47500` means 47.5 litres. Distances are whole
  kilometres.
- Dates are `YYYY-MM-DD`. Commands that depend on "today" accept
  `--today YYYY-MM-DD` so you can preview or reproduce a report.
- Success exits 0. A rejected entry prints `Error: ...` and exits 2,
  and leaves the database unchanged.
- Run `fleetdesk --help` or `fleetdesk <command> --help` any time.

## First run: explore with demo data

```bash
fleetdesk --db demo.db init
fleetdesk --db demo.db demo
fleetdesk --db demo.db dashboard
fleetdesk --db demo.db due
fleetdesk --db demo.db licences
fleetdesk --db demo.db vehicle-list
fleetdesk --db demo.db report costs
```

The demo seed is fictional and labelled (DEMO plates and
"(fictional)" driver/vendor names; the seeded drivers have no email
addresses) and includes an overdue plan, a due-soon plan, fuel
fills with two full tanks, maintenance, and expenses. It
only seeds an empty database; running it again changes nothing. Use
a throwaway file like `demo.db` so your real database starts clean.
`examples/demo-data.json` shows the shape of the demo set.

## Setting up your fleet

```bash
fleetdesk --db fleet.db init

fleetdesk --db fleet.db vehicle-add --plate AB-1234 \
    --make "Example" --model "Cargo Van" --year 2021 \
    --fuel-type diesel --odometer-km 84500 \
    --purchase-date 2023-03-15 --purchase-cents 1850000

fleetdesk --db fleet.db driver-add --name "Demo Driver" \
    --licence-number DEMO-LIC-001 --licence-category B \
    --licence-expiry 2027-05-31 --email driver@example.invalid
```

Plates are unique and stored upper-case. Vehicle status starts as
`active`; change it with
`fleetdesk --db fleet.db vehicle-status 1 maintenance`
(or `retired` when a vehicle leaves the fleet — retired vehicles
drop out of the due report).

IDs are shown in list output (`#1`, `#2`, ...) and are what other
commands reference:

```bash
fleetdesk --db fleet.db vehicle-list
fleetdesk --db fleet.db vehicle-list --status active
fleetdesk --db fleet.db driver-list --active-only
```

## Assigning vehicles to drivers

```bash
fleetdesk --db fleet.db assign --vehicle-id 1 --driver-id 1 \
    --start-date 2026-01-05 --odometer-start-km 84500
# ... later, when the vehicle comes back:
fleetdesk --db fleet.db unassign 1 --end-date 2026-01-20 \
    --odometer-end-km 84980
```

Rules enforced for you:

- The vehicle and driver must both be active.
- If the driver has a licence expiry date, it must not be before
  the start date, nor before the end date when one is given
  (expiring on the day itself is fine). Open-ended assignments are
  checked against the start date only — watch `licences` for a
  licence expiring while one runs.
- A vehicle or driver cannot have two overlapping assignments;
  an assignment without `--end-date` is open-ended and blocks all
  later ones until closed.
- Odometer readings can never go backwards — not here, and not on
  fuel or maintenance records either. A higher reading advances the
  vehicle's odometer automatically.

## Maintenance plans and the due list

Create a recurring plan by distance, by time, or both:

```bash
fleetdesk --db fleet.db plan-add --vehicle-id 1 \
    --kind "Oil and filter change" \
    --interval-km 10000 --interval-days 365 \
    --last-done-date 2025-06-01 --last-done-km 80000

fleetdesk --db fleet.db plan-list --vehicle-id 1
fleetdesk --db fleet.db due
```

`due` lists every active plan on a non-retired vehicle, overdue
first, then due soon (within 14 days or 500 km), then ok, then
unknown (no baseline to compute from). If you omit the last-done
baseline, the purchase date and 0 km are used as the fallback.

When the work is done, record it against the plan and the baseline
advances automatically:

```bash
fleetdesk --db fleet.db maintenance-add --vehicle-id 1 --plan-id 1 \
    --date 2026-01-12 --odometer-km 84980 \
    --kind "Oil and filter change" --cost-cents 12900 \
    --vendor "Example Garage"
```

Maintenance without `--plan-id` is fine too (one-off repairs).

## Fuel and expenses

```bash
fleetdesk --db fleet.db fuel-add --vehicle-id 1 --driver-id 1 \
    --date 2026-01-10 --odometer-km 84900 \
    --volume-ml 47500 --cost-cents 8075 --full-tank

fleetdesk --db fleet.db expense-add --vehicle-id 1 \
    --date 2026-01-01 --category insurance --amount-cents 64000 \
    --vendor "Example Insurance Co"
```

Mark fills that brim the tank with `--full-tank`: consumption
(ml per 100 km) is computed full-tank to full-tank, so two full
tanks are needed before an efficiency figure appears in the vehicle
report. Expense categories: insurance, tax, toll, parking, repair,
tyres, cleaning, fine, other.

## Watching licence expiries

```bash
fleetdesk --db fleet.db licences                 # next 60 days
fleetdesk --db fleet.db licences --within-days 90
fleetdesk --db fleet.db licences --today 2026-06-01
```

Expired licences are included and shown as expired, so nothing
falls off the list by being already late.

## Dashboard and reports

```bash
fleetdesk --db fleet.db dashboard
fleetdesk --db fleet.db report dashboard
fleetdesk --db fleet.db report due
fleetdesk --db fleet.db report licences
fleetdesk --db fleet.db report costs
fleetdesk --db fleet.db report costs \
    --start-date 2026-01-01 --end-date 2026-03-31
fleetdesk --db fleet.db report vehicle --vehicle-id 1
```

Reports are Markdown: redirect them to a file or paste them into
any document. The vehicle report shows fuel/maintenance/expense
totals, the expense category breakdown, distance driven, cost per
kilometre, and fuel efficiency. The costs report does the same
across the fleet, optionally for a date range.

## CSV import and export

Kinds: `vehicles`, `drivers`, `fuel`, `maintenance`. Use `-` for
stdout/stdin.

```bash
fleetdesk --db fleet.db export vehicles vehicles.csv
fleetdesk --db fleet.db export fuel - > fuel.csv
fleetdesk --db fleet.db import drivers drivers.csv
```

Headers must match exactly (export once to see them). Import
validates every row through the same rules as manual entry, imports
the good rows, and reports each bad row by number; the exit code is
2 if any row failed. Fuel and maintenance rows reference vehicles by
plate, so import vehicles first. Exports guard against spreadsheet
formula injection and are written owner-only (mode 0600).

CSV scope is vehicles, drivers, fuel, and maintenance only:
assignments, maintenance plans, and expenses are **not** exported
or imported, and imported fuel/maintenance rows carry no driver or
plan link. Within that scope, a restore reproduces the data
exactly: export all four kinds, then into a fresh database import
vehicles, drivers, fuel, and maintenance (in that order) and the
vehicles (including final odometers), drivers, fuel and
maintenance history, totals, and fuel efficiency all match the
source. History rows are applied in odometer order; importing
history into a vehicle that already has records of that kind keeps
strict odometer monotonicity, so rows below its current reading
are reported as row errors. For a complete backup, copy the
database file itself (see Backups).

## Web UI

```bash
FLEETDESK_TOKEN='choose-a-long-random-token' \
    fleetdesk --db fleet.db serve --host 127.0.0.1 --port 8765
```

Open `http://127.0.0.1:8765` and log in with the token
(16-512 characters, letters/digits and `. _ ~ -` only). Login
exchanges it for a derived session cookie that expires after
12 hours; the cookie never contains the token itself. Signing out
clears the browser cookie only — a copied session value stays
valid until it expires, so rotate the token to revoke immediately.
Repeated failed logins from one address are locked out briefly.
Without `FLEETDESK_TOKEN` on a loopback bind, a token is generated
and printed once to the terminal; serving on a non-loopback host
without `FLEETDESK_TOKEN` refuses to start. Keep it on loopback
unless you put TLS in front of it (and then set
`FLEETDESK_COOKIE_SECURE=1`); see [SECURITY.md](SECURITY.md).
Stop with Ctrl+C.

## Backups

The database is one file. Stop the server (if running) and copy it:

```bash
cp fleet.db fleet-backup-2026-01-15.db
```

Restoring is copying it back. CSV exports are a useful second,
human-readable copy of the main records.

## Troubleshooting

- **`Error: ... overlap ...`** — the vehicle or driver already has
  an assignment covering those dates. Close it with `unassign`
  first, or pick different dates.
- **`Error: ... odometer ...`** — the reading is below the vehicle's
  current odometer. Check for a typo; readings never go backwards.
- **Plan shows `unknown`** — no last-done baseline and no purchase
  date to fall back on. Record a maintenance entry against the plan
  or recreate it with `--last-done-date`/`--last-done-km`.
- **No fuel efficiency figure** — fewer than two full-tank fills, or
  zero distance between them. Keep marking `--full-tank`.
- **Import reports row errors** — the message names the row and the
  reason; fix those rows and re-import (already-imported rows will
  be reported as duplicates, which is safe to ignore).
- **Web UI rejects the Host header** — you reached it under a name
  other than localhost/127.0.0.1. Use the loopback address, or see
  the reverse-proxy note in [SECURITY.md](SECURITY.md).
