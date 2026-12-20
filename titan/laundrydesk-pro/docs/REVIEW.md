# LaundryDesk Pro — Independent Adversarial Review

Reviewer: independent (did not write the product). Scope: README, docs,
`src/laundrydesk/*.py`, tests; adversarial probes against the
service/store/CLI/web layers with throwaway scripts in `/tmp`
(`ldprobe1.py`–`ldprobe4.py`). No product files were edited.

## Overall score: 7/10

A broad, well-tested local-first product whose core money and pipeline
guards mostly hold under attack. It is not publish-ready at a ≥9 bar:
two critical money/identity defects (refund of an on-account payment;
invoice/tag/ticket reuse after a counter-reset restore), plus several
headline-rule bypasses (delicate acknowledgment, QC subset pass,
unpaid partial pickup, load completion resurrecting picked-up
garments, delivery fees never charged) need fixing first.

## Test suite result

`PYTHONPATH=src python3 -m unittest discover -s tests` →
**311 tests, OK** (7.9 s), matching README/REPORT claims. 91 CLI
commands verified by counting parser subcommands, matching README.

Conventions below: default probe shop = customer with 50000¢ credit
limit, dry-clean shirt 650¢, default order 2 shirts = 1300¢.
Only reproduced defects are listed as findings.

## Critical

### C1. Refunding an on-account payment pays out cash and double-charges the account
- Repro: ready order 1300¢ → `add_payment(1300, order_id, method="account")`
  (account balance 1300, due 0) → `add_refund(order_id, 1300, method="cash")`
  succeeds → `pickup_order(allow_balance=True)`.
- Expected: refund of money never collected in cash is refused, or the
  account balance is reduced instead; customer ends owing ≤1300 total.
- Actual: customer receives 1300¢ cash, garments are picked up, and the
  account balance ends at **2600¢** (original charge never reversed,
  reopened due charged again). `add_refund` caps only at
  `order_paid_cents`, which counts `method="account"` payments as paid,
  and never adjusts `account_balance_cents`.
  `services.py:1697` (`add_refund`), `services.py:527`
  (`order_paid_cents`). Related: full refund after pickup reopens
  `balance_due_cents=1300` on a terminal `picked-up` order and the 13
  loyalty points earned are kept.

### C2. Restore with reset counters reuses invoice numbers, tags and tickets
- Repro: create order + invoice (`INV-0001`, ticket `T-000001`, tag
  `LD-000001`), take `io_csv.backup()`, set `payload["counters"] = {}`,
  `io_csv.restore()` into a fresh shop (accepted), create a new order
  and invoice.
- Expected: README safety rules 2 and 9 — tags unique forever, invoice
  numbers sequential and never reused; validator rejects or repairs
  counters that lag existing records.
- Actual: second order gets ticket `T-000001` and tag `LD-000001`
  (duplicates in the same database) and its invoice is again
  `INV-0001`. `validate_backup_payload` never cross-checks counters
  against existing ticket/tag/invoice maxima, and auto-tag generation
  in `create_order` does not check the generated tag against existing
  tags (only explicit tags are checked). `io_csv.py:519`,
  `store.py:236` (`next_counter` — contrast `next_id`, which does
  guard against stale counters), `services.py:432` (`create_order`).

## Major

### M1. Backup semantic validation has wide holes (README: "validates the whole payload semantically")
Each mutation below was applied alone to a valid backup and **restored
successfully** (`io_csv.py:519` `validate_backup_payload`,
`io_csv.py:440` `_validate_value`):
- refund of 99999¢ with only 1300¢ paid; payment of 13000¢ on a 1300¢ order;
- order `package_applied_cents=99999` → restored `balance_due_cents = -99999`
  (violates "balances never go negative");
- garment `quantity=-5, weight_grams=-1`, line total inconsistent with
  order subtotal; inventory `quantity=-100`; machine
  `capacity_grams=-1, cycles=-9`; staff `commission_bps=999999`;
- claim `approved_cents=13000` with `claimed_cents=100` (only cap checked);
- dangling references inside list fields: load `garment_ids=[999]`,
  route `delivery_ids=[999]` (list contents are never reference-checked;
  floats inside invoice `lines` dicts also pass);
- duplicate active-customer email/phone, duplicate package-ledger
  idempotency keys, two live (open+paid) invoices for one order;
- delicate silk garment with `delicate_ack=False`; shift ending before
  it starts with `minutes=-60, pay_cents=99999`.
Expected: rejection before replace, per README import/export section.
Actual: all restored; several leave the shop in states the service
layer itself can never produce.

