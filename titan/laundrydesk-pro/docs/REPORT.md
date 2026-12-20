# LaundryDesk Pro — Build Report

## What was built

A complete, fully-local laundry / dry-cleaning shop management
application in Python 3 (standard library only), mirroring the
structure and quality bar of the existing Desk Pro line:

- `src/laundrydesk/` — `domain.py` (constants, validation, money/
  weight math, separation rules), `store.py` (atomic JSON store with
  snapshot transactions and corruption refusal), `services.py`
  (all business logic), `reports.py`, `io_csv.py` (CSV + validated
  backup/restore), `cli.py` (91 commands), `web.py` (read-only
  localhost dashboard), `errors.py`.
- `examples/demo-data.json` — demo shop: 4 staff, 4 customers,
  10 price items, 5 machines, 5 inventory items, 4 orders across
  pipeline stages, 2 credit packs. Seeded idempotently by `demo`.
- `tests/` — helpers plus seven test files, including
  `test_review_fixes.py` with a regression test for every finding
  in the independent review.
- `install.bat`, `run.bat`, `build-exe.bat`, `launcher.py`,
  `pyproject.toml`, `LICENSE`, `README.md`, `docs/MEETING.md`.

## Domain coverage

Customers (preferences, credit limit, loyalty), garment intake with
unique forever tags and delicate-item acknowledgment, guarded
intake→sorting→cleaning→pressing→quality-check→ready→pickup/delivery
pipeline with QC free-rewash loop, rush surcharges (+50%/+100%),
per-item and per-kg wash & fold pricing with minimum charge,
discounts, delivery fee/free threshold, prepaid credit packs with
exactly-once idempotency-key ledger, loyalty earn/redeem, machines
with capacity and maintenance blocking, separation-safe load
creation and planning, chemical inventory with reorder points,
staff shifts (no overlap, ≤24h) and ironing piece-rate payroll with
commission, damage/loss claims with liability cap (default 10×
cleaning charge), delivery/pickup stops and same-day same-zone
routes, unclaimed-items storage fees (idempotent accrual) and
disposal policy (period + warnings), payments/deposits/refunds/
account settlements, sequential VAT invoices, customer statements,
end-of-day reconciliation, 13 reports, CSV import/export for
customers/prices/orders, semantically validated JSON backup/restore.

## Verification

- Test suite: **342 tests, all passing**
  (`PYTHONPATH=src python3 -m unittest discover -s tests`;
  pytest is not installed in the build environment, unittest is
  the runner — the suite is plain `unittest` and also runs under
  pytest).
- CLI smoke-tested end to end: `demo` seed, `report summary`,
  `order-list`, customer/order creation, pipeline advance, QC,
  unpaid-pickup refusal, payment, pickup, backup/restore files,
  error exit codes.
- Dashboard smoke-tested over HTTP in the test suite: dashboard,
  orders, customers (HTML escaping), machines, reports, health,
  404, non-local Host rejection.

Two defects were caught and fixed during the build: pipeline advance
from sorting incorrectly excluded the cleaning stage, and marking a
package expired inside a failing transaction was rolled back (now
persisted before the refusal).

## Independent review fixes

An independent adversarial review (`docs/REVIEW.md`, 7/10) reported
2 Critical, 13 Major and 12 Minor findings; all 27 are fixed, each
with a regression test in `tests/test_review_fixes.py`:

- Critical: on-account payments can only be reversed back to the
  account (never cash-refunded), with loyalty clawback on refunds;
  restore repairs lagging counters so ticket/tag/invoice numbers are
  never reissued.
- Major: backup validation now enforces the service invariants
  (overpayment/refund caps by route, negative quantities, dangling
  list references, duplicate customers/keys/invoices, delicate
  acknowledgments, shift consistency, live-invoice totals, claim
  cap consistency); delicate acknowledgment cannot be overridden off
  or fabricated by CSV import; QC pass must cover every garment;
  unpaid partial pickup is blocked; lost/damaged garments no longer
  strand orders; loads revalidate at start/complete; cancelling an
  order returns package credit and loyalty points; scheduled-stop
  fees are charged to the order (and reversed on cancel); the claim
  liability cap is aggregate; package refunds and claim payments are
  recorded as payouts so end-of-day cash reconciles; open invoices
  track storage/delivery charges and later charges get a
  supplementary invoice; the dashboard/store reload on external
  change and serialize writers with a lock file; non-loopback
  dashboard binds are refused.
- Minor: idempotency-key amount mismatch, future storage accrual,
  early unclaimed warnings, mixed-bag load planning, payroll leaks
  (piece work timing/status, commission net of refunds, sub-minute
  shifts), JPY loyalty, money-cap totals, CSV header/integer/
  apostrophe quirks, clean CLI errors (nan/inf capacity, directory
  paths, semantically invalid database), export/backup refusing to
  overwrite the live database, format-insensitive phone uniqueness,
  README example/discount wording and `run.bat` interpreter choice,
  invoice-pay method validation.

## Known gaps / deliberate limits

- Dashboard is read-only by design; all mutations go through the
  CLI/service layer.
- No card-terminal, SMS/email, cloud sync or multi-branch support
  (see `docs/MEETING.md` non-goals).
- Garment lines with quantity > 1 share one tag (a bundle tag);
  partial pickup works per line, not per individual piece inside a
  bundle.
- Load planning is a greedy batching suggestion, not an optimizer.
- Packaged as `laundrydesk-pro.zip` and pushed to GitHub under
  `titan/laundrydesk-pro`; storefront publication is handled by the
  release pipeline.
