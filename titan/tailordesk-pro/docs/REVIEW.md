# TailorDesk Pro — Independent Adversarial Review

Reviewer: independent (did not build this product). Scope: `README.md`,
`docs/MEETING.md`, `docs/REPORT.md`, `src/tailordesk/*.py`, `tests/`.
All defects below were reproduced with throwaway probes against
in-memory databases (service API, plus CLI where noted); no product
files were edited during probing. Only reproduced defects are listed.

## Score: 6 / 10

The core is genuinely solid: guarded pipeline transitions, fitting
tailor/room conflict detection (back-to-back allowed, cancelled slots
freed), never-negative stock, refund cap at payment time, rush-percent
and price snapshots, HTML escaping, and localhost binding all held up
under probing. However, several money-integrity holes are reachable
through normal CLI use (storage fees at pickup, repricing a ready job,
mutating a settled claim, duplicate invoicing), and the claimed
semantic backup validation accepts materially inconsistent payloads.
Not publishable at $49 until the Critical and Major items are fixed.

## Verification of builder claims

- Test suite run by reviewer:
  `PYTHONPATH=src python3 -m unittest discover -s tests`
  → **Ran 351 tests in 9.915s, OK**. Claim confirmed.
- CLI commands counted from `--help`: **97**. Claim confirmed.

## Critical

### C1. Pickup ignores accrued-but-unassessed storage fees

- Repro: job total 10000, paid in full, marked `ready` on 2026-01-01.
  On 2026-06-01 `ready_jobs` shows `accrued_storage_cents = 13700`,
  but `balance_cents = 0` and `set_job_status(job, "picked-up")`
  succeeds with no storage payment and no override.
- Expected (README/MEETING): storage fees join the balance and block
  pickup until paid. Actual: only fees already assessed via
  `storage-assess` count; forgetting to assess makes them vanish at
  pickup.
- Where: `src/tailordesk/services.py:717` (pickup guard uses
  `_job_totals` only), `services.py:627` (`_job_totals` counts only
  recorded `storage-fee` payments), `services.py:878` (assessment is
  a separate manual step).

### C2. Paying an assessed storage fee as a new payment double-counts it

- Repro: ready job, work paid (10000), `assess_storage_fees` bills
  1700 (balance 1700). Client pays via
  `add_payment(job, 1700, label="storage-fee")` (the natural CLI
  `payment-add --label storage-fee`). Result: `storage_fees_cents`
  becomes 3400, `paid_cents` 11700, balance still **1700**, pickup
  refused as unpaid. Symmetrically, a manual paid `storage-fee`
  payment of 999999 on a job with no fee owed leaves the balance at
  the full work total — the overpayment is never credited — and it
  suppresses later legitimate assessment (`assess` returns 0 because
  it sums all `storage-fee` payments as "already assessed").
- Expected: a paid storage-fee payment settles the assessed fee.
  Actual: every `storage-fee` row is simultaneously added to amounts
  due and (if paid) to amounts paid, so paying the fee this way never
  reduces the balance.
- Where: `src/tailordesk/services.py:641-645` (`storage_due` sums
  all `storage-fee` payments regardless of `paid_on`),
  `services.py:1041` (`add_payment` accepts the label with no guard),
  `services.py:878` (assessment `already` sum).

### C3. A ready job can be repriced or emptied, then picked up free

- Repro: job total 10000 advanced to `ready`. Then
  `update_job_line(line, unit_cents=1)` succeeds (total 1);
  `update_job(job, discount_cents=1)` succeeds (total 0); on a fresh
  ready job, `delete_job_line` on its only line succeeds (total 0)
  and `picked-up` then succeeds with nothing paid.
- Expected: `add_job_line` already refuses ready/unclaimed jobs
  ("reopen via adjustments"); edit/delete/discount/rush changes
  should be refused the same way. Actual: only adding lines is
  guarded, so the amount owed at the rail is freely rewritable.
- Where: `src/tailordesk/services.py:576` (guard in `add_job_line`
  only), `services.py:588` (`update_job_line`), `services.py:614`
  (`delete_job_line`), `services.py:675` (`update_job`) — all check
  only terminal status via `_require_job_editable`.

### C4. Settled damage claims are mutable; payout record diverges

