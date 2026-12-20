# OptiDesk Pro

Local-first management software for a small optical store / optician
shop. OptiDesk Pro runs entirely on your own computer: a Python
command-line tool plus a local web dashboard, backed by a single
SQLite database file. No cloud account, no subscription service, and
no customer data leaving the machine unless you export it yourself.
The product makes no network calls.

Built by TITAN Software Labs. Python 3.11 or newer, standard library
only - there are no third-party runtime dependencies to install or
audit.

## Who it is for

- A single optical shop (owner, optometrist, front desk) that wants
  customers, eye prescriptions, frame inventory, lens catalog,
  orders with lab tracking, deposits and balances, warranties,
  eye-exam appointments and owner reports in one place.
- Shops that prefer owning their data in one file over renting a
  hosted service month after month.
- Front-desk staff who like a browser dashboard, and owners who like
  a scriptable command line for reports and backups.

## Features

- **Customers** - name, phone, email, optional birth year, address,
  notes, active flag, search by name/phone/email.
- **Eye prescriptions** - per-eye SPH / CYL / AXIS / ADD, pupillary
  distance (PD), prescriber, issue date and expiry/recall date
  (default validity 24 months). Strict optical validation: powers in
  exact 0.25-diopter steps within sane ranges (SPH -30..+30, CYL
  -12..+12, ADD 0..+5), AXIS (integer 0-180) required if and only if
  CYL is non-zero, PD in 0.5 mm steps between 40 and 80 mm. Full
  history per customer, latest-prescription lookup, and an
  expiring-prescription recall list that only considers each active
  customer's newest prescription, so superseded exams never trigger
  a recall.
- **Frame inventory** - brand/model/color/size/SKU, supplier, cost
  and price, stock quantity and reorder level with low-stock alerts.
  Every stock change is an audited movement (initial, restock, sale,
  reservation, release, adjustment, damage, return); stock can never
  go negative.
- **Lens catalog** - type (single vision, bifocal, progressive,
  reading, other), refractive index, coatings, supplier, cost and
  price.
- **Orders** - customer + prescription + frame + lenses + extras
  (cases, cleaning kits, ...), with catalog prices snapshotted at
  creation. Lifecycle: draft -> sent to lab -> in production ->
  ready -> delivered, with cancellation allowed only before the pair
  is ready. Creating an order reserves the frame from stock
  (audited); cancelling releases it back. Cancellation is refused
  while money is still held - refund first, so a deposit is never
  silently kept. Deposit at order time, partial payments, refunds
  capped at the amount paid, balance due always visible, overpaying
  blocked. An order belonging to a prescription of a different
  customer is rejected.
- **Money and VAT** - integer agorot only (100 agorot = 1 NIS).
  Catalog prices are gross (VAT included) by default; an order can
  instead be priced net with `--vat-exclusive`. Both directions are
  exact integer math at 18%: gross orders use
  `net = round_half_up(gross / 1.18)`, `vat = gross - net`; net
  orders use `vat = round_half_up(net * 0.18)`, `gross = net + vat`.
  Either way net + VAT always equals the gross to the agora, and a
  discount is applied before the VAT computation.
- **Lab orders / suppliers** - suppliers (lab, frames, lenses,
  other) and per-order lab tracking: reference, sent / expected /
  received dates, cost, and a guarded status lifecycle
  (pending -> sent -> in production -> received, or cancelled), with
  an overdue-lab report.
- **Warranties and claims** - delivering an order creates its
  warranty record (frame and lens months, defaults 12 and 24, from
  the delivery date). Claims are checked against the component's
  expiry and follow open -> approved -> resolved (or rejected).
- **Eye-exam appointments** - optometrists with weekly working hours
  (default Sunday-Thursday 09:00-19:00, Friday 09:00-13:00, Saturday
  closed; configurable per optometrist), exam types with duration
  and price, and rooms. Booking is conflict-safe: the optometrist,
  the room and the customer can never be double-booked, and bookings
  outside working hours are rejected. Complete / no-show / cancel /
  reschedule, with future appointments (including later today)
  protected from being closed early. A waitlist entry matching a cancelled slot is marked
  "offered" and can be promoted into a booking in one command.
