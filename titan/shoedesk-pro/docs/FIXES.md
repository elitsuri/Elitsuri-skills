# ShoeDesk Pro — Review Fixes

Response to the independent adversarial review in
`docs/REVIEW.md` (score 6.5/10 as built; findings C1-C5 critical,
M1-M12 major, m1-m7 minor). Every finding was reproduced from the
review's repro steps and fixed in the service/domain/io/web
layers; no README claim was weakened to make a defect disappear
(the one claim that was itself wrong — on-account refunds "never
as cash" — was corrected in both code and docs, see C4).

Regression coverage lives in `tests/test_review_fixes.py`
(58 new tests). Full suite after the fixes:
`PYTHONPATH=src python3 -m unittest discover -s tests` →
**395 tests, all passing** (was 337). CLI commands: **121**,
unchanged (`customer-update` gained a `--reactivate` flag; no
command added or removed). Schema version is now 2; v1 databases
are migrated in place and v1 backups still restore (new columns
take legacy defaults: commission snapshot `-1` = fall back to the
staff member's current rate, empty assignment currency = the
job's currency, empty `deleted_at` = not deleted).

## Critical

### C1. Job total shrunk below collected/invoiced
`_recompute_job` now enforces a floor on every total change:
the recomputed total may never drop below
`max(net collected, non-void invoiced)`. This single choke point
covers line removal, discount changes and rush reductions, and
the error tells the operator to refund or void first. The whole
mutation rolls back, so the job is left unchanged.
Tests: `test_c1_remove_line_below_collected_rejected`,
`test_c1_discount_below_invoiced_rejected`,
`test_c1_rush_reduction_below_collected_rejected`.

### C2. Unscoped idempotency keys; deposit retry failed
An existing key now identifies one exact operation: amount, job,
kind, customer, method/tender, gift card, staff and (when given)
date must all match, otherwise the reuse is a `ConflictError`,
never a fake success for another customer or tender.
`collect_deposit` looks the key up before computing the
outstanding amount, so the natural retried click returns the
original payment (and a retry with a different tender still
errors). Tests: `test_c2_key_reuse_for_other_customer_rejected`,
`test_c2_key_reuse_with_other_tender_rejected`,
`test_c2_deposit_retry_returns_original`.

### C3. Gift-card expiry stranded balances
Design choice: expiry blocks redemption, it does not confiscate
the money. `expire_gift_cards` rejects a future `as_of` (like
storage accrual), writes a zero-delta `expire` ledger entry, and
the balance stays in the summary liability figure until it is
paid out. The exit path is `cancel_gift_card(refund_unused=True)`,
which now works on expired cards and records a
`gift_card_refund` payout plus a `cancel` ledger entry, so the
ledger still sums to the (zero) balance.
Tests: `test_c3_future_expiry_run_rejected`,
`test_c3_expired_balance_stays_liability_and_payable`.

### C4. Refund routing dead-ends; other customer's card
Design choice: account settlements are allocated to the
customer's account charges oldest-first (FIFO). The settled
portion of a job's account charge becomes refundable by the
settlement tender (cash/card/...); the unsettled portion still
refunds back to the account. Partial settlements split the
routes accordingly, and backup validation recomputes the same
allocation. A gift-card refund onto a card owned by a different
customer is rejected (anonymous bearer cards remain usable).
README's "on-account charges reverse back to the account — never
as cash" was corrected to describe this.
Tests: `test_c4_settled_account_job_refundable_as_cash`,
`test_c4_partial_settlement_splits_refund_routes`,
`test_c4_gift_refund_cannot_land_on_other_customers_card`.

### C5. Backup/restore semantic validation gaps
`_validate_cross_field` now also checks, before the live
database is touched: refund-by-route caps (including the C4
settlement allocation) and refund currency/customer linkage;
payment kind/tender/customer/currency linkage per kind (job
payment without a customer, `gift_card_sale` on a job, etc.);
invoice exactly-one-of job/sale, customer/currency match,
`vat_bps` range, retail invoice not above the sale's net total
and at most one live invoice per sale; gift-card status vs
balance (exhausted/cancelled must be zero, active must be
positive), ledger starting at the issue amount and every
`balance_after_cents` matching the running sum; claim aggregate
cap, approved vs cap, paid status vs paid amount, claims on
cancelled jobs; deposit due recomputed from total and percent,
deposit percent and discount bps ranges; all `*_on`/`*_at`
fields valid dates/timestamps and ordered against intake;
job status vs item status matrix (e.g. picked-up job with
received items); duplicate active customer email/phone; account
balance recomputed from charges − settlements − account
refunds; retail refunded amount vs refund rows and sale status
vs returned quantities; stock-move `balance_after` running
quantities; staff/assignment/payment/refund bps ranges;
assignment start/finish/minutes consistency; shift minutes and
overlaps; warning dates. Settings must contain exactly the shop
settings (a partial object no longer silently keeps live
values) and are restored normalized via `validate_settings`
(lowercase `usd` restores as `USD`, and headline reports keep
working); `schema_version: true` is rejected as a non-integer.
Tests: the 16 `test_c5_*` methods in `C5BackupValidationTests`,
replaying every mutation listed in the review plus an
untampered-restore sanity check.

## Major

### M1. Payroll commission snapshot and currency mixing
Commission rate is snapshotted onto every payment/refund row
(schema v2); payroll groups net collections by
(currency, snapshotted rate) so a raise never rewrites past
payroll. Assignments snapshot the job currency; foreign-currency
net collected, commission and piece pay are reported in a
per-currency `foreign_currency` list and never summed into
shop-currency totals. Tests:
`test_m1_commission_rate_snapshotted`,
`test_m1_foreign_currency_not_mixed_into_payroll`.

### M2. Pickup closed a job with a lost item
Ready items may be handed over, but the job only closes once
every lost/damaged item has a resolved (paid or rejected) claim;
until then it stays open (ready/unclaimed) with the liability
visible. After resolution, a final pickup closes it.
Test: `test_m2_pickup_does_not_close_job_with_lost_item`.

### M3. Disposal bypassed unclaimed; same-day warnings
`dispose_unclaimed` accepts only `unclaimed` jobs. Warnings must
fall on at least the configured minimum of distinct days,
span at least 7 days, and the latest must be at least 7 days
before disposal — counted from the later of the warned date and
the date the warning was recorded, so backdating two warnings
in one sitting cannot fabricate the trail.
Test: `test_m3_disposal_requires_unclaimed_and_spaced_warnings`.

### M4. Assignments outside the job's life; invented minutes
Assignments can only be created on live pre-ready jobs
(received/assessed/in_progress/quality_check), only a started
assignment can be finished, finishing on a terminal job is
rejected, start/finish cannot be in the future or before
intake, and supplied minutes must equal the elapsed
start/finish minutes (max 24h).
Tests: `test_m4_assignment_on_ready_job_rejected`,
`test_m4_finish_requires_start_and_real_minutes`.

### M5. Sequential retail returns kept discount cents
Returns now refund cumulatively: the target for everything
returned so far is `floor(returned_gross × total / subtotal)`
and each return pays the difference from what was already
refunded, so the final return trues up to exactly the total
paid (66 + 66 + 68 = 200 in the review's repro).
Test: `test_m5_sequential_returns_refund_exact_total_paid`.

### M6. Paid retail invoice stayed at full value after return
Design choice: the invoice is the tax record, so returns are
blocked while a live invoice stands on the sale; the operator
voids the invoice (its number is retired forever, keeping the
trail), returns the items, and re-invoices the net amount
actually charged. Retail invoices are issued at
`total − refunded` with line composition reconciled to that
amount. Test: `test_m6_invoiced_sale_return_blocked_until_void`.

### M7. Storage accrual rate-history blindness
Design choice: a day is priced at the policy in force that day.
Changing the storage fee or free window first assesses
everything due under the old policy and stamps every ready job
assessed-through the change date, so a rate rise (including
from a zero fee), a shorter free window, or a later fee
introduction never charges retroactively for days already lived
through; the new policy prices only later days. A zero rate
accrues nothing and consumes nothing by itself.
Tests: `test_m7_zero_rate_days_never_charged_later`,
`test_m7_rate_rise_not_retroactive`,
`test_m7_shorter_free_window_not_retroactive`.

### M8. Shop currency change redenominated balances
`update_settings` rejects a currency change once any money has
been recorded (jobs, payments, refunds, payouts, invoices,
retail sales, gift cards, claims, expenses, or a live account
balance); before that, it is still allowed.
Tests: `test_m8_currency_change_blocked_with_live_balance`,
`test_m8_currency_change_allowed_before_any_money`.

### M9. Deactivation with a terminal-job balance
Deactivation is blocked by any non-cancelled job with a
non-zero balance (owed or overpaid), picked-up and disposed
jobs included, in addition to open jobs and account balance.
Tests: `test_m9_balance_on_picked_up_job_blocks_deactivation`,
`test_m9_balance_on_disposed_job_blocks_deactivation`.

### M10. Cancelled job ate consumed materials
Cancellation returns net consumed materials to stock as logged
`job_return` moves (consume minus earlier returns), so stock
stays truthful. Test:
`test_m10_cancel_returns_consumed_materials`.

### M11. Catalog-price override; internal payment kinds
A coded line whose explicit `unit_cents` differs from the
catalog price is rejected (change the catalog price, or price
one-off work without a code); this also closes the CLI
`job-line-add --service X --price 0` path. `add_payment`
rejects `retail` and `gift_card_sale` kinds outright — that
money enters only through its own flow.
Tests: `test_m11_coded_line_cannot_override_catalog_price`,
`test_m11_internal_payment_kinds_rejected_on_jobs`.

### M12. Claims on cancelled jobs; approved-zero stuck
`add_claim` rejects cancelled jobs. Approving at zero resolves
the claim immediately (status `paid`, resolved date set, no
payout), so it no longer counts as open forever; a legacy
approved-at-zero row is likewise closed by `pay_claim`.
Tests: `test_m12_claim_on_cancelled_job_rejected`,
`test_m12_approved_zero_claim_is_terminal`.

## Minor

### m1. CSV duplicate handling
Duplicate header columns are rejected instead of silently
dropping a column. Customer duplicate detection keys on email
*or* normalized phone (both, including inactive customers), so
`skip_duplicates` skips a phone match. Expenses duplicate-check
on the full row, so re-importing an export with
`skip_duplicates` skips every row (without the flag, identical
rows still import — two identical real expenses are legitimate).
A tuple-key bug that made the expense key never match was fixed
in the same pass. Tests: `test_m1_duplicate_header_rejected`,
`test_m1_phone_duplicate_skipped`,
`test_m1_expense_reimport_skips_duplicates`.

### m2. Oversized money crashed / echoed
`parse_money` rejects over-long input before any `int()`
conversion, settings integers are length-checked, and CSV
integer parsing never echoes the field back; the CLI surfaces a
clean `RANGE` validation error. Tests:
`test_m2_oversized_money_is_clean_validation_error`,
`test_m2_cli_oversized_amount_is_clean_error`.

### m3. Dashboard HEAD/OPTIONS
HEAD is handled like GET without a body; OPTIONS/TRACE/CONNECT
join POST/PUT/DELETE/PATCH as 405. Every method goes through
Host validation and the security headers first.
Test: `test_m3_head_and_options_host_validated`.

### m4. Promised date moved after ready
`set_job_promised` is locked once the job is ready (or has a
ready date), so on-time history cannot be rewritten.
Test: `test_m4_promised_date_locked_once_ready`.

### m5. Payments/refunds backdated before intake
`paid_on`/`refunded_on` before the job's intake date are
rejected (account settlements likewise cannot predate the
charge they settle). Test:
`test_m5_payment_and_refund_cannot_predate_intake`.

### m6. Future shifts in payroll; silent deletes
Payroll only counts shifts/assignments/payments dated up to
today (and within the requested window). `delete_shift` and
`delete_expense` are soft deletes: the row stays with a
`deleted_at` stamp as an audit trail and is excluded from
lists, payroll and reports. Tests:
`test_m6_future_shift_not_in_payroll_and_soft_delete`,
`test_m6_expense_delete_keeps_audit_row`.

### m7. Inactive-party checks; customer reactivation
Gift-card issue (and retail sales) reject inactive customers;
payments, refunds, gift-card issue, retail sales and QC reject
inactive staff, matching shifts/assignments. Customers can be
reactivated via `update_customer(active=True)` /
`customer-update --reactivate`, with the usual contact
uniqueness checks; deactivation through update keeps all its
guards. Test: `test_m7_inactive_parties_and_customer_reactivation`.

## Verified-good behavior preserved

The areas the review verified still hold and remain covered by
the pre-existing suite: sequence integrity across void/disposal/
restore, idempotency happy path, refund-by-route caps,
concurrent payment/redemption safety, CSV formula escaping,
dashboard Host checks and HTML escaping, rush/discount math,
price-unit enforcement, deposit re-collection guard, and JPY
whole-unit amounts. No finding was found non-reproducible; all
24 are fixed as described above.
