# FrameDesk Pro — independent adversarial review

Reviewer: independent adversarial reviewer (not the builder).
Scope: service layer, geometry, money/gift/invoice/claim flows,
retail, payroll, CSV, backup/restore, web dashboard, demo seed,
concurrency. Product code was not edited; all probes were throwaway
scripts under `/tmp` driving the public service API with a fake
clock starting 2026-01-05 (the test-suite harness conventions:
service `FRAME` = 12,000 cents, standard job total 12,000 cents,
50% deposit = 6,000 cents unless stated).

## Verification performed

- `python3 -m unittest discover -s tests` — **363 tests, OK**
  (11.4 s), matching the builder's claim.
- CLI `--help` lists **148 commands**, matching the claim.
- ~120 additional adversarial probes (below). Only reproduced
  findings are listed, each with an exact repro.

## Score: 7.0 / 10

A broad, well-tested product with genuinely strong cores (integer
geometry, idempotency, concurrency, revenue accounting), but
several Desk-series gate invariants that sibling products were
failed for are still open here: future `as_of` destruction, a
stale QC pass, cutting that can be skipped entirely, deposit
refunds after cutting, invoice/retail divergence, claim-cap
currency and zero-cap holes, and restore accepting consistently
tampered money. Not shippable at the ≥9 gate until the majors
are fixed.

Counts: **1 critical, 14 major, 11 minor.**

## Critical

### C1. Restore accepts consistently tampered money (gift double-spend, claim cap, invoice gross)

`validate_backup` reconciles each table internally but never
cross-checks gift payments against the gift ledger, claim caps
against the frozen declared value/settings, or invoice gross
against the job/sale total. README claims "tampered backups are
rejected before anything is written".

Repros (backup of: job total 18,646, deposit 9,323 cash, gift card
20,000 with 5,000 redeemed on the job, standard invoice, claim
approved 10,000):

1. Append a second gift-card payment row (new id, 4,000 cents,
   same card/job) with **no** ledger debit. Restore succeeds:
   job paid = 18,323 while the card balance is still 15,000 —
   the same gift money spent twice.
2. Set `jobs.claim_cap_cents = claims.cap_cents =
   claimed = approved = 999,999`. Restore succeeds with a
   999,999-cent approved claim on an 18,646-cent job.
3. Add 50,000 to invoice `gross_cents`/`net_cents` and its first
   line. Restore succeeds: invoice gross 68,646 vs job total
   18,646.
4. Add a fake `adjust` ledger entry of +50,000 and raise the card
   balance to 65,000. Restore succeeds (indistinguishable from a
   real adjustment — which is exactly why the payment/ledger
   cross-check in (1) matters).
5. Status/date incoherence is accepted wholesale: job
   `delivered` with empty `delivered_on` and an unpaid balance;
   `ready_on = 2030-01-01`; `cancelled` with payments kept;
   gift card `expired` with a live balance; claim `paid` with
   `paid_cents = 0`; a second customer whose phone differs only
   by dashes; `account_balance_cents = 12,345` with no account
   payments behind it.
6. Retired identifiers in the backup are ignored on restore
   (the table is skipped in `restore`). Restore a backup whose
   only content is `retired_identifiers = [gift_card MYCODE]`
   into a fresh DB, then `issue_gift_card(1000, code="MYCODE")`
   succeeds. Likewise, deleting the voided invoice rows and
   zeroing the invoice counter (retired `INV-000001` still in
   the backup) makes the next issued invoice `INV-000001`
   again — sequence reuse.
7. Missing settings leak from the target DB: delete
   `currency`/`vat_bps`/`deposit_percent` from the backup,
   restore into a DB set to EUR / VAT 0 / deposit 99%, and the
   restored DB keeps EUR/0/99 instead of the backup's
   configuration (settings are never wiped, only overwritten
   key by key).

## Major

### M1. Future `as_of` destroys gift balances and invents storage fees

No future-date guard on the mutating `as_of` operations.

- `issue_gift_card(10000)` (expires 2027-01-05), then
  `expire_gift_cards(as_of="2030-01-01")` → card expired,
  balance 10,000 → 0, today.
- Ready job (total 12,000, paid): `accrue_storage(job,
  as_of="2027-01-01")` → accrued 82,750 cents, total 94,750,
  `storage_assessed_through = 2027-01-01`; delivery then
  demands the invented balance.
- `mark_unclaimed(job, as_of="2027-06-01")` → status
  `unclaimed`, storage fee 120,500 cents.

### M2. QC gate accepts a stale pass after rework

Drive a job to `quality_check`, `log_qc(job, 1)` (pass), advance
back to `assembly` (rework_count 1), advance to `quality_check`
again, then `advance_job(job, "ready")` **succeeds with no new
check** — the pre-rework pass is still "latest". (The fail path
is correctly blocked; only the pass-then-rework loop is stale.)

