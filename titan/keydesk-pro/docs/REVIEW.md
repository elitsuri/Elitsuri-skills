# KeyDesk Pro — independent adversarial review

Reviewer did not build this product. Product files were not edited;
all probes were throwaway scripts under `/tmp/kdreview/` driving the
public service API (plus one real HTTP server for the dashboard and
real on-disk SQLite files for concurrency). Every finding below was
reproduced; unreproduced suspicions are not listed.

## Score: 5/10 — do not publish yet

The breadth is real and the happy paths are well guarded, but three
headline promises fail under adversarial use: the product's own
backup cannot be restored once a retail sale exists, restricted
blanks can be removed from stock with no authorization by choosing a
different stock-move reason, and an on-account refund after
settlement lets the shop collect the same job twice. Backup
"semantic validation" also accepts most invented money/state.

## Verification performed

- **Test suite re-run independently:**
  `PYTHONPATH=src python3 -m unittest discover -s tests` →
  **317 tests, OK** (3.6 s), matching README/REPORT. One
  `ResourceWarning` (unclosed file in CLI restore, `cli.py:94`).
- **CLI count verified programmatically:** imported
  `keydesk.cli.COMMANDS` → **126 entries, 126 unique names**,
  matching the claim.
- **Adversarial probes (~70 scenarios):** money shrinkage,
  deposits, idempotency scoping/replay, every refund route incl.
  the on-account settlement chain, gift-card
  expiry/exhaustion/cancel/concurrent double-spend, retail
  discounted-share and duplicate returns, invoice
  void/supplementary/credit, VAT/settings bounds, callout ID gate,
  code-cut authorization, restricted blanks, key-registry
  double-issue/lost/reissue, code masking/reveal log, pipeline
  transitions/QC rework, storage accrual/warnings/disposal,
  assignments/shifts/payroll, claims, customer deactivation and
  currency change, inventory move sums, CSV duplicate
  headers/duplicates/formula injection/oversized money/BOM,
  backup tampering (~35 mutations), dashboard Host/methods/
  escaping over real HTTP.
- **Confirmed working (no finding):** concurrent payments cannot
  over-collect (4 racing full payments → 1 ok, paid = total);
  concurrent gift-card double-spend is blocked (one ok, one
  ConflictError, balance 0); callout entry without any ID record is
  blocked; QC fail → rework with counter; illegal pipeline
  transitions blocked; zero-amount claim approval rejected;
  customer deactivation with an account balance blocked; stock
  move deltas sum to quantity with correct `balance_after` chain;
  CSV formula injection is escaped (`=`, leading space/tab variants
  are stripped then escaped); oversized CSV money is rejected
  cleanly (20-digit and 5000-digit); backup tampering of job
  total, gift-card balance-vs-ledger, VAT split, and staff role
  enum is rejected; dashboard escapes HTML and rejects
  `Host: evil.com`.

## Critical

### C1. The product's own backup is unrestorable after any retail sale
`src/keydesk/io_csv.py:273` (`validate_backup`, integer-column list
~line 320)