### M2. Delicate-item acknowledgment can be bypassed two ways
- Repro A: `create_order` with
  `{"fabric":"silk","delicate":False,"unit_price_cents":500}` (no ack)
  succeeds; same for `service_type="leather-special"` with
  `delicate=False`. The explicit flag overrides the fabric/service
  derivation. `services.py:359`.
- Repro B: CSV order import hard-codes
  `"delicate": False, "delicate_ack": True`, so importing a silk line
  records an acknowledgment that never happened and stores
  `delicate=False`. `io_csv.py:240`.
- Expected (README/meeting): silk/cashmere/leather/suede/leather-special
  cannot be taken in without recorded acknowledgment.

### M3. QC pass on a subset readies the whole order
- Repro: 2-line order in `quality-check` →
  `record_qc(id, "pass", garment_ids=[first_id])`.
- Expected: unchecked garments are not ready (or subset pass is rejected).
- Actual: order → `ready`, **both** garments `ready`; the unchecked
  garment can be picked up. `services.py:697` (`record_qc` pass path
  calls `_mark_ready` for all garments). (Fail-subset behaves better:
  only checked garments get rewash counters.)

### M4. Unpaid partial pickup lets most of the value leave
- Repro: ready 2-line order, balance 1300¢ unpaid →
  `pickup_order(id, garment_ids=[one_id])` succeeds; balance gate only
  fires when the last ready garment leaves (`services.py:837-840`).
- Expected (README safety rule 3): "unpaid balances block handover
  unless put on account within credit limit."
- Actual: with unequal lines (e.g. 1200¢ coat + 100¢ tie) the customer
  can take the coat unpaid and abandon the tie; the shop's leverage is
  the cheapest line. If the code comment's "gate at last garment" is
  intended, README must say so.

### M5. Lost/damaged garments strand or silently complete orders
- Repro A: partial-pickup one line, `mark_garment_lost` on the other →
  order stuck in `ready`; `pickup_order` raises "no ready garments";
  only `deliver_order(allow_balance=True)` terminates it, as
  `delivered` with garments `['picked-up','lost']`.
- Repro B: mark one ready garment damaged, pay, `pickup_order` → order
  `picked-up` while the damaged garment remains in the shop with status
  `damaged` forever; nothing flags it outstanding.
  `services.py:761` (`_finish_order_if_all_out` treats
  lost/damaged/disposed/returned as "out"), `services.py:903/916`.
- Related: partial pickup then `deliver_order` labels the order
  `delivered` with mixed `picked-up`/`delivered` garments.

### M6. Loads are not revalidated at start/complete — picked-up garment resurrected
- Repro: create planned load in `sorting`; advance order to ready, pay,
  pick up; then `start_load` + `complete_load` both succeed and the
  garment returns to `in-process` while the order stays `picked-up`.
  Also: shrink machine capacity below the load weight after creation →
  `start_load` still succeeds.
- Expected: start re-checks garment/order state and capacity (as
  creation does); completing never moves a picked-up garment backwards.
- Actual: `start_load` checks only machine block/running/empty;
  `complete_load` unconditionally sets garment `in-process`.
  `services.py:1278`, `services.py:1300`.

### M7. Cancelling an order strands package credit and loyalty points
- Repro: order 1300¢; apply 500¢ package credit, redeem 100 loyalty
  points, deposit 300¢ → `cancel_order` (intake) succeeds.
- Expected: package credit and points returned (or cancellation blocked
  until settled); deposit refundable (it is, manually).
- Actual: package balance stays debited (9500 of 10000), loyalty stays
  spent, no ledger reversal. `services.py:670` (`_cancel_order`).

### M8. Scheduled-delivery fee is recorded but never charged
- Repro: ready order paid in full; `schedule_delivery(kind="delivery")`
  sets `fee_cents=700`, order due stays 0; `set_delivery_status(id,
  "completed")` succeeds with the fee never added to the balance or
  collected. Same for pickup-stop fees.
- Expected (README): "scheduled stops with … fee (free over the
  threshold; never double-charged…)".
- Actual: fee exists only on the delivery row; completing delivery
  checks only the order balance. `services.py:2140`, `services.py:2237`.

### M9. Claim liability cap is per-claim, so splitting defeats it
- Repro: one 1300¢ order (cap 13000¢); open three `loss` claims of
  13000¢ each, approve and pay all → **39000¢ paid** on a 1300¢ ticket.
  Claims are also accepted on cancelled orders.
