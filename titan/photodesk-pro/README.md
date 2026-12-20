# PhotoDesk Pro

Local-first management software for photography studios. One SQLite
file, no subscription, no cloud account, no network: your clients,
shoots, gear and money stay on your computer.

Python 3.11+ standard library only. Version 1.0.0, by TITAN Software
Labs. Proprietary single-business license (see `LICENSE`).

## Features

- **Clients & lead pipeline** — client type (family, corporate,
  wedding, newborn, maternity, portrait, event, commercial), lead
  source, allergies/pet notes, minor clients with guardian and
  consent tracking, model-release status, and a guarded lead
  pipeline: lead → contacted → consultation → quoted → booked →
  client (or lost, revivable), with follow-up dates that surface
  when due (`leads-followup`) and per-client lifetime value.
- **Photographers** — specialties, working days and hours, commission
  %, license/insurance expiry warnings (expired and expiring within
  a configurable window), and time off that blocks bookings (and
  cannot be added over booked shoots).
- **Packages & add-ons** — session type, duration, price, included
  digitals/prints, deposit percent, turnaround days and buffer
  minutes; add-ons (extra hour, album, second shooter…) attach to
  bookings and flow into the balance.
- **Shoots & conflict detection** — bookings move inquiry → booked →
  shot → culling → editing → proofing → delivered → archived
  (cancelled/no-show only before the shoot; a cancelled booking
  revives to inquiry). The occupied window includes buffer time and
  travel time both ways, and conflicts are checked for the
  photographer, the studio space, every reserved gear item and every
  assigned second shooter — plus working days/hours and time off.
  Inquiries neither block nor are blocked. Editing, rescheduling,
  reviving, recurring series and waitlist conversion all re-check
  conflicts atomically. Outdoor shoots support weather holds.
- **Contracts & releases** — contract, model-release, minor-consent
  and print-release records per booking; a shoot cannot be marked
  shot until the contract is signed (and guardian consent is in
  place for minors).
- **Proofing galleries** — proof total vs selected counts; selections
  beyond the package's included digitals are charged per extra image
  and added to the balance. Delivery stage deadlines follow the
  package turnaround (culling 25%, editing 60%, proofing 85%,
  delivered 100%) with overdue pipeline alerts.
- **Payments & invoicing** — deposit/final schedule created
  automatically on booking and reconciled when price, deposit or
  travel fee changes (paid rows are history and never rewritten);
  exact-cent installment schedules (remainder in the final payment);
  travel fees per kilometre beyond a free allowance; overdue alerts;
  sequential VAT invoices (`INV-0001`, …, never reused) with per-line
  VAT — a paid invoice cannot reopen, marking paid records a linked
  payment, voiding offsets it. Cancellation forfeits a tiered share
  of the deposit — 0% at 14+ days notice, 25% at 7+, 50% at 3+, 75%
  at 2, 100% under 2 — refunding everything else collected (earlier
  refunds count toward it); no-show fee is a configurable percent of
  the price. All money is exact integer cents — never floats.
  Supported currencies: USD, EUR, GBP, ILS, AUD, CAD, CHF, JPY, NZD,
  ZAR, INR, AED (JPY amounts are whole yen, no minor unit).
- **Print & product orders** — prints, albums, wall art and digital
  products with quantity, unit price, lab cost and margin, vendor and
  tracking, and a fulfilment pipeline (pending → ordered →
  in-production → shipped → delivered); cancelling voids unpaid
  order payments.
- **Equipment inventory** — cameras, lenses, lighting, backdrops and
  props with serials, replacement cost, assigned photographer, and a
  lifecycle (available / maintenance / calibration / damaged / lost /
  retired). Reservations conflict-check against overlapping shoots;
  maintenance gear is bookable again after its return date; damage
  or loss on return charges a fee and marks the item.
- **Second shooters & payroll** — assignments with role, flat fee
  and/or hourly rate, conflict-checked against the person's own
  shoots and other assignments; payroll reports commission on
  collected money (refund clawback, tips on top) separately from
  assignment pay scheduled/owed/paid, per photographer and currency.