- **Payments and arrears** - deposits, payments and refunds per
  order; arrears count only balances already due (due date, else
  promised date, else creation date) aged into 0-30 / 31-60 / 61-90 /
  90+ day buckets.
- **Owner reports** - dashboard, sales by period and by month
  (recognized on delivery, with gross/net/VAT and cash collected),
  best-selling frames, order pipeline by status with open balance,
  recall list, low stock with restock cost, inventory value at cost
  and retail, overdue lab orders, appointment outcomes with explicit
  denominators, warranty summary, and per-customer statements.
- **CSV export and import** - export or import one table at a time as
  CSV, for spreadsheets and accountants. Import is all-or-nothing:
  every row lands or none do, with cross-field validation (for
  example net + VAT must equal gross and match the line total minus
  discount, paid must be within 0..gross, prescription AXIS/CYL rules,
  an appointment must end after it starts). Duplicate headers, rows
  with extra or missing fields, missing required columns and control
  characters in names are rejected; a UTF-8 BOM is accepted.
  Spreadsheet formula (DDE) injection is neutralized on export -
  including leading-whitespace payloads (non-breaking spaces too) and
  sign-prefixed formulas such as `-2+3+cmd|...`, while plain numbers
  such as `-5` stay numeric - and export/import round-trips
  losslessly, even for literal values starting with a quote. Import
  also re-checks the invariants the service layer maintains wherever
  one table completes them: an order's VAT must be the exact 18%
  split, imported payments must sum to the order's paid total,
  extras to its extras total, stock movements to the frame's stock,
  and appointments must not double-book anyone (working hours
  are not re-enforced on import, matching the booking override). For a full migration, import tables in dependency
  order (customers and catalog first, then orders, then payments /
  extras / movements), or use a snapshot instead.
- **Snapshot export and import** - the whole database as one JSON
  snapshot file, for backup and migration. Import requires exactly
  the full set of tables and, per row, the full set of columns - a
  partial or empty snapshot is rejected instead of wiping the tables
  it omits - validates every cross-table invariant the service layer
  maintains (exact VAT split, paid == sum of payments, extras and
  stock-movement totals, prescription ownership, appointment
  conflicts / room requirement (working hours are not re-enforced
  on import, so appointments booked with --ignore-working-hours
  still restore), warranty only on
  delivered orders with consistent expiry, claims opened inside the
  warranty period, service-layer field lengths and phone/email
  formats), and swaps the contents atomically (validate before
  replace), so a crafted snapshot cannot smuggle in inconsistent
  books.