- Expected: aggregate compensation per order/garment capped at the
  liability cap (README safety rule 7 reads that way).
- Actual: no aggregate check, no duplicate-claim guard, no order-status
  check in `add_claim`. `services.py:2040`, `services.py:2067`.

### M10. Cash-out events are not recorded, so end-of-day cash is wrong
- Repro A: `cancel_package(refund_unused=True)` returns
  `refund_cents=8550` but writes no payment/refund record (counts
  unchanged). `services.py:1844`.
- Repro B: pay a 500¢ claim in cash after collecting 1300¢ cash →
  `end_of_day` still reports `cash_expected_cents=1300`.
  `services.py:2106`, `reports.py:240`.
- Expected (meeting doc): "every payment, refund, account charge and
  settlement is a record; end-of-day shows expected cash."

### M11. Invoice total goes stale when storage fees accrue; paying records more than the invoice
- Repro: invoice created at 1300¢; order readied, 20 days pass,
  `accrue_storage_fees()` → due 2600¢, invoice total still 1300¢;
  `set_invoice_status(id,"paid")` records a 2600¢ payment against a
  1300¢ invoice.
- Expected: invoice reflects amount collected, or storage accrual after
  invoicing is blocked/rebilled.
- Actual: gross is snapshotted at creation; payment is "current due".
  `services.py:1937`, `services.py:2008`.

### M12. Dashboard never reloads; a second writer silently loses the first writer's data
- Repro: serve dashboard from one `LaundryService`; add a customer via
  a second service instance on the same file (the CLI-while-serving
  workflow) → dashboard still does not show the new customer. Then
  mutate through the first (stale) instance → the second instance's
  customer disappears from the file entirely.
- Expected: dashboard reflects CLI changes; concurrent writers do not
  lose updates (file lock / reload-on-read).
- Actual: whole DB is cached in memory at open; every save rewrites
  the full document from that snapshot; the lock is in-process only.
  `store.py:192`, `store.py:138`. (The dashboard itself is read-only,
  so the lost-update needs a second writer; staleness alone is
  guaranteed in normal serve+CLI use.)

### M13. `serve --host 0.0.0.0` defeats the localhost-only dashboard
- Repro: parser accepts `--host 0.0.0.0` (`cli.py:167`, undocumented);
  bound that way, a request with a spoofed `Host: localhost` header
  returns 200 with customer PII. The Host check is not an
  authentication boundary once the socket is LAN-reachable.
- Expected (README): "starts a read-only dashboard on 127.0.0.1:8769;
  non-local Host headers are rejected" — non-loopback binds refused or
  loudly warned.
- Actual: any host accepted silently. `web.py:248`, `web.py:183`.

## Minor

- **m1. Idempotency-key replay with a different amount silently returns
  the original entry** (apply 500¢ with key K, replay 800¢ with K →
  `already_applied=True`, delta −500, no error). Exactly-once held (no
  double debit), but a client bug is masked. `services.py:1774`.
- **m2. Storage policy soft spots:** `accrue_storage_fees(as_of=+365d)`
  charges 35800¢ of future fees that never decrease (API-only; CLI
  exposes no date), and unclaimed warnings can be recorded on day 0,
  pre-satisfying the disposal warning count. `services.py:959/979`.
- **m3. `load-plan` suggests an illegal batch:** two `mixed` garments
  are planned as one batch that `create_load` then rejects with
  SEPARATION — plan is not "separation-safe" for mixed bags.
  `services.py:1214`.
- **m4. Payroll leaks:** piece work can be logged at intake (before any
  pressing) and on lost/damaged garments (only cancelled/disposed
  blocked); commission is paid on payments later fully refunded
  (130¢ commission on a refunded 1300¢); a 59-second shift records
  0 minutes / 0 pay. `services.py:1516/1561/1477`.
- **m5. JPY loyalty:** zero-decimal currency still earns
  `total_cents // 100` points (1300¥ order → 13 points, not 1300 per
  "whole currency unit"). `services.py:773`.
- **m6. Totals can exceed the money cap:** unit price 10^12¢ × quantity
  1000 → order total 10^15¢, far above `MAX_MONEY_CENTS`; inputs are
  capped, products are not. `services.py:331/432`.
- **m7. CSV quirks:** headers with spaces (`name, phone, …`) pass the
  header check then fail every row with a misleading "needs phone or
  email" error; quantity `1_0` imports as 10 (Python `int()`); a name
  literally starting `'=literal` loses its apostrophe on
  export→import round-trip. `io_csv.py:53/28/35`. Formula injection
  itself held (see below).
