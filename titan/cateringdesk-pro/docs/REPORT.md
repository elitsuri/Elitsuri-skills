# CateringDesk Pro - Build Report

Version 1.0.0, TITAN Software Labs. Local-first catering / events
management: Python 3.11+ standard library only, single SQLite file,
integer-cents money with exact 18% VAT, CLI + localhost read-only
web dashboard, CSV and JSON snapshot import/export, fictional demo
seed (`demo` command; `examples/demo-data.json` is a snapshot of
that seed and can be loaded with `import-snapshot`).

## Verified at build time

- Full unittest suite passes (see tests/; run
  `PYTHONPATH=src python3 -m unittest discover -s tests -v`),
  including `tests/test_regressions_review.py`, which pins the
  behavior fixed after independent review: final-guest billing
  re-prices down to `max(final, guaranteed)` (reports included),
  deposit/payment overpay ceilings and the no-quote payment block,
  persistent damage charges with damaged units out of service until
  repaired, event moves shifting and re-checking staff/equipment,
  guaranteed-never-above-expected and capacity over all guest
  counts, cancellation fees on the effective gross plus damage in
  full with explicit reservation closure, and snapshot/CSV import
  validation of ranges, dates, statuses and whole-database
  invariants with rollback.
- Smoke: fresh database -> `demo` -> `dashboard` -> `shopping-list`
  -> `report quote-conversion` all succeed; the confirmed demo
  wedding carries a deposit, staff assignments, equipment
  reservations and a 9-task prep plan.

## Known limitations

Documented in README.md ("Limitations"): not a tax invoice system,
single business/database, read-only localhost dashboard, no
reminders/online booking/payment processing, no ingredient stock
ledger, fixed cancellation tiers, no prebuilt EXE (build-exe.bat).
Refunds after a downward final-guest re-price are recorded manually
(the balance reports the refund due; no money moves automatically).
