# OptiDesk Pro - Build Report

Date: 2026-12-20
Builder: TITAN Software Labs (builder agent)
Reference: PhysioDesk Pro (same architecture and quality bar)

## What was built

A complete, sellable, fully local optical store / optician
management product: Python 3.11+ standard library only, single
SQLite file, CLI plus a token-authenticated read-only web dashboard
on localhost (127.0.0.1:8767). No network calls, no personal data,
all documentation in English. Demo data is fictional.

Modules (`src/optidesk/`): `domain` (money/VAT, optical powers,
working hours), `errors`, `store` (schema, BEGIN IMMEDIATE
transactions, busy_timeout, WAL), `services` (all business rules),
`reports` (owner reports), `io_csv` (CSV + JSON snapshot with
formula-injection protection), `cli` (argparse), `web` (stdlib
http.server dashboard).

## Features delivered

- Customers with contact details, notes, search, active flag.
- Eye prescriptions: per-eye SPH/CYL/AXIS/ADD stored as integer
  quarter-diopter units, PD in tenths of a millimetre, prescriber,
  issue/expiry dates (default 24-month validity). Strict validation:
  0.25 D steps, SPH -30..+30, CYL -12..+12, ADD 0..+5, AXIS 0-180
  required iff CYL != 0, PD 0.5 mm steps 40-80 mm. History,
  latest-prescription lookup, expiring-prescription recall list
  (latest per active customer only).
- Frame inventory: brand/model/color/size/SKU, supplier, cost/price,
  stock, reorder level, low-stock alerts, audited stock movements
  (initial/restock/sale/reservation/release/adjustment/damage/
  return); stock never negative.
- Lens catalog: single/bifocal/progressive/reading/other, refractive
  index, coatings, supplier, cost/price.
- Orders: customer + prescription + frame + lenses + extras, price
  snapshots, strict lifecycle draft -> sent_to_lab -> in_production
  -> ready -> delivered (cancel only before ready), frame reserved
  from stock at creation and released on cancellation, cancellation
  refused while money is held, deposit + partial payments + capped
  refunds + balance due, discount before VAT, VAT-inclusive and
  VAT-exclusive exact integer-agorot math at 18%.
- Warranty record created on delivery (frame/lens months, defaults
  12/24), claims checked against per-component expiry with a guarded
  status lifecycle.
- Eye-exam appointments: optometrists with working hours, exam
  types, rooms, conflict-safe booking (optometrist, room and
  customer), complete/no-show/cancel/reschedule, waitlist with
  offer-on-cancel and promotion.
- Suppliers and lab-order tracking with overdue report.
- Payments and arrears aging (0-30/31-60/61-90/90+).
- Owner reports: dashboard, sales by period and month, best-selling
  frames, order pipeline by status, recall list, low stock,
  inventory value, lab overdue, appointment outcomes, warranty
  summary, customer statement.
- CSV export/import (all-or-nothing, cross-field validation,
  spreadsheet formula-injection protection, lossless round-trip) and
  full JSON snapshot backup/restore (exact table/column set required,
  validate before replace, atomic swap).
- CLI covering all of the above; local web dashboard (dashboard,
  customers, orders, appointments today, recalls, low stock,
  arrears) with token auth and security headers.
- Concurrency safety mirroring the reference: BEGIN IMMEDIATE write
  transactions, state/balance/stock checks repeated inside,
  conditional UPDATEs with rowcount guards.

## Tests

198 unittest tests, all passing:

- `tests/test_domain.py` - 40: VAT split/add exactness and rounding,
  order totals, power parsing/formatting, eye validation (AXIS/CYL
  rule, ranges), PD, working hours, overlaps.
- `tests/test_core.py` - 34: customers, catalog, prescriptions
  (history/latest/recall), frame stock movements and low stock.
- `tests/test_orders.py` - 47: order totals (gross/net/discount),
  reservation and out-of-stock, lifecycle including illegal
  transitions, payments/refunds/overpay, lab orders, warranty
  claims, appointment conflicts, waitlist.
