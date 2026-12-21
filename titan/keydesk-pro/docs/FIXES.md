# KeyDesk Pro — review fixes

Fixes for the independent adversarial review in `docs/REVIEW.md`
(C1–C6 critical, M1–M14 major, plus minors), and for the
residuals found by independent verification of that fix pass.
Regression tests live in `tests/test_review_fixes.py`; each test
replays the review repro and asserts the fixed behavior.
Full suite: `PYTHONPATH=src python3 -m unittest discover -s tests`
— 356 tests, all passing.

## Critical

- **C1 — own backup unrestorable after a retail sale.**
  `retail_sale_lines.returned_quantity` (and `refunded_cents`)
  are now in the backup integer-column whitelist, so a backup
  taken after any retail sale restores cleanly. A retail
  round-trip regression test covers this.
- **C2 — restricted blanks leaving stock without authorization.**
  Every stock-decreasing move reason (`adjust`, `damage`,
  `count`, `job_return`, `consume`, `key_issued`, `retail_sale`)
  now requires a recorded authorization note for restricted
  blanks; retail sale of restricted blanks stays blocked.
- **C3 — on-account refund after settlement double-collected.**
  Refunding an on-account charge now splits by how much of the
  account balance was already settled: the unsettled part
  reverses to the account, the settled part returns via the
  original settlement tender (cash/card/…). The account balance
  is never silently clamped, so the shop cannot collect the
  same job twice.
- **C4 — job total shrinking below collected/invoiced.**
  Recomputing a job now enforces a floor of
  max(net collected, live standard invoice gross); line removal
  or a discount increase below that floor is rejected with the
  whole mutation rolled back. See also the C4 residual below
  for total *growth* after invoicing.
- **C5 — backup semantic validation accepting invented state.**
  Restore now validates settings (known keys only, no
  duplicates, bounded values, supported `schema_version`),
  currencies, enums, references, dates and boolean flags, and
  cross-checks money/state for self-consistency: surcharge and
  deposit-due recomputation, refunds bounded by their payment,
  account balances against charges/settlements, claim caps and
  approved ≤ claimed ≤ cap, invoice gross against the job/sale
  with no duplicate live standard invoice, inventory quantity
  against stock moves, payment currency against the job, key
  registry double-issue (case/whitespace-insensitive) and level
  within the system, code-cut authorization, callout ID record,
  completed-job balance, and gift-card status/ledger/initial
  amount. Duplicate idempotency keys and out-of-range integers
  are clean `ValidationError`s, not tracebacks. Note the backup
  is still **unsigned**: a hand-edited backup that is fully
  self-consistent will restore (see known gaps in
  `docs/REPORT.md`); validation catches inconsistency, not
  authorship.
- **C6 — key registry double-issue via code variants.** Key
  codes are normalized (stripped, case-folded) for the clash
  check and storage, so `MK-1`, `mk-1` and `" MK-1 "` are the
  same code and cannot be issued to two holders at once.

## Major

- **M1 — deposit re-collection and idempotent replay.**
  `add_payment(kind="deposit")` is capped at the deposit due
  like `collect_deposit`; replaying `collect_deposit` or
  `settle_account` with the same idempotency key returns the
  original payment instead of raising.
- **M2 — idempotency fingerprints.** Retail-sale and gift-card
  fingerprints now cover tender (method, gift card), customer,
  staff and notes, so reusing a key for a materially different
  operation is a conflict, not a silent replay.
- **M3 — gift-card refund routes and expiry.** A refund onto a
  cancelled card lands on a replacement card; a refund onto a
  past-expiry active card extends its expiry so the balance is
  spendable store credit again (not cashable via cancellation);
  `expire_gift_cards` rejects future `as_of` dates.
- **M4 — retail returns.** Duplicate return entries for one line
  are aggregated before refunding/restocking; discounted line
  shares sum exactly to the amount paid and cumulative
  proportional refunds return the full paid amount on a full
  return; a fully returned sale cannot be invoiced, a return
  against a live invoice auto-issues a credit invoice, and
  unpaid retail sales are rejected at the till (on-account
  tender is the credit route).
- **M5 — credit/supplementary invoice bounds.** Cumulative
  credit cannot exceed the parent gross, cumulative
  supplementary cannot exceed the parent gross, and
  supplementary/credit invoices attach only to a live standard
  invoice, never to another supplementary/credit invoice.
- **M6 — hollowed authorization/ID records.** The authorization
  note cannot be blanked on code-cut/decode or destructive safe
  jobs (and the advance gate re-checks it), terminal jobs are
  frozen for editing, callout ID verification requires a real
  last-4 (including at booking), and key-cutting/safe jobs
  require their key type/origin and opening method.
