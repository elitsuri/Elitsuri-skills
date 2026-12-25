# SkiDesk Pro — Independent Adversarial Review

Reviewer role: independent reviewer (not the builder). No product code was
fixed or changed; this file is the only product-tree write. Probes were
written and run from `/tmp/skireview/probes.py` (outside the product).

## Score: 6/10 — not publish-ready until Critical/Major items are fixed

The single-threaded core is genuinely strong: integer-cents validation,
overlap logic, waiver/deposit gates, job transition table, discount caps,
tax snapshots, CSV atomicity and invoice-number monotonicity all held up.
But there are reproducible money-creation / money-loss paths (concurrency
races, duplicate sale-return entries, gift-card double refunds, unpaid
sale returns leaving phantom balances), a backup validator that accepts
data which bricks or corrupts the shop, and web CSRF/XSS holes. Those
contradict several README claims (see "False claims" below).

## Verification performed

- Builder test suite run independently:
  `python3 -m unittest discover -s tests` → **307 tests, OK** (1.2s).
  The "307 tests passing" claim is true.
- Independent probes: **240 probes, 186 passed, 54 failed**
  (`/tmp/skireview/probes.py`). Failures are grouped into the findings
  below; several findings account for multiple failed probes.
- Zip: `skidesk-pro.zip` (28 files, 71K) extracted to a clean directory
  and `diff -r` against the product dir: **identical**. No `__pycache__`,
  no `.pyc`, no `.db` files. Contains `install.bat`, `run.bat`,
  `build-exe.bat`, `README.md`, `LICENSE`. Packaging claim is true.
- CLI command count verified: **58 subcommands** ("50+" claim is true).

Areas that passed probing (sample): rate-plan unit boundaries for all
four plans (unit−1s / unit / unit+1s), percent rounding half-up incl.
negatives, late-fee ceil + cap + uncapped, half-open overlap truth
table, back-to-back rentals, cancel freeing an asset, partial return
freeing an asset, extension into another booking rejected, waiver gate,
deposit gate, discount cap + mandatory reason, tax snapshot surviving a
rate change, damage-after-full-payment balance, deposit release
deducting balance (single-threaded), lost-item charge, all 36 job
status-transition pairs, job parts oversell incl. duplicate-line
aggregation, cancel restocking exactly once (single-threaded), rush-fee
math, payroll math, sale oversell incl. duplicates, return-more-than-sold
(single entry), gift redeem > balance / > sale balance / expired /
voided, invoice void number not reused, invoice number not reused after
restoring an older backup, CSV duplicate-in-file and bad-row atomicity
(0 rows left), CSV unicode round-trip, backup checksum tamper without
re-hash rejected, web customer-name XSS escaped, foreign Host header
403, non-localhost bind refused, path traversal 404, concurrent
`record_payment` never over-collects.

---

## Critical

### C1. Concurrency: check-then-act outside the transaction creates/loses money
- Where: `services.py` — `release_deposit` (~970), `refund_payment`
  (~1555), `void_gift_card` (~1647), `cancel_job` (~1245),
  `adjust_stock` (~484), `redeem_gift_card` (~1663, writes a stale
  precomputed `new_balance`).
- Reproduction (each with two threads released on a barrier, shared
  service; all reproduced on the first trial):
  - Two concurrent `release_deposit` on a returned, fully paid rental:
    **both succeed**, each releasing 20000; `deposit_collected_cents`
    ends at **−20000**. The shop pays the deposit twice.
  - Two concurrent `refund_payment("sale", id, 5000)` on a 5000 sale:
    both succeed; net paid = **−5000**.
  - Two concurrent `void_gift_card`: both succeed; ledger gets two
    −10000 void entries for one card.
  - Two concurrent `cancel_job` with 3 parts consumed: both succeed;
    stock goes 10 → **13** (parts restocked twice).
  - Two concurrent `adjust_stock(-60)` on stock 100: both succeed,
    final stock 40 (one adjustment silently lost; neither rejected).
  - Concurrent `redeem_gift_card` 4000 + 6000 against two sales on a
    10000 card: both payments recorded, final card balance **6000**
    instead of 0 (stale `new_balance` write resurrects 6000).
