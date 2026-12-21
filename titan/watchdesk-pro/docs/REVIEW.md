# WatchDesk Pro — Independent Adversarial Review

Reviewer did not build this product. Product files were not edited
during probing (probes lived in `/tmp/wdreview/`); this file is the
only addition. Every finding below was reproduced against the public
service API, the real CLI, real HTTP, or real SQLite files — no
speculative findings.

## Score: 6 / 10

A broad, mostly well-guarded application: the pipeline, estimate
gate, deposit/payment caps, gift-card ledger, claim cap, storage
disposal policy and backup validator all hold up under direct
attack, and the claimed test/CLI counts are exact. It is held back
by a small number of real money bugs on plausible counter paths —
a double refund through the settled-account chain, invented stock
and repeat refunds from duplicate retail-return lines, and a backup
that cannot restore its own discounted invoice — plus several
report/accounting double-counts. Fix the four Criticals and this is
an 8+.

## Verification performed

- Test suite re-run independently:
  `PYTHONPATH=src python3 -m unittest discover -s tests` →
  **366 tests, all passing** (10.2s). Claim confirmed.
- CLI count verified programmatically via
  `watchdesk.cli._build_commands()`: **131 commands, 131 unique
  names**. Claim confirmed.
- ~200 adversarial probe checks (four probe scripts) over the
  public service API with a controlled clock, covering: money
  shrinkage/over-collection, deposit re-collection, idempotency
  scoping/replay, every refund route including the settled
  on-account chain (single- and multi-tender), gift-card
  expiry/exhaustion/cancel/adjust/concurrent double-spend (two
  SQLite connections on one file), retail discounted-share and
  duplicate returns, invoice void/supplementary/number reuse,
  VAT/settings bounds, estimate-approval gate (line/discount/rush
  changes, catalog repricing), illegal pipeline transitions, QC
  fail/rework, warranty expiry/repeat/lost-piece, serial
  uniqueness/history, high-value/fragile acknowledgment, partial
  pickup/double pickup, storage accrual/policy-change/disposal
  warnings, assignments/payroll snapshots, claim liability cap,
  customer deactivation with balances, inventory move sums and
  inactive/restricted parts, CSV duplicate headers/formula
  injection/oversized money/BOM/round-trip, ~40 backup mutations
  with recomputed checksums (totals, balances, enums, floats,
  invariants, retail-sale restorability), dashboard Host/methods/
  escaping over real HTTP, CLI money parsing and atomicity, and
  corrupt/foreign database handling.

## Confirmed working (attacked, held)

- Pipeline: no skipped stages; `advance` to
  ready/picked_up/unclaimed/disposed/cancelled is refused in favour
  of dedicated commands; pickup before ready, QC outside
  quality_check, QC pass with failed water test, cancel after
  ready, and double pickup all blocked. QC fail returns to bench
  with rework counter incremented.
- Estimate gate: bench work without approval blocked; adding a
  line after approval resets approval and re-blocks bench;
  catalog repricing does not alter an approved job's total.
- Money floors: discount/remove-line shrinking below collected or
  invoiced amounts blocked; overpayment blocked; wrong-route
  refund blocked; deposit re-collection after coverage blocked.
- Settled-account refunds in the simple chain are exact, including
  a 3333/3333/3334 cash/card/account split of a 10000 charge —
  each tender capped at its share (the Critical below needs an
  earlier account refund in the chain).
- Gift cards: redeem expired-by-date (even before the expiry
  sweep), over-redeem, redeem exhausted, adjust below zero, issue
  with gift/account tender, and past expiry all blocked; expired
  balance stays in liability and cancel-with-refund pays it out;
  double cancel blocked; concurrent double-spend from two
  connections on one SQLite file prevented (one succeeds, balance
  ends 0, paid exactly once).
- Claims: aggregate cap blocks split claims; approve above claimed,
  pay open claim, pay above approved, transitions out of paid, and
  item-from-another-job all blocked; partial payments work;
  approval respects a lowered cap setting.