Repro: create any retail sale → `io_csv.backup(s)` →
`io_csv.restore(fresh, backup)`.
Expected: round-trip restore (README: "Validated JSON
backup/restore"). Actual:
`ValidationError: retail_sale_lines.returned_quantity must be text`.
`returned_quantity` is missing from the integer-column whitelist, so
the integer the backup itself wrote is rejected as non-text. A
backup without retail lines restores fine, which is why the suite
misses it. For a shop that sells padlocks over the counter, every
backup is unrestorable — silent data-loss risk discovered only at
restore time.

### C2. Restricted blanks leave stock with no authorization via other move reasons
`src/keydesk/services.py:593` (`adjust_stock`, gate at ~617)

Repro: restricted blank, qty 20. `adjust_stock(id, -5, "adjust")`,
then `"damage"`, `"count"`, `"job_return"` — all succeed, qty 0.
Only `consume`/`key_issued` check authorization; `retail_sale` is
blocked at the sale layer. Expected (README/MEETING): restricted
blanks "only leave the shelf against a master-key job or a recorded
authorization". Actual: any operator can write restricted blanks
out of inventory under four other reasons, defeating the
key-control story the product is sold on.

### C3. On-account refund after settlement double-collects the job
`src/keydesk/services.py:1576` (`refund_payment`, account branch
~1603)

Repro: job 10000 → complete on account → `settle_account(10000,
cash)` → `refund_payment(account_payment)`.
Expected: refund reverses the account charge; if already settled in
cash, the customer is owed 10000 back or the refund is blocked.
Actual: account balance is clamped with `max(balance-amount, 0)`
(0, silently absorbing the reversal), job balance reopens to
10000, and a second cash payment is accepted — **20000 cash
collected for a 10000 job**, no record of the discrepancy.

### C4. Job total can shrink below money collected and below the issued invoice
`src/keydesk/services.py:1133` (`remove_job_line`), `:1149`
(`set_job_discount`)

Repro A: two-line job 20000, pay 20000, issue invoice, remove one
line → total 10000, paid 20000, **balance −10000**, invoice still
gross 20000 / status paid. Repro B: job 10000 paid in full and
`ready`, `set_job_discount(discount_bps=5000)` → total 5000,
balance −5000. Neither operation checks paid or invoiced amounts.
Expected: shrinkage below collected/invoiced is blocked or forces
a refund/credit note. Actual: stranded overpayment and an invoice
that no longer matches the job, with no warning.

### C5. Backup semantic validation accepts invented money, state and settings
`src/keydesk/io_csv.py:357` (`_validate_semantics`), `:459`
(`restore`)

Each mutation below was applied to a genuine backup and **restored
successfully** (only job-total, gift-ledger-sum, VAT-split and a few
enum tampers are caught):

- Settings: `currency="not-a-currency!!"`, `vat_bps="999999999"`,
  `deposit_percent="9999"`, unknown setting keys (persisted),
  duplicate settings rows (last wins). `schema_version="99"` is
  silently ignored rather than rejected.
- Money: invented `surcharge_cents` (job total 10000 → 60000,
  self-consistent), invented `deposit_due_cents`, refund of 999999
  against a 4000 payment (job paid becomes −995999), customer
  account balance + credit limit both invented to 500000, claim
  cap/claimed/approved invented to 9999999, claim approved >
  claimed, invoice gross invented to 777777 with matching lines,
  duplicate standard invoice for the same job, inventory quantity
  invented to 999999 (stock moves not summed), payment currency
  changed to EUR on a USD job, job currency `"ZZZZZ"`.
- Locksmith state: same key code issued to Alice **and** Mallory,
  key issued at `grand_master` in a system without that level,
  master system `levels=99`, code-cut job with authorization note
  removed, callout `in_progress` with `id_verified=1` but empty
  `id_type`, job `completed` with 6000 still owing, gift card
  `cancelled` with a live balance, invented gift-card
  `initial_cents`, junk enums (`key_origin="teleport"` — most enum
  fields are not in `_ENUM_FIELDS`), dangling `master_system_id=
  424242` (most references are not in `_REFERENCES`), junk dates
  (`ready_on="not-a-date"`, which then crashes `accrue_storage`),
  `active=7`.
- Two tampers crash instead of clean rejection, escaping the CLI's
  error handling as tracebacks: duplicate idempotency key →
  `sqlite3.IntegrityError`; money `2**70` → `OverflowError`.

README claims restore "re-checks schema, types, enums, references,
job totals, gift-card ledger sums, claim caps and VAT splits". In
practice claim caps, references and enums are checked only for a
small subset, and anything self-consistent is believed.

### C6. Key registry double-issue via case/whitespace variants of the key code
`src/keydesk/services.py:756` (`issue_key`, clash check ~768)

Repro: system levels=4; issue `MK-1` to Alice; issue `mk-1` to Bob
→ issued; issue `" MK-1 "` to Bob → issued (stored stripped as
`MK-1`). Expected: "The same key code cannot be issued to two
holders at once." Actual: three live keys for one code, two of them
stored byte-identical. The clash check compares the raw,
case-sensitive input while storage normalizes whitespace.

## Major

### M1. Deposit can be re-collected through `add_payment`; idempotent replay of deposit/settlement fails
`services.py:1504`, `:1531`, `:248`

`collect_deposit` correctly blocks re-collection, but
`add_payment(amount, kind="deposit")` bypasses the deposit cap
entirely (deposit_paid 10000 vs due 5000). Separately, replaying
`collect_deposit` or `settle_account` with the same idempotency
key after success raises ConflictError ("already covered" /
"exceeds balance") instead of returning the original payment,
because the balance pre-check runs before the idempotency lookup —
exactly the retry-after-timeout case idempotency keys exist for.

### M2. Idempotency fingerprints omit material fields
`services.py:1802` (retail), `:1629` (gift issue)

Same key + same lines/total but tender changed from cash to a gift
card returns the original sale and never debits the card. Same key
+ same amount but different `customer_id` returns the first gift
card; the second customer is silently not recorded. "Scoped to the
full operation" (README) is not true for tender/customer/staff.

### M3. Gift-card refund routes strand or launder money; expiry can be forced from the future
`services.py:1715` (`_credit_gift_card`), `:1757`
(`expire_gift_cards`)

(a) Redeem a card in full, cancel it (balance 0), then refund the
job payment → `ConflictError: cannot credit a cancelled gift
card`; the refund is impossible and the money is stranded on the
job. (b) Refund onto a card past its expiry date but still
`active` succeeds; the balance cannot be spent (expired) but
`cancel_gift_card` pays it out in **cash** — gift-card money
converted to cash, against the stated refund-route rule.
(c) `expire_gift_cards(as_of="2999-01-01")` expires live cards
today; no future-date guard (storage accrual has one).

### M4. Retail returns: duplicate entries, rounding loss, invoice-after-return, unpaid sales
`services.py:1957`, `:1802`, `:2028`

(a) One return call with the same line twice (`quantity 1` + `1`
on a 3-unit line) refunds 2000 and restocks 2 but records
`returned_quantity=1` (stale snapshot overwritten) — records,
stock and refunds permanently disagree. (b) Discounted-share
flooring loses money: 3×100 with 100 discount → shares 66/66/66 =
198 of the 200 paid; returning everything refunds 198.
(c) A fully returned sale can still be invoiced at full gross
(status open). (d) A sale with no payments is `completed` with
balance 1000 and there is no route to collect it later (payments
are job-only).

### M5. Credit/supplementary invoices are unbounded
`services.py:2109`

On a 10000 invoice: credit invoice of −999999 accepted, then a
supplementary invoice of +888888 **on the credit invoice**
accepted. No cap against parent gross, no cumulative-credit check,
no restriction that the parent be a standard invoice.

### M6. Authorization/ID records can be hollowed out after booking
`services.py:1163` (`update_job`), `:1228` (`verify_callout_id`),
`:837` (`create_job`)

A code-cut job's authorization note can be blanked via
`update_job` and the job then advanced to `in_progress` (the
advance gate re-checks drilling but not code-cut/decode).
`update_job` also edits terminal (cancelled/completed) jobs —
declared value, promised date, authorization. Callout ID
verification accepts empty `id_last4`, and a callout can be booked
pre-verified with `id_type="other"`, `id_last4="ab"` and proceed
to entry; the legally important record can be junk. Key-cutting
jobs need no `key_type`/`key_origin`, safe jobs no opening method,
so the gates only apply if the operator volunteers the fields.

### M7. Claims on cancelled jobs; cap multiplied by editing declared value
`services.py:2182`, `:1163`

A claim can be added to and approved on a cancelled job (50000
approved on a job that never ran). Worse: approve 100000 (the cap
on a 10000 job), edit `declared_value_cents` to 1000000 via
`update_job`, add a second claim — its cap is now 1000000 and
900000 more is approved. The aggregate-cap check uses the newest
claim's cap, so the "splitting cannot multiply the cap" guarantee
is defeated by one field edit.

### M8. Storage fees are retroactively repriced; disposal needs no real warnings and ignores unpaid balance
`services.py:1335`, `:1371`, `:1394`

Accrual prices the whole unassessed period at the *current* rate:
10 billable days at 150/day become a 100000 fee after raising the
rate to 10000/day before assessing. Three disposal warnings can be
recorded in the same minute on the day the job becomes ready, and
after 90 days the item is disposed with balance 21550 unpaid and
0 paid — warnings need not be spaced or post-date the free-storage
window, and disposal never checks money held/owed.

### M9. Cancelling a job does not return consumed materials
`services.py:1289` (`_cancel_job`)

Consume 3 blanks on an `assessed` job, cancel it: stock stays at 7
of 10, no `job_return` move. Cancellation is allowed from stages
where consumption is already permitted, and inventory silently
leaks.

### M10. Payroll: commission rewrites history, gift cards double-count, future/invented time pays
`services.py:2440`, `:2403`, `:2344`, `:2434`

Commission uses the current rate (REPORT admits it; README's
"Rates are snapshotted, so a raise never rewrites past payroll"
does not) — raising commission 500→10000 bps changed past
commission 500 → 10000. Selling a gift card and later redeeming it
both count as collected (20000 collected on 10000 cash). A shift
dated 2030 pays hourly now; an assignment started/finished in
2030/2031 records 525600 invented minutes and earns piece rate;
assignments can be finished after the job is completed. Hourly pay
is denominated in the *current* shop currency — changing the
setting rewrote 48000 USD of past shifts to EUR. `delete_shift`
(and `delete_expense`) hard-delete with no audit trail.

### M11. Account balances have no currency; reports double-count and mix currencies
`services.py:248`, `reports.py:30`, `:74`, `:157`

An EUR job put on account, shop currency changed to JPY,
`settle_account` records a JPY payment for the EUR debt at par.
Summary/revenue "collected" counts account charges **and** their
settlements, and gift-card sales **and** redemptions: 30000
"collected" on 15000 real cash in. `service_mix` revenue sums USD
and EUR job lines into one number, against "money is always
grouped by currency".

### M12. CSV import silently disarms restricted blanks and duplicates staff
`src/keydesk/io_csv.py:110`

Inventory import with `restricted=TRUE` or `yes` imports the blank
as **unrestricted** (only `1/true/True` count) with no warning.
Duplicate headers are accepted, first column silently dropped
(`phone,phone` keeps the second). Staff import has no duplicate
check — importing the same file twice doubles staff. A UTF-8 BOM
header fails with the misleading "name is required". Extra fields
in a row are silently ignored.

### M13. Settings are unbounded and can break or distort the shop
`services.py:68`, `:1039`

`update_settings(vat_bps=100000)` is accepted and invoices then
split 10000 gross into net 909 / VAT 9091.
`deposit_percent=999` is accepted as a setting and then every job
creation fails validation. After-hours surcharge is not
snapshotted: changing `after_hours_bps` and touching the job
(discount edit, line edit, storage accrual) reprices an existing
job 15000 → 10000.

### M14. Refunding a completed, invoiced job reopens it invisibly
`services.py:1576`, `:2129`

Refund a completed job's payment: job stays `completed` with
balance 10000 due, its paid invoice flips back to `open` and can
then be voided — a completed, handed-over job with an open balance
and no live invoice, reachable in two ordinary operations.

## Minor

- **Dashboard** (`web.py:118`, `:164`): `Host: [::1]evil.com` is
  accepted (parser takes text inside brackets and ignores the
  rest) and `Host: 127.0.0.1:` passes; HEAD/OPTIONS/TRACE return
  bare 501 from the stdlib handler instead of the documented
  405/headers (the `_send` HEAD branch is dead code);
  `localhost.` is 403. No data leak found — Host validation works
  for ordinary rebinding names — but the allowlist parser is
  sloppier than claimed.
- **Zero-decimal currencies:** JPY amounts are treated as cents
  everywhere; the dashboard renders 10000 as `100.00 JPY`.
- **Master-system shrink** is blocked by long-returned keys, not
  just issued ones (`services.py:690`); lost keys can be reissued
  under the same code to a new holder with no warning (arguably
  intended, but for a lost master key this deserves a flag).
- **Code records** can be added to cancelled jobs; records created
  with `restricted=False` show their value in plain list output to
  anyone; blocked reveal attempts are not written to the access
  log (`services.py:1418`, `:1443`).

## What is genuinely good

- Concurrency discipline is real: serialized `BEGIN IMMEDIATE`
  transactions make payment caps and gift-card debit exactly-once
  under racing writers, verified on a real file database.
- The pipeline model is coherent: per-kind transitions, QC rework
  loop, callout ID gate and drilling-authorization gate at advance
  time, VIN shape validation, price snapshotting from the catalog.
- Money is integer cents with bps percentages, over-large
  discounts are rejected rather than capped, refunds follow the
  original route in the normal paths, gift-card ledger sums are
  maintained, and invoice/ticket/key-tag numbers are high-water
  and survive restore.
- The dashboard's escaping, security headers and read-only posture
  are solid; CSV export formula-escaping and all-or-nothing import
  rollback work; corrupt/foreign database files are refused.
- 317 tests pass and the 126-command CLI is exactly as claimed;
  demo seeding, reports and documentation are unusually complete
  for the price point. The known-gaps section in REPORT.md is
  honest as far as it goes.

## Recommendation: don't publish yet

Fix before listing, in order: (1) the `returned_quantity` backup
bug and a retail round-trip test — unrestorable backups are a
refund-and-reputation event; (2) restricted-blank stock reasons
and key-code normalization — these are the product's headline
security claims; (3) account-refund-after-settlement and
shrink-below-paid/invoiced; (4) backup semantic validation for
settings, refunds, claims, invoices, registry and references, or
downgrade the README claim to match reality; (5) deposit/
idempotency replay and fingerprint scope. The remaining majors are
ordinary hardening. With C1–C6 fixed and regression tests added,
this would be a credible 7–8/10 listing; as-is, a locksmith who
restores a backup or audits restricted blanks will find the core
promises broken.