- Expected: exactly one winner / exact final balances, as already
  achieved by `record_payment` (which re-checks inside the write
  transaction).
- Actual: state is read and validated **before** `store.transaction()`;
  the transaction only serializes the writes, so both racers pass the
  check. This also applies across processes sharing the DB file, and to
  the threaded web server.
- Suggested fix: re-read and re-validate inside the transaction (the
  `record_payment` pattern), or use conditional UPDATEs
  (`... WHERE status=...` / `balance_cents>=?`) and check rowcount.
  For redeem, compute the new balance from the in-transaction row.

### C2. Duplicate entries in one sale return over-restock and corrupt the sale
- Where: `services.py:1398` `return_sale_items` — availability is
  checked per entry against the original line, and allocations are
  computed from the same stale line, so duplicates double-count.
- Reproduction: product stock 10, sell 2 (stock 8), pay 200, then
  `return_sale_items(sale, [{"sku":"P-1","quantity":2},
  {"sku":"P-1","quantity":2}])`.
- Expected: reject (4 > 2 returnable) or return 2, stock back to 10,
  status `returned`.
- Actual: refund 200, **stock 12** (4 units restocked), 
  `returned_quantity` = 4 > quantity 2, status stuck at
  `partially_returned` forever. Inventory is created from nothing.
- Suggested fix: aggregate duplicate product entries before the
  availability check (as `create_sale`/`create_job` already do), and
  allocate against a running remaining count.

### C3. Unpaid / partially-paid sale returns leave a phantom balance (and invoice)
- Where: `services.py:1398` `return_sale_items`, `_sale_view` (~1375),
  `_ref_totals` (~1495), `create_invoice` sale branch (~1746).
  `refunded_cents` records only cash actually refunded, but balance and
  invoice total are computed as `total − refunded − paid`, so returned
  goods that were never paid for never reduce what is owed.
- Reproduction: sell 2 × 5000 (total 10000), pay nothing, return 1.
  Balance stays **10000** (expected 5000); return the second: status
  `returned`, balance still **10000**, and `record_payment` then happily
  collects 10000 for goods the shop has back. An invoice issued after
  the partial return also totals **10000** with subtotal 10000.
  `outstanding_balances` reports the phantom 10000.
- Related rounding leak: 3 × 333 with a 500 discount (total 499), paid
  in full, returned one-by-one: refunds 166+166+166 = 498; the shop
  keeps **1 cent** on a fully returned sale (net paid 1, balance 0, so
  nothing flags it).
- Expected: returned value reduces the amount owed regardless of how
  much cash was collected; final return settles rounding so a fully
  returned sale nets to exactly 0.
- Suggested fix: track returned *value* separately from cash refunded
  (balance = total − returned_value − net_paid, where returned_value is
  the proportional share), and make the last return absorb rounding.

### C4. Gift-card money can be refunded twice (cash + back to card)
- Where: `services.py:1398` (sale return always refunds as `cash`),
  `refund_payment` (~1555, no check that held money came from a gift
  card), `refund_to_gift_card` (~1705, checks only gift-card payments,
  which the cash sale-return refund does not reduce).
- Reproduction: sell 5000, pay entirely by gift card, return the item →
  5000 cash refund recorded, card balance stays 0. Then
  `refund_to_gift_card(code, "sale", id, 5000)` **also succeeds**:
  card balance back to 5000, sale net paid = **−5000**. The customer
  has both the cash and the card value. Separately,
  `refund_payment(..., method="cash")` directly cashes out gift-paid
  money.
- Expected: a return of gift-paid goods refunds to the card (or at
  minimum blocks the second refund); generic cash refunds cannot exceed
  cash/card/bank money actually held.
- Suggested fix: allocate refunds by original payment method; make
  `refund_to_gift_card` account for all refunds already issued against
  the record, and cap `refund_payment` at non-gift held amounts.

### C5. Backup restore validation is far weaker than claimed; a re-hashed backup can brick/corrupt the shop
- Where: `io_csv.py:242` `_validate_backup`, `restore_backup` (~301).
  The SHA-256 checksum is not a MAC — anyone editing the JSON can
  recompute it — so validation is the only line of defence, and it only
  checks table/column shape, duplicate ids, and 10 of the cross-table
  references.
