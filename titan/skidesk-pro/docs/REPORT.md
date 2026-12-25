# SkiDesk Pro — Build Report

## What was built

A complete, offline management application for a ski & snowboard
rental + service (tuning/repair) shop. Python 3.11+ standard library
only; one SQLite database file; no network calls in the product.

### Modules (`src/skidesk/`)
- `errors.py` — typed errors with stable codes
  (VALIDATION / CONFLICT / NOT_FOUND).
- `domain.py` — enums, validators (integer-cents money, booleans and
  floats rejected as money), rate-plan billing units, late-fee and
  overlap math, settings schema.
- `store.py` — SQLite schema (18 tables, schema v2 with an
  automatic v1 migration), WAL, serialized access, re-entrant
  `BEGIN IMMEDIATE` transactions, never-reused sequence counters,
  foreign/corrupt/newer database refusal.
- `services.py` — all business logic: customers/waivers, staff,
  fleet, service catalog, retail products/stock moves, rental
  contracts (overlap protection, waiver + deposit checkout gates,
  partial returns, extensions that never re-price returned items,
  late fees, damage, lost items, deposit release), workshop jobs
  (guarded pipeline, one open job per fleet item, parts
  consumption, rush fees, labor logging), sales with proportional
  returns that reduce the amount owed and refund to the original
  tender, payments/refunds capped at money actually held,
  gift cards with ledger, sequential invoices with frozen line
  and header snapshots, demo seeding.  Every mutation is wrapped in one write
  transaction covering validation and writes.
- `reports.py` — summary, daily revenue by category, revenue by
  category, fleet utilization, overdue rentals, maintenance due,
  technician workload/payroll, top customers, low stock,
  outstanding balances, deposits held, gift-card liability,
  equipment profitability.
- `io_csv.py` — CSV import/export (customers, fleet, products;
  all-or-nothing imports, BOM/minimal-column tolerant,
  formula-injection-neutralized exports) and SHA-256-checksummed
  JSON backup/restore with full validation (settings, types,
  ranges, enums, uniqueness, all references, counters, money
  consistency including gift-payment/ledger and invoice/record
  ties, tender nets, stock-ledger quantity ties, and
  equipment/rental/job state consistency) and forward-only
  counters.
- `cli.py` — 50+ argparse subcommands, JSON output, integer-cents
  money arguments.
- `web.py` — localhost-only dashboard (dashboard, customers, fleet,
  rentals, jobs, sales, reports) with add-customer / add-equipment
  forms; HTML-escaped, cross-site POSTs refused, capped request
  bodies, no external assets.

## Tests

398 unittest tests, all passing
(`python3 -m unittest discover -s tests`):

- Domain math, customer/staff/fleet validation and settings.
- Rental pricing per rate plan, tax/discount rules, overlap truth
  table, availability search, checkout gates, late fees and caps,
  damage, partial returns, extensions, lost items, deposit release.
- Job pipeline transition truth table (all 30 from/to pairs),
  parts stock consumption/restock, sales and proportional returns,
  payments/refunds, gift cards, invoice numbering.
- Reports, CSV round-trips and atomic rejection, backup/restore
  including tamper rejection and counter monotonicity.
- CLI end-to-end flows, live web server GET/POST smoke test,
  concurrency: simultaneous payments never over-collect; second
  checkout of the same asset fails cleanly.
- Re-verification residuals (`tests/test_reverification_fixes.py`,
  40 tests): re-hashed backup mutations for gift-payment/ledger
  reconciliation, invoice/record consistency, equipment/rental/
  job state consistency and the minor backup acceptances, plus
  expired-card refund fall-through, tender-matched refunds,
  invoice header snapshots, CSV BOM/apostrophe round trips, and
  a complex legitimate backup that must still restore.
- Generated matrices for pricing, tax/discount, late fees, percent
  rounding, conditions, deposits, gift amounts, sale returns,
  report windows, abilities, roles, multi-item rentals, discount
  caps and extensions.

## How to run

```bash
python3 launcher.py demo-seed     # fictional demo shop
python3 launcher.py serve --open  # dashboard on 127.0.0.1:8766
python3 launcher.py --help        # CLI reference
```

Windows: `install.bat` once, then `run.bat`. `build-exe.bat`
optionally builds a standalone EXE via PyInstaller.

## Packaging