- Repro: claim 5000 settled at 2000 with `record_payment=True`
  (payout payment 2000 recorded). Then
  `update_claim(id, status="settled", settled_cents=4999)` succeeds,
  and `update_claim(id, settled_cents=1111, description="changed")`
  also succeeds. Claim now says 1111; payment history still says
  2000.
- Expected (README): "closed claims immutable". Actual: the guard
  only fires when the status *changes*; same-status edits to amount,
  type, and description pass.
- Where: `src/tailordesk/services.py:1782` (`update_claim` closed
  check compares requested status to current status only).

## Major

### M1. Duplicate and cancelled-job invoicing; invoice payment double-counts deposits

- Repro: `invoice_for_job(job)` twice yields INV-0001 and INV-0002,
  both for the full job total; `invoice_for_job` on a cancelled job
  also succeeds. With a 5000 deposit already paid on a 10000 job,
  marking the 10000 invoice paid records another 10000 payment:
  `paid_cents = 15000`, `balance_cents = -5000`.
- Expected: one live invoice per job (or an explicit reissue path),
  no invoicing cancelled work, and marking paid should not re-collect
  money already held as a deposit. Actual: none of these guards
  exist.
- Where: `src/tailordesk/services.py:1267` (`invoice_for_job`, no
  status/existing-invoice check), `services.py:1324`
  (`set_invoice_status` always records the full invoice total).

### M2. Refund cap can be bypassed by voiding a paid invoice afterwards

- Repro: invoice a 10000 job, mark paid (linked payment 10000),
  refund 10000 (allowed, cap met exactly), then void the invoice.
  The linked payment is deleted: `paid_cents = 0`,
  `refunded_cents = 10000`, balance 20000 — money was handed back
  against a payment that no longer exists.
- Expected: voiding must refuse (or account) when refunds have been
  paid against the linked payment. Actual: unconditional delete.
- Where: `src/tailordesk/services.py:1324` (paid→void deletes linked
  payments), refund cap at `services.py:1041`.

### M3. Restore rolls back invoice-number and garment-tag high-water marks

- Repro: issue INV-0001 / intake tag `TAG-1`, restore a backup taken
  before either existed, then invoice/intake again: the new invoice
  is again **INV-0001** and tag `TAG-1` is accepted for a different
  garment. No counter survives restore (next number is derived by
  scanning existing invoices; tags are checked only against existing
  garments).
- Expected (README): invoice numbers "never reused", tags "unique
  forever" — including against documents/tags already handed to
  clients before a restore. Actual: restore resets both.
- Where: `src/tailordesk/services.py:1189` (`_next_invoice_number`
  scans current rows), `services.py:364` (tag check against current
  rows), `src/tailordesk/io_csv.py:635` (`restore` replaces all
  tables including settings, preserving no high-water mark).

### M4. Backup "semantic validation" accepts materially inconsistent payloads

Each of the following crafted backups restored successfully
(`io_csv.restore` returned counts, data live afterwards):

- Job `discount_cents = 999999` on a 10000 job → total −989999,
  balance −994999, deposit due −495000.
- Paid refund of 999999 against 5000 held → refunded 999999,
  balance 1004999.
- Two live (non-terminal) jobs for the same garment.
- Invoice number `"GARBAGE"` (next issued invoice is then INV-0001,
  coexisting with it); invoice VAT inconsistent with `vat_bps` and
  subtotal (line VAT 5000 at 0 bps, subtotal 0, total 15000) as long
  as the two checked sums agree.
- Garment tag `"=cmd|evil tag!!"` (fails the service tag grammar).
- Two double-booked 48-hour fittings in the same room.
- Inventory quantity 5000 with a `consumption` move of +5000 and
  `balance_after_milli = 999999` (quantity/moves never reconciled;
  move sign vs kind unchecked).
- Payment and invoice `client_id` different from the job's client.
- Measurement profile with `neck_mm = 1` (outside plausible range;
  only 0–5000 is checked).
- Rejected claim with `settled_cents = claimed_cents`; picked-up job
  with no `ready_on` and an unpaid balance.
- Settings `currency = "usd"` stored verbatim (validation result is
  discarded, raw rows are loaded) and missing setting keys silently
  dropped from the restored settings table.

- Expected (README): restore "validates the whole payload
  semantically … cross-field consistency". Actual: cross-field checks
  cover only a short list (tag/number uniqueness, job-line and
  invoice sums, claim cap, profile-version uniqueness).