- Reproductions (each: mutate exported backup, recompute checksum,
  restore → **accepted**):
  - Remove `app_marker` from settings → restore succeeds; the database
    is then refused on next open ("not a SkiDesk Pro database file") —
    the shop's data is bricked by its own restore.
  - `tax_bps = "not-a-number"` → restore succeeds; next rental creation
    crashes with a raw `ValueError`. `tax_bps = "999999"` also accepted.
  - Payment referencing sale 999, invoice referencing sale/customer 999,
    sale referencing customer 999 → accepted (these references are not
    in the checked list; nor are `stock_moves.product_id`,
    `service_jobs.technician_id`, `job_services.service_id`).
  - Gift card `balance_cents = 999999` on a 1000 card → accepted
    (spendable invented money). Product `stock = -50` → accepted.
    Invoice counter set to −5 → accepted (next invoice number regresses
    / collides later).
  - Duplicate `asset_code` → restore dies mid-transaction with a raw
    `sqlite3.IntegrityError` (data rolls back, but the error is
    unhandled and unhelpful; same class of crash as C/M7).
- Expected: restore rejects anything the live service could never have
  produced, with a `ValidationError`, before touching data.
- Suggested fix: validate settings against `INT_SETTINGS`/known keys
  and require `app_marker`/`schema_version`; validate all references
  (incl. payments/invoices polymorphic refs); range/type-check money,
  stock, balances (0 ≤ balance ≤ initial), counters (≥ 0 and ≥ max
  issued number), enum fields; convert integrity errors to
  `ValidationError`.

### C6. Extending a rental re-prices items already returned
- Where: `services.py:769` `extend_rental` — the conflict check skips
  returned items, but the re-pricing loop updates **all** items.
- Reproduction: 2 items × 4000/day, 1 day; check out; return item 1;
  extend to 3 days. Subtotal becomes **24000** (both items × 3 days)
  instead of 16000 (returned item 4000 + kept item 12000). The customer
  is charged 8000 for equipment already back on the shelf.
- Suggested fix: only re-price unreturned items; keep returned lines
  frozen.

---

## Major

### M1. Invoice text mixes current lines with stale totals; invoices for cancelled records
- Where: `services.py:1746` `create_invoice`, `1824` `invoice_text`.
- Reproduction: invoice a rental (total 4000), then return it 2 days
  late with 1000 damage. `invoice_text` now prints the rental line
  4000 **plus** "Late fee: $120.00" and "Damage: $10.00" above
  "Subtotal: $40.00 / TOTAL: $40.00" — lines sum to 17000, total says
  4000. Same class: invoice before adding a job part, or before a sale
  return (see C3). Also `create_invoice` happily invoices a
  **cancelled** rental for its full total.
- Expected: an issued invoice is a frozen snapshot (lines included), or
  creation is blocked for cancelled/void records and the text renders
  only snapshot data.
- Suggested fix: snapshot line items into the invoice (or render text
  from stored totals only); reject cancelled rentals/jobs.

### M2. Deposit lifecycle holes
- Where: `services.py:1555` `refund_payment`, `1509` `record_payment`,
  `970` `release_deposit`.
- Reproductions:
  - `refund_payment(kind="deposit")` while the rental is **checked
    out** succeeds — the deposit security evaporates mid-rental.
  - After return + deposit release, `record_payment(kind="deposit")`
    on the returned rental succeeds and `release_deposit` pays it out
    again (a repeatable deposit in/out loop on a closed contract).
  - `release_deposit(method="bogus-method")` is accepted and written
    into payment rows (method never validated).
- Suggested fix: deposit refunds only via `release_deposit` after
  return (or before checkout); deposit payments only on
  reserved/checked-out rentals; validate `method` against
  `PAYMENT_METHODS` (and forbid `gift_card` there).

### M3. Gift card redeemable against a cancelled rental
- Where: `services.py:1663` `redeem_gift_card` (no record-status check,
  unlike `record_payment`).