### M3. Cutting stage can be skipped entirely; no stock consumed

Job with all four materials chosen, glass stock adjusted to 0:
`cut_materials` correctly fails all-or-nothing — but
`advance_job(job, "assembly")` then succeeds anyway, and the job
can proceed through QC to ready/delivered having cut nothing.
Nothing requires cut records (for cutting kinds with chosen
materials) before leaving `cutting`.

### M4. Deposit refunded after cutting; production continues

Approve estimate, collect deposit 9,323 (job with materials,
total 18,646), advance to `cutting`, `refund_payment` the
re-collected deposit (4,661): net deposits 4,662 < due 9,323,
yet `advance_job(job, "assembly")` succeeds. The deposit gate
is only checked on entry to `cutting`; refunds afterwards are
unrestricted. (Pre-cutting behaviour is correct: partial refund
blocks cutting, re-collection tops up exactly.)

### M5. Estimate approval bypassed by fitting materials afterwards

Approve a 12,000 estimate, collect the 6,000 deposit, then
`add_material_to_job` a 50,000-cent hardware item (allowed in
`estimate_approved`): total becomes 62,000, deposit due stays
6,000, and `advance_job(job, "cutting")` succeeds. The customer
approved 12,000; the studio cuts against 62,000 with a 6,000
deposit. Same in `cutting`/`assembly`.

### M6. Kerf/waste settings retroactively change the cut, not the price

Job with materials priced at default kerf 3 mm / waste 10%
(required moulding 2,346 mm, materials 6,646). Set
`default_waste_bps=10000`, `default_kerf_mm=20`, approve,
collect, cut: required moulding becomes **4,400 mm** of stock
consumed, while job total/materials stay at the old price.
Kerf/waste are read from live settings in `_job_geometry`, never
snapshotted on the job — unlike every price.

### M7. Retail return after invoicing leaves a live full-gross invoice; credit then impossible

