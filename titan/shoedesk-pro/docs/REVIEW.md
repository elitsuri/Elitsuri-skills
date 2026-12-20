# ShoeDesk Pro — Independent Adversarial Review

Reviewer: independent (did not build this product). Date: 2026-12-20.
Scope: `README.md`, `docs/MEETING.md`, `docs/REPORT.md`,
`src/shoedesk/*.py`, `tests/*.py`, plus throwaway probes in `/tmp`
(in-memory services with a fixed/mutable clock, CLI against a
throwaway DB, real HTTP requests to the dashboard, tampered backup
payloads). Product files were not edited; this review is the only
file written.

## Score: 6.5 / 10

The product is broad, coherent, and honestly documented, and the
builder's headline claims check out (see below). Counter numbering,
refund-by-route caps, price-unit enforcement, and concurrent-payment
safety are genuinely strong. It is not yet safe to sell at $49: a job
total can be shrunk below money already collected or invoiced,
idempotency keys can silently fake a settlement for the wrong
customer, a future-dated gift-card expiry run can strand customer
balances with no way back, an on-account job becomes unrefundable
once settled, and backup restore accepts internally inconsistent
money/state that the README says it validates. Those are
trust-destroying defects in exactly the areas the README promises
are guarded.

## Verification performed

- Test suite re-run by reviewer:
  `PYTHONPATH=src python3 -m unittest discover -s tests`
  → `Ran 337 tests in 8.286s — OK`. The claimed 337 tests are real.
- CLI command count verified programmatically from the argparse
  subparsers: **121 commands**, as claimed.
- Adversarial probes covering deposits/re-collection, refund routes
  and caps, discount/rush math, VAT split incl. JPY whole-yen,
  gift-card/store-credit double-spend and idempotency conflicts,
  retail returns with discount allocation, invoice numbering across
  void/restore, storage-fee accrual, claims aggregate cap, payroll
  rate snapshots, multi-currency reports, pipeline transitions,
  pickup/disposal rules, tag reuse, price-unit enforcement,
  cancelled-job invoicing/payments, CSV formula injection and
  duplicates, backup tamper validation, dashboard Host validation
  and escaping, and concurrency (separate service instances on one
  DB file).