- Reproduction: create rental, cancel it, `redeem_gift_card` 4000
  against it → succeeds; card balance drained into a dead contract.
- Suggested fix: same status guards as `record_payment` (cancelled
  rental/job, fully returned sale).

### M4. Fleet equipment / workshop state conflicts
- Where: `services.py:1009` `create_job` (only `rented` blocked),
  `1204` `advance_job` pickup, `1245` `cancel_job`.
- Reproductions:
  - Two open jobs on the same fleet item are allowed; picking up the
    first sets the equipment `available` while the second job is still
    open — it can then be rented out from under the workshop.
  - A job can be created for **lost** (also retired/maintenance)
    equipment.
  - Manual `set_equipment_status(..., "available")` on equipment in an
    open job, then renting it out, is allowed (observed in exploration;
    arguably an admin override, but nothing warns).
- Suggested fix: one open fleet job per equipment (or reference-count
  maintenance), reject lost/retired, and only free equipment when no
  other open job references it.

### M5. `top_customers` report multiplies spend by rental count
- Where: `reports.py:235` — `LEFT JOIN rentals` fans out payment rows.
- Reproduction: customer with 2 rentals, paid 4000 + 4000 → report
  says `spent = 16000`. Every additional rental multiplies the total
  again.
- Suggested fix: aggregate payments in a subquery per customer, or drop
  the rentals join and count rentals separately.

### M6. Web UI: CSRF on POST forms; currency-symbol XSS on dashboard
- Where: `web.py:248` `do_POST` (Host check only, no Origin/Referer or
  token), `web.py:60/74` dashboard cards (values interpolated
  unescaped), `services.py:65` `set_setting` (currency symbol up to 80
  chars, any content incl. newlines/markup).
- Reproductions:
  - Cross-site form POST to `http://127.0.0.1:8766/customers` with
    `Origin: https://evil.example` → **200, customer created** (with
    waiver flag settable). Any website the shop owner visits can add
    customers/equipment to the local shop.
  - `set_setting("currency_symbol", "<script>alert(1)</script>")` →
    raw script rendered on the dashboard (money values in cards are not
    escaped, unlike table cells). The same symbol with newlines forges
    extra "TOTAL: $0.00" lines in plain-text invoices.
- Suggested fix: reject POSTs whose Origin/Referer is not localhost
  (or add a CSRF token); escape card values; constrain
  `currency_symbol` to a short printable non-markup string.

### M7. Auto gift-card code collides with a custom code → raw IntegrityError
- Where: `services.py:1595` `issue_gift_card`.
- Reproduction: `issue_gift_card(100, code="GIFT-000001")`, then
  `issue_gift_card(100)` (auto) → unhandled
  `sqlite3.IntegrityError: UNIQUE constraint failed: gift_cards.code`
  (CLI: traceback). Same pattern exists for duplicate checks done
  outside the transaction in `add_equipment`/`add_product`/
  `add_service` under concurrency.
- Suggested fix: skip counter values whose code already exists; map
  integrity errors to `ConflictError`.

### M8. CSV export formula injection
- Where: `io_csv.py:40` `_to_csv`.
- Reproduction: customer named `=2+5+cmd|' /C calc'!A0` (or `+SUM(...)`,
  `@evil`) exports verbatim as a leading-`=`/`+`/`@` cell — spreadsheet
  formula injection when the shop opens the export in Excel/Sheets.
- Suggested fix: prefix cells starting with `= + - @ \t \r` with `'`
  (and strip it back on import if round-trip fidelity matters).

### M9. Inactive customers can still check out and buy
- Where: `services.py:706` `checkout_rental`, `1317` `create_sale`
  (rental/job creation do check `active`).
- Reproduction: reserve + collect deposit, deactivate customer, checkout
  succeeds; `create_sale(customer_id=inactive)` succeeds.
- Suggested fix: check `active` in both, consistent with creation.

---

## Minor

- **CSV import ergonomics** (`io_csv.py:51,167`): a UTF-8 BOM header is
  rejected ("missing columns: ['name']" — Excel's default CSV export
  has a BOM); minimal-column files fail because empty
  `ability_level`/`condition`/`status` are not defaulted even though
  only the first two columns are required; equipment `status=rented`
  is silently rewritten to `available` instead of rejected/preserved.