- **Local web dashboard** - token-authenticated, read-only dashboard
  served from the same database (dashboard, customers, orders,
  today's appointments, recalls, low stock, arrears). It binds to
  127.0.0.1 port 8767 by default and always requires the access token
  printed at startup. Responses carry `Cache-Control: no-store`, a
  restrictive Content-Security-Policy and `X-Frame-Options: DENY`.
  Binding a non-loopback host prints a warning and requires a token
  of at least 16 characters (a shorter token on loopback also
  warns); the port must be in 1-65535. Keep it on localhost where
  possible: it shows customer data over plain HTTP.
- **Multi-process safety** - the CLI and dashboard (or two CLI runs)
  may use the same database file at once. Every write runs under
  SQLite's `BEGIN IMMEDIATE` write lock with state, balance and
  stock checks repeated inside the transaction, so racing processes
  cannot oversell the last frame, overpay, over-refund or
  double-book; the loser gets a clear conflict error.
- **Demo mode** - seeds a fictional optical shop so you can explore
  safely. All demo names, people and figures are fictional examples,
  not real customers and not performance claims.

## Install

Windows:

1. Install Python 3.11+ from https://www.python.org/downloads/
   (tick "Add python.exe to PATH").
2. Unzip this package and run `install.bat` once.
3. Run `run.bat` to start the web dashboard, or use the command line
   below from the package folder.

macOS / Linux:

```sh
python3 -m venv .venv
. .venv/bin/activate
python -m pip install .
```

No third-party packages are required at runtime; `pip install .`
only registers the `optidesk` command. You can also run everything
without installing, from the package folder:

```sh
python3 launcher.py --db shop.db demo
```

## About the EXE

This package does **not** include a prebuilt Windows EXE. If you want
a single-file `optidesk-pro.exe`, run `build-exe.bat` on a Windows
machine with Python installed: it installs PyInstaller (the only step
that downloads anything, and only on that build machine) and produces
`dist\optidesk-pro.exe`. The EXE still stores its data in a local
SQLite file next to wherever you run it.

## Quick start

```sh
# Seed fictional demo data and look around
optidesk --db demo.db demo
optidesk --db demo.db dashboard
optidesk --db demo.db report sales
optidesk --db demo.db report pipeline
optidesk --db demo.db recalls --within-days 60
optidesk --db demo.db serve        # dashboard at 127.0.0.1:8767

# Real shop setup
optidesk --db shop.db add-optometrist --name "Optometrist Name" \
    --license-no "12345"
optidesk --db shop.db add-room --name "Exam Room 1"
optidesk --db shop.db add-exam-type --name "Full eye exam" \
    --duration-min 30 --price-agorot 15000
optidesk --db shop.db add-customer --name "Customer Name" \
    --phone "050-1234567"
optidesk --db shop.db add-prescription --customer-id 1 \
    --r-sph -2.50 --r-cyl -0.75 --r-axis 180 \
    --l-sph -2.75 --l-cyl -0.50 --l-axis 175 --pd-mm 63.5
optidesk --db shop.db add-frame --brand "Brand" --model "Model" \
    --price-agorot 54900 --cost-agorot 21000 --stock-qty 4
optidesk --db shop.db add-lens --name "Single vision 1.60 AR" \
    --lens-type single --refractive-index 1.60 --price-agorot 39900
optidesk --db shop.db create-order --customer-id 1 \
    --prescription-id 1 --frame-id 1 --lens-id 1 \
    --deposit-agorot 50000 --deposit-method card
optidesk --db shop.db order-status --order-id 1 --status sent_to_lab
optidesk --db shop.db order-status --order-id 1 --status in_production
optidesk --db shop.db order-status --order-id 1 --status ready
optidesk --db shop.db order-status --order-id 1 --status delivered
optidesk --db shop.db list-orders
optidesk --db shop.db pay --order-id 1 --amount-agorot 84700 \
    --method card
```

Run `optidesk --help` and `optidesk <command> --help` for the full
command list: customers, optometrists, rooms, exam types, suppliers,
prescriptions and recalls, frames and stock, lenses, orders and lab
orders, payments/deposits/refunds, warranties and claims,
appointments and waitlist, reports, CSV and snapshot import/export,
and the web dashboard (`serve`).

## Data, backup and privacy

- Everything lives in one SQLite file (default `optidesk.db` in the
  folder you run from; choose with `--db`). The preferred backup is
  `optidesk export-snapshot --out backup.json` (one self-contained
  file, validated on restore). If you copy the database file itself,
  stop the app first: while it is running, the newest commits may
  live only in the `optidesk.db-wal` sidecar file, so copying just
  `optidesk.db` can silently lose them. Copy `optidesk.db`,
  `optidesk.db-wal` and `optidesk.db-shm` together, or copy after a
  clean shutdown (closing the app checkpoints the WAL back into the
  main file).
- The web dashboard binds to localhost by default and requires its
  access token; do not expose it to the internet. Anyone with the
  database file can read it, so protect the computer and your backups
  accordingly - prescription data is sensitive.
- The software makes no network calls and sends nothing anywhere.
- Verify figures against your accountant's requirements before
  relying on them for tax filings; this tool is shop management
  software, not tax advice, and it does not issue tax invoices.

## Limitations (honest list)

- Single shop, single database file; no multi-branch sync, no user
  accounts or role permissions beyond the dashboard token.
- The web dashboard is read-only; data entry is via the CLI.
- No online booking, SMS/email reminders, payment-gateway integration
  or tax-invoice issuing.
- One working-hours span per day per optometrist (no split shifts).
- Lenses are catalog items made to order; lens blank stock is not
  tracked (frame stock is). One frame per order; create a second
  order for a second pair.
- Prescriptions store SPH/CYL/AXIS/ADD and PD; prism, base curve and
  segment height are not modeled - use the notes field.
- No prebuilt EXE is included; `build-exe.bat` builds one on Windows.

## License

Single-business license - see `LICENSE`. Your data is yours.