Retail sale 10,000, `issue_invoice` (gross 10,000), return the
item: refund 10,000, sale `returned`, but invoice stays `open`
at gross 10,000 with no credit note, and
`credit_invoice(inv, 10000)` is then **rejected** ("cannot
adjust invoices on a fully returned sale"). The only escape is
voiding the standard invoice — erasing the tax document instead
of crediting it. Job storage accrual auto-creates a
supplementary; retail returns create nothing.

### M8. Voiding the storage supplementary diverges invoice from job total

Ready job invoiced at 12,000; advance clock 40 days,
`accrue_storage` → total 14,500, auto supplementary 2,500
(`total_delta_cents = 0`). `void_invoice` on that supplementary
succeeds and, because the delta is 0, the job total stays
14,500 while live invoice gross falls back to 12,000 —
permanent divergence, no warning.

### M9. Credit below amount paid: negative balance, negative receivable, double benefit

Paid-in-full job 12,000 invoiced; `credit_invoice(inv, 12000)`
→ total 0, paid 12,000, balance **−12,000**, summary receivable
`{USD: -12000}` (offsetting real receivables), delivery allowed.
Then `refund_payment` on the balance payment still refunds
6,000 in cash on top of the full credit. No step forces the
refund that a below-paid credit implies, nor blocks refunding
after it.

### M10. Claim cap ignores declared-value currency; zero cap recomputes from live settings

- Artwork declared 80,000 **EUR**, job in **USD** (total
  12,000): `claim_cap_cents = 80,000` and a claim of 80,000 is
  approved and payable in USD. Declared currency is never
  compared to job currency (same for retail: EUR-declared
  for-sale artwork sells at a default price of 80,000 **USD**).
- With `claim_cap_multiplier = 0` and declared 0, intake cap is
  0; raise the multiplier to 100 and `add_claim(job, 1000000)`
  gets cap **1,200,000** — `claim_cap()` treats a stored 0 as
  "missing" (`job.get("claim_cap_cents") or recompute`) and
  recomputes from current settings/total, defeating the freeze.
  (Non-zero caps are correctly frozen against declared/line/
  settings mutation.)

### M11. Partially paid claim can be investigated, then rejected

Claim approved 10,000, `pay_claim(4000)` (status stays
`approved`), then `investigate_claim` and `reject_claim` both
succeed: final claim `rejected`, `approved_cents = 0`,
`paid_cents = 4,000`, payout of 4,000 on record. Paid money ends
up attached to a rejected claim with no recovery path, and
restore's own cross-check (`paid <= approved`) would reject
this legitimately produced state.

### M12. Changing shop currency relabels on-account balances

Customer owes 6,000 on account (USD shop). `update_settings(
currency="EUR")`: statement now reports the same 6,000 as EUR,
and `settle_account` records the settlement payment in EUR.
Account balances carry no currency of their own, so a settings
change silently re-denominates every outstanding balance
(inventory value and shift currency have the same shape).
EUR job/retail on-account charges are correctly blocked while
the shop is USD — the hole is the relabel, not the charge.

### M13. Payroll: double piece, commission on refunded money, future work paid

- Two assignments for the same staff/stage/job, both finished:
  piece 600 + 600 = **1,200** in payroll (5% of 12,000, twice).
  No uniqueness or pool-splitting per job/stage.
- Payment 10,000 with 10% commission staff, then full refund:
  payroll commission stays **1,000**.
- Assignment started/finished 2030-01-01 and a shift on
  2030-01-02: payroll today includes piece 600 + hourly 24,000.
  No future guard on `start_assignment`/`finish_assignment`/
  `add_shift` (backdating is likewise unrestricted).
- Finishing an assignment on a **cancelled** job still pays
  piece 600.

### M14. Artwork sold while an installation job is open

For-sale studio artwork + `installation` job (artwork status
stays `for_sale` for installation): `create_retail_sale` on the
artwork succeeds mid-job; artwork becomes `sold` while the job
is in `intake`. Relatedly, a for-sale studio artwork can be put
on a customer `custom_frame` job, flipping it to `in_studio`
with no sale. (Dimensions are correctly frozen mid-job, and
declared value/currency edits mid-job do not move the frozen
cap — see Probed clean.)

## Minor

1. **Gift card cash-out after expiry date.** Card expiring
   2026-01-10, clock at 2026-02-04, status still `active`:
   debit/credit/adjust are blocked as expired, but
   `cancel_gift_card` pays the 10,000 balance out in cash.
2. **Direct refund of a retail payment** bypasses the return
   flow: sale stays `completed`, stock not restocked,
   `refunded_cents` shows 10,000; the subsequent proper return
   is blocked as over-refund, stranding the restock.
3. **Refund after delivery is invisible as a receivable.**
   Delivered job, refund 5,000 → balance 5,000, but summary
   receivable `{}` and WIP empty (only active jobs counted);
   customer statement does show it, and re-payment is accepted.
4. **Pre-approval deposit uses the stale initial estimate.**
   Add a 100,000 line in intake (total 112,000);
   `collect_deposit` collects 6,000 (50% of the original
   12,000 `estimate_cents`), not 56,000.
5. **Contact uniqueness format holes.** Existing
   `+1 (555) 014-1000`: `0015550141000` is accepted as a
   different customer (normalize strips `00` after the
   11-digit `1` check, leaving `1555…`), as is the same number
   in Arabic-Indic digits `٥٥٥٠١٤١٠٠٠` (validate counts them as
   digits, normalize never folds them). Plain/dashed/`+1`
   variants and email case are correctly caught.
6. **Case-variant codes.** Service `ABC`/`abc`, SKU
   `SKU-1`/`sku-1`, gift code `GiftCard1`/`giftcard1` coexist;
   lookups are exact-case. Staff email/phone have no uniqueness
   at all.
7. **CSV formula escape misses exotic whitespace.**
   `escape_cell` does not neutralise `\x0b=2+2`, `\x0c=2+2`,
   `\xa0=2+2`, `\u2003=2+2`, `\ufeff=2+2`, `\u200b=2+2`
   (space/tab/CR/LF prefixes are handled). Import: duplicate
   header silently keeps the second column (`name,name` →
   imported name = second value), a UTF-8 BOM header is
   rejected as unknown column, and `_int_cell` accepts
   `1_000` and `+1000` via Python `int()`. A duplicate-phone
   import rolls back correctly but raises raw `ConflictError`
   without the CSV line number other errors get.
8. **Web Host parsing is prefix-based.** `Host: [::1]evil`,
   `127.0.0.1:99999`, `127.0.0.1:abc`, `127.0.0.1:8765:extra`
   all return 200. Non-GET/POST methods (PUT/DELETE/PATCH/
   OPTIONS/HEAD) return stdlib **501 HTML**, not 405 JSON.
   (Evil/suffix hosts, traversal paths, and non-localhost bind
   are correctly refused; `//api/summary` normalises to the API.)
9. **Demo seed guard is partial.** It only checks
   customers/jobs: seeding into a DB with pre-existing staff or
   services succeeds and merges (staff 1 → 5); a staff-only
   seed can be applied twice, duplicating rows. Full demo
   re-seed is correctly refused.
10. **Money overflow crashes raw.** Job/retail line
    `quantity=10^7 × unit_price=10^12` raises uncaught
    `OverflowError: Python int too large to convert to SQLite
    INTEGER` (transaction does roll back cleanly and the DB
    stays usable). Individual fields are capped; products are
    not. `adjust_gift_card(+10^12)` likewise pushes a balance
    past `MAX_CENTS` (1,000,001,000,000).
11. **Future-dated expense** `spent_on="2030-01-01"` is
    accepted. Claim `approved → investigating` retains
    `approved_cents` (aggregate cap still enforced on
    re-approval, so impact is reporting-only).

## Probed clean

- **Deposit gate (pre-cutting):** partial deposit refund blocks
  `cutting` with exact due/collected; default re-collection
  tops up to the cent; full prepayment in intake/design counts
  as deposit; idempotent deposit replay after refund returns
  the original payment and the gate still blocks (no phantom
  collection).
- **QC fail path:** failed check blocks `ready`, including
  after assembly→quality_check with no new log; raising the
  tolerance setting does not resurrect an old fail; installation
  jobs are QC-exempt by design.
- **Cutting:** exactly-once under idempotency key (stock
  decremented once, replay returns same records), new key after
  cutting refused, same key with different notes conflicts,
  partial stock (no glass) cuts nothing and records nothing.
- **Geometry:** zero/negative/bool/float/huge dimensions,
  overlap ≥ half the artwork, clearance eating the glass,
  sheet fit in both orientations, piece larger than sheet in
  both orientations, exact-fit and rotated-fit sheets,
  waste/kerf rounding (required ≥ perimeter + kerf, ceiling),
  discount cap in quotes, standard-size fit — all correct.
  (Note: `sheets_needed` can only ever return 1 for a piece
  that fits, by construction.)
- **Money validation:** float/bool/NaN/Infinity/string/
  negative/zero/huge payment amounts and float/bool quantities
  all rejected as `ValidationError`.
- **Idempotency fingerprints:** payment replay with different
  amount/method/reference/staff conflicts; gift issue likewise;
  retail/settle/stock/fit-material fingerprints include their
  parameters.
- **Gift cards:** refund redirection to a different-currency
  card blocked; redirection to a live same-currency card works
  as documented (including after the original expires);
  expired-by-date debit/credit/adjust blocked.
- **On-account:** foreign-currency job and retail account
  charges blocked; credit limit enforced; refund of a settled
  account charge blocked.
- **Invoices (job side):** line add/remove, discount, design
  change, material fit and cancel are all blocked with a live
  standard invoice; supplementary/credit void reverses the job
  total; storage accrual auto-supplements; supplementary cap
  and aggregate credit cap enforced; retail supplementary
  void reverses the sale total; return after full credit
  cannot double-refund.
- **Claims (non-zero cap):** cap frozen at intake against
  declared-value, line and multiplier mutation; aggregate
  approved cap enforced across claims including the
  investigating detour; approval above claimed blocked.
- **Artwork:** dimensions frozen while a job is open; sold/
  disposed/lost artwork cannot take a job; second open job on
  one artwork blocked; artwork of another customer blocked.
- **Revenue:** gift-card sale counted once, redemption excluded;
  account charge excluded, settlement counted — no double
  counting either way. Reports group by currency.
- **CSV import:** bad row and duplicate-contact row both roll
  back the whole file (nothing imported); formula-leading names
  are escaped on export.
- **Restore (basic):** foreign app marker, missing settings
  marker, and single-field total tampering rejected; restoring
  an older backup into a used DB keeps the invoice high-water
  mark (next invoice INV-000002, no reuse in the normal path).
- **Concurrency:** 10 threads paying the full job total →
  exactly 1 succeeds, paid = total; 5 threads spending one
  10,000 gift card → exactly 1 succeeds, balance 0.
- **Web:** evil/suffix/`@` hosts 403, traversal 404, POST 405,
  unknown report/status 400, `0.0.0.0` bind refused.
- **Disposal:** notice period + minimum warnings + 30-day
  final-warning grace all enforced; held-from-cutting job
  cannot be cancelled and resumes to `cutting`.

## Verdict

**FAIL — fix and re-review.** The product is substantial and the
363-test suite is real, but 1 critical (restore tampering,
including identifier reuse) and 14 majors — several of them
exact repeats of Desk-series failure modes (future `as_of`,
stale QC, deposit refund after the gate, invoice divergence,
claim-cap holes, payroll double piece/commission) — keep it
below the ≥9 publish gate. Highest priority: C1 cross-checks in
`validate_backup` (gift payments↔ledger, claim cap↔frozen
declared, invoice↔job/sale, retired identifiers imported,
settings replaced wholesale), future-date guards (M1), QC
freshness after rework (M2), cut-records requirement (M3),
deposit-refund and post-approval material rules (M4/M5), and
retail-return credit notes (M7).