- Invoices: double-invoice blocked; void → re-invoice issues a new
  number at the net amount; pay void/paid blocked; supplementary
  invoice after storage accrual is exactly the storage amount;
  VAT split at 18% sums to total; VAT/settings out-of-range values
  (incl. huge) rejected.
- Retail: sequential partial returns of a discounted line true up
  to the exact amount paid (899 of 899 in probe); return beyond
  sold blocked; discounted sale + void + return + re-invoice
  backup validates.
- Storage/disposal: accrual idempotent and never into the future;
  disposal with same-day warnings blocked.
- Inventory: consume before assessed blocked; negative stock
  blocked; reserved stock reasons blocked via adjust; move deltas
  sum to quantity.
- Customers: deactivation with job balance blocked; new job for
  inactive customer blocked; settled customer deactivates.
- Staff/payroll: shift overlap and >24h blocked; future shifts
  excluded from payroll; shift hourly-rate snapshot survives a
  raise.
- CSV: duplicate headers (including after whitespace stripping)
  rejected; formula leads `= + - @ \t` escaped; oversized credit
  limit and quantity rejected per line.
- Backup: mutations to job totals, account balance, enums, float/
  bool money, gift balance, stock quantity, invoice total/VAT,
  claim cap, overpayment, duplicate claim number, dangling FK,
  settings range, and over-cap discount (with all derived fields
  recomputed) are all rejected even with a recomputed checksum.
- Dashboard (real HTTP): customer `<script>` name escaped;
  POST/PUT/DELETE/PATCH/OPTIONS → 405; foreign Hosts (including
  `127.0.0.1.evil.com`, `localhost@evil.com`, empty) → 403; HEAD
  returns no body; `/api/summary` JSON correct; encoded traversal
  404.
- Partial pickup: leaves job ready, re-pickup of the same item
  blocked, duplicate item ids in one call deduplicated, second
  partial closes the job. Warranty rework after expiry blocked;
  concurrent second rework blocked by the open-job watch guard.

## Critical

### C1. Settled-account chain allows refunding the same money twice
`src/watchdesk/services.py:2140` (`_account_allocation`),
`:2165` (`_refundable_by_method`)

Reproduction: customer with credit limit; job A charged 10000 on
account, then refunded 10000 by `account` (balance back to 0);
job B charged 10000 on account; settle 10000 cash. Now
`add_refund(A, 10000, method='cash')` **succeeds** — A has been
refunded 20000 against 10000 paid. The FIFO settled-share
allocation assigns the cash settlement to the oldest charge (A)
without netting out A's earlier account refund; the refund is
subtracted from the `account` bucket (driving it negative) while
the moved `cash` bucket stays fully refundable. The resulting
state also fails the product's own backup validation
("job refunds exceed payments").

Fix direction: allocate settlements only over charges net of
account refunds per charge/job, and clamp each refundable bucket
at zero after subtracting prior refunds; add a regression test
for refund-then-settle ordering.

### C2. Duplicate retail-return lines invent stock and repeat refunds
`src/watchdesk/services.py:2842` (`return_retail_items`),
prepared-loop check ~`:2895`, update loop ~`:2955`

Reproduction: sell 10 straps; return
`[{line_id, quantity:6}, {line_id, quantity:6}]` in one call.
Each spec is checked against the original `returned_quantity`
(0+6 ≤ 10) without accumulating duplicates, and the update loop
writes from the stale line dict. Result: **12 units restocked**
for 10 sold, `returned_quantity` ends at 6, refund 45000 paid —
and a further return of 4 then refunds another 27000. Total
refunded exceeds the sale and stock is created from nothing.
(Mixing `line_id` and `sku` specs for the same line is the same
hole.)

Fix direction: aggregate return specs by line id before the
quantity check (as `create_retail_sale` already does for
duplicate items), and update from freshly read rows.

