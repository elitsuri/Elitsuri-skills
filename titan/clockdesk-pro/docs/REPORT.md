# ClockDesk Pro — build report

## Summary

ClockDesk Pro is a local-first management application for an
antique clock restoration studio, built to the Desk-series
pattern: Python 3 standard library only, single SQLite file,
transactional service layer, 141-command CLI, localhost-only
read-only web dashboard, CSV import/export and validated JSON
backup/restore. All documentation is in English. No personal
data; the demo data is fictional.

## Domain coverage

- **Customers** with contact validation (phone or email required,
  unique among active customers), credit limits and on-account
  balances with settlement.
- **Clock registry**: longcase, wall, mantel, carriage, cuckoo,
  tower, bracket, regulator and skeleton clocks; maker, circa
  year, movement type, serial/markings, provenance, declared
  value, condition grade/report, photo filename references;
  permanent sequential tags; per-clock service history;
  insurance-expiry warnings.
- **Restoration jobs**: eight kinds (full overhaul, movement
  service, case restoration, dial restoration, pendulum/weight
  work, strike-train repair, appraisal, house call) on one
  guarded pipeline (intake → assessment → estimate approved →
  in workshop → testing → ready → delivered, plus on-hold with
  resume, cancelled, unclaimed, disposed). Estimate-approval
  gate and deposit policy before workshop work.
- **Regulation/testing log**: beat error, amplitude and rate
  deviation per test day; ready is blocked until the configured
  consecutive qualifying days pass (defaults: 3 days, ±30 s/day,
  beat error ≤ 50 ms, amplitude ≥ 180°).
- **Parts inventory** (mainsprings, bushings, hands, dials,
  weights, pendulums, glass, …) with logged stock moves,
  low-stock alerts, stock counts, and parts fitted to jobs
  decrementing exactly once under idempotency keys.
- **Money**: integer cents only; payments/refunds capped at the
  balance; idempotency keys; on-account settlement; gift
  cards/store credit with an exactly-once ledger and expiry;
  sequential VAT invoices (never reused, including across
  restore) with supplementary, credit and void invoices.
- **Retail sales** of restored clocks and parts with
  discounted-share returns that refund to the cent.
- **Damage/loss claims** with frozen declared value and an
  aggregate liability cap per job.
- **Unclaimed clocks**: storage-fee accrual (idempotent per
  day), collection warnings, disposal after notice period plus
  minimum warnings.
- **Staff**: bench assignments by stage, shifts with overlap
  protection, hourly/piece/commission payroll with rate
  snapshots, certification/insurance expiry warnings.
- **Appraisals** with valuation history grouped by currency and
  expiry warnings.
- **Reports** grouped by currency (never mixed): summary,
  revenue, WIP/aging/overdue, clocks, inventory value,
  technician productivity, payroll, gift cards, claims,
  unclaimed, invoices, customer balances, expenses, regulation,
  retail, service mix, end-of-day.
- **CSV** export (formula-injection safe) and all-or-nothing
  import; **JSON backup/restore** (schema v4; legacy v1–v3
  backups restore and re-backup as v4) validated fail-closed
  (unknown fields, bool-as-int, floats, dangling references,
  duplicate uniques, negative money, foreign markers, and
  cross-field recomputation of totals, ledgers, caps and frozen
  parameters), with sequence high-water marks merged so numbers
  are never reissued.
- **Concurrency/atomicity**: one re-entrant lock, `BEGIN
  IMMEDIATE` transactions, rollback on any rejected operation;
  concurrent payments cannot over-collect (tested with threads).

## Verification

- `PYTHONPATH=src python3 -m unittest discover -s tests` —
  **421 tests, all passing** (schema version 4;
  customers/staff/catalog/inventory, clocks and appraisals, job
  pipeline and regulation gate, money/gift cards/invoices,
  retail/claims/unclaimed, assignments/shifts/payroll, reports,
  CSV, backup/restore, CLI, web dashboard, adversarial edge
  cases).
- An independent adversarial review (`docs/REVIEW.md`, 6.5/10,
  12 major and 9 minor findings) was fixed in full, followed by
  two independent re-verification rounds whose residuals were
  also fixed; see `docs/FIXES.md`. Regression tests replaying
  every finding live in `tests/test_review_fixes.py` and
  `tests/test_reverify_fixes.py`. The final re-verification
  replayed all round-2 residuals plus variants (double-return
  refund legs, frozen-parameter tampering on non-disposed jobs,
  v3 restore re-backing up as v4, a rich legitimate backup
  round-trip) with fresh probe scripts and found no remaining
  major residual.
- CLI smoke-tested end to end: demo seed, customer/clock/job
  creation, estimate approval, deposit, workshop, testing, and
  the regulation gate refusing `ready` without readings.
- Dashboard smoke-tested over HTTP on 127.0.0.1 (health,
  summary API, HTML, 404), non-localhost binding refused, and
  foreign or duplicate `Host` headers rejected.

## Known limitations

- Photos are filename references only; image files live outside
  the app.
- The dashboard is read-only; all writes go through the CLI or
  the service API.
- Single-studio, single-database design; no multi-user sync or
  online payments.
- Regulation readings are entered manually (no timing-machine
  integration).
- Backup validation catches inconsistency, not authorship: the
  backup is unsigned, so a consistently rewritten backup cannot
  be told from a genuine one. Protect the backup file like the
  database itself.
- A domestic trunk-0 phone number written without a country
  code only matches itself exactly for contact uniqueness,
  since its country is unknown; explicit country-code and NANP
  local forms are matched class-aware.