- **Gift cards & session packs** — issued/redeemed with balances,
  expiry and idempotent ledgers (a retried redemption never
  double-spends); packs track credits used/refunded/exhausted.
- **Expenses & profit** — categorized expenses (lab, gear, travel,
  studio rent, props, software, marketing, insurance…) with VAT
  split, optionally linked to a booking, and a per-currency profit
  report (net collected minus expenses).
- **Reports** — dashboard summary, upcoming shoots, delivery
  pipeline, overdue payments/pipeline, outstanding balances, revenue
  by month/package/photographer, inquiry conversion and
  cancel/no-show rates, turnaround SLA compliance, photographer
  utilization, orders and margins, lead pipeline, gear alerts,
  expenses, profit. Money is grouped by currency and never summed
  across currencies. Rates show `null` instead of a fake number when
  there is no denominator.
- **Import / export / backup** — CSV import/export for clients,
  photographers, packages, gear, bookings and expenses. Imports are
  atomic per row (a bad row leaves nothing behind), report physical
  line numbers, tolerate Excel's UTF-8 BOM, reject duplicate headers
  and extra values, warn about exact-duplicate rows
  (`--skip-duplicates` to skip them), and exports neutralise
  spreadsheet formula injection. JSON backup/restore validates the
  whole payload semantically — all 23 tables required, known columns
  and settings only, enums, ISO dates, money ranges and strict types
  — in a scratch database before an atomic replace, so a bad or
  truncated file never destroys live data. Restoring an empty backup
  over live data requires `--yes`.
- **Local web dashboard** — summary cards, upcoming shoots, overdue
  pipeline/payments, photographer/gear/lead-follow-up warnings,
  bookings, clients, delivery pipeline and reports pages. Binds to
  localhost only (`127.0.0.1`, `localhost` or `::1`), validates the
  Host header, HTML-escapes everything, no external assets.
  Read-only; changes go through the CLI.
- **Edit / delete / deactivate** — every core entity can be corrected
  from the CLI (`client-edit`, `photographer-edit`, `package-edit`,
  `space-edit`, `gear-edit`, `booking-edit`, `order-edit`,
  `payment-edit`, `assignment-edit`, `expense-edit`, plus `*-delete`
  and `*-deactivate` commands), so typos never need hand-editing
  SQLite. Paid payments and paid assignments are history and cannot
  be edited or deleted.

## Quick start

Windows: double-click `install.bat` once (offline; creates a local
`.venv`, downloads nothing), then `run.bat` to open the dashboard.
`run.bat <command>` passes arguments to the CLI and returns its exit
code. `build-exe.bat` optionally builds a standalone EXE with a
pinned PyInstaller (needs internet for PyInstaller itself; the app
ships as source and needs no EXE).

Any platform:

```bash
cd photodesk-pro
python3 launcher.py demo            # seed realistic demo data
python3 launcher.py report summary  # dashboard numbers as JSON
python3 launcher.py serve --open    # http://127.0.0.1:8769/
```

`demo` is idempotent and refuses to merge demo data into a database
that already has records (use a fresh `--db` file, or `demo --force`
to merge anyway). Or install the console script: `pip install .`
then `photodesk …` (build isolation may download setuptools; the
launcher needs nothing).

The database defaults to `photodesk.db` in the current folder;
override with `--db PATH` or the `PHOTODESK_DB` environment variable.
The parent folder must already exist — a typo'd path is an error, not
a fresh empty database. Back it up by copying the file, or with
`backup`.

## CLI reference

127 commands. Money arguments are decimal amounts (`350.00`;
thousands separators must group by three, so `12,34` is rejected
rather than read as 1,234.00). Output is JSON (`--json` is accepted
before or after the command and is the default). Domain errors print
`error [CODE]: message` to stderr and exit 1; codes are stable
(`VALIDATION`, `CONFLICT`, `NOT_FOUND`, `DOUBLE_BOOKED`, `BACKUP`,
`DB`, …). Command-line usage errors (unknown command/option) exit 2
with usage text, as usual for argparse. Run
`photodesk <command> --help` for options.

