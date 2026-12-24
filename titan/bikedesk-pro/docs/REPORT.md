# BikeDesk Pro — build report

## Summary

BikeDesk Pro is a local-first management application for a bicycle
repair shop, built to the Desk-series pattern: Python 3 standard
library only, single SQLite file, transactional service layer,
132-command CLI, localhost-only read-only web dashboard, CSV
import/export and validated JSON backup/restore. All documentation
is in English. No personal data; the demo data is fictional.

## Domain coverage

- **Customers** with contact validation (phone or email required,
  unique among active customers, format-insensitive matching),
  credit limits and on-account balances with settlement (cash,
  card, bank or gift card); a credit limit cannot drop below the
  balance owed.
- **Bike registry**: road, mountain, hybrid, e-bike, cargo, kids,
  BMX, gravel, touring, folding, track and other; permanent
  sequential tags, unique serial numbers with padded/respelled
  variants folded to one identifier and retired serials never
  reissued; brand, model, frame size, wheel size, colour, model
  year, declared value with currency, condition grade/report,
  photo filename references, owner or shop-owned for-sale status,
  next-service-due date; per-bike history. Owner, serial and
  declared value are frozen while a job is open.
- **Repair jobs**: thirteen kinds (tune-up, brake service,
  drivetrain, wheel true, wheel build, suspension service,
  e-bike diagnostics, custom build, safety check, flat repair,
  bearing service, frame alignment, general repair) on one
  guarded pipeline (intake → diagnosed → estimate approved → in
  repair → quality check → ready → delivered, plus on-hold with
  resume, cancelled, unclaimed, disposed). Estimate-approval gate
  and deposit policy before repair, with the estimate/approved
  amount floored at the job total so the deposit gate cannot be
  undercut; post-approval line/part growth raises the deposit due
  (storage fees excluded, as they accrue after the gate), the
  gate is re-checked entering quality check, at ready and on
  resume from hold, and refunds after repair starts — including
  while on hold from repair — cannot drop held money below the
  deposit due. Cancellation only pre-repair and only once
  collected money is refunded; delivery only once settled
  (storage fees accrued first), creating the next-service
  reminder.
- **QC gate**: brakes/gears/wheels/torque/test-ride flags plus a
  safety score, verdict and threshold frozen per check so setting
  changes never retro-pass or retro-fail a logged check; ready
  blocked until the latest check in the current epoch passes
  (configurable minimum passing checks). Rework is counted and
  increments the epoch, so a stale pre-rework pass — even
  same-day — never counts.
- **Labor catalog**: flat rates and hourly rates billed by the
  minute with half-up integer rounding (worked example in the
  README); custom lines; currency must match the job.
- **Parts inventory**: SKU, category, stock, reorder point,
  cost/price, supplier; logged stock moves for every change
  (opening, receive, consume, return, sale, adjust, waste),
  low-stock alerts, parts consumed only in repair or quality
  check (never pre-approval or on hold), decrementing exactly
  once under idempotency keys, multi-line consumption
  all-or-nothing, stock never negative, job-part returns restock.
- **Money**: integer cents only; payments/refunds capped at the
  balance and at the method bucket (gift/account/external);
  idempotency keys; on-account settlement; gift cards with an
  exactly-once ledger and expiry (future `as_of` can never
  destroy balances); sequential VAT invoices and credit notes
  (never reused, including across restore) with supplementary
  invoices, credit floored at money already paid, and retail
  returns after invoicing auto-crediting so invoice gross never
  diverges from the job/sale total.
- **Retail sales** of parts/accessories with largest-remainder
  discount allocation and discounted-share returns that refund
  to the cent across partial returns.
- **Damage/loss/theft claims** with frozen declared value,
  currency and multiplier, one aggregate liability cap per job,
  and the zero-cap case (zero multiplier) held at zero;
  partially paid claims cannot be investigated or rejected.
- **Unclaimed bikes**: storage-fee accrual (idempotent per day,
  daily rate frozen per accrual, future `as_of` rejected),
  collection warnings (only those after the free period count),
  disposal after notice period plus minimum warnings plus
  final-warning grace, with balance write-off and serial/tag/
  ticket retirement.