- **Report argument validation** (`reports.py:53,102`):
  `fleet_utilization(days=0)` with a non-empty fleet raises raw
  `ZeroDivisionError` (also via CLI `report utilization --days 0`);
  `daily_revenue(days<=0)` silently returns `[]`.
- **Gift-card liability includes expired cards** (`reports.py:295`):
  an expired 1000 card still counts as outstanding liability/active.
  (Accounting treatment may be deliberate — but then it should be
  labelled; expired value is normally breakage, not liability.)
- **Web malformed requests** (`web.py:248`): non-numeric or negative
  `Content-Length` kills the handler with a traceback and no HTTP
  response; a huge declared length blocks the thread waiting for a body
  that never comes. No body-size cap.
- **CLI rough edges** (`cli.py:489,269`): the service is constructed
  before the `try`, so a foreign/corrupt `--db` file produces a full
  Python traceback instead of `error [VALIDATION]: ...` exit 1;
  `set-setting shop_name 123` fails because numeric-looking values are
  coerced to `int` (a shop literally named "123" cannot be set).
- **`add_job_part` accepts inactive products** (`services.py:1274`),
  unlike `create_job`/`create_sale`.
- **`update_customer` field validation gaps** (exploration, not in probe
  count): `phone`/`boot_size`/`notes` accept ints (stored via SQLite
  type affinity), and `height_cm` allows 400 while `add_customer` caps
  at 300.
- **Rental timing is unconstrained** (design question): checkout 30 days
  before `start_at` or 9 days after `end_at` is allowed and immediately
  marks equipment rented/overdue. Early pickup may be intended, but
  there is no sanity window or warning.

## False / overstated claims in README/REPORT

1. "Every mutation runs in a SQLite transaction, so concurrent payments
   can never over-collect" — true for `record_payment`, false for
   refunds, deposit release, gift redeem/void, job cancel and stock
   adjustment (C1). Checks run outside the transaction.
2. "Restore verifies checksum, shape and **cross-table references**" —
   only 10 references are checked; payments/invoices/sales-customer
   etc. are not, and settings/balances/counters are not validated (C5).
3. "Returns … refund the proportional share … **never more than was
   collected**" — gift-paid returns can be refunded twice, exceeding
   collection (C4); unpaid returns leave phantom balances (C3).
4. Web UI "**HTML-escaped**" — dashboard card values (incl. currency
   symbol) are not escaped (M6).
5. "Invoices … print as plain text ready to email" — printed lines can
   contradict the invoice total after late fees/damage/returns (M1, C3).
6. True claims verified: 307 tests pass; 58 CLI commands ("50+");
   zip matches product dir with launchers/README/LICENSE and no
   pycache/db; invoice/contract numbers never reused incl. after
   restore; CSV imports are all-or-nothing; localhost-only bind and
   foreign-Host rejection work.

## Recommended fix order

1. C1 (move all check-then-act inside transactions), C2, C3, C4, C6 —
   money correctness.
2. C5 backup validation, M6 CSRF/XSS, M8 CSV formula injection —
   data-safety/security claims.
3. M1–M5, M7, M9, then Minor items. Add regression tests for each
   reproduction above (the current 307 tests pass despite all of these,
   which is itself a signal about coverage of concurrency, duplicate
   list entries, unpaid returns, and restore validation).

---

## Re-verification — 2026-12-25 (independent)

Verdict: **FAIL — not publish-ready yet.** The 23 original findings are
fixed in the live service, but backup-restore validation (C5) is still
incomplete in ways that create money and corrupt state, contradicting
the README claim that "a tampered backup that the live service could
never have produced is rejected" and that "every cross-table
reference" is validated.

### Verification performed

- Builder suite run independently: `python3 -m unittest discover -s
  tests` → **358 tests, OK**. The "358 passing" claim is true.
