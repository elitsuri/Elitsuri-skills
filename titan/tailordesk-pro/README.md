# TailorDesk Pro

Local-first management software for tailoring and alterations
studios. One SQLite file, no subscription, no cloud account, no
network: your clients, measurements, garments, jobs and money stay
on your computer.

Python 3.11+ standard library only. Version 1.0.0, by TITAN Software
Labs. Proprietary single-business license (see `LICENSE`).

## Features

- **Clients & measurements** — contacts, lead source, and versioned
  measurement profiles (neck, shoulder, chest, waist, hips, sleeve,
  inseam, outseam, thigh, bicep, wrist, back/front/skirt length) in
  integer millimetres with plausible-range checks. Adding a profile
  appends a new version; old versions are never rewritten, and a job
  can pin the exact version it was cut from.
- **Garment intake** — every garment gets a tag that is unique
  forever (never reused after pickup, disposal, deletion or a
  backup restore; price codes, SKUs and measurement versions are
  likewise never recycled), with type,
  description, brand, colour, size, condition at intake, and
  declared value. A garment can have only one live job at a time.
- **Alteration job pipeline** — guarded transitions:
  intake → measured → cutting → sewing → fitting → adjustments →
  qc → ready → picked-up, plus unclaimed/disposed for abandoned
  work and cancellation before ready. No stage skipping; rework
  loops (fitting↔adjustments, qc→adjustments) are allowed.
  Cancelling a job cancels its fittings and open assignments.
- **Pricing** — price list by alteration type and garment type with
  turnaround days; job lines snapshot the price, so later price
  edits never reprice existing work. Rush/express surcharges
  (configurable percents, snapshotted per job), discounts capped at
  subtotal + rush, and a configurable deposit percent
  (snapshotted per job at intake) with deposit-due vs
  deposit-paid tracking. Once a job is ready its price is frozen:
  lines, discount and rush can no longer be edited. All money is exact integer
  cents — never floats. Supported currencies: USD, EUR, GBP, ILS,
  AUD, CAD, CHF, JPY, NZD, ZAR, INR, AED (JPY is whole yen).
- **Deposits, balances, pickup guard** — payments (deposit, balance,
  refund, storage fee, damage settlement), scheduled receivables
  with overdue alerts, refunds capped at money actually held, and
  pickup refused while a balance is owed — including storage
  fees that have accrued but not yet been assessed — unless an
  owner override with a written reason is given. Paying a storage
  fee (recording the assessed charge, or a new `storage-fee`
  payment) settles it; it is never charged twice. Paid payments
  are immutable history, and money held on a cancelled job stays
  visible as a liability owed back.
- **Fittings** — diary with tailor and room conflict detection
  (back-to-back is fine, cancelled fittings free the slot),
  first/second/final/measurement/pickup kinds, outcomes, no-shows.
  Naive timestamps are read as studio-local wall time.
- **Invoices** — sequential VAT invoices (`INV-0001`, …) whose
  numbers are never reused, even after voiding or restoring an
  older backup; per-line VAT; one live invoice per job (void to
  reissue), never for a cancelled job. Invoice a job's work lines
  (rush as its own line, discount folded into unit prices, exact
  even when it does not divide by quantity) in one command.
  Marking paid records a linked payment for only what is still
  owed, so a deposit is never collected twice; voiding a paid
  invoice removes that payment unless refunds were already paid
  against it; a paid invoice never reopens.
- **Fabric & notions inventory** — SKUs, categories (fabric, lining,
  thread, buttons, zippers, notions, interfacing, elastic), units
  (metre/yard/piece/spool/pack/gram), quantities in exact
  milli-units (1.5 m), consumption against jobs, waste/adjustment
  moves with a full move history and balance-after audit, stock
  never negative, low-stock alerts at reorder level.
- **Tailors & piece-rate payroll** — roles (master-tailor, tailor,
  seamstress, cutter, fitter, apprentice), hourly rate and piece
  rate as a percent of job total, stage assignments with duplicate
  protection, payroll (piece + hourly, hourly rate snapshotted at
  completion) that excludes cancelled jobs, and mark-paid with
  immutable paid history that later rate changes cannot reprice.
