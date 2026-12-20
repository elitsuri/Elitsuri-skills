# PetDesk Pro — Build Report

## What was built

A complete, local-first pet shop + grooming salon management product
(Python 3.11+ standard library only, single SQLite file, no network,
no API keys):

- `src/petdesk/domain.py` — pure rules: integer-cents money, exact 18%
  VAT split/add (round-half-up), pet size classes from weight, age
  calculation, cancellation fee tiers, loyalty earn/redeem math,
  validation helpers.
- `src/petdesk/store.py` — SQLite schema (24 tables), `BEGIN IMMEDIATE`
  write transactions, foreign keys, whole-database dump/replace for
  snapshot restore.
- `src/petdesk/services.py` — all business rules: settings, suppliers,
  products, FEFO batches, waste, adjustments, purchase orders,
  customers, pets, vaccinations with the rabies gate, staff/shifts,
  stations, kennels, grooming catalog with size price/duration tiers,
  appointments (overlap, skill, species, deposit gate, lifecycle,
  cancellation/no-show fees, checkout with retail extras, reminders),
  boarding stays, POS sales, invoices/payments/void, loyalty ledger,
  demo-data loading, snapshot backup/restore.
- `src/petdesk/reports.py` — summary, revenue (kind/service/product),
  groomer utilization vs shifts, arrears aging, top customers/pets,
  inventory health, vaccination report, appointment outcomes,
  boarding report.
- `src/petdesk/io_csv.py` — CSV export (10 kinds) and validated import
  (customers, suppliers, products, pets, services, staff,
  vaccinations) with row-numbered errors.
- `src/petdesk/web.py` — read-only localhost dashboard (dashboard,
  appointments, pets, inventory, reports, `/api/summary` JSON).
- `src/petdesk/cli.py` — CLI for day-to-day flows (record updates
  are Python-API only), JSON output, money in cents.
- `examples/demo-data.json` — fictional demo shop (2 suppliers,
  8 products with stock, 4 owners, 6 vaccinated pets, 3 staff,
  3 stations, 4 kennels, 8 services).
- `README.md`, `LICENSE`, `pyproject.toml`, `launcher.py`,
  `install.bat`, `run.bat`, `build-exe.bat`, `docs/MEETING.md`.

## Key domain rules

- Size class from weight: S <10 kg, M <25 kg, L <40 kg, XL ≥40 kg;
  service price tiers must be non-decreasing; duration grows per size.
- Rabies gate at booking and check-in (block by default, warn-only
  configurable); boarding requires cover through the checkout date;
  a future-dated vaccination does not satisfy the gate today;
  expiring-soon warnings ride on appointments/reminders.
- Groomer + station + pet overlap checks (half-open, back-to-back OK;
  "done" still occupies the slot; only groomer/bather roles can be
  booked to groom); station size limit; required-skill and species
  gates; optional shift-coverage enforcement over the union of
  adjacent shifts.
- Deposit gate: gross ≥ threshold (default 300.00) or owner with 2+
  no-shows → 30% deposit to confirm. Cancellation 0/25/50/100% at
  48/24/4 hours; fees invoiced, only the fee amount of a deposit is
  linked, remainder refund due; unconfirmed pending-deposit bookings
  cancel free. Checkout caps the applied deposit at the (possibly
  loyalty-reduced) gross, excess refund due.
- FEFO consumption; expired batches unsellable; audited movements;
  sales must be dated today (no backdating past expiry). Voiding
  restocks the original batches at original expiry/cost (expired
  meanwhile stays expired) and returns an unpaid grooming/boarding
  appointment/stay to its pre-checkout state.
- Credit limit enforcement (0 = pay now); anonymous sales pay in full;
  overpayment rejected. Loyalty: 1 pt per full 10.00 of gross on a
  fully paid invoice, never on cancellation/no-show fees; redeem
  1.00/pt capped at 20% of invoice.
- Boarding: kennel size gate, kennel/pet overlap, no past or early
  check-in, checkout invoices actual nights stayed (min 1), owner
  discount applies, occupancy.

## Tests

`python3 -m unittest discover -s tests` — **266 tests, all passing**
(domain/money, inventory/FEFO/PO, appointments/vaccination gate,
sales/boarding/loyalty, reports/CSV/snapshot/web/CLI/demo, a
validation/not-found matrix, and regression tests for the
independent-review findings in `tests/test_review_fixes.py`).
In-memory DB except CLI tests, which use temporary files.

## Known limitations

- Dashboard is read-only; entry via CLI or the Python API.
- No prebuilt EXE (optional PyInstaller build script included; the
  build needs internet for PyInstaller and build dependencies, and
  the demo data is not bundled into the EXE).
- No payment processing, SMS/email, multi-branch sync, or user login;
  reminders are actionable lists. Refunds are reported as due, paid
  outside the tool.
- CSV import is row-by-row: rows before a bad row stay imported (the
  error message says how many), so the file can be fixed and resumed.
  Import assigns new ids; foreign keys must already exist in the
  target database; stock levels are not recreated. Formula-looking
  cells are apostrophe-prefixed on export.
- Voiding restocks retail lines into their original batches
  (allocations recorded at sale time; original expiry and cost).
  Lines from before allocations existed fall back to the movement
  ledger, then to a batch expiring today — never a fresh shelf life.
- Snapshot restore requires every table to be present (v1 snapshots
  may omit the allocations table) and validates settings and
  enum-like columns before replacing anything.