### C3. Backup cannot restore its own discounted job invoice
`src/watchdesk/services.py:2597` (invoice adjustment line),
`src/watchdesk/io_csv.py:340` (`_NONNEGATIVE`)

Reproduction: create a job with a 30% discount, invoice it
(lines: 28000 + "Rush / discount / storage adjustment" −8400),
export a backup, validate/restore it → **rejected**:
`invoice_lines.unit_cents cannot be negative`. Any job whose
discount exceeds rush+storage produces a negative invoice line
that the backup validator forbids, so the shop's backup is
unrestorable precisely for discounted work.

Fix direction: either emit the discount as a properly signed
adjustment the validator accepts (allow negative `unit_cents`/
`line_total_cents` on invoice lines only, with line-sum and
`quantity × unit` recomputation), or invoice net-priced lines.
Add a round-trip test: discounted job → invoice → backup →
restore.

### C4. Retail return after account settlement: refund vanishes, backup breaks
`src/watchdesk/services.py:2842` (`return_retail_items`),
account branch ~`:2978`

Reproduction: sell on account (4500), settle the account in cash,
then return the item. The return insists on the original tender
(`account`) and does `account_balance = max(0, 0 − 4500)`: the
customer gets nothing back, a 4500 refund row is recorded, and
the account ledger no longer recomputes — the product's own
backup validation then rejects the database ("customer account
balance does not recompute"). Job refunds handle the settled
share correctly; retail returns do not.

Fix direction: apply the same settled-share allocation as job
refunds to retail account sales (refund by settlement tender for
the settled portion), and never clamp the balance silently.

## Major

### M1. Warranty rework renews the full warranty — perpetual free work
`src/watchdesk/services.py:1469` (`create_warranty_rework`),
pickup warranty stamping `:1325`

Reproduction: overhaul (730-day warranty) picked up; at day 700
open a warranty rework, complete and pick it up → rework's
`warranty_until` is a fresh 730 days from its pickup (2030-01-30
vs original 2028-03-01), and that rework can itself spawn another
near its expiry, indefinitely. Lines copy `warranty_days`
verbatim and pickup stamps `today + warranty_days` with no cap
at the original job's `warranty_until`.

Fix direction: cap a rework job's `warranty_until` at the
original job's, or give rework lines a short fixed warranty.

### M2. Lost-piece handling: single-item job can never close; rework includes the lost piece
`src/watchdesk/services.py:1325` (`pickup_job` closing branch),
`:1469` (`create_warranty_rework`)

Reproduction (a): one-item job, item marked lost, claim rejected,
job ready and paid → `pickup_job` raises "no ready items to hand
over" forever (closing branch requires some item already
`picked_up`); the job sits in ready/unclaimed accruing storage
fees and never starts warranty. (b): two-item job, one lost
(claim rejected), other picked up, job closes → warranty rework
is created containing **both** watches, including the lost one,
as free zero-priced lines.

Fix direction: allow closing when every item is picked up or
lost/damaged with a resolved claim; exclude lost/damaged/disposed
items from warranty rework.

### M3. Storage policy rise charges retroactively, despite the README
`src/watchdesk/services.py:1503` (`_storage_fee_due`),
`:1512` (`accrue_storage_fees`), `:59` (`update_settings`)

Reproduction: ready job, 40 days pass, accrue (fee 1000 at
100/day). Raise `storage_fee_cents_per_day` to 200 (settings
change correctly assesses 1000 under the old policy first).
Advance **one** day and accrue → fee jumps to **2200**, i.e. all
11 billable days repriced at the new rate, because due is always
recomputed as `days × current rate` and `storage_assessed_through`
is never used in the math. README promises "a rise never charges
retroactively". (The existing test
`test_storage_policy_change_not_retroactive` actually asserts the
retroactive 4000 outcome after 10 more days.)

Fix direction: accrue incrementally from
`storage_assessed_through` at the rate in force for each period;
store the assessed fee as a floor plus new days only.

