# BikeDesk Pro — independent adversarial review

Reviewer: independent (did not build the package). No code was fixed;
probe scripts were written only under `/tmp`
(`/tmp/probe_bikedesk.py`, `/tmp/probe_bikedesk2.py`,
`/tmp/probe_bikedesk3.py`, plus small follow-ups). This file is the
only package file written by the review.

## Score and verdict

**Score: 6.5 / 10 — FAIL against the >= 9/10 publish gate.**

The core is genuinely strong: the guarded pipeline, deposit/QC gates,
method-bucket refunds, idempotency, concurrency and most restore
tamper checks held under attack, and the shipped suite passes. But
two ordinary, non-adversarial workflows are broken (multi-line
discounted retail sales, and backup/restore after any storage fee),
and several headline README claims (serial padding, commission net of
refunds, disposal protection, exactly-once gift handling) do not hold
in reachable cases. Those must be fixed and re-reviewed before
publishing.

## Baseline verification

- `PYTHONPATH=src python3 -m unittest discover -s tests` —
  **357 tests, OK** (builder claim confirmed).
- CLI help lists **132 commands** (claim confirmed).
- Demo seed via CLI works and is a no-op on a non-empty database;
  summary/customer list render as documented.
- README worked example verified live: 8,500 tune-up, 30% deposit
  2,550; adding a 3,499 chain gives total 11,999 and deposit due
  3,600.
- Documentation/code are English only (a couple of non-ASCII symbols
  and one emoji in a test), and no personal details were found
  (searched owner/employer/account identifiers; demo data is
  fictional).

## Probe coverage

**368 automated adversarial checks** across three probe scripts,
using variations rather than copies of the shipped tests, covering:
money (overpay, bucket refunds, idempotency-key reuse with different
amount/method/operation, gift double-spend and expiry boundary,
invoice/credit-note sequencing and voiding, credit below paid,
supplementary invoices, currency mixing); pipeline (stage skips,
deliver without QC, stale same-day QC after rework, QC threshold
changes, cancel after repair / with unrefunded deposit, hold/resume,
estimate floor, post-approval deposit growth, refund floor);
inventory (negative stock, consume outside repair/QC and on hold,
double consumption, multi-line atomicity); bikes/customers (serial
respelling/padding, retired serials, mid-job freezes, two open jobs,
credit limit, contact respellings); claims/unclaimed (aggregate and
zero caps, frozen declared value, storage accrual boundaries and
idempotence, disposal notice/warnings/grace); payroll (piece +
commission, rework piece, overlapping/future shifts, rate snapshots,
commission after refund); restore tampering (~45 mutations: gift
ledger both directions, invoice vs totals, claim cap, stock chains,
QC verdicts/epochs, job totals, deposit due, settings completeness,
retired identifiers padded, counter rollback/deletion, unknown
fields, bool-as-int, floats, NaN, duplicate JSON keys, dangling refs,
foreign marker); future `as_of` in 17 date-driven operations;
reminders; CSV formula injection and all-or-nothing rollback; web
dashboard host/method/traversal/XSS; concurrency (parallel payments,
gift spend, consumption, invoice issue, shared idempotency key);
docs vs reality.

A few probe "failures" were probe artefacts or documented behaviour
and are **not** counted as defects: trunk-0 phone matching (documented
limitation in REPORT.md), restoring a backup whose settings differ
(wholesale settings replacement is the documented design), and
external-bucket refunds across cash/card/bank (documented bucket
design).

## Critical findings

### C1. Retail discount allocation is broken whenever the discount does not divide evenly — returns get stuck and the sale's own backup is rejected

`create_sale` allocates the discount by floor shares, then computes
`leftover = (subtotal - discount) - sum(nets)` and only distributes
while `leftover > 0`; with floor shares the leftover is negative, so
the largest-remainder distribution never happens.