- **m8. CLI tracebacks instead of clean errors (exit 1 with stack):**
  `machine-add X washer nan` and `inf` (float capacity, `cli.py:309/703`),
  `restore <directory>` / `import-customers <directory>`
  (`IsADirectoryError` uncaught, `cli.py:941` catches only
  `LaundryError`/`FileNotFoundError`), and a structurally-valid but
  semantically-empty DB file (`customers:[{"id":1}]`) loads, lists the
  row, then tracebacks in `report summary` (`store.py:47` checks shape
  only at load).
- **m9. `export-*`/`backup --out` will overwrite the live DB file**
  with no guard: `export-customers --out shop.json` destroys the shop
  (subsequent commands report corrupt JSON). Operator error, but a
  one-line guard fits the product's safety posture. `cli.py:536`.
- **m10. Phone uniqueness is format-sensitive:** `555-0100` and
  `5550100` coexist as different customers (email case is handled).
  `services.py:148`.
- **m11. Docs/example inaccuracies:** README example session fails as
  written — after `demo`, `customer-add "Nina Alvarez" --phone 555-0202`
  is a DUPLICATE (she is a demo customer); discounts are described as
  "capped at the order amount" but an over-large discount is rejected,
  not capped; `run.bat` falls back to bare `python` (possible Microsoft
  Store stub) when no venv exists, unlike `install.bat`'s careful
  check. Bats otherwise sane: offline install, PyInstaller pinned
  (6.11.1), demo data bundled via `--add-data`, exit codes propagated.
- **m12. `invoice-pay` with a bogus method succeeds when nothing is
  due** (method validated only inside `add_payment`, which is skipped
  at due=0). `services.py:2008`.

## What was probed and held up

- Money: overpayment, refund > net cash-paid (single method), package
  double-spend across keys/exhaustion/other-customer, loyalty
  over-redeem and double-redeem, on-account credit-limit bypass via
  payment and via pickup `allow_balance`, account settlement > owed
  and settlement-on-account, discount > amount and 100%-bps+1¢,
  express rounding (1¢ subtotal → 1¢ surcharge, half-up), per-kg
  ceiling (10001 g @350¢/kg → 3501¢) and minimum charge, storage
  accrual idempotency at a fixed date, single-claim cap, invoice
  void→paid / paid→void / second live invoice / number increment after
  void, negative/zero/float/bool/string amounts all rejected,
  `parse_money` rejects `12,34`, `1.234`, `1e3`.
- State machine: stage skipping/reversing, pickup before ready, QC
  bypass via bare advance (both directions), cancel after cleaning,
  deliver after pickup, rewash loop (counters up, price unchanged),
  duplicate partial-pickup garment ids.
- Tags/garments: explicit tag reuse after cancel and case-variant reuse
  rejected; tag lookup works.
- Machines/loads: capacity overflow, maintenance-overdue block at
  create, dry-clean-in-washer and bench-work exclusion (via test suite
  + probes), garment in two live loads, completing a planned load,
  separation whites/darks and mixed-bag at create.
- Staff: shift overlap and >24 h rejected, piece-work double-log same
  kind rejected, payroll hourly+piece arithmetic.
- Store/backup/CSV: corrupt and empty DB files refused with clear
  errors; empty-backup-over-live-data requires confirm (test suite);
  CSV formula injection escaped on export (`=2+5+cmd…` → `'=…`) and
  restored on import; duplicate headers/extra values/BOM (test suite).
- CLI/web: bad money and unknown command exit codes (1 / 2), missing
  restore file clean error, demo seed idempotent and refuses to merge
  into a non-empty DB without `--force`, dashboard HTML-escapes
  `<script>` customer names, non-local Host → 403, POST → 405, path
  traversal → 404, Host variants (`localhost.evil.com`,
  `127.0.0.1.evil.com`, `localhost@evil.com`) all rejected.
- Docs: 91 commands and 311 tests as claimed; demo counts as claimed.

## Unverified / not reproduced

- Windows `.bat` files and the PyInstaller EXE build were read but not
  executed (Linux review environment).
- LAN reachability of M13 was demonstrated by binding `0.0.0.0` and
  fetching with a spoofed Host from loopback; not tested from a second
  physical host.
- Simultaneous CLI-process write race (M12) was demonstrated with two
  service instances on one file; timing with real parallel CLI
  processes was not measured.
- Maintenance due *today* is allowed to run (blocked only when
  overdue); treated as intended semantics, not a defect.