- Confirmed working (no finding): rush math (express +50% /
  same-day +100% of subtotal, discount bps applied to
  subtotal+rush), deposit re-collection blocked once covered (and
  correctly re-opened after a refund), gift-card money cannot be
  refunded as cash, exhausted gift card cannot be double-spent
  (sequentially or in a 4-way concurrent race — exactly one
  redemption won, balance 0), 4-way concurrent full payment of one
  job collected exactly once, price units enforced
  (pair/single/key mismatches rejected), tag reuse after
  cancellation rejected, invoice numbers never reused after void
  (`INV-000001` → void → `INV-000002`) or after restoring an older
  backup (ticket/tag/invoice counters merged forward, retired
  custom gift-card code and tag rejected), cancelled job cannot be
  invoiced, paid, discounted, or assigned, claims aggregate cap
  blocks splitting (cap formula `10 × max(total, declared value)`
  is the builder's tested intent), JPY CLI amounts stay whole yen
  on job/payment/gift-card/service paths, CSV formula escaping on
  export (`=2+2`, `+cmd`, `@SUM(A1)` apostrophe-escaped and
  round-tripped), dashboard HTML escaping (script payload in a
  customer name renders escaped), evil `Host: evil.com` and
  `localhost.evil.com` → 403, `Host: localhost.` → 200 (a genuinely
  local name, not a rebinding bypass), POST/PUT → 405.

Only reproduced defects are listed below. Amounts are integer cents
unless stated. "Expected" is per README/MEETING/REPORT claims.

## Critical

### C1. Job total can be shrunk below money collected or invoiced (line removal has no overpayment check; discount ignores invoices)
- Repro A: job with RESOLE (8000) + HEEL line (3000), total 11000,
  paid in full while still `received`. `remove_job_line` the HEEL
  line → succeeds; total 8000, balance **−3000** (customer overpaid,
  nothing surfaces a refund due).
- Repro B: job 8000, `create_invoice` → `INV-000001` for 8000.
  `set_job_discount(discount_cents=3000)` → total 5000. Pay 5000,
  mark the invoice paid → succeeds; a paid invoice for 8000 now
  stands against 5000 collected.
- Expected: payments are "capped at the balance due" and a job
  "cannot be double-invoiced"; symmetrically the total must not
  drop below net collected or below the non-void invoiced amount
  (the discount path already checks overpayment — line removal
  checks nothing, and neither checks invoiced).
- Actual: `remove_job_line` only checks pipeline stage and
  last-line-per-item; `set_job_discount` checks balance < 0 but
  not invoiced amount. The same hole lets a supplementary-invoice
  history and the job total diverge permanently (no credit note
  path exists).
- Where: `src/shoedesk/services.py:785` (`remove_job_line`),
  `src/shoedesk/services.py:806` (`set_job_discount`).

### C2. Idempotency keys are unscoped: a reused key silently fakes success for a different customer/method; deposit retry with the same key fails
- Repro A: customers 1 and 2 each owe 8000 on account. Settle
  customer 1 with key `K1`. Settle customer 2, same amount, key
  `K1` → returns customer 1's payment row as success; customer 2's
  balance is still 8000, no error.
- Repro B: pay 1000 cash on a job with key `K2`. Retry the same
  amount/job/kind with `method="gift_card"` and a gift-card code,
  key `K2` → returns the cash row; the card is never debited.
- Repro C: `collect_deposit(job, idempotency_key="D1")` succeeds;
  the identical retry (amount omitted, the natural retried click)
  → `ConflictError: the deposit is already fully collected`
  instead of returning the original payment.
- Expected: "Payments … support idempotency keys, so a retried
  click never double-charges" — a retry of the same operation
  returns the original; a key reused for a different
  customer/method/tender is an error.
- Actual: the existing-key check compares only amount, job, and
  kind — not customer, method, gift card, or staff — and
  `collect_deposit` computes the outstanding amount (now 0) and
  raises before the key is ever looked up.
- Where: `src/shoedesk/services.py:1515` (`add_payment`, key check
  at ~1532), `src/shoedesk/services.py:1641` (`collect_deposit`).

### C3. Gift-card expiry can be run into the future, stranding balances with no recovery and erasing the liability
- Repro: issue a 5000 card expiring 2027-03-02.
  `expire_gift_cards(as_of="2099-01-01")` → card `expired` today,
  balance still 5000. Summary gift-card liability drops to 0.
  `cancel_gift_card(refund_unused=True)` → rejected ("gift card is
  expired"); redemption and refund-credit onto it are also
  rejected. The 5000 is unreachable by every path.
- Expected: cards "expire them on schedule"; every movement is in
  the ledger and the balance equals the ledger sum. (Storage
  accrual explicitly refuses future `as_of`; expiry does not.)
- Actual: no future-date guard on `as_of`, expiry writes no ledger
  entry, and expired-with-balance is a dead end — no payout, no
  reactivation, liability report silently excludes it. Even a
  legitimate on-schedule expiry leaves the same stranded balance
  and vanished liability.
- Where: `src/shoedesk/services.py:1976` (`expire_gift_cards`),
  `src/shoedesk/services.py:1948` (`cancel_gift_card`),
  liability query in `src/shoedesk/reports.py` (`summary`).

### C4. Refund routing dead-ends: on-account job is unrefundable after settlement; refunds can land on another customer's card
- Repro A: job 8000 picked up on account, then settled in cash
  (account balance 0, collected 8000). Refund by `account` →
  rejected (exceeds account balance 0); by `cash` → rejected (job
  payment method was `account`, 0 collected by cash); by
  `gift_card` → rejected (0 collected by gift card). There is no
  route left to give the customer their money back.
- Repro B: customer 1 pays 8000 by gift card. Refund with
  `method="gift_card"` and the code of customer 2's exhausted card
  (initial 100) → succeeds; customer 2's card now holds 8000.
- Expected: "Refunds return by the route the money arrived" — and
  to the customer who paid; a settled account charge is cash in
  the till and must be refundable as such (or as store credit).
- Actual: refundable-by-method is computed only from job payment
  rows, so the account→settlement hop breaks the chain; a
  supplied gift-card code is checked for currency only, never for
  ownership.
- Where: `src/shoedesk/services.py:1686` (`add_refund`),
  `src/shoedesk/services.py:1674` (`_refundable_by_method`).

### C5. Backup/restore semantic validation accepts internally inconsistent money/state
- Repro (each: take a real backup, mutate one thing, restore into
  a fresh service — all accepted): refund of 4000 by `cash` in EUR
  against a job paid 4000 by `card` in USD (wrong tender and
  currency); job payment with `customer_id=null`; invoice with no
  job, no sale, and no customer, and separately invoice currency
  flipped to EUR on a USD job; invoice `vat_bps=99999` with the
  split recomputed to match; gift card `exhausted`/`cancelled`
  with balance 5000, `initial_cents=1` with balance 5000, ledger
  `balance_after_cents=999999`; claim approved 99,999,999 with
  `cap_cents=1` (aggregate cap not checked), claim `paid` with
  `paid_cents=0 < approved_cents=1000`; `deposit_due_cents=999999`
  and `deposit_percent=250` on an 8000 job; job `ready` with
  `ready_on="banana"`, job `picked_up` whose items are still
  `received`; two active customers sharing a phone; account
  balance 50000 with no account payments behind it; retail sale
  `refunded_cents=950, status=returned` with no refund rows; stock
  move `balance_after=999999`; staff `commission_bps=999999`;
  payment `kind="gift_card_sale"` attached to a job; settings
  currency stored as lowercase `usd` (validation result discarded,
  raw value restored — headline reports then filter on `usd` and
  miss every USD payment); `settings={}` (restore silently keeps
  the live database's currency/VAT instead of the backup's);
  `schema_version: true`.
- Expected: restore "validates … the money invariants … before
  touching the live database".
- Actual: cross-field checks cover job totals/rush/discount,
  overpayment and refund totals per job, gift ledger sum, stock
  move sum, retail totals, invoice line sums/VAT split/invoiced
  ≤ job total, claim approved ≤ claimed and paid ≤ approved, and
  account balance ≤ credit limit. Tender/currency/customer
  linkage, status-vs-balance consistency, caps, deposit
  recomputation, date validity, duplicate phones, settings
  normalization/completeness, and bps ranges are unchecked.
- Where: `src/shoedesk/io_csv.py:522` (`_validate_cross_field`),
  settings handling at `src/shoedesk/io_csv.py:411`
  (`_validate_backup`).

## Major

### M1. Payroll commission is not snapshotted and mixes currencies
- Repro A: cobbler at 500 bps commission collects 8000; payroll
  commission 400. Raise the cobbler to 1000 bps; payroll for the
  same past payment now shows commission 800.
- Repro B: the 8000 collection above was on a EUR job; payroll
  reports `net_collected_cents=8000, currency="USD"` (shop
  currency). Piece bases from foreign-currency jobs are likewise
  summed into the shop-currency total.
- Expected: "Rates are snapshotted, so a raise never rewrites past
  payroll"; reports "never mix or convert" currencies.
- Actual: hourly and piece rates are snapshotted on shifts/
  assignments, but commission uses the staff member's current
  `commission_bps`, and collected/piece sums ignore currency.
- Where: `src/shoedesk/services.py:2624` (`payroll`).

### M2. Pickup closes a job whose other item is lost
- Repro: two-item job (11000), ready, paid in full. Mark item 2
  `lost`. `pickup_job` (all items) → succeeds; job `picked_up`
  (terminal), item 1 `picked_up`, item 2 still `lost` with no
  claim, refund, or open state anywhere.
- Expected: "nothing leaves before the job is ready" and partial
  pickup is by item; a lost item is an unresolved liability, not
  a completed handover.
- Actual: pickup considers only `ready` items; if every ready
  item is chosen the job closes regardless of lost/damaged items.
  QC pass has the same blind spot (lost items stay lost while the
  job becomes ready).
- Where: `src/shoedesk/services.py:988` (`pickup_job`).

### M3. Disposal bypasses the unclaimed stage; both warnings can be recorded the same day
- Repro: job ready, advance clock 91 days (status still `ready`,
  never `unclaimed`). Record two warnings today, then
  `dispose_unclaimed` → succeeds directly from `ready`.
- Expected: pipeline `ready → unclaimed → disposed`; disposal
  "only after the policy period and the minimum recorded
  warnings — so the shop can prove it tried".
- Actual: `dispose_unclaimed` accepts `ready` as well as
  `unclaimed` (the `advance_job` transition table forbids
  ready→disposed, the direct command does not), and warnings have
  no spacing/age requirement, so the entire paper trail can be
  created minutes before disposal.
- Where: `src/shoedesk/services.py:1209` (`dispose_unclaimed`),
  `src/shoedesk/services.py:1176` (`record_warning`).

### M4. Bench assignments can be created/finished outside the job's life, with invented minutes and future dates
- Repro: job ready and paid; `assign_staff` succeeds. Pick the job
  up; `finish_assignment(minutes=1440)` (never started) →
  `done`, payroll piece pay 2000, bench minutes 1440. Separately:
  start 09:00, finish 10:00 with `minutes=1440` → accepted as
  1440; finish at `2099-01-01` → accepted and counted in payroll
  today.
- Expected: assignments track bench work on live jobs; minutes
  reflect start/finish.
- Actual: assignment creation only excludes terminal jobs (ready/
  unclaimed accepted), finishing checks neither job status nor
  date sanity, and supplied minutes are never cross-checked
  against start/finish.
- Where: `src/shoedesk/services.py:1241` (`assign_staff`),
  `src/shoedesk/services.py:1288` (`finish_assignment`).

### M5. Sequential retail returns keep part of the discount share forever
- Repro: 3 × 100 item, discount 100, total paid 200. Return one
  at a time (cash): refunds 66 + 66 + 66 = 198; sale `returned`,
  2 cents of the customer's money kept with no record.
- Expected: returns "refund exactly the discounted share actually
  paid".
- Actual: each partial return floors `gross × total // subtotal`
  independently; the final return does not true-up to
  `total − already_refunded` when all goods are back.
- Where: `src/shoedesk/services.py:2324` (`return_retail_items`).

### M6. Paid retail invoice stays at full value after a full return
- Repro: sell 2 × polish (1900), invoice the sale, mark paid.
  Return both items → refund 1900, sale `returned`. The invoice
  remains `paid` at 1900, and re-invoicing is blocked ("sale is
  already invoiced; void the invoice to reissue") — voiding a
  paid invoice is the only correction, with no credit-note trail.
- Expected: invoice reflects what was actually charged; later
  charges get supplementary invoices, so later refunds need the
  symmetric treatment or a block.
- Actual: returns never look at invoices; invoice status/total
  and the sale's net diverge silently. (Job side has the mirror
  hole in C1.)
- Where: `src/shoedesk/services.py:2324`, invoice guard at
  `src/shoedesk/services.py:2022` (`create_invoice`).

### M7. Storage-fee accrual is rate-history-blind: zero-rate days are consumed, rate rises apply retroactively
- Repro A: `storage_fee_cents_per_day=0`, job ready 30 days,
  accrue → 16 days assessed at 0, `storage_assessed_through`
  stamped. Raise the fee to 100 and accrue again → nothing; those
  16 days can never be charged.
- Repro B: fee 100, job ready 30 days unassessed; raise fee to
  500, then accrue → 16 days × 500 = 8000 charged for days when
  the posted rate was 100.
- Expected: accrual is "idempotent and never decreases"; the fee
  for a day should be the rate in force that day (or accrual
  should not stamp days it did not charge).
- Actual: only the assessed-through date is stored, so the
  current rate is applied to all unassessed days and a zero rate
  permanently consumes them.
- Where: `src/shoedesk/services.py:1111` (`accrue_storage_fees`).

### M8. Changing the shop currency reinterprets account balances and orphans collected money
- Repro: customer owes 8000 on account (USD job, shop USD).
  `settings-set currency=EUR`. Settle the account → recorded as
  an 8000 **EUR** cash payment against a USD charge; summary
  headline collected (EUR) and the USD job history no longer
  reconcile, and pre-switch USD collections vanish from headline
  figures.
- Expected: account balances are single-currency by design
  (REPORT); changing the shop currency must not silently
  redenominate existing balances.
- Actual: `update_settings` accepts a currency change with live
  account balances/jobs and no guard or warning; settlement stamps
  the new shop currency.
- Where: `src/shoedesk/services.py:52` (`update_settings`),
  settlement in `src/shoedesk/services.py:1515`.

### M9. Customer can be deactivated while still owing on a terminal job
- Repro A: job picked up and paid, then refunded 8000 → balance
  8000 owed on a `picked_up` job. `deactivate_customer` →
  succeeds. Repro B: disposed unclaimed job with balance 15600 →
  deactivation succeeds (balance still shows in customer-balance
  report under an inactive customer).
- Expected: deactivation is blocked by open jobs and account
  balance; a balance owed is a balance owed regardless of job
  status.
- Actual: only `ACTIVE_JOB_STATUSES` and `account_balance_cents`
  are checked; terminal-job balances are ignored.
- Where: `src/shoedesk/services.py:194` (`deactivate_customer`).

### M10. Materials consumed on a job are not returned when the job is cancelled
- Repro: job assessed, consume 2 leather soles (stock 10 → 8),
  cancel the job (allowed from `assessed`, no money held) →
  cancelled, stock stays 8, no return move.
- Expected: every stock change is a logged move and stock is
  truthful; cancelling before bench work should not silently eat
  materials (consumption is allowed in `assessed`, cancellation
  too).
- Actual: `_cancel_job` cancels assignments and returns items
  but never reverses `consume` moves.
- Where: `src/shoedesk/services.py:960` (`_cancel_job`),
  `src/shoedesk/services.py:1464` (`consume_material`).

### M11. Service API allows catalog-price override and internal payment kinds on jobs
- Repro A: `create_job` line `{"service_code":"RESOLE",
  "unit_cents":1}` → job total 1 (catalog price 8000);
  `add_job_line` with `unit_cents=0` likewise. The CLI exposes
  the same via `job-line-add --service RESOLE --price 0`.
- Repro B: `add_payment(kind="gift_card_sale", job_id=...)` and
  `kind="retail"` on a job → recorded and counted as collected,
  with no gift card or sale behind them (CLI restricts kinds;
  the service layer, which the dashboard/report claims rely on,
  does not).
- Expected: "Prices are snapshotted onto the ticket at intake"
  from the catalog; "One-off work can be priced inline **without
  a code**"; gift-card/retail money enters through its own flow.
- Actual: an explicit `unit_cents` silently overrides the catalog
  price while keeping the service code/category, and payment
  kinds are not tied to their flows.
- Where: `src/shoedesk/services.py:506` (`_clean_line_spec`),
  `src/shoedesk/services.py:1515` (`add_payment`).

### M12. Claims can be opened on cancelled jobs; an approved-zero claim is stuck forever
- Repro A: cancel a job before bench work, then `add_claim` →
  open claim with cap 80000 on a job that never had work done;
  it can be approved and paid.
- Repro B: approve a claim at `approved_cents=0` → `pay_claim`
  always fails ("amount_cents must be positive"), claim stays
  `approved` and counts as an open claim forever; no transition
  out exists.
- Expected: claims attach to work/items actually held; approved
  is a payable state or a terminal zero.
- Actual: `add_claim` checks only that the job/item exist;
  zero-approval is accepted but unpayable and unclosable.
- Where: `src/shoedesk/services.py:2456` (`add_claim`),
  `src/shoedesk/services.py:2482` (`set_claim_status`).

## Minor

### m1. CSV duplicate handling: duplicate header silently drops a column; phone duplicates error instead of skipping; expenses always re-import
- Repro: header `name,name,phone,…` with values `First,Second,…`
  imports as name `Second`, `First` silently discarded. Existing
  customer phone `555-1111`; import same phone with a new email
  and `skip_duplicates=True` → per-line DUPLICATE error, skipped
  count 0 (key is email when present, phone never consulted).
  Re-importing an expenses export into the same DB with
  `skip_duplicates=True` duplicates every expense (no natural
  key, by design, but the flag then lies).
- Where: `src/shoedesk/io_csv.py:48` (`_from_csv`),
  `src/shoedesk/io_csv.py:141` (`import_customers`),
  `src/shoedesk/io_csv.py:251` (`import_expenses`).

### m2. Oversized money crashes with an uncaught ValueError; CSV errors echo the whole field
- Repro: CLI `payment-add --amount <5000 digits>` → rc 1 with
  Python's `Exceeds the limit (4300 digits)…` instead of a clean
  validation error. CSV import with a 5000-digit
  `credit_limit_cents` reports the row error with the entire
  5000-digit value embedded in the message.
- Where: `src/shoedesk/domain.py:373` (`parse_money`),
  `_int_or` in `src/shoedesk/io_csv.py`.

### m3. Dashboard HEAD/OPTIONS return bare 501 without Host validation or security headers
- Repro: `HEAD /` and `OPTIONS /` with `Host: evil.com` → 501
  from `BaseHTTPRequestHandler` defaults. No data leaks and
  GET/POST/PUT/DELETE/PATCH are handled correctly (403/405), so
  this is robustness/consistency, not a demonstrated bypass.
- Where: `src/shoedesk/web.py:254` (handler method table).

### m4. Promised date can be moved after the job is ready, rewriting on-time history
- Repro: job promised 2026-03-03, ready 2026-03-07 → on-time
  rate 0.0. `set_job_promised(2026-03-20)` on the ready job →
  on-time rate 1.0.
- Where: `src/shoedesk/services.py:844` (`set_job_promised`).

### m5. Payments/refunds can be backdated before the job existed
- Repro: job created 2026-03-02; `add_payment(paid_on=
  "2020-01-01")` and `add_refund(refunded_on="2019-01-01")` both
  accepted; revenue-by-month shows a −1000 month in 2019 and
  +1000 in 2020. Future dates are correctly rejected; pre-intake
  dates are not.
- Where: `src/shoedesk/services.py:1515`, `:1686`.

### m6. Future shifts count in payroll today; shifts/expenses can be deleted with no audit trail
- Repro: shift `2099-01-01 09:00–17:00` → payroll hourly 24000
  today; `delete_shift` then erases it and payroll drops to 0.
  `delete_expense` likewise rewrites profit history silently.
- Where: `src/shoedesk/services.py:392` (`add_shift`), `:444`
  (`delete_shift`), `:2617` (`delete_expense`).

### m7. Inactive-party checks are inconsistent; customers cannot be reactivated
- Repro: gift card issued to a deactivated customer → succeeds;
  payment recorded with a deactivated staff member → succeeds
  (shifts/assignments correctly reject inactive staff). A
  deactivated customer has no reactivation path at all
  (`update_customer(active=True)` → field error), unlike staff,
  services, and inventory.
- Where: `src/shoedesk/services.py:1860` (`issue_gift_card`),
  `:1515` (`add_payment`), `:152` (`update_customer`).

## What is genuinely good

- 337 real tests, all passing; 121 real CLI commands; claims in
  README/REPORT match the code on counts, pipeline, units,
  escaping, and localhost binding.
- Sequence integrity is the strongest area: high-water counters
  plus retired identifiers mean ticket/tag/invoice/gift-card
  numbers survive void, disposal, cancellation, and restore of an
  older backup — verified, not just claimed.
- Integer-cent money, refund-by-tender caps, deposit
  re-collection guard, gift-card ledger sums, concurrent payment/
  redemption safety on one DB file, and fail-closed CSV/backup
  structure checks are all present and mostly work.
- The defects above are concentrated in cross-entity consistency
  (total vs collected/invoiced, key vs operation, expiry vs
  liability, account charge vs settlement vs refund, ledger vs
  status, edit paths vs create paths) — fixable without redesign,
  but they must be fixed before charging for this.

## Recommendation

Do not publish at $49 yet. Fix C1–C5 first (block total shrinkage
below collected/invoiced, scope idempotency to the full operation
and make deposit retry return the original, guard gift-card
expiry against future `as_of` and give expired balances a ledger
exit, make settled account charges refundable and check gift-card
ownership on refunds, and close the backup cross-field gaps),
then M1–M12, and add regression tests for each repro above — the
current suite passes while every one of these defects exists, so
coverage of cross-entity paths is the real gap.