Reproduction: three parts at 100 cents, `discount_cents=100` →
sale total 200, but line nets are `[67, 67, 67]` (sum 201). Pay 200,
return the lines one by one: two refunds of 67 succeed, the third
return raises `refund exceeds net paid of 66 cents` and rolls back —
the last item can never be returned and the sale total never reaches
0. The bps variant fails too (3 x 333 at 1000 bps: nets sum 900,
total 899). Because restore validates that line nets sum to
subtotal - discount, **a backup containing such a sale is rejected on
restore** (`sale line nets do not match subtotal - discount`). This
contradicts the README claim that partial returns always sum to the
line net. Any percentage discount on a multi-line sale is likely to
hit this.

### C2. Backup/restore is broken after any storage fee has accrued

`storage_fees.fee_cents_per_day` is classified as a TEXT column
(`is_int_column` matches `_cents`/`_bps`/`_id`/`_days` suffixes;
`fee_cents_per_day` matches none), so SQLite stores the rate as the
string `'500'`. On restore, the cross-check
`amount_cents != days_charged * fee_cents_per_day` compares an int
against a repeated string and always fails.

Reproduction: ready job, advance 20 days, `accrue_storage` (3,000
cents), `backup_json`, restore into a fresh service →
`invalid backup: storage fee amount does not match days x rate`.
Every shop that has ever charged storage has an unrestorable backup.

## Major findings

### M1. Backdating `ready_on` and warnings defeats disposal and invents storage fees

Future `as_of` is rejected everywhere (verified), but past dates are
unbounded and exposed on the CLI (`job-advance --as-of`,
`job-warn --warned-on`, `job-deliver --as-of`). A job that became
ready today can be advanced with `as_of` 100 days ago: `ready_on`
is backdated, storage status immediately shows 86 due days, the job
can be marked unclaimed, three warnings backdated after the
(backdated) free period satisfy count and grace, and
`dispose_job` succeeds **the same real day the bike became ready** —
the notice/warning/grace protection for a customer's bike is void.
Related incoherence is accepted: `diagnosed_on` before `intake_on`,
and `delivered_on` years before `ready_on` (and that backup
restores cleanly).

### M2. An expired gift card can still settle a credit account

`record_payment` and `refund` check `expires_on`; `settle_account`
checks status/currency/balance but not expiry. Reproduction: card
with 1-day expiry, account balance 3,000, advance 2 days (card past
expiry, status still `active`): gift payment is rejected, but
`settle_account(..., method="gift_card")` succeeds and drains the
expired card.

### M3. Stray `gift_card_id` on a cash refund/settlement corrupts the record and breaks restore

`record_payment` rejects `gift_card_id` for non-gift methods;
`refund` and `settle_account` do not. `refund(..., method="cash",
gift_card_id=<id>)` (also reachable via CLI `--gift-card-id`) stores
a payment row with a gift card id but no ledger entry; the resulting
genuine backup is then rejected on restore
(`gift_card_id must match the payment method`). Same for
`settle_account` by cash with a stray gift id.

### M4. Serial padding is not folded when the serial ends in a letter (the common format)

`normalize_identifier` only strips zero padding from a purely
numeric tail. `WTU123456A` (the README/demo serial format) and
`WTU0123456A` register as two different bikes; `A1B2` vs `A01B2`
likewise. The README claim that padded variants count as the same
serial, and that a retired serial can never be re-registered in a
padded variant, is false for letter-suffixed serials.

### M5. Bike can be marked `sold` mid-job, retiring its serial/tag under an open job

Owner/serial/declared-value/currency are frozen while a job is open,
and `disposed`/`lost` are blocked, but `update_bike(status="sold")`
during an open job succeeds and retires the serial and tag while the
job continues. Separately, a bike can be transferred to an inactive
customer (`update_bike` does not check `active`, unlike `add_bike`).

### M6. Commission is not net of refunds unless the refund is recorded with the same staff id

Payroll subtracts commission only from refund rows carrying a
`staff_id`/`commission_bps`. Reproduction: payment 5,950 with staff
(commission 238), then refund 5,950 with no staff (the CLI default) —
payroll still shows commission 238 on money fully refunded. Refunding
with a different staff id instead docks that person (negative
commission) and leaves the earner whole. The README claim
"commission net of refunds" fails in the normal workflow.

### M7. One rework cycle allows unlimited rework piece-rate assignments