- **M7 — claims on cancelled jobs; cap inflation.** Claims
  cannot be added to cancelled/disposed jobs, the aggregate cap
  is frozen per job (later claims reuse the first cap), and the
  declared value freezes once a claim exists. See also the M7
  residual below, which freezes it much earlier.
- **M8 — storage repricing and disposal trail.** Storage fees
  accrue at the rate in force for the period (rate changes do
  not reprice unassessed days retroactively); disposal requires
  the minimum warnings on distinct days after the free-storage
  window, spanning at least 7 days with the latest at least
  7 days before disposal, and a settled job balance.
- **M9 — cancellation returns materials.** Cancelling a job
  returns consumed stock with `job_return` moves.
- **M10 — payroll snapshots and future time.** Commission rate
  is snapshotted onto each payment (a raise never rewrites past
  payroll), gift-card sale and redemption count as collected
  only once, future shifts/assignments are rejected,
  assignments cannot finish after job completion, hourly pay
  keeps its currency, and shift/expense deletion is a soft
  delete with an audit timestamp.
- **M11 — account currency and report double-counting.** Account
  settlements record the currency actually owed; summary/revenue
  "collected" counts real cash-in once (not account charges
  plus settlements, not gift-card sales plus redemptions);
  service-mix revenue is grouped by currency.
- **M12 — CSV import hardening.** Boolean spellings such as
  `TRUE`/`yes` import restricted blanks as restricted, duplicate
  headers and extra row fields are rejected, staff import is
  de-duplicated, and a UTF-8 BOM header is accepted.
- **M13 — settings bounds and surcharge snapshot.** Settings are
  range-validated at update time (VAT, deposit percent, etc.),
  and the after-hours surcharge rate is snapshotted onto the job
  at booking so later setting changes never reprice open jobs.
- **M14 — refunding a completed, invoiced job.** The refund
  reopens the job visibly (back to `ready` with the balance due)
  and the invoice returns to `open`, instead of leaving a
  completed job with an invisible balance.

## Minor

- Dashboard Host parsing rejects `[::1]evil.com` and `127.0.0.1:`,
  accepts `localhost.` and `[::1]:8774`; non-GET methods
  (OPTIONS/TRACE/…) get 405 with security headers instead of a
  bare stdlib 501.
- Zero-decimal currencies render without a fractional part
  (`10000 JPY`, not `100.00 JPY`).
- Master-system shrink is blocked only by keys still out, not
  long-returned ones; reissuing a lost key's code to a new
  holder carries an explicit warning.
- Code records cannot be added to cancelled jobs, unrestricted
  code values are masked in list/detail output, and blocked
  reveal attempts are written to the access log.

## Residuals fixed after verification

- **M7 residual — declared value editable before first claim.**
  The declared value sets the claim liability cap, so it is now
  frozen at the earliest of: the job leaving its initial intake
  stage (`received`), any payment or deposit being collected,
  or a claim existing. Correction is still allowed while the
  job is in `received` with no money collected — the intake
  window where a mis-declared value can legitimately be fixed —
  and is rejected with a `ConflictError` afterwards, so the cap
  cannot be inflated after the shop has taken the item or the
  money, even before any claim.
  Tests: `test_m7_residual_declared_value_correctable_at_intake`,
  `test_m7_residual_declared_value_frozen_after_intake`,
  `test_m7_residual_declared_value_frozen_after_money`.
- **C4 residual — job total growing after invoicing.**
  Once a non-void standard invoice exists for a job, edits that
  would grow the job total are blocked with a `ConflictError`:
  adding a job line, and reducing the effective discount
  (money and/or basis points). There is no post-booking
  surcharge edit to block — rush level, after-hours rate and
  travel fee are snapshotted at booking — and time-based
  storage accrual is not an edit. The error tells the user to
  issue a supplementary invoice for the extra amount, or void
  the invoice first (if unpaid), make the change, and re-issue
  it; both routes are covered by tests, and the supplementary
  flow itself is unchanged. Shrinking edits remain governed by
  the C4 collected/invoiced floor.
  Tests: `test_c4_residual_add_line_after_invoice_blocked`,
  `test_c4_residual_discount_reduction_after_invoice`.
- **Retail balance after a partial return.** `balance_cents` on
  a retail sale is now measured against the effective total
  after returns — `(total − refunded) − net paid` — and the
  detail also exposes `refunded_cents`. A partially or fully
  returned sale that was paid in full at the till reads balance
  0 (the returned portion is not money owed), consistent with
  the summary report's outstanding figure, instead of reading
  as the refunded amount still owed.
  Test: `test_retail_balance_after_partial_return_is_zero`.