### M4. Reports double-count gift-card money and omit settled account revenue
`src/watchdesk/reports.py:110` (`revenue_by_month`),
`:192` (`profit_summary`), `:265` (`end_of_day`)

Reproduction: sell a 10000 gift card for cash, redeem 2500 on a
job. Revenue-by-month and profit report collected **12500** (the
sale and the redemption both counted as collected); end-of-day
shows a `gift_card` till bucket of 2500 as if it were till money.
Conversely, a job charged on account and then settled in cash
produces **no** revenue-by-month entry at all (account charges
and account settlements are both excluded), so on-account revenue
never appears there.

Fix direction: count gift-card money once (at sale for cash
reports, or at redemption for revenue — not both); exclude
gift-card tender from till expectations; count account
settlements (not charges) in revenue-by-month.

### M5. On-account balance mixes currencies; settlement recorded in shop currency
`src/watchdesk/services.py:1955` (`add_payment`),
`:2110` (`settle_account`), `src/watchdesk/reports.py:53`

Reproduction: EUR job charged 10000 on account (shop currency
USD); `settle_account` records the settlement payment in **USD**.
The customer has one scalar `account_balance_cents` and one
credit limit regardless of charge currency, and summary reports
`account_receivable_cents` with no currency. README states
reports "never mix or convert" currencies; the account ledger
does both implicitly.

Fix direction: either restrict account tender to the shop
currency, or track account balances per currency end to end.

### M6. Watch record editable under an open job: claim cap and owner can be rewritten
`src/watchdesk/services.py:603` (`update_watch`)

Reproduction: battery job (claim cap 25000); while the job is
open, `update_watch(insurance_value_cents=9000000,
acknowledged=True)` raises the job's claim cap to **9,000,000**,
and `update_watch(customer_id=<other>)` transfers the watch to
another customer while it is on the first customer's ticket.
Serial and condition are likewise editable mid-job. There is no
open-job lock and no snapshot of insurance value at intake.

Fix direction: snapshot insurance value (and owner) onto the job
item at intake for claim purposes, and/or refuse
owner/serial/insurance changes while the watch is on an active
job.

### M7. High-value acknowledgment not rechecked for registered watches
`src/watchdesk/services.py:822` (`create_job`, `watch_id` path),
`:492` (`_clean_watch_spec`)

Reproduction: register a watch insured at 400000 (threshold
500000, no acknowledgment needed); lower
`high_value_threshold_cents` to 100000; create a job from the
existing watch → accepted with `acknowledged=0`, `high_value=0`,
even though the piece is now above the threshold. The ack gate
only runs when a new watch spec is cleaned, never on the
existing-watch intake path.

Fix direction: re-evaluate fragile/condition/high-value against
current settings on every intake, requiring recorded
acknowledgment then.

### M8. Same watch twice on one ticket
`src/watchdesk/services.py:822` (`create_job`)

Reproduction: `create_job` with two items both referencing the
same `watch_id` succeeds — two job items, double service lines
and total for one physical watch. The open-job check runs during
preparation, before either item exists, and duplicates within
the request are never detected. (Duplicate serials in one
request do roll back via `add_watch`.)

Fix direction: reject duplicate `watch_id`s (and duplicate
serials/tags) within a single create request.

### M9. Backup validator accepts semantically impossible states
`src/watchdesk/io_csv.py:362` (`validate_backup`),
`:491` (`_validate_money_invariants`)