- **Staff**: mechanic assignments by stage (piece rate paid once
  per stage per job unless declared rework, which requires a
  real rework cycle; assignments start only in repair or quality
  check, or on hold from one of those — never before the deposit
  gate, never once ready/delivered/unclaimed, so piece pay
  cannot be created outside repair; finishing may be recorded
  late), shifts with overlap protection and future shifts
  excluded from payroll, hourly/piece/commission payroll with
  rate snapshots, commission net of refunds, and no
  piece-plus-commission double-counting on the same job;
  certification expiry warnings.
- **Service reminders**: automatic on delivery at a configurable
  interval (also updating the bike's next-service-due date),
  manual reminders per bike, due/overdue listing by date with
  future `as_of` rejected.
- **Reports** grouped by currency (never mixed): summary,
  revenue by method, jobs, WIP/aging/overdue, service mix, bike
  registry, inventory value/low stock, technician productivity,
  payroll, gift cards, claims, unclaimed/storage, invoices,
  customer balances, expenses, QC/rework, retail, reminders,
  end-of-day.
- **CSV** export (formula-injection safe) and all-or-nothing
  import (customers, staff, labor, parts, bikes, expenses);
  **JSON backup/restore** validated fail-closed (unknown fields,
  bool-as-int, floats, NaN/Infinity, duplicate JSON keys,
  dangling references, duplicate uniques including padded
  variants, negative money, foreign markers, and cross-table
  reconciliation: gift payments vs ledger, claim caps vs the
  frozen declared value, invoice gross vs job/sale totals, stock
  chains and job-consumption reconciliation, QC epoch coherence
  and verdict recomputation, job totals vs lines + parts +
  storage, deposit-due recomputation, sale return shares,
  account balances vs credit limits, assignment/shift coherence),
  with sequence high-water marks merged, retired identifiers
  honoured (including the target database's own retired set) and
  settings replaced wholesale from a validated complete set
  (incomplete settings rejected) so numbers are never reissued
  and the target's policy never leaks into a restore.
- **Concurrency/atomicity**: one re-entrant lock, `BEGIN
  IMMEDIATE` transactions, rollback on any rejected operation;
  concurrent payments cannot over-collect, concurrent consumption
  under one idempotency key consumes exactly once, and concurrent
  consumption of the last part succeeds exactly once (all tested
  with threads).

## Verification

- `PYTHONPATH=src python3 -m unittest discover -s tests` —
  **401 tests, all passing** (customers/staff/labor/parts/bikes/
  settings, job creation and pipeline, estimate/deposit gates,
  QC gate and rework epochs, parts consumption, payments/refund
  buckets/credit accounts, gift cards, VAT invoices/credit
  notes, retail returns, claims caps, unclaimed/storage/disposal,
  reminders, assignments/shifts/payroll, expenses, reports, CSV
  formula-injection and all-or-nothing import, backup/restore
  including ~40 tamper cases, CLI end-to-end flow, web dashboard,
  concurrency, adversarial edge cases, and 44 regression tests for
  the independent review findings below).
- CLI smoke-tested end to end: demo seed, customer/bike/job
  creation, estimate approval, deposit, repair, QC gate refusing
  `ready` without a passing check, then ready, payment, invoice
  and delivery; backup/restore and CSV export/import through the
  CLI.
- Dashboard smoke-tested over HTTP on 127.0.0.1 (health, summary
  API, HTML, 404, POST refused), non-localhost binding refused,
  and foreign `Host` headers rejected.

## Independent review fixes

The independent adversarial review (`docs/REVIEW.md`, 6.5/10)
found 2 critical, 11 major and ~10 minor issues. All critical and
major findings and the minors below are fixed, each with regression
tests in `tests/test_review_fixes.py` (43 tests):

- **C1** Retail discount allocation now distributes the leftover
  discount cents by largest remainder, so line nets sum exactly to
  subtotal − discount; every line returns and the sale's own backup
  restores.
- **C2** `storage_fees.fee_cents_per_day` is an INTEGER column;
  schema-1 database files are migrated in place and schema-1
  backups (text fee rate, no frozen-policy columns) restore.
- **M1** Event dates (diagnosed/ready/delivered/warned/unclaimed/
  disposed) are recorded on the day they happen — backdated
  `as_of`/`warned_on` is rejected — and restore validates event
  date ordering. Computation `as_of` dates may still look back.
- **M2/M3** Expired gift cards cannot settle credit accounts;
  stray `gift_card_id` on cash refunds/settlements is rejected.
- **M4** Identifier normalization folds zero padding in every
  numeric run (`WTU0123456A` = `WTU123456A`), including retired
  identifiers and migrated stored norms.
- **M5** A bike cannot be marked sold (or disposed/lost) mid-job,
  nor transferred to an inactive customer.
- **M6/M11** Payroll commission is net of refunds attributed to
  the original earner (most recent payment first), regardless of
  the refund's staff id; commission earned before a piece
  assignment finishes is paid in its period and clawed back in the
  finishing period, so period payroll is never underpaid and piece
  + commission never both stand.
- **M7** One rework piece assignment per stage per rework cycle
  (service and restore).
- **M8/M9/M10** Restore additionally validates: deposit gate for
  in-repair/QC/ready/unclaimed/on-hold-from-repair jobs; open-job
  frozen declared value against the bike record; disposed jobs
  evidence notice period, counting warnings and grace under the
  frozen policy; sale/job stock moves reconcile per target and
  reference; gift ledger entries reconcile per card and target;
  chronological payment coherence; open-job bike/customer state.
- **Minors** Idempotency fingerprints include staff/reference (and
  notes/currency where applicable); refund/settlement reject
  inactive staff; `collect_deposit` is bounded by the deposit due
  and approval, with idempotent replay preserved; gift refunds
  return only to the card redeemed from; free-storage/disposal/QC
  policy is frozen on the job at ready time (schema 2 columns);
  restore rejects future ready/invoice dates, empty names,
  malformed email/phone, NUL bytes, owner/status incoherence,
  rework assignments without a cycle, and implausibly large
  integers (also clean service/CLI errors); the estimate approver
  is recorded; report date bounds are validated and end-of-day no
  longer double-counts account payments with their settlement;
  the dashboard sends a CSP header and answers HEAD/OPTIONS with
  405; CSV formula escapes round-trip on import.

Intentionally not changed: CSV export remains active-rows-only
(documented in the README; exporting inactive rows would make the
file unimportable where an inactive row shares contact details
with an active one, and import has no inactive flag to restore
them with). Schema-1 backups predate frozen policy, so the
disposal/QC/storage evidence checks are skipped for legacy jobs
only (their policy is backfilled from the backup settings; the QC
minimum as 1), with every other restore check still applied.
Idempotency fingerprints changed shape, so a key recorded before
this fix replays as a conflict rather than a silent match — keys
are short-lived retry guards, and failing closed is safer.

## Independent re-verification

A second independent verifier (neither builder nor fixer)
re-attacked every finding in `docs/REVIEW.md` with fresh
variations — 286 adversarial probe checks covering discount
allocation exactness (fixed and bps, permuted/one-by-one returns,
own-backup restore), storage-fee backup/restore including a
constructed schema-1 legacy backup, backdating of every event
date, expired gift settlement, stray `gift_card_id`, serial
padding variants including retired serials, sold-mid-job and
transfer to an inactive customer, commission reversal without a
refund staff id (partial refunds, multiple earners, LIFO lots,
odd-cent lots, later-period clawback), rework piece limits per
stage per cycle, restore deposit gate in each status, frozen
declared-value inflation, disposed-job evidence, stock and
gift-ledger reconciliation tampering, piece/commission period
interplay, plus spot-checks of the pipeline/QC gates, method
buckets, idempotency, concurrency, CSV formula round-trip, the
web dashboard and future `as_of` rejection.

Result: **PASS against the >= 9/10 publish gate.** All 286 probes
pass and the shipped suite is **401 tests, all passing**. One
residual was found and fixed during re-verification: QC checks
and assignment start/finish dates before the job's intake date
were accepted by the service but rejected by restore, so such a
shop's own backup was unrestorable; those dates are now rejected
at entry (intake-day late recording still works), pinned by a
regression test. The packaged zip was verified from an extracted
copy: full suite plus CLI demo-seed/summary smoke.

## Known limitations

- Photos are filename references only; image files live outside
  the app.
- The dashboard is read-only; all writes go through the CLI or
  the service API.
- Single-shop, single-database design; no multi-user sync or
  online payments.
- QC readings are entered manually (no torque-wrench or
  diagnostic-tool integration); e-bike diagnostics are billed as
  labor, with no motor/battery telemetry.
- Backup validation catches inconsistency, not authorship: the
  backup is unsigned, so a consistently rewritten backup cannot
  be told from a genuine one. Protect the backup file like the
  database itself.
- A domestic trunk-0 phone number written without a country
  code only matches itself exactly for contact uniqueness,
  since its country is unknown; explicit country-code and NANP
  local forms are matched class-aware.
