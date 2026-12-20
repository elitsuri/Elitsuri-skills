# WeddingDesk Pro

Local-first management software for wedding and event planning studios.
One SQLite file, no subscription, no cloud account, no network: your
couples, vendors, budgets, guest lists and money stay on your computer.

Python 3.11+ standard library only. Version 1.0.0, by TITAN Software
Labs. Proprietary single-business license (see `LICENSE`).

## Features

- **Couples & pipeline** — contacts, wedding date, venue and capacity,
  guest-count estimate, package tier (day-of / partial / full / luxury /
  custom) and price, lead source, and a guarded status pipeline:
  lead → consultation → booked → planning → final-week → completed
  (or cancelled). A wedding cannot be created as completed/cancelled,
  and booked-or-later requires a date; creating one with a past date
  returns a warning. Guest estimates over venue capacity are rejected,
  and confirmed guests (including plus-ones) can never exceed venue
  capacity either — adding, RSVP-ing or lowering capacity past the
  confirmed headcount is refused, and reports flag any legacy
  over-capacity wedding. Moving the wedding date or reviving a
  cancelled wedding re-checks every vendor, inventory and staff
  commitment, so neither can smuggle in a double booking. New
  bookings, guests, payments, invoices, tasks and checklists are
  refused on cancelled/completed weddings.
- **Vendors** — category (venue, catering, photo, video, music/DJ,
  florist, cake, makeup, officiant, transport, rentals, stationery,
  attire), contact, rating, and insurance/license expiry warnings
  (expired and expiring within a configurable window).
- **Vendor bookings** — per-wedding contracts with total, deposit and
  balance due dates and arrival time. Contracting a vendor creates
  the deposit/balance payment schedule automatically, and editing
  the total, deposit or due dates — or cancelling the booking —
  reconciles the unpaid payments in the same transaction (paid rows
  are history and never rewritten; a total below what was already
  paid is refused). Only `contracted` / `paid-in-full` bookings
  reserve the vendor's date: an inquiry or quote neither blocks nor
  is blocked, and carries no payment schedule until contracted.
  `vendor-book --allow-double-book` overrides the clash check
  explicitly.
- **Budget** — planned vs actual by category, contingency percent,
  per-guest cost (confirmed heads, falling back to the estimate,
  rounded half-up), over-budget category alerts, optional per-line
  VAT rate, one currency per wedding (locked once payments, invoices
  or refunds exist). All money is exact integer cents — never floats.
  Supported currencies: USD, EUR, GBP, ILS, AUD, CAD, CHF, JPY, NZD,
  ZAR, INR, AED (JPY amounts are whole yen, no minor unit).
- **Guests & RSVP** — households, plus-ones, meal choice,
  dietary/allergy flags, RSVP counts and response rate,
  capacity-enforced table seating (plus-ones take two seats;
  declining frees the seat and clears any check-in), seating chart,
  and day-of check-in (confirmed guests only). `meals` /
  `dietary_flags` count parties; `meal_heads` / `dietary_heads`
  count heads including plus-ones — the numbers caterers need.
  Invited/maybe guests who are seated do hold their seats.
- **Planning timeline** — a 23-item months-before checklist template
  (idempotent; re-applying after a date change re-anchors open
  tasks to the new date), task owners and due dates, overdue
  detection (cancelled/completed weddings excluded), and a day-of
  run sheet: minute-by-minute events with vendor arrival times and
  overlap warnings (parallel vendor logistics — setup, arrivals,
  teardown — don't warn against each other, but do warn against
  ceremony/reception events). Events far from the wedding date are
  rejected unless `--allow-off-date` is passed. Naive timestamps
  are read as studio-local wall time (see `timezone` below).
