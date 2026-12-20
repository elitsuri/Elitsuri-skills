# PetDesk Pro

Local-first management software for a pet shop with a grooming salon
(and optional boarding kennels). One SQLite file on your own computer,
Python standard library only, no accounts, no cloud, no network calls
except the localhost dashboard you start yourself.

## Features

- **Owners and pets** — contact details, discount percent, credit limit
  and payment terms per owner; pets with species, breed, weight-based
  size class (S/M/L/XL), age from birthdate, temperament, allergies,
  medical notes and handling flags (for example "muzzle for nails").
- **Vaccination tracking with a rabies gate** — record vaccination
  expiry dates per pet; booking grooming is blocked when rabies cover
  is missing or expired on the appointment date, and boarding
  requires cover running through the whole stay (expiry on or after
  the checkout date). Configurable to warn-only, re-checked at
  check-in, with an expiring-vaccinations reminder list (overdue and
  expiring-soon counted separately) including owner phone numbers. A
  vaccination recorded with a future "given on" date does not count
  as cover until that date.
- **Grooming catalog** — services and add-ons with price tiers and
  durations per pet size class, required groomer skill, and species
  restrictions (for example a cat-only groom).
- **Appointments** — booking with groomer and station overlap checks
  (a "done" pet still occupies its slot until checkout; only
  groomer/bather roles can be booked to groom), station size limits,
  optional shift-coverage enforcement (adjacent shifts count as one
  covered stretch), deposit gate for large bookings (and for repeat
  no-show owners), cancellation fee tiers (free 48h+, 25% / 50% /
  100% later; cancelling a never-confirmed pending-deposit booking is
  always free and any partial deposit is refund due), no-show
  tracking, check-in → in-progress → done → checkout lifecycle, and a
  reminder list with deposit-due and vaccination warnings.
- **Boarding / daycare kennels** — kennels by size class with nightly
  rates, overlap checks per kennel and per pet, occupancy view,
  checkout invoicing. Check-in cannot be in the past or before the
  booked date; checkout invoices the actual nights stayed (actual
  checkout minus actual check-in, minimum 1 night — early pickup
  pays fewer nights, late pickup pays the extra), and the owner's
  discount percent applies like grooming and retail.
- **Retail inventory** — products (food, litter, toys, health, …) with
  dated batches consumed FEFO (earliest expiry first), expired stock
  that cannot be sold, low-stock alerts, waste/expiry write-offs,
  stock adjustments and a full audited movement ledger.
- **Suppliers and purchase orders** — draft → ordered → partially
  received → received, receiving creates batches at the ordered cost.
- **POS-lite sales and invoices** — retail sales, grooming checkout
  (optionally adding retail items to the bill) and boarding invoices;
  prices are gross and every invoice splits net + exactly 18% VAT with
  integer-cent math (net + VAT always equals gross). Partial payments,
  credit-limit enforcement, arrears aging, and invoice voiding with
  restock into the original batches (original expiry and cost;
  stock that expired meanwhile comes back expired, never as fresh
  shelf life). Voiding an unpaid grooming/boarding invoice returns
  the appointment/stay to its pre-checkout state for re-checkout.
  Sales are recorded on the day they happen: backdated or
  future-dated sales are rejected, so expired stock cannot be sold
  through a past date.
- **Loyalty points** — earn 1 point per full 10.00 of the gross of a
  fully paid invoice (after discounts and any redemption);
  cancellation/no-show fee invoices earn no points. Redeem at 1.00
  per point, capped at 20% of the invoice, with a full ledger.
- **Staff and shifts** — groomers/bathers with skills, shift roster
  with overlap checks, groomer utilization reporting.
- **Reports** — daily summary, revenue by kind/service/product,
  groomer utilization, arrears aging buckets, top customers and pets,
  inventory health, vaccination expiry, appointment outcomes and
  no-show rate, boarding occupancy.
- **CSV import/export** for customers, pets, products, suppliers,
  services, staff and vaccinations (export also for appointments,
  invoices and batches), plus **JSON snapshot backup/restore** of the
  whole database. See "CSV limits" below.
- **Local web dashboard** (read-only) with today's numbers, reminders,
  appointments, pets with rabies status, inventory and reports, plus a
  `/api/summary` JSON endpoint.
- **CLI** for the day-to-day flows (booking, deposits, checkout,
  boarding, sales, payments, reports, CSV, backup/restore, settings);
  all output is JSON, money in cents. Record updates (editing a
  customer/pet/product after creation) and a few admin views are
  Python-API only (`petdesk.services`).

## Install and run

Requires Python 3.11 or newer. No downloads are needed: PetDesk Pro
uses only the standard library.