- Where: `src/tailordesk/io_csv.py:577` (`_validate_cross_field`),
  `io_csv.py:635` (`restore`), specs at `io_csv.py:325`.

### M5. Payroll history reprices when the hourly rate changes; paid assignments can be deleted with the job

- Repro: tailor at 1000/hr, assignment done (2h, piece 1000) →
  payroll total 3000. Raise rate to 5000 → same done assignment now
  totals 11000. Mark payroll paid, raise rate to 9000 → *paid*
  history now reads hourly 36000 / total 38000. Separately,
  `delete_job` on a job with a paid assignment succeeds and deletes
  the assignment: payroll history becomes empty.
- Expected (README): "paid assignments become immutable history";
  piece pay is snapshotted, hourly pay is not. Actual: hourly pay is
  recomputed from the tailor's current rate forever, and job
  deletion cascades into paid payroll.
- Where: `src/tailordesk/services.py:1633` (`payroll` uses current
  `hourly_rate_cents`), `services.py:806` (`delete_job` deletes
  assignments without a paid check).

### M6. Mixed currencies are summed in client balances and two reports

- Repro: one client with USD, EUR, and JPY jobs of 10000 each.
  `client_balance` returns `total_cents = 30000` with no currency;
  `Reports.pipeline()` returns `value_cents = 30000`;
  `revenue_by_alteration()` returns `value_cents = 30000` with no
  currency field (the web reports page then displays it in the studio
  currency). The clients web page likewise shows the summed balance
  in the studio currency.
- Expected (README): "Money is grouped by currency and never summed
  across currencies." Actual: summary/revenue-by-month group
  correctly, but these three paths sum raw cents across currencies
  (JPY whole yen added to USD cents).
- Where: `src/tailordesk/services.py:1173` (`client_balance`),
  `src/tailordesk/reports.py:80` (`pipeline`),
  `reports.py:124` (`revenue_by_alteration`),
  `src/tailordesk/web.py:145` (clients page balance).

### M7. Cancelled fittings/assignments can be resurrected; fitting edit bypasses guards

- Repro: schedule a fitting, cancel the job (fitting auto-cancelled),
  then `update_fitting(id, status="scheduled", ends_at=+24h)`
  succeeds on the cancelled job — a 24-hour fitting, although
  scheduling caps fittings at 8 hours. `update_fitting` also assigns
  a deactivated tailor, and a cancelled assignment on a cancelled job
  can be completed via `complete_assignment` (payroll correctly
  excludes it, but the record now claims done work on cancelled
  work). Room conflict detection also misses `"Room  1"` vs
  `"Room 1"` (internal whitespace not normalised; trailing space is
  stripped and does clash).
- Expected: cancel cascades are final; edits enforce the same rules
  as creation (duration cap, active tailor, live job). Actual:
  `update_fitting`/`update_assignment` check almost none of these.
- Where: `src/tailordesk/services.py:971` (`update_fitting`, no
  duration/job-status/tailor-active check), `services.py:1570`
  (`update_assignment`), `services.py:918` (`_fitting_clash` room
  comparison).

### M8. Backdated status dates bypass storage/disposal policy

- Repro: job intaken 2026-01-01; `set_job_status(job, "ready",
  on="2020-01-01")` succeeds (ready six years before intake).
  Accrued storage is immediately 217800, assessment bills it, and
  `unclaimed`/`disposed` transitions with 2020 dates succeed at
  once, defeating the 90-day unclaimed window in real time.
- Expected: transition dates cannot precede intake/ready dates.
  Actual: `on` is accepted unchecked for every transition.
- Where: `src/tailordesk/services.py:717` (`set_job_status` date
  handling).

### M9. Cancelled job with a held deposit disappears from balances but not revenue

- Repro: 5000 deposit paid, job cancelled. `client_balance` shows
  paid 0 / balance 0; summary shows collected 0; but
  `revenue_by_month` reports collected 5000. The studio still holds
  the client's 5000 (no refund was recorded) and no balance anywhere
  shows it as owed back.
- Expected: held money on cancelled jobs remains visible as a
  liability, and reports agree. Actual: balances/summary exclude
  cancelled jobs entirely while revenue-by-month includes their
  payments.