- **Promised dates & unclaimed work** — overdue job alerts with
  days overdue, ready/unclaimed rail with days-ready and accrued
  storage fees (configurable grace days and per-day fee; accrued
  fees join the balance whether or not they have been assessed,
  and assessment is idempotent), and disposal only after the
  configured unclaimed window. Status dates cannot precede
  intake/ready dates, so the policy cannot be backdated away.
- **Damage claims** — damage/loss/stain/tear/shrinkage claims with
  claimed vs settled amounts, settlement capped at the claim,
  closed claims immutable, optional payout recording that does not
  pollute the job balance.
- **Expenses & reports** — expense categories and monthly totals;
  dashboard summary, pipeline, overdue, revenue by month and by
  alteration type, tailor workload, client balances, profit
  summary, turnaround, and on-time-ready rate. Money is grouped by
  currency in every report and balance and never summed across
  currencies (headline figures are the studio currency, with a
  per-currency breakdown); rates show `null` instead of a fake
  number when there is no denominator.
- **Import / export / backup** — CSV import/export for clients,
  price list, inventory and expenses. Imports are atomic per row,
  report physical line numbers, tolerate Excel's UTF-8 BOM, reject
  duplicate headers, empty headers and extra values, warn about
  exact duplicates (`--skip-duplicates`), preserve the active
  flag, and exports neutralise spreadsheet formula injection
  (round-trip safe, including apostrophe-prefixed names). JSON
  backup/restore validates the whole payload semantically — all
  17 tables, known columns and settings only (values normalised,
  missing settings completed from defaults), enums, ISO dates,
  money ranges, strict types, and cross-field consistency
  (identity grammar/uniqueness, discount and refund caps, one
  live job per garment, one live invoice per job, invoice VAT
  arithmetic, fitting double-booking, inventory move
  reconciliation, claim settlement rules, settled-or-override
  pickups) — in a scratch database before an atomic replace.
  Invoice/tag/code/SKU/measurement high-water marks only move
  forward across a restore. Restoring an empty backup over live
  data requires `--yes`.
- **Local web dashboard** — summary cards, overdue jobs, the
  ready/unclaimed rail, upcoming fittings, low-stock warnings.
  Binds to localhost only (`127.0.0.1`, `localhost` or `::1`),
  validates the Host header, HTML-escapes everything, no external
  assets. Read-only; changes go through the CLI.
- **Edit / delete / deactivate** — every core entity can be
  corrected from the CLI (`client-edit`, `garment-edit`, `job-edit`,
  `fitting-edit`, `payment-edit`, `item-edit`, `claim-update`, plus
  `*-delete` and `*-deactivate`), so typos never need hand-editing
  SQLite. Identity fields (garment tag, price code, SKU) are
  permanent.

## Quick start

Windows: double-click `install.bat` once (offline; creates a local
`.venv`, downloads nothing), then `run.bat` to open the dashboard.
`run.bat <command>` passes arguments to the CLI and returns its exit
code. `build-exe.bat` optionally builds a standalone EXE with a
pinned PyInstaller (needs internet for PyInstaller itself; the app
ships as source and needs no EXE).

Any platform:

```bash
cd tailordesk-pro
python3 launcher.py demo            # seed realistic demo data
python3 launcher.py report summary  # dashboard numbers as JSON
python3 launcher.py serve --open    # http://127.0.0.1:8771/
```

`demo` is idempotent and refuses to merge demo data into a database
that already has records (use a fresh `--db` file, or `demo --force`
to merge anyway). Or install the console script: `pip install .`
then `tailordesk …` (build isolation may download setuptools; the
launcher needs nothing).

The database defaults to `tailordesk.db` in the current folder;
override with `--db PATH` or the `TAILORDESK_DB` environment
variable. The parent folder must already exist — a typo'd path is an
error, not a fresh empty database. Back it up by copying the file,
or with `backup`.

## CLI reference