`skidesk-pro.zip` contains the full product folder (source, tests,
docs, examples, batch launchers, README, LICENSE) excluding
`__pycache__` and database files. The packaged copy was verified by
extracting it to a clean directory, running the full test suite and
a demo-seed + CLI smoke test from the extraction.

## Independent review fixes

An independent adversarial review (`docs/REVIEW.md`, 6/10) found
6 Critical, 9 Major and 8 Minor issues; all are fixed, each with
regression tests in `tests/test_review_fixes.py` (51 new tests,
358 total):

- Concurrency: every mutation now runs its check-then-act sequence
  inside one `BEGIN IMMEDIATE` transaction, so concurrent deposit
  releases, refunds, gift-card void/redeem, job cancellations and
  stock adjustments have exactly one winner, including across
  separate connections to the same database file.
- Sale returns aggregate duplicate entries, reduce the amount owed
  for unpaid goods, absorb rounding so a fully returned sale nets
  to zero, and refund to the original tender (gift-card money
  returns to the card; refunds go back by the original tender), closing the gift-card double-refund path.
- Backup restore validates settings (including `app_marker`),
  types, ranges, enums, uniqueness, every reference (payments,
  invoices, sales, stock moves, technicians, job services),
  counters and money consistency; integrity failures surface as
  clean validation errors.  v1 backups and v1 database files are
  migrated.
- Rental extension no longer re-prices returned items; invoices
  snapshot their lines at issuance and cannot be issued for
  cancelled records; deposit lifecycle, gift-card redemption
  targets, workshop/fleet conflicts, `top_customers` aggregation,
  web CSRF/XSS, gift-code collisions, CSV formula injection and
  inactive-customer checkout/sale are all guarded.
- Minor fixes: CSV BOM/minimal columns and honest `rented`
  rejection, report day validation, expired gift cards excluded
  from liability, malformed/oversized web request bodies, clean
  CLI errors on foreign databases, numeric shop names, inactive
  job parts, `update_customer` field validation, and a checkout
  timing warning outside the booked window.

The reviewer's probe suite was re-run after the fixes: 242/242
checks pass (three probe setups that assumed the buggy behavior
succeeded were adapted to assert the rejection instead).

## Re-verification fixes (2026-12-25)

An independent re-verification confirmed the 23 original findings
fixed but failed the product on incomplete backup-restore
validation.  All residuals are now fixed, each with regression
tests in `tests/test_reverification_fixes.py` (40 new tests,
398 total):

- Gift-card payments reconcile per card and record against
  `gift_ledger` redeem/refund deltas (a forged gift payment with
  no ledger delta, or a forged ledger refund with no payment, is
  rejected); ledger reasons, references, signs, issue/void shape
  and expiry dates are validated.
- Invoices tie to their record: customer and tax rate must match,
  rental/job discount must match with tax exactly
  `percent_of(subtotal - discount, tax_bps)`, sale amounts must
  equal the exact kept-share function of the invoice subtotal,
  snapshot lines are non-negative, structurally match the record
  and carry no control characters, and an issued invoice for a
  cancelled record is rejected (cancelling now requires voiding
  a live invoice first).  The header (shop name, currency symbol,
  customer name) is snapshotted too, and a fully returned sale
  cannot be invoiced.
- Cross-entity state is validated: equipment status vs
  checked-out rentals and open jobs, rental status vs item
  returns/timestamps, job status vs ready/pickup/cancel
  timestamps and technician, one open job per fleet item, and no
  overlapping reserved/checked-out bookings per asset.
- Minor backup acceptances closed: counter cap, sale
  `refunded_cents` tied to sale-return refund payments, orphan
  `stock_moves`/`gift_ledger` references, stock-move quantity
  ties to sales/jobs, tender nets (negative cash only against a
  voided/expired gift-card share), invalid emails, and
  sale/job line SKU/description/price ties to their product.
- Live minors: `refund_to_gift_card` refuses expired cards and
  that share falls through to a cash `refund_payment`, exactly
  like a sale return; refunds (manual and sale-return) go back
  by the original tender; CSV formula neutralization covers a
  leading U+FEFF and round-trips apostrophe-prefixed formulas
  without growing apostrophes.

Note: restore is deliberately stricter than the pre-fix service,
so a backup containing a state only the old bugs could produce
(e.g. an issued invoice on a cancelled record, a tender-mismatched
refund, a gift payment with no ledger delta) is rejected rather
than imported.