Windows:

1. Run `install.bat` once (creates a local `.venv` and checks the app).
2. Run `run.bat` to start the dashboard at http://127.0.0.1:8765/
3. Or use the CLI: `run.bat --db shop.db customer-list`

Any platform:

```bash
python3 launcher.py --db shop.db demo examples/demo-data.json
python3 launcher.py --db shop.db serve            # dashboard
python3 launcher.py --db shop.db report summary
python3 launcher.py --help                       # all commands
```

Try the demo data first: it creates suppliers, products with stock,
owners, vaccinated pets, groomers, stations, kennels and a grooming
catalog so you can book an appointment immediately:

```bash
python3 launcher.py --db demo.db demo examples/demo-data.json
python3 launcher.py --db demo.db pet-list
python3 launcher.py --db demo.db book 1 2 "2026-12-24 10:00" --groomer-id 1 --station-id 1
```

## Optional: build a standalone EXE (Windows)

`build-exe.bat` uses PyInstaller to produce `dist\petdesk-pro.exe`.
This step needs internet access: it downloads PyInstaller and the
build dependencies for `pip install .`. The demo data
(`examples/demo-data.json`) is **not bundled** into the EXE — copy it
next to the EXE if you want to load it. **No prebuilt EXE is
included** — the product ships as source and runs without one.

## Money, VAT and rules worth knowing

- All amounts are integer cents; prices you enter are gross
  (VAT included). Invoices split net + 18% VAT exactly.
- A pet's size class comes from weight: S < 10 kg, M < 25 kg,
  L < 40 kg, XL ≥ 40 kg. Service price and duration follow the size.
- Deposit: bookings at or above the threshold (default 300.00) need a
  30% deposit before they become `booked`; owners with 2+ no-shows
  always need a deposit. Threshold and percent are settings.
- Cancellation fees: 48h+ free, 24–48h 25%, 4–24h 50%, under 4h or
  no-show 100%. Fees become invoices; only the fee amount of any
  deposit is applied to them and any remainder is reported as refund
  due (pay it back outside the tool — PetDesk Pro does not move
  money). The same cap applies at checkout: if loyalty redemption
  shrinks the bill below the deposit already paid, the excess is
  refund due. Cancelling a pending-deposit booking that was never
  confirmed is always free.
- Credit: an unpaid balance may not exceed the owner's credit limit;
  a limit of 0 means "pay in full now". Anonymous sales must be paid
  in full.
- Settings: `rabies_policy` (block/warn), `vaccination_warn_days`,
  `deposit_threshold_cents`, `deposit_percent`, `require_shift`,
  `reminder_days`, `business_name` — via `settings` / `set-setting`.

## CSV limits

- Importable: customers, suppliers, products, pets, services, staff,
  vaccinations. Appointments, invoices and batches are export-only.
- Import assigns new ids. Foreign keys in the file (`customer_id`,
  `pet_id`, `supplier_id`) must refer to records already in the
  target database, so import in dependency order (suppliers and
  customers first, then products/pets, then vaccinations).
- Notes, medical notes, loyalty points, no-show count and the active
  flag are preserved on round-trip. Stock levels are not: importing
  products does not recreate batches (use snapshot backup/restore to
  move a whole database).
- A UTF-8 BOM is tolerated. Cells a spreadsheet could read as a
  formula (leading `=`, `+`, `-`, `@`) are apostrophe-prefixed on
  export and restored on import. Import is row-by-row: rows before a
  bad row stay imported, and the error says how many.

## Honest limits

- Single business, single computer: the SQLite file can be opened by
  the CLI and dashboard at the same time, but this is not a
  multi-branch or cloud system and there is no user login — anyone
  with access to the computer and database file has access to the data.
- The dashboard is read-only; data entry is through the CLI (or the
  Python API in `petdesk.services`). It binds to 127.0.0.1 by
  default; binding another host prints a warning, because there is
  no login and anyone who can reach the address can read the data.
- No payment processing, no SMS/email sending: reminders are lists
  you act on yourself. No fiscal/tax-authority integration — verify
  invoice and VAT requirements for your jurisdiction.
- Rabies policy is a business rule, not veterinary or legal advice.
- Keep backups: use `backup` regularly and store copies elsewhere.

## Development

```bash
python3 -m unittest discover -s tests
```

266 tests cover domain rules, money/VAT exactness, FEFO, overlap and
capacity checks, the vaccination gate, cancellation tiers, loyalty
caps, boarding date guards, CSV round-trips, snapshot backup/restore,
CLI (including every report kind) and the web dashboard.

## License

Single-business license — see `LICENSE`. Your data is yours.
