# BakeryDesk Pro — Build Report

**Version:** 1.0.0
**Date:** 2026-12-20
**Stack:** Python 3.11+ standard library only, single SQLite file,
local web dashboard (`http.server`, localhost, token-protected).
No network calls, no third-party dependencies.

## What was built

- **Ingredients/inventory** — units, supplier, cost per unit, stock,
  low-stock threshold, expiry date, FEFO-ordered expiry alerts with
  value at risk, audited stock movements with balance-after, stock
  never negative.
- **Recipes/products** — bill of materials per batch, yield, allergens,
  shelf-life hours, gross shelf price, exact batch/unit cost,
  food-cost % (vs net price) and margin; ingredient cost changes
  report affected products with suggested prices; optional repricing
  to a target food-cost percent.
- **Production planning** — `planned → in_production → done/cancelled`
  lifecycle, ingredient reservation at plan time (availability =
  stock − other planned), consumption at start that cannot
  over-consume, oven/station capacity conflict checks over time
  windows, scaled requirements, shopping list (requirements − stock),
  daily production sheet, finished-goods batches with expiry, waste
  recording (unsold/expired/damaged/production loss) with waste %.
- **Customers** — retail + wholesale discount tiers
  (standard/silver/gold/platinum = 10/15/20/25%), credit limits,
  duplicate contact detection.
- **Custom cake orders** — flavor/size/inscription, pickup or
  delivery, extras, deposit gate (default 50%), guarded lifecycle,
  cancellation fee tiers (7+ days 0%, 3–6 days 25%, 1–2 days 50%,
  same day 100%), refundable-balance handling.
- **Sales/invoices** — POS-lite sales and wholesale invoices decrement
  finished stock FEFO with per-batch allocations; void restores exact
  batches after refunds; payments never overpay; arrears aging
  buckets; revenue/VAT split with net + VAT = gross exactly (18%).
- **Staff/shifts** — roles, hourly rates, overlap-protected shift
  assignment, exact labor cost, staff-hours report.
- **Reports** — dashboard, production sheet, shopping list, waste,
  best sellers, revenue/VAT, revenue by month, arrears aging, expiry,
  food cost vs target, staff hours, customer statement, upcoming
  cake orders.
- **I/O** — CSV export/import per table with formula-injection
  protection; JSON snapshot backup/restore, all-or-nothing, with
  type/range/choice validation, exact money recomputation, foreign
  keys and whole-database invariant checks (capacity, shift overlaps,
  payment ceilings, deposit gate).
- **Interfaces** — 60+ CLI subcommands, read-only token-protected web
  dashboard with HTML escaping and strict CSP, Python API
  (`BakeryService`), demo data (`demo` command +
  `examples/demo-data.json`).
- **Packaging** — `install.bat`, `run.bat`, `build-exe.bat`
  (PyInstaller), `launcher.py`, `pyproject.toml`, English README,
  single-business LICENSE.

## Verification

- `python3 -m unittest discover -s tests -v` — **355 tests, all
  passing** (domain math, stock invariants, production lifecycle and
  station capacity, deposit gate and cancellation tiers, FEFO
  sales/invoices/arrears, reports, CSV/snapshot round-trips and
  tamper rejection, CLI end to end, web dashboard + escaping).
- Demo seed and dashboard exercised via the CLI; snapshot export of
  the demo database shipped as `examples/demo-data.json` (the `demo`
  command, with relative dates, is canonical).
- Post-review hardening: snapshot import reconciles documents,
  allocations, finished goods and the stock ledger and normalizes
  datetimes; expired goods/ingredients are blocked by default;
  station capacity is peak-instantaneous; recipes lock while planned
  orders reserve against them; credit limits bind at cake
  confirmation; regression tests in `tests/test_review_fixes.py`.

## Design decisions

- Shelf prices are **gross** (VAT included); food cost is measured
  against the net price. Money is integer cents; ingredient
  quantities are integer milli-units. No floating point in money or
  stock paths.
- Planned production **reserves** ingredients; starting consumes.
  `--allow-shortage` planning is explicit and still cannot
  over-consume at start.
- Finished goods are lot-tracked and sold **FEFO**; allocations make
  voids exact.
- All writes run in `BEGIN IMMEDIATE` transactions with state checks
  repeated inside, so CLI + dashboard concurrency cannot double-spend
  stock, capacity or payments.

## Known limitations

- One expiry date per ingredient (refreshed on receipt); finished
  batches are lot-tracked, ingredients are not.
- Single business, single database file; no multi-location sync.
- No barcode/POS hardware, online ordering, payment processing,
  payroll or tax filing.
- Dashboard is read-only and plain HTTP on localhost by design;
  data entry is via CLI/API.
- VAT rate is fixed at 18% for this release.