- Original reviewer probes (`/tmp/skireview/probes.py`) were no longer
  present, so the 6 Criticals were re-probed from the reproductions
  above (all fixed) and **207 fresh adversarial probes** were written
  and run: **181 passed, 26 failed** (failures grouped below; several
  are minor). Areas that held: concurrency races on sale/job payment,
  deposit collection, gift-card issue collision (custom vs auto and
  duplicate custom), sale oversell, rental overlap, checkout, sale
  return, refund-to-gift, redeem-vs-void, invoice creation, equipment
  duplicate, cancel-vs-pay, advance-vs-cancel, rental return,
  refund-vs-return (17 scenarios x3 trials, exact final balances);
  sale-return tender allocation (two gift cards + cash, voided/expired
  card share falling through to cash, manual gift/cash refund before
  return, tax+discount partial returns netting to exactly zero);
  deposit lifecycle loops (no mid-rental refund, no re-collect/re-
  release after return, method validation, balance deduction);
  extension + partial return + late-fee combinations; invoice line/
  total snapshot after extend/late/damage/lost/add-part/payment/sale-
  return/tax-change/rate-change; 20 CSRF/Host header variants (all
  correct); `top_customers` with rentals+jobs+sales+refund mixed
  (exact).
- Zip: `skidesk-pro.zip` = 30 files, extracted and `diff -r` against
  the product dir: **identical** (before this section was appended;
  the zip must be rebuilt to include it). No `__pycache__`/`.pyc`/
  `.db`; `install.bat`, `run.bat`, `build-exe.bat`, `README.md`,
  `LICENSE` present. Packaged copy test suite: **358 tests, OK**.

### Residual Major — C5 backup validation still incomplete

Where: `io_csv.py:538` `_validate_backup_consistency`. Each case:
mutate exported backup, recompute SHA-256, restore → **accepted**,
with verified downstream impact:

- **Gift payment not tied to the gift ledger.** Add a 2000
  `method='gift_card'` payment on a job with no ledger delta and no
  balance change → restore accepted; `refund_to_gift_card` then
  credits the card 5000 → 7000. **2000 of spendable money created.**
  Gift payments must reconcile per card against `gift_ledger`
  redeem/refund deltas.
- **Invoice not tied to its record.** `tax_cents=9999,
  total_cents=13999` on a 4000 rental invoice (lines still sum to
  subtotal, arithmetic identity holds) → accepted; `invoice_text`
  prints TOTAL $139.99. Also accepted: invoice `customer_id` pointing
  at a different customer, an invoice for a **cancelled** rental, and
  negative snapshot lines (+10000/-6000 summing to subtotal). Tax
  must match `percent_of(subtotal-discount, tax_bps)` (within the
  sale kept-share rounding), customer must match the record's,
  cancelled records must have no issued invoice, snapshot amounts
  must be >= 0.
- **State consistency not validated.** Equipment `status='available'`
  while its rental is checked out → accepted, and a workshop job can
  then be created on the rented-out item (M4 reopened via restore).
  Rental `status='returned'` with items still out
  (`returned_at` null) → accepted; `release_deposit` pays out the
  full 20000 while the equipment is still out and stuck `rented`.
  Two open jobs on the same equipment → accepted. Overlapping
  rentals for one asset → accepted (second checkout is still blocked
  by the live guard). Validate equipment status vs open
  rentals/jobs, rental status vs item `returned_at`, one open job
  per equipment, and rental overlap.

### Residual Minor

- `refund_to_gift_card` re-credits an **expired** card (balance
  restored but unredeemable, excluded from liability) whereas sale
  returns fall through to cash for expired cards — inconsistent,
  value trapped (`services.py:1979`).
- `refund_payment` does not match tender: a cash payment can be
  refunded recorded as `method='card'` (only gift vs non-gift is
  capped) (`services.py:1791`).
- Invoice header is not snapshotted: shop name, currency symbol and
  customer name render current values on reprint (lines/totals are
  frozen) (`services.py:2183`). A $0 invoice can be issued for a
  fully returned sale (`services.py:2030`).
- CSV: a name starting with U+FEFF then `=` exports unneutralized
  (`io_csv.py:57` strips only spaces); a name literally starting
  `'=cmd` gains an apostrophe on every export/import round trip
  (`io_csv.py:71`).