- **Payments & invoicing** — client payment schedule generated from
  the package price (deposit %, installments, final payment due
  before the wedding; exact cent split, remainder in the final, due
  dates always in order even for near weddings;
  `--replace-unpaid` discards stray unpaid rows and reschedules),
  vendor payments due (cancelled bookings/weddings excluded),
  overdue alerts, payment receipts, and sequential VAT invoices
  (`INV-0001`, …) with per-line VAT. Invoices must total more than
  zero, cannot be due before they are issued, and a paid invoice
  cannot reopen (void it instead); marking an invoice paid records
  a linked client payment unless `--no-record-payment` is given,
  and voiding a paid invoice removes that payment again.
  Cancellation refunds follow the policy tier — 100% at 180+ days
  before, 75% at 90+, 50% at 60+, 25% at 30+, 10% at 14+, otherwise
  0% — applied to everything the client paid, with earlier manual
  refunds counting toward the tier (they cannot stack past it). A
  dateless lead refunds 100%. Manual refunds on a
  cancelled/completed wedding need `--override`. Cancelling a
  wedding also cancels its vendor bookings (voiding unpaid vendor
  payments), voids open invoices and releases inventory
  reservations. Refunds are recorded with `refund-add`, never as a
  payment labelled "refund".
- **Staff** — planners/coordinators with hourly rate and commission %,
  wedding assignments and day-of shifts (a shift needs both start
  and end; overlapping shifts for the same person are rejected; a
  second timed shift on the same wedding — setup plus teardown — is
  allowed and commission is earned once per wedding), per-wedding
  pay and a payroll report (cancelled weddings excluded).
- **Decor / rental inventory** — quantities, reservation conflicts
  across weddings (a dateless reservation promises stock on every
  date), top-up of an existing reservation, re-reserving after a
  return, partial returns that stay open until every unit is
  accounted for, and damage/loss fees at replacement cost (lost
  items reduce stock).
- **Reports** — dashboard summary, upcoming weddings, budget vs
  actual, vendor payments due, RSVP and seating, run sheet, revenue
  by month and by package, lead conversion by source. Money is
  grouped by currency (`by_currency` in the summary; headline
  figures are the studio currency) and never summed across
  currencies. Rates show `null` instead of a fake number when there
  is no denominator.
- **Import / export / backup** — CSV import/export for guests,
  vendors, budget and payments. Imports are atomic per row (a bad
  row leaves nothing behind), report physical line numbers,
  tolerate Excel's UTF-8 BOM, reject duplicate headers and extra
  values, warn about exact-duplicate rows (`--skip-duplicates` to
  skip them), and exports neutralise spreadsheet formula injection
  (`=`, `+`, `-`, `@` … cells are quoted as text and restored on
  import). JSON backup/restore validates the whole payload
  semantically — all 17 tables required, known columns and settings
  only, enums, ISO dates, money ranges and strict types — in a
  scratch database before an atomic replace, so a bad or truncated
  file never destroys live data. Restoring an empty backup over
  live data requires `--yes`.
- **Local web dashboard** — summary cards, upcoming weddings, overdue
  tasks/payments, vendor warnings, capacity and mixed-currency
  warnings. Binds to localhost only (`127.0.0.1`, `localhost` or
  `::1`), validates the Host header, HTML-escapes everything, no
  external assets. Read-only; changes go through the CLI.
- **Edit / delete / deactivate** — every core entity can be corrected
  from the CLI (`wedding-edit`, `vendor-edit`, `booking-edit`,
  `budget-edit`, `guest-edit`, `task-edit`, `payment-edit`,
  `staff-edit`, `item-edit`, `table-edit`, plus `*-delete` and
  `*-deactivate` commands and `guest-rsvp --no-plus-one`), so typos
  never need hand-editing SQLite. Paid payments are history and
  cannot be edited or deleted.

## Quick start

Windows: double-click `install.bat` once (offline; creates a local
`.venv`, downloads nothing), then `run.bat` to open the dashboard.
`run.bat <command>` passes arguments to the CLI and returns its exit
code. `build-exe.bat` optionally builds a standalone EXE with a
pinned PyInstaller (needs internet for PyInstaller itself; the app
ships as source and needs no EXE).

Any platform:

```bash
cd weddingdesk-pro
python3 launcher.py demo            # seed realistic demo data
python3 launcher.py report summary  # dashboard numbers as JSON
python3 launcher.py serve --open    # http://127.0.0.1:8768/
```

`demo` is idempotent and refuses to merge demo data into a database
that already has records (use a fresh `--db` file, or `demo --force`
to merge anyway). Or install the console script: `pip install .`
then `weddingdesk …` (build isolation may download setuptools; the
launcher needs nothing).

The database defaults to `weddingdesk.db` in the current folder;
override with `--db PATH` or the `WEDDINGDESK_DB` environment
variable. The parent folder must already exist — a typo'd path is an
error, not a fresh empty database. Back it up by copying the file,
or with `backup`.

