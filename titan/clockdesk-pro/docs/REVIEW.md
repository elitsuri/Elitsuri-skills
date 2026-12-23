# ClockDesk Pro — independent adversarial review

Reviewer ran the shipped suite (327 tests, all passing, confirmed
independently) and 141 unique CLI commands (confirmed), then probed
invariants with throwaway scripts outside the product. No product
code was changed. Only reproduced findings are listed.

**Score: 6.5/10** — 0 critical, 12 major, 9 minor.

The core is genuinely strong (integer-cents validation, idempotency
conflicts, stock floors, concurrency, backup schema checks all held
under probing; see "Probed clean"). But several headline invariants
in the build report — deposit gate, consecutive regulation days,
frozen claim cap, invoice integrity, currency separation, validated
restore — can be broken through the public API.

## Major

### M1. Refunded deposit still opens the workshop gate
`services.py:1326` (and `:1782`) sums gross `deposit` payments,
ignoring refunds. Repro: approve estimate (deposit due 42500),
`collect_deposit`, `refund_payment(deposit)` → paid = 0, yet
`advance_job(id,"in_workshop")` succeeds. Worse, `collect_deposit`
again raises "already collected", so the deposit can never be
re-collected. Expected: gate and re-collection use net deposits.

### M2. Regulation gate: days need not be consecutive, readings can predate the job
`services.py:1480-1519` counts the most recent N distinct logged
days with no calendar-consecutiveness check, and `log_regulation`
accepts any past date. Repro: readings dated 2020-01-01, 2021-06-15,
2026-03-02 (job created 2026-03-02) → `qualifying_days=3`,
`advance_job(id,"ready")` succeeds same day. Also a bad reading
followed by a good one the same day silently replaces the day
(`by_day` last-write-wins, `:1500`). Expected: consecutive calendar
days within the testing period; backdating before intake/testing
rejected.

### M3. Storage fees can be accrued into the future
`services.py:1579` `accrue_storage(as_of=...)` and `:1614`
`mark_unclaimed(as_of=...)` never check `as_of <= today`. Repro: job
ready today, `accrue_storage(id, as_of="2030-01-01")` → status
unclaimed, storage fee 342750, total 427750 (was 85000).
`mark_unclaimed(as_of="2030-01-01")` on the day it became ready also
succeeds, bypassing the free-storage period. Expected: future
`as_of` rejected (as expenses/regulation already do).