```text
demo [--force]  serve [--open]  settings  set key=value...
client-add  client-list  client-show  client-edit
client-deactivate  client-delete  lead-status  leads-followup
client-value
photographer-add  photographer-list  photographer-edit
photographer-deactivate  photographer-delete  photographer-warnings
timeoff-add  timeoff-list  timeoff-delete
package-add  package-list  package-edit  package-deactivate
package-delete  addon-add  addon-list  addon-edit  addon-delete
space-add  space-list  space-edit  space-deactivate  space-delete
gear-add  gear-list  gear-edit  gear-deactivate  gear-delete
gear-reserve  gear-reservations  gear-checkout  gear-return
gear-cancel-reservation
booking-add  booking-list  booking-show  booking-edit
booking-delete  booking-status  booking-cancel  booking-reschedule
booking-recurring  booking-weather-hold  booking-proof
booking-addon-add  booking-addons  booking-addon-delete
booking-balance  booking-sign
waitlist-add  waitlist-list  waitlist-edit  waitlist-convert
waitlist-delete
order-add  order-list  order-show  order-status  order-edit
order-delete
payment-schedule [--replace-unpaid]  payment-add  payment-record
payment-list  payment-edit  payment-void  payment-delete
refund-add [--override]  tip-add
giftcard-add  giftcard-list  giftcard-show  giftcard-redeem
giftcard-void  giftcard-ledger
pack-add  pack-list  pack-show  pack-use  pack-refund-credit
pack-void  pack-ledger
invoice-create  invoice-list  invoice-show
invoice-status [--no-record-payment]
contract-add  contract-list  contract-status  contract-delete
staff-assign  assignments  assignment-edit  assignment-delete
payroll
expense-add  expense-list  expense-edit  expense-delete
report summary|upcoming|pipeline|overdue|balances|revenue-month|
       revenue-package|revenue-photographer|conversion|sla|
       utilization|orders|leads|gear|expenses|profit
export-clients|export-photographers|export-packages|export-gear|
export-bookings|export-expenses [--out FILE]
import-clients|import-photographers|import-packages|import-gear|
import-bookings|import-expenses [--skip-duplicates] FILE
backup [--out FILE]  restore [--yes] FILE
```

Example flow:

```bash
photodesk client-add "Emma Wilson" --email emma@example.com \
  --type family --source referral
photodesk photographer-add "Maya Chen" --work-days 0,1,2,3,4,5 \
  --commission-bps 1000
photodesk package-add "Family Session" --duration 60 --price 350.00 \
  --digitals 15 --turnaround-days 10
photodesk booking-add 1 --photographer 1 --package 1 \
  --date 2027-01-04 --start 10:00 --status booked
photodesk booking-sign 1 --contract --model-release
photodesk payment-list --booking 1
photodesk report summary
```

Settings (`set key=value`): `business_name`, `currency`, `timezone`
(IANA name such as `Europe/London`; empty = this computer's local
timezone — "today" for overdue flags, SLA stages and forfeiture tiers
is studio-local, never UTC), `vat_bps` (2000 = 20%),
`deposit_percent`, `invoice_due_days`, `insurance_warn_days`,
`buffer_min`, `travel_min`, `no_show_fee_percent`,
`extra_image_cents`, `travel_fee_per_km_cents`, `free_travel_km`.

## Tests

439 tests, Python standard library `unittest` only:

```bash
PYTHONPATH=src python3 -m unittest discover -s tests
# Ran 439 tests ... OK
```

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
- No email/SMS sending; proofing galleries are tracked as counts,
  not hosted online, and photo files live outside the product.
- One currency per booking; reports group by currency, with no
  conversion between them.
- Cancellation forfeiture tiers are fixed policy (see Features);
  manual refunds with `--override` cover exceptions.