- Where: `src/tailordesk/services.py:1173` (`client_balance` live
  filter), `src/tailordesk/reports.py:100` (`revenue_by_month`, no
  cancelled exclusion), `reports.py:19` (summary exclusion).

## Minor

### m1. Invoice-from-job fails for common discount/quantity combinations

Job with one line quantity 3 × 100 and discount 100:
`invoice_for_job` raises `STATE: discount cannot be allocated across
lines` because the per-unit cut floors (33×3=99, remainder 1 with no
further line). A routine discounted multi-quantity job cannot be
invoiced in one command. `src/tailordesk/services.py:1267`.

### m2. Identity reuse after delete (tag, price code, SKU, measurement version)

Deleting a garment with no jobs/claims frees its tag for a different
garment; same for price code (re-added at a different price) and SKU.
Deleting the latest measurement profile frees its version number:
v2 (waist 810) deleted, next profile is again v2 (waist 999), so a
version reference is not stable history. README calls tags unique
forever and identity fields permanent. `services.py:429`,
`services.py:333`, `services.py:1442`, `services.py:193`.

### m3. Deposit-due is not snapshotted

`deposit_due_cents` is computed from the *current* `deposit_percent`
setting: changing the setting from 50 to 10 retroactively changes an
existing job's deposit due from 5000 to 1000 (rush percent, by
contrast, is correctly snapshotted). `services.py:646`.

### m4. Inventory sign flips and consumption against cancelled jobs

`consume_stock(item, -1000)` consumes 1000 and
`restock_item(item, -1000)` adds 1000 (sign silently absolutised
instead of rejected; reachable via CLI negative quantity).
Consumption against a cancelled job is accepted. Stock itself never
went negative in any probe. `services.py:1474`.

### m5. CSV import crashes on oversized fields; round-trip losses

- A CSV field over 131072 chars raises uncaught `_csv.Error`:
  CLI prints a traceback (exit 1) instead of the coded
  `error [CODE]:` contract. `io_csv.py:60`, `cli.py:1175`.
- Deactivated clients/price items/items export without their active
  flag and re-import as active.
- A client named `'=legit` exports as `'=legit` and re-imports as
  `=legit` (formula-unescape eats the legitimate apostrophe).
- Duplicate clients (same name/email/phone, different source/notes)
  are only warned about and both import unless `--skip-duplicates`;
  the warning text claims "exact duplicate" although source/notes
  differ. Values under an empty header column are silently dropped.
  `io_csv.py:37`, `io_csv.py:60`, `io_csv.py:141`.

### m6. Dashboard Host validation accepts malformed hosts, rejects `localhost.`

`_host_is_local` returns True for `localhost:8771@evil.com`,
`[::1]evil.com`, and `localhost:abc`, and False for the legitimate
`localhost.`. No XSS was reproduced (client names and business name
are escaped), and binding is loopback-only; this is a validation
hygiene issue, not a demonstrated rebinding bypass.
`src/tailordesk/web.py:198`.

### m7. Invoice totals can exceed money caps / crash into SQLite limits

`create_invoice` with quantity 10000 × unit 10^12 produces a
10^16-cent invoice (above `MAX_MONEY_CENTS`); 1000 such lines fail
with `error [STORE]: Python int too large to convert to SQLite
INTEGER` instead of a validation error. `services.py:1200`.

### m8. Unpaid refunds appear as overdue receivables; settle-at-zero inconsistency; profit month scope

- A scheduled (unpaid) refund with a past due date is listed by
  `overdue_payments` alongside money owed *to* the studio.
  `services.py:1159`.
- `settle_claim(id, 0, record_payment=True)` settles at zero, although
  `update_claim` explicitly requires a non-zero settlement ("use
  rejected for a zero settlement"). `services.py:1828`.
- `profit_summary(month="1999-01")` still reports all-time
  `payroll_unpaid_cents` for that month. `reports.py:184`.

## What held up under attack (no defect reproduced)

Pipeline stage-skipping and terminal-state edits; fitting tailor/room
double-booking including back-to-back and cancellation freeing slots;
stock never-negative including adjustment moves; refund cap at
payment/record time; rush and price-list snapshots; measurement
range checks on the service path; CSV formula escaping for
`=`, `+`, `-`, `@` leaders on export; backup rejection of wrong app,
missing tables, duplicate tags/numbers, and broken references;
dashboard escaping and loopback-only binding.