After a single QC→repair rework, five `assign_mechanic(...,
stage="brakes", is_rework=True)` calls all succeed and, once
finished, pay 5 x piece rate (10,000 vs 2,000 in the probe). There is
no per-stage/per-cycle cap on rework assignments.

### M8. Restore accepts a job in repair below its deposit due

Restore checks `paid >= deposit_due` only for `ready`/`unclaimed`.
Deleting the deposit payment rows from a backup and setting the job
to `in_repair` restores cleanly, after which parts can be consumed
although the deposit gate was never satisfied in the restored data.
The same gap applies to `quality_check` and on-hold-from-repair.

### M9. Restore accepts claim-cap inflation when frozen value and cap are raised together

Raising only `cap_cents` is caught, and raising the claim's frozen
value alone is caught, but raising `jobs.frozen_declared_cents`,
`claims.frozen_declared_cents`, `cap_cents` and the approved amount
together restores cleanly even though the bike's declared value
(unchanged, and frozen while the job is open) is far lower. For an
open job the frozen value should reconcile with the bike record.

### M10. Restore coherence gaps: disposed without warnings, sale stock moves, gift ledger targets

Each of these single-purpose tamperings was accepted: (a) flipping a
ready job+bike to `disposed` with a settling write-off but no
warnings, notice period or grace; (b) relabelling a `sale` stock
move to `adjust` (sale-line stock is never reconciled, only job
consumption is); (c) pointing a gift `redeem` ledger entry at a
nonexistent target job (reconciliation is by card totals only, not
per target). Individually these need a tampered backup, but they are
exactly the inconsistency classes the restore validation claims to
catch.

### M11. Piece assignment finishing in a later period suppresses commission in the payment period

Payroll builds the piece-job set from all `done` assignments
regardless of period. Payment with commission on 2026-03-02,
assignment finished 2026-03-07: payroll for 2026-03-01..02 shows
neither commission nor piece for that staff member, so a period
payroll run underpays and the commission is never recovered in a
later period either.

## Minor findings

- Idempotency fingerprints for `settle_account` (and reference fields
  generally) exclude `staff_id`/`reference`: reusing a key with a
  different staff id silently replays the original row instead of
  conflicting.
- `refund`/`settle_account` accept inactive staff and snapshot their
  commission rate; `record_payment` correctly rejects inactive staff.
- `collect_deposit` accepts an explicit amount before estimate
  approval (deposit due 0) and above the deposit due, recording it
  as kind `deposit`.
- Gift refunds may land on a different card than the one redeemed
  (README wording arguably allows this, but it also launders expiry
  onto a fresh card).
- `free_storage_days` is read from current settings, not frozen at
  ready time: raising it retroactively drops due days below days
  already charged (no refund path); deposit percent, claim
  multiplier and QC threshold are correctly frozen, storage policy
  is not.
- Restore accepts: future `ready_on` and invoice `issued_on`; empty
  customer name; malformed email; NUL byte in a name; an `active`
  bike with no owner and a `for_sale` bike with an owner; a rework
  assignment on a job with `rework_count=0`; `qc_min_checks=20` in
  settings alongside a ready job with one passing check. A huge
  integer (10^30) escapes as an unhandled `OverflowError` instead of
  a clean validation error (CLI traceback).
- `approve_estimate(approved_by=...)` discards the approver; no audit
  record of who approved.
- Reports: `revenue`/`expenses` date bounds are unvalidated string
  comparisons; end-of-day "taken" counts both an account payment and
  its same-day settlement.
- Web dashboard: correct host/method/traversal behaviour, but no
  CSP header; HEAD/OPTIONS get the default 501.
- CSV: export excludes inactive rows and formula-escaped cells gain a
  leading apostrophe on re-import (round-trip is lossy); import
  itself is correctly all-or-nothing.

## What was verified correct (attacked and held)