## CLI reference

91 commands. Money arguments are decimal amounts (`6500.00`;
thousands separators must group by three, so `12,34` is rejected
rather than read as 1,234.00). Output is JSON (`--json` is accepted
before or after the command and is the default). Domain errors
print `error [CODE]: message` to stderr and exit 1; codes are
stable (`VALIDATION`, `CONFLICT`, `NOT_FOUND`, `CAPACITY`,
`DOUBLE_BOOKED`, `BACKUP`, `DB`, …). Command-line usage errors
(unknown command/option) exit 2 with usage text, as usual for
argparse. Run `weddingdesk <command> --help` for options.

```text
demo [--force]  serve [--open]  settings  set key=value...
wedding-add  wedding-list  wedding-show  wedding-status  wedding-cancel
wedding-edit  wedding-delete
vendor-add  vendor-list  vendor-warnings  vendor-book  vendor-bookings
vendor-edit  vendor-deactivate  vendor-delete
booking-edit  booking-delete
budget-add  budget-list  budget-summary  budget-edit  budget-delete
table-add  table-list  table-edit  table-delete
guest-add  guest-list  guest-rsvp [--no-plus-one]  guest-seat
guest-checkin  guest-edit  guest-delete
rsvp-summary  seating
task-add  checklist  task-list  task-done  task-edit  task-delete
tasks-overdue
timeline-add [--allow-off-date]  timeline-delete  run-sheet
payment-schedule [--replace-unpaid]  payment-add  payment-record
payment-list  payment-edit  payment-delete
payments-overdue  refund-add [--override]
invoice-create  invoice-list  invoice-show
invoice-status [--no-record-payment]
staff-add  staff-list  staff-assign  staff-edit  staff-deactivate
staff-delete  assignments  assignment-delete  payroll
item-add  item-list  item-reserve  item-return  item-edit
item-deactivate  item-delete
reservations  reservation-cancel  reservation-delete
report summary|upcoming|budget|vendor-due|revenue-month|
       revenue-package|conversion|overdue
export-guests|export-vendors|export-budget|export-payments [--out FILE]
import-guests|import-vendors|import-budget|import-payments
       [--skip-duplicates] FILE
backup [--out FILE]  restore [--yes] FILE
```

Example flow:

```bash
weddingdesk wedding-add "Emma Wilson" --partner2 "Jack Murphy" \
  --date 2027-06-12 --venue "Rosewood Manor" --venue-capacity 180 \
  --guests 140 --package full --price 6500.00 --status booked
weddingdesk checklist 1
weddingdesk payment-schedule 1 --deposit-percent 30 --installments 2
weddingdesk vendor-add "Golden Fork Catering" --category catering \
  --insurance-expires 2027-01-14
weddingdesk vendor-book 1 1 --status contracted --total 11200.00 \
  --deposit 3360.00 --deposit-due 2026-12-20 --balance-due 2027-05-29
weddingdesk guest-add 1 "Ava Thompson" --household Thompson \
  --rsvp confirmed --meal chicken --plus-one
weddingdesk table-add 1 "Table 1" --capacity 10
weddingdesk guest-seat 1 1
weddingdesk report summary
```

Settings (`set key=value`): `business_name`, `currency`, `timezone`
(IANA name such as `Europe/London`; empty = this computer's local
timezone — "today" for overdue flags and refund tiers is
studio-local, never UTC), `vat_bps` (2000 = 20%),
`contingency_percent`, `deposit_percent`, `invoice_due_days`,
`insurance_warn_days`.

## Data & privacy

Everything lives in one SQLite file on your machine. The app makes no
network calls; the dashboard listens on localhost only. Demo data
(`examples/demo-data.json`) is entirely fictional. CSV exports and
JSON backups contain whatever you entered — treat them like the
database. There are no user accounts or passwords; protect the file
with your operating-system account.

## Limitations

- Single studio / single location; no multi-user sync or cloud backup
  (copy the database file, or use `backup`).
- The web dashboard is read-only; data entry is via the CLI.
- Payments are recorded, not processed — use your bank/card reader.
- No email/SMS sending; RSVP is tracked, not collected online.
- One currency per wedding; reports group by currency, with no
  conversion between them.
- Cancellation refund tiers are fixed policy (see Features); manual
  refunds are supported for exceptions.