97 commands. Money arguments are decimal amounts (`45.00`;
thousands separators must group by three, so `12,34` is rejected
rather than read as 1,234.00). Measurements are millimetres;
quantities are decimals (`1.5`). Output is JSON (`--json` is
accepted before or after the command and is the default). Domain
errors print `error [CODE]: message` to stderr and exit 1; codes
are stable (`VALIDATION`, `CONFLICT`, `NOT_FOUND`, `DOUBLE_BOOKED`,
`UNPAID_PICKUP`, `STOCK`, `BACKUP`, `DB`, …). Usage errors exit 2.
Run `tailordesk <command> --help` for options.

```text
demo [--force]  serve [--open]  settings  set key=value...
client-add  client-list  client-show  client-edit
client-deactivate  client-delete  client-balance
measure-add  measure-list  measure-latest  measure-delete
tailor-add  tailor-list  tailor-edit  tailor-deactivate
tailor-delete
price-add  price-list  price-edit  price-deactivate  price-delete
garment-add  garment-list  garment-show  garment-edit
garment-delete
job-create [--line CODE:QTY]  job-list  job-show  job-status
job-cancel  job-edit  job-delete
job-line-add  job-line-edit  job-line-delete  job-lines
jobs-overdue  jobs-ready  storage-assess
fitting-schedule  fitting-list  fitting-status  fitting-edit
fitting-delete
payment-add [--unpaid]  payment-record  payment-list
payment-edit  payment-delete  payments-overdue
invoice-create  invoice-from-job  invoice-list  invoice-show
invoice-status [--no-record-payment]
item-add  item-list  item-edit  item-deactivate  item-delete
item-move  item-consume  item-restock  item-moves  items-low-stock
assign  assignments  assignment-complete  assignment-edit
assignment-delete  payroll  payroll-paid
expense-add  expense-list  expense-edit  expense-delete
claim-open  claim-list  claim-update  claim-settle  claim-delete
report summary|pipeline|overdue|revenue-month|revenue-alteration|
       workload|balances|expenses|profit|turnaround|on-time
export-clients|export-price|export-items|export-expenses [--out F]
import-clients|import-price|import-items|import-expenses
       [--skip-duplicates] FILE
backup [--out FILE]  restore [--yes] FILE
```

Example flow:

```bash
tailordesk client-add "Emma Wilson" --email emma@example.com
tailordesk measure-add 1 --waist 760 --chest 920 --hips 980
tailordesk price-add HEM-DRESS "Dress hem" --alteration hem \
  --garment dress --base 35.00 --turnaround-days 5
tailordesk garment-add 1 TD-1001 --type dress \
  --description "Blue evening dress" --colour blue
tailordesk job-create 1 1 --promised 2027-06-12 --line HEM-DRESS
tailordesk payment-add 1 17.50 --label deposit
tailordesk fitting-schedule 1 2027-06-08T10:00:00 \
  2027-06-08T10:30:00 --tailor 1 --room "Fitting room 1"
tailordesk job-status 1 measured
tailordesk report summary
```

Settings (`set key=value`): `business_name`, `currency`, `timezone`
(IANA name such as `Europe/London`; empty = this computer's local
timezone — "today" for overdue/storage boundaries is studio-local,
never UTC), `vat_bps` (2000 = 20%), `invoice_due_days`,
`deposit_percent`, `rush_percent`, `express_percent`,
`storage_grace_days`, `storage_fee_cents_per_day`,
`unclaimed_days`.

## Data & privacy

Everything lives in one SQLite file on your machine. The app makes
no network calls; the dashboard listens on localhost only. Demo
data (`examples/demo-data.json`) is entirely fictional. CSV exports
and JSON backups contain whatever you entered — treat them like the
database. There are no user accounts or passwords; protect the file
with your operating-system account.

## Limitations

- Single studio / single location; no multi-user sync or cloud
  backup (copy the database file, or use `backup`).
- The web dashboard is read-only; data entry is via the CLI.
- Payments are recorded, not processed — use your bank/card reader.
- No email/SMS sending; fitting reminders are tracked, not sent.
- Reports group money by currency, with no conversion between them.
- Storage-fee and disposal policy is fixed by settings; exceptions
  use the unpaid-pickup override with a written reason.

## Tests

379 unit tests, all passing:

```bash
PYTHONPATH=src python3 -m unittest discover -s tests
# Ran 379 tests ... OK
```