- Money: overpayment, zero/negative/float/bool/string amounts,
  refund beyond net and beyond each method bucket (gift/account/
  external), idempotency-key reuse with different amount, method or
  operation, gift double-spend, gift usable on its expiry date and
  expired the day after, future-`as_of` expiry refused, gift code
  respelling/retired reuse, credit-limit floor at the balance,
  settlement caps, currency mixing refused for gift/account/labor/
  parts/sales/jobs, invoice sequencing (supplementary, void,
  credit-below-paid, number never reused after void, top-up after
  growth), VAT split sums to gross.
- Pipeline: every stage skip from intake refused; estimate and
  approved amount floored at job total; deposit gate exact to the
  cent; post-approval lines raise deposit due and re-block repair;
  cancel only pre-repair and fully refunded (including from hold);
  refund floor at deposit due in repair and on hold from repair;
  QC gate (score threshold, latest-check-wins, `qc_min_checks`,
  stale pre-rework pass same day, threshold changes neither
  retro-pass nor retro-fail); deliver only when settled.
- Inventory: consume only in repair/QC (not intake, not on hold),
  stock never negative, duplicate lines aggregated, multi-line
  consumption atomic, idempotent consumption/receiving exactly once,
  returns restock and cannot exceed consumption, SKU respelling and
  retired-SKU reuse refused, inactive parts refused.
- Bikes/customers: respelled serial duplicates refused (subject to
  M4), retired serial reuse refused, mid-job owner/serial/value/
  currency freeze, two open jobs per bike refused, job for another
  customer's bike refused, contact uniqueness across email case and
  phone formats (+1/001/0044/NANP local).
- Claims/unclaimed: aggregate cap across claims, zero cap stays
  zero, cap frozen at intake even after the bike's declared value is
  later raised, partially-paid claim cannot be rejected/investigated,
  storage boundary at free-period end, accrual idempotent per day,
  warnings on/before the free-period end do not count, disposal
  refused until notice + counting warnings + grace (subject to M1),
  disposed serial cannot be re-registered.
- Payroll: duplicate non-rework stage refused, rework assignment
  without a rework cycle refused (subject to M7), piece + commission
  not both paid on the same job in the same period, overlapping
  shifts refused, adjacent shifts allowed, future payroll refused,
  shift rate snapshots immune to later rate changes, assignments
  cannot start before repair or after ready.
- Restore: foreign marker, unknown/missing fields, bool-as-int,
  floats, NaN, duplicate JSON keys, dangling references, gift
  balance/ledger/payment mismatches in both directions, invoice
  gross tampering, padded duplicate invoice numbers, claim cap
  raised alone, aggregate claims over cap, stock chain tampering,
  QC verdict/score/epoch tampering, ready job with QC deleted, job
  totals and deposit-due tampering, incomplete settings, counter
  rollback/deletion, retired identifier live again, duplicate
  serial respelled, two open jobs, delivered-but-unpaid, credit
  limit below account balance; restoring an older backup into a
  database with higher counters does not reissue invoice numbers.
- Future `as_of` rejected in all 17 date-driven operations probed
  (advance, deliver, QC log, gift expiry, storage, unclaimed, warn,
  dispose, reminders, staff expiry, expense, payroll, WIP/unclaimed/
  reminders/end-of-day reports, storage status).
- CSV: formula cells (`=`, `+`, `@`, tab-led) escaped on export;
  import all-or-nothing with rollback on bad row, in-file duplicate
  phone, unknown/duplicate columns, float integers, ragged rows;
  future-dated expense import refused.
- Web: localhost only, foreign/suffix-trick/duplicate/missing Host
  rejected, traversal and encoded traversal 404, POST/PUT/DELETE
  405, shop name HTML-escaped, non-localhost bind refused.
- Concurrency: 20 parallel payments never over-collect; parallel
  gift spend stops exactly at the balance; parallel consumption of
  the last part succeeds once; parallel full-amount invoice issue
  succeeds once; parallel same idempotency key records one payment.
- Reports group money by currency (revenue and summary balances
  verified with USD+EUR data).

## Recommendation

Fix C1 and C2 first (both break ordinary use and the backup story),
then M1–M11, add regression tests for each reproduction above, and
re-run this review. The architecture does not need rework; the gap
is between the documented invariants and a set of reachable edge
paths the current 357 tests do not cover.