- `tests/test_reports_io_cli_web.py` - 38: reports, arrears aging,
  CSV/snapshot round-trips and rejection paths, formula injection,
  CLI smoke (demo, reports, full order flow, error exit codes),
  web handler smoke (auth, pages, 404/405, bind validation).
- `tests/test_regressions.py` - 39: independent-review regressions
  (see below).

Run them with:

```sh
PYTHONPATH=src python3 -m unittest discover -s tests
```

Result after the review fixes below: `Ran 198 tests ... OK`. The CLI demo flow was
also smoke-tested end to end (demo seed, dashboard, pipeline/sales
reports, recalls, snapshot export/import into a fresh database).

## Deliverables in this folder

`README.md`, `LICENSE`, `pyproject.toml`, `launcher.py`,
`install.bat`, `run.bat`, `build-exe.bat`, `examples/demo-data.json`
(fictional), `docs/MEETING.md`, `docs/REPORT.md`, `src/optidesk/`
(9 modules), `tests/` (5 files; excluded from the customer zip by
the parent).

## Independent review fixes (2026-12-20, scored 8.5/10 ship-after-fixes)

- Snapshot import now validates every cross-table invariant the
  service layer maintains, atomically before replacing anything:
  exact 18% VAT split recomputed per order (zeroed VAT rejected),
  `paid_agorot` == sum of payment rows with the running balance
  always inside 0..gross (paid-with-no-payments and over-refunds
  rejected), `extras_agorot` == sum of extras rows, prescription
  ownership matches the order customer, appointment overlaps
  (optometrist/room/customer), working hours and room requirement,
  `stock_qty` == sum of stock movements (never negative en route),
  warranty only on delivered orders starting on `delivered_on` with
  expiry exactly `starts_on + months`, claims opened inside the
  component warranty period, dangling foreign keys, and
  service-layer field lengths plus phone/email formats. CSV import
  applies the same VAT/field checks per row and the cross-table
  checks wherever one table completes an invariant against the
  database (payments, extras, stock movements, warranties, claims,
  appointments, prescription ownership); taking money on an order
  whose payment rows do not sum to `paid_agorot` is refused, so an
  orders-only CSV import cannot be refunded before its payments
  land.
- README quick start fixed (balance 84,700 agorot, not 84,800) and
  verified by executing the documented commands to a zero balance;
  backup advice now warns about the WAL sidecar, and `Store.close()`
  checkpoints the WAL into the main file.
- Minors: future appointments (including later today) cannot be
  completed/no-showed; claim `resolved_on` >= `opened_on`; lab
  `received_on` >= `sent_on` and lab orders cannot progress after
  the parent order is cancelled; `delivered_on` more than a year in
  the future rejected; waitlist booked/cancelled are terminal;
  inactive customers cannot get new orders, prescriptions,
  appointments or waitlist entries; manual stock adjustment cannot
  forge the system `reservation`/`release` reasons; web dashboard
  returns 405 with security headers for every non-GET verb;
  `.bat` files are script-relative (`%~dp0`) with `errorlevel`
  checks; CSV export neutralizes NBSP/Unicode-space-prefixed
  formula cells; lens refractive index is canonicalized to two
  decimals (`1.6` -> `1.60`, `1.605` rejected) in the service layer
  and on import.
- No existing test encoded the buggy behavior, so none was changed;
  39 regression tests were added in `tests/test_regressions.py`.

## Known limitations (also in README)

- No prebuilt EXE; `build-exe.bat` builds one on Windows via
  PyInstaller.
- Single shop / single database; dashboard is read-only; data entry
  via CLI. No online booking, reminders, payment gateway or tax
  invoices.
- Lenses are made-to-order catalog items (no lens-blank stock); one
  frame per order.
- Prescriptions model SPH/CYL/AXIS/ADD/PD only; prism, base curve
  and segment height go in notes.
- Not zipped, not pushed, not published - packaging and publishing
  are the parent's step after independent review.