With checksums recomputed, all of the following were **accepted**
by `validate_backup`: a card refund on a job paid only in cash
(refund route not validated); a second standard invoice doubling
the invoiced total for a job; invoice customer/currency
mismatching its job; claim `approved_cents` > `claimed_cents`;
claim customer mismatching its job; gift card `cancelled` while
holding a balance; gift `initial_cents` unrelated to the issue
ledger entry; `active=999` / `fragile=-5`; `commission_bps=
999999`; job with empty `intake_on` and estimate approval years
before intake; fragile/damaged watch with no acknowledgment;
retail line `unit_cents` inconsistent with `line_total_cents`;
bogus currency strings (`<script>`) on job/payments; duplicate
settings keys; duplicate counter names; negative counter value;
`gift_card_sale` payment attached to a job; zero-amount expense
with bogus currency; a picked-up job with no items or lines.
The validator is strong on recomputed totals but does not check
linkage, route, status-consistency, boolean/bps ranges, or
currency format. Since the checksum is unkeyed, anyone who can
edit a backup can recompute it; semantic validation is the only
defence the README claims.

Fix direction: add linkage checks (invoice/claim/refund/payment
customer+currency vs job/sale), refund-route caps, invoiced-total
≤ job/sale total, claim approved ≤ claimed, gift status/balance
consistency, 0/1 and bps ranges, currency format, required-date
and date-order checks, and uniqueness for settings/counters/
retired identifiers.

### M10. Payroll commission double-counts account and gift money; refunds don't claw back
`src/watchdesk/services.py:3195` (`payroll`)

Reproduction: staff at 3% commission; 10000 charged on account
with `staff_id`, then settled 10000 cash with same `staff_id` →
commission **600** (both the charge and the settlement count).
Gift-card sale 10000 + redemption 10000 by same staff →
commission 600, and a subsequent 10000 gift refund recorded
without `staff_id` claws back nothing. Commission should attach
to cash actually collected, once.

Fix direction: exclude `account`-method charges and gift-card
redemptions (or gift sales) from commission; attribute refunds
to the original payment's staff for clawback.

### M11. CLI money parsing ignores zero-decimal currencies (JPY ×100)
`src/watchdesk/cli.py:25` (`_money`)

Reproduction: fresh DB, `settings-set currency=JPY`, then
`customer-add --credit-limit 1200` stores
`credit_limit_cents=120000`. `_money` calls
`parse_money(value)` without a currency, so every CLI money
argument is treated as hundredths even in a JPY shop, despite
domain support for whole-unit JPY.

Fix direction: parse CLI money in the shop currency (load
settings before parsing, or parse after service creation).

### M12. Foreign SQLite database with a `settings` table is adopted and mutated
`src/watchdesk/store.py:314`, `:326`, `:333`

Reproduction: create a SQLite file containing only
`settings(key,value)` with a foreign row; opening it as a
WatchDesk DB succeeds, creates all WatchDesk tables in it, and
inserts `_app=watchdesk-pro` — because the `_app` check runs
after `INSERT OR IGNORE` of `_app` itself. README promises a
non-WatchDesk file "is refused with a clear error instead of
being silently replaced".

Fix direction: check for the `_app` marker (and schema version)
before creating tables or inserting defaults; refuse if tables
exist without a matching marker.

### M13. Idempotency replay does not verify the full request
`src/watchdesk/services.py:2079` (`collect_deposit`),
`:2370` (`issue_gift_card`), `:1955` (`add_payment`)

Reproduction: `collect_deposit(job, 5000, key='K1')` then
`collect_deposit(job, 9999, key='K1')` returns the original 5000
payment with no conflict; `issue_gift_card(5000, customer=A,
key='G1')` then `issue_gift_card(99999, key='G1')` returns the
first card; a gift-card payment replayed with a *different* gift
card code returns the original payment. No double charge occurs,
but the operator is silently told a different amount/card was
processed than requested.

Fix direction: compare amount, customer, method, gift card and
other material fields on replay (as `add_payment` partially
does) and conflict on any difference.

### M14. Gift-card refund can credit a card in another currency
`src/watchdesk/services.py:2212` (`add_refund`),
`:2446` (`_credit_gift_card`)

Reproduction: job paid 5000 by USD gift card; refund by
`gift_card` with an explicit EUR card code → EUR card balance
increases by 5000. `_redeem_gift_card` checks currency;
`_credit_gift_card` does not. Same path exists in retail returns.