### M4. Gift-card refunds can change currency and land on expired cards
`services.py:1838` lets the caller redirect a refund to any
`gift_card_id`; `_credit_gift_card` (`:1970`) checks neither currency
nor expiry date. Repro A: pay 5000 USD by gift card, refund with
`gift_card_id` of a EUR card → EUR balance 5000→10000, original card
stays 0 (silent 1:1 currency conversion). Repro B: card expires
2026-03-10, refund on 2026-04-01 succeeds, card becomes
`active` with balance 5000 but can never be spent ("gift card has
expired") — money stranded. Expected: refund returns to the original
card/currency, or a live same-currency card.

### M5. On-account balance mixes currencies; settlement invents shop currency
Account balance is one scalar regardless of job/sale currency, and
`settle_account` (`services.py:258`) stamps the shop currency.
Repro: EUR job charged 85000 on account (credit limit 100000),
`settle_account(85000)` records a USD settlement — EUR debt settled
1:1 in USD, revenue reports then split it across currencies.
Expected: per-currency balances or refusal to charge foreign-currency
jobs to account.

### M6. Job total can diverge from its live invoice three ways
Only `add_job_line`/`add_part_to_job` call
`_block_total_growth_if_invoiced`. `remove_job_line` (`:1168`) and
`set_job_discount` (`:1194`) do not, and `accrue_storage` does not.
Repro: invoice gross 130000 → remove a line and add a discount →
job total 75000, invoice still 130000. Separately: pay in full,
invoice 85000 marked `paid`, accrue 60 days storage → balance 7500
owed while the invoice still reads `paid` at 85000. Expected: total
changes blocked (or supplementary/credit forced) once invoiced;
invoice status reflects supplementary/storage amounts.

### M7. Claim cap is not frozen — mutate declared value / job total, then claim again
`add_claim` (`services.py:2617`) reads the clock's *current*
`declared_value_cents`, ignoring the job's frozen snapshot, and each
claim carries its own cap computed from the *current* job total.
Repro: claim 1 approved at cap 850000; `update_clock(declared=
100_000_000)` + add 100 overhaul lines; claim 2 cap = 85,850,000,
approve 5,000,000 → aggregate approved 5,850,000 against an original
liability cap of 850,000. Reverse direction also works (declared
dropped to 100 → new claims capped at 100 despite job snapshot
1,200,000). Expected: cap fixed at job intake from the frozen
declared value; aggregate checked against that one cap.

### M8. A customer's clock can be sold mid-restoration
`update_clock` (`services.py:696`) allows `status="for_sale"` while a
job is open (only `customer_id` transfer is blocked), and retail
sale does not check for open jobs or ownership. Repro: clock with an
intake job → `update_clock(status="for_sale")` →
`create_retail_sale([{clock_id, 1000}])` completes; clock is `sold`,
still `customer_id=1`, job still active. Expected: status flips and
clock sales blocked while a job is open / clock is customer-owned.

### M9. Restore accepts tampered totals and nonsense fields
`validate_backup`/`_validate_row_money` (`io_csv.py:298,406`) check
types, enums, references and non-negativity, but never recompute
anything. All of these restored successfully in one backup: job
`total_cents=1` with lines summing to 85000; invoice gross 999999
with net 1 + VAT 1; gift-card balance 10^12 on a 5000 card;
customer account balance 10^9; empty customer name; job currency
`"XXX-notacurrency"`; `intake_on="not-a-date"`. Separately, a backup
with a payment of 10^9 against an 85000 job, and one with a refund
of 10^9 against a 1000 payment, both restored. Expected:
cross-field recomputation (line sums, net+VAT=gross, ledger vs
balance, payments/refunds caps) and currency/date/name validation —
the report claims "validated fail-closed".

### M10. Payroll pays commission on refunded money and piece rate repeatedly
`payroll` (`services.py:2908`) sums commission over gross payments
with no refund deduction, and piece rate over every done assignment
at the job's *current* total. Repro: pay 85000 with staff, refund in
full → commission still 4250. Finish a "cleaning" assignment
(piece 17000), assign+finish the same stage again → piece 34000.
Later job-total changes also rewrite past piece pay. Expected:
commission net of refunds; piece snapshotted at finish and not
double-payable for the same stage without explicit rework.

### M11. Revenue double-counts gift cards
`reports.py:70-121` sums all payments including `gift_card_sale`
and the later gift-card redemption. Repro: issue 5000 card, pay a
job 5000 by gift card → revenue `payments_cents=10000`,
`net_cents=10000` for 5000 actually received. Expected: redemption
excluded from revenue (or sale treated as liability, not revenue).

### M12. Dashboard has no Host check (DNS-rebinding exposure)
`web.py:103` serves customer/job/inventory JSON to any `Host`
header; `GET /api/customers` with `Host: evil.example.com` returned
200 with full data. Binding is localhost, but a malicious website
can rebind and read the API from the victim's browser. Expected:
reject non-localhost `Host` headers.

## Minor

1. **Supplementary invoices unbounded** (`services.py:2489`): 10× the
   parent gross accepted; a full-parent credit is then still allowed
   on top. No tie to job balance.
2. **Invoice for fully returned sale / disposed job**
   (`services.py:2399`): invoicing a 100%-returned retail sale
   issues a gross invoice; a disposed job can still be paid
   (`add_payment` only blocks `cancelled`), invoiced, and claimed
   against. Claims also succeed on cancelled jobs (approve + pay).
3. **Disposal warnings need no notice spacing** (`services.py:1630,
   1655`): after the disposal date passes, all 3 required warnings
   can be recorded the same day and the clock disposed immediately —
   the "notice" never actually precedes disposal.
4. **Demo seed is not idempotent** (`services.py:2974`): second
   `seed_demo` raises `ConflictError: another active customer uses
   this email` (transactionally clean, but not a no-op).
5. **Foreign DB without app marker is adopted** (`store.py:211`): a
   SQLite file with a `settings(key,value)` table and no `app` row
   is silently converted into a ClockDesk database instead of being
   refused. (Garbage files and wrong-schema settings are refused.)
6. **Web edge cases** (`web.py:131,150`): advertised `::1` host
   crashes with raw `gaierror` (AF_INET server); unknown report
   kwargs return 500 leaking the Python exception text instead of
   400.
7. **CSV formula escape misses leading-space formulas**
   (`io_csv.py:131`): `" =2+2"` and `"|calc"` pass through
   unescaped. Import itself is all-or-nothing (verified).
8. **Contact uniqueness is format-sensitive**: `555-0141` and
   `5550141` coexist as different customers (email case-folding
   works). Duplicate clock serial markings are also accepted.
9. **Idempotency fingerprints omit some fields**: gift-card issue
   replay with different method/expiry, and retail sale replay with
   a different `gift_card_id`, silently return the original instead
   of conflicting (no double charge, but caller intent is ignored).

## Probed clean

- Money validation: float, bool, NaN, Infinity, string, negative,
  zero and 10^30 amounts all rejected; payment/refund caps hold.
- Idempotency: same key + different amount/method conflicts.
- Gift cards: over-balance debit, double-spend, expired-card spend
  all refused; exactly-once ledger on the happy path.
- Credit limit: on-account charge and delivery-on-account respect
  it; limit cannot drop below current balance; refund of a settled
  on-account charge is blocked.
- Pipeline: illegal transitions, estimate/deposit happy-path gates,
  cancel-after-workshop, hold/resume all behave; parts consumption
  cannot drive stock negative; phantom part returns refused.
- Invoices: sequential numbers, void/supplementary/credit child
  rules, credit cap vs parent, VAT net+VAT=gross on issue.
- Backup: unknown fields, bool-as-int, floats, duplicate ids,
  dangling references, foreign app marker all rejected; sequence
  high-water marks survive restore; empty-settings restore keeps
  current settings (noted, not counted).
- CSV import rolls back fully on a bad row; store refuses garbage
  and newer-schema databases.
- Concurrency: 4 concurrent full-balance payments from separate
  connections → exactly one succeeds, paid = total.
- CLI: 141 unique commands; domain errors exit 2 with JSON;
  unknown commands exit 2. Web: non-localhost bind refused, path
  traversal 404, POST 405.
- Validation: unknown update fields, bool/float/str ids, photo-ref
  traversal all rejected.

## Verdict

Ship-blocking for a paid product: M1–M3 and M6–M9 break promises the
README/report make explicitly (deposit gate, consecutive testing,
frozen liability cap, invoice integrity, fail-closed restore). The
fixes are mostly small (net-of-refund sums, date checks, one frozen
cap, recomputation on restore). Re-review after fixes; the rest of
the engine is solid enough that these read as oversights, not
architecture problems.
