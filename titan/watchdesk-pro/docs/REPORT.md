# WatchDesk Pro — Build Report

## What was built

A complete local-first watch/clock repair shop application in
`watchdesk-pro/`, modeled on the house Desk Pro structure
(ShoeDesk Pro layout) with original watch-repair domain code.
Python 3.11+ standard library only, single SQLite file, no
network, no personal details anywhere in code, docs or demo data.

Modules (`src/watchdesk/`): `domain` (constants, validation, money
math), `store` (schema-driven SQLite, transactions, sequence
counters, corrupt-file refusal), `services` (all business rules),
`reports` (18 currency-grouped reports), `io_csv` (CSV
import/export with formula-injection escaping; JSON backup/restore
with checksum + semantic validation), `cli` (131 JSON commands),
`web` (read-only localhost dashboard, Host/method guards, escaped
output), `demo` (idempotent seed), `errors`.

## Domain coverage

- Customers with credit limits and on-account balances; unique
  active phone/email; deactivation blocked by balances.
- Watch/clock registry: kind, brand, model, caliber/movement,
  unique serial, case material, strap type, condition, condition
  and photo notes, insurance value, fragile/high-value
  acknowledgment gate; service history by serial.
- Intake tickets with claim numbers (never reused), multi-piece
  jobs, per-piece tags, service catalog (overhaul, battery,
  crystal, crown, strap, regulation, water-resistance test, etc.)
  with watch/clock/movement/item price units enforced against
  piece kind and prices snapshotted.
- Guarded pipeline received → assessed → in_progress →
  quality_check → ready → picked_up (+ unclaimed/cancelled/
  disposed), estimate-approval gate before bench work (reset by
  estimate changes), timing/water QC with free rework, partial
  pickup, lost/damaged claim-resolved closure.
- Rush surcharges (+50%/+100%), capped discounts, deposits
  collectable in parts and never re-collected, payments capped at
  balance with idempotency keys, refunds by original route
  (including settled-account tender allocation and gift-card
  store credit), on-account within credit limits.
- Parts inventory (movements, crystals, crowns, straps, batteries…)
  with logged stock moves and low-stock; retail sales with exact
  discounted-share returns that true up over sequential partials.
- Bench assignments + hourly/piece/commission payroll with rate
  snapshots; gift cards/store credit with exactly-once ledger and
  expiry; damage/loss claims with aggregate liability cap;
  unclaimed storage-fee accrual and disposal policy; sequential
  VAT invoices never reused plus supplementary invoices; repair
  warranty with free in-warranty rework tickets.
- 18 currency-grouped reports; CSV import/export with
  formula-injection escaping and per-line errors; validated JSON
  backup/restore (checksum, type/enum/FK/uniqueness and money
  invariant validation, tamper rejection, identifier non-reissue
  after restore); demo seed data; localhost dashboard.

## Verification

- Test suite: **403 tests, all passing**
  (`PYTHONPATH=src python3 -m unittest discover -s tests`),
  covering domain/money, settings, customers, catalog, registry,
  intake, rush/discount caps, pipeline/estimate gate, QC/rework,
  pickup/warranty, deposits/payments/refunds, gift cards,
  invoices, retail returns, inventory, payroll, claims, unclaimed/
  storage/disposal, expenses, reports, CSV, backup/restore, demo,
  CLI end-to-end, dashboard guards and edge cases. This includes
  `tests/test_review_fixes.py` (37 tests) with a regression test
  for every finding in the independent adversarial review
  (`docs/REVIEW.md`): all 4 critical, 14 major and 14 minor
  findings fixed in product code, including settled-account
  double-refund allocation net of account refunds, duplicate
  retail-return aggregation, discounted-invoice backup round-trip,
  retail returns after account settlement, warranty non-renewal,
  lost-piece closure/rework exclusion, non-retroactive storage
  accrual, single-count gift/account reporting and payroll
  commission, shop-currency-only account tender, open-job watch
  freeze, intake acknowledgment re-check, duplicate-piece ticket
  rejection, backup semantic linkage validation, shop-currency
  CLI money parsing, foreign/empty database refusal, full
  idempotency replay verification, and gift-card refund currency
  matching. One pre-existing storage test asserted the old
  retroactive outcome (4000); its expectation was corrected to
  the non-retroactive 3000 the README always promised.
- CLI command count: **131** (requirement: 100+).
- Smoke test in a temp directory: `init`, `demo` (4 customers,
  3 staff, 12 services, 9 inventory items, 4 jobs T-000001…
  T-000004, gift card GC-000001), customer add, job create with
  deposit, advance → approve estimate → bench → QC pass (rate/
  amplitude/water test) → payment → invoice INV-000001 → pickup →
  warranty status (365 days) → service history by serial →
  backup → CSV export/import with skip-duplicates (5 skipped,
  0 errors) → restore into a fresh database → report summary.
  All steps exited 0 with expected JSON.

## Packaging

Included: `README.md` (English, honest limits), `LICENSE`,
`pyproject.toml`, `install.bat`, `run.bat`, `build-exe.bat`,
`launcher.py`, `examples/demo-data.json`, `docs/MEETING.md`,
`docs/REPORT.md`, `tests/`.

Not done here, by instruction: no zip, no publish, no GitHub push,
no queue/listings edits — the parent handles review/fix/publish
(independent review, zip with the usual layout, Payhip first at
the Desk Pro price point, then other existing-account sites).

## Known gaps / honest limits

- Dashboard is read-only; intake and money are CLI-only (stated
  in README). No card-terminal processing, no SMS/email sending,
  no multi-branch sync; photo notes reference external photos.
- Storage/disposal/warranty/liability defaults are configurable
  policies, not legal advice (stated in README).
- Windows batch files follow the sibling products' pattern but
  were not executed on Windows in this environment; the Python
  entry points they call were smoke-tested on Linux.
- The EXE build (PyInstaller) was not run here; it needs internet
  once, as documented.