Fix direction: require the credited card's currency to match the
job/sale currency.

## Minor

- **Bare QC→bench advance** (`services.py:1178`): explicit
  `advance_job(job, 'in_progress')` from `quality_check` succeeds
  with no QC record and no rework-counter increment, contradicting
  the domain rule that the backward edge is taken only through
  `record_qc(fail)`.
- **Serial uniqueness is case-sensitive** (`services.py:566`,
  `domain.py:303`): `ABC-1` and `abc-1` register as two watches;
  history lookup by serial is likewise exact-case.
- **CSV import** (`io_csv.py:112`, `cli.py:144`): a UTF-8 BOM
  (standard Excel export) makes the first header unknown and the
  import fails outright; exported `active=0` customers/services/
  staff/inventory re-import as active, and watch `status` is
  dropped, so round-trips are not faithful; rows with extra fields
  are imported with the extras silently discarded.
- **Formula escaping** (`io_csv.py:67`): cells starting with a
  space before `=` (`" =2+2"`, `" \t=2+2"`) or with `|` are not
  escaped; some spreadsheets trim leading whitespace before
  evaluating.
- **CLI job-create --deposit is not atomic** (`cli.py:62`): with
  `deposit_percent=0`, `job-create --deposit` creates the job,
  then fails collecting the deposit, leaving an orphan ticket
  (T-000005 in probe) while reporting an error; a retry duplicates
  the job or clashes on serial.
- **Assignment minutes override** (`services.py:1701`):
  `finish_assignment(minutes=10080)` immediately after start is
  accepted when no `at` timestamp is given (the elapsed check
  only runs when `at` is supplied), falsifying bench minutes/
  workload.
- **Inventory sign/inactive guards** (`services.py:1874`,
  `:1894`): `adjust_stock(+5, reason='damage')` increases stock;
  materials can be consumed from a deactivated item.
- **Customer deactivation after disposal** (`services.py:231`):
  a disposed job's unpaid balance blocks deactivation forever,
  with no write-off path (payment on a disposed job is refused).
- **Gift refund onto expired card** (`services.py:2212`): refund
  credits the original card even after expiry; balance is trapped
  for redemption (cancel-with-payout is the only exit).
- **Overflow/crash hygiene**: ten lines of
  quantity 1,000,000 × unit 10¹² raise raw `OverflowError` from
  SQLite (rolled back, but uncaught by the CLI); restoring a
  backup with duplicate counters raises `IntegrityError`, and a
  tag like `WD-99999999999999999999` raises `OverflowError` in
  counter raising (`io_csv.py:682`) instead of a clean validation
  error.
- **Empty database file** (`store.py:286`): a zero-byte file is
  silently initialised, contradicting the README's "empty …
  file is refused".
- **Currency codes unrestricted** (`domain.py:275`): any
  three-letter code (`XXX`) is accepted as shop/job currency
  despite the `CURRENCIES` list; harmless until reports/JPY
  handling assume known codes.
- **Zero-total account retail sale** (`services.py:2699`):
  100%-discount account sale inserts a 0-amount payment row,
  which backup validation then rejects ("payment amount must be
  positive") — another unrestorable-own-backup case, narrower
  than C3.
- **Dashboard strictness** (`web.py:139`, `:147`): `TRACE`
  returns 501 instead of 405; Host `[::1]evil` is accepted by the
  parser (not a Host a browser would send, but the guard should
  match exactly).

## Bottom line

The guard rails that exist are genuinely strong — pipeline,
estimate gate, caps, ledgers, disposal policy, concurrency, and
the totals side of backup validation all survived direct attack,
and 366 tests / 131 CLI commands check out exactly. The failures
concentrate where two subsystems meet: refunds × account
settlement, returns × duplicate specs, invoices × backup
validation, warranty × pickup stamping, gift cards × reports.
Fix C1–C4 first (each is a small, local change with an obvious
regression test), then M1–M4; re-run the probe scenarios above as
tests before shipping.