- Backup minor acceptances (no verified impact): counter set to
  10^15, `sales.refunded_cents` inconsistent with payments, job
  `picked_up` with no `picked_up_at`, orphan `stock_moves.ref_id` /
  `gift_ledger.ref_id` (so "every cross-table reference" is not yet
  true), a negative cash payment netting against gift money,
  invalid customer email, `sale_items.sku` not matching its product,
  newline in an invoice snapshot label (mitigated by `clean()` in
  `invoice_text`).

### Required before publish

Fix the three Major backup-validation groups above with regression
tests (gift payment<->ledger reconciliation, invoice<->record
consistency, equipment/rental/job state consistency), rebuild the
zip (including this section), and re-verify. Minor items may ship or
be fixed at the builder's discretion; if they ship, soften the README
backup claim to match reality.

---

## Final re-verification — 2026-12-25 (independent)

Verdict: **PASS — publish-ready.** All three residual Major groups
from the re-verification above are fixed, with no false rejections
found. (Appending this section makes the current zip stale; the
publisher must rebuild it, as planned.)

### Verification performed

- Builder suite run independently: `python3 -m unittest discover -s
  tests` → **398 tests, OK**. The "398 passing" claim is true.
- **65 fresh independent probes, 65 passed** (written for this
  round, outside the product tree):
  - Residual Majors, each mutated into an exported backup with
    SHA-256 recomputed and required to be rejected (24 probes):
    fake gift payments on job/rental/sale, fake gift refund
    payment, wrong gift code, shrunk ledger redeem, forged ledger
    ref_type, gift payment as deposit kind; forged invoice
    tax/total/discount, wrong/null invoice customer, invoice for a
    cancelled rental, negative snapshot lines, snapshot lines not
    summing to subtotal, forged header customer name; equipment
    available/maintenance/retired while checked out, returned
    rental with items still out, two open jobs on one equipment,
    overlapping rentals (checked-out vs reserved and reserved vs
    reserved), open-job equipment not in maintenance, reserved
    equipment marked rented. **All rejected.**
  - Legitimate edge backups that must restore (30 probes): empty
    shop, free items, 100% discount sale/rental/job (with the
    discount cap raised in settings), voided card, expired card
    with balance, fully redeemed card, partial sale return with
    rounding, deposit applied to balance, rush job, sale invoice
    after partial return under tax, back-to-back rentals, lost
    item, manual maintenance/retired, zero-stock adjustment, 100%
    tax, unicode shop/customer/currency, void-invoice-then-cancel,
    customer-less sale invoice, cancelled job with parts, picked-up
    job, partial rental return, late+damage+deposit, manual refund
    to gift card, mixed-tender full return, far-future reservation,
    job invoiced before a part is added, deposit refund before
    checkout, and a **v1 backup** (schema_version 1, invoices
    without `lines_json`) which restores and prints. **All
    restored** — the stricter validation does not reject anything
    the live service produced in these scenarios, including a rich
    combined state (tax, gift redeem, invoiced checked-out rental,
    reservation, cancelled rental, open fleet job, partial sale
    return).
  - Tender/header live checks (8 probes): card/cash/bank refund
    tender caps exact, gift+cash return allocation summing exactly,
    two-gift-card full return restoring both balances, expired-card
    refund refused to card and falling through to cash exactly
    once, voided-after-redeem return netting to zero, invoice
    header snapshot (shop name, currency, customer name) surviving
    rename and backup restore, invoice total frozen after payment.
    **All passed.**
- Zip: `skidesk-pro.zip` = **121,731 bytes** as claimed; extracted
  to a clean directory and compared with the product dir:
  **identical** (the only differences seen were `__pycache__`
  directories created by running the test suites, present in
  neither the zip nor the product dir afterwards). No
  `__pycache__`/`.pyc`/`.db` in the zip; `install.bat`, `run.bat`,
  `build-exe.bat`, `README.md`, `LICENSE` present. Packaged-copy
  test suite: **398 tests, OK**.

No residuals found in this round. Publish-ready once the zip is
rebuilt to include this section.
