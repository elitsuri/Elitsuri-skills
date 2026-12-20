# Invoice Aging & Cashflow Guard — Protocol

Full specification of `scripts/invoice_guard.py` (v1.1.0). Stdlib only,
Python 3.10+, offline, read-only (stdout only), integer cents everywhere,
currencies never summed/converted/netted.

## 1. Input

One JSON object, ≤ 5,000,000 bytes, UTF-8. Duplicate JSON keys anywhere
are an input error (exit 1). Unknown keys at every level are an input
error. Secret-like keys (containing `password`, `passwd`, `token`,
`secret`, `api_key`, `apikey`, `private_key`, `credential`, `auth_key`,
case-insensitive) anywhere are an input error — an export never needs them.

| Field | Type | Rules |
|---|---|---|
| `schema_version` | int | must be exactly integer `1` (float `1.0`, string, and bool rejected) |
| `as_of` | date | `YYYY-MM-DD`, real calendar date, 2000–2100; datetimes rejected |
| `exported_at` | date | same |
| `invoices` | list ≤ 10,000 | see below |
| `payments` | list ≤ 20,000 | optional, default `[]` |
| `credit_notes` | list ≤ 20,000 | optional, default `[]` |
| `period_sales` | list ≤ 50 | optional; one entry per currency |
| `policy` | object | optional; unknown keys rejected |
| `waivers` | list ≤ 500 | optional |

Ids (`id`, `customer_id`, `invoice_id`, `requester`, `approver`, promise
`id`) must match `^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$`. This is a format
check only: emails and spaces are input errors, but a name-shaped token
(`JohnSmith`) passes the format — the exporter must use genuinely opaque
ids; the tool cannot detect names. Currency must match `^[A-Z]{3}$`.
Cents must be JSON integers (floats, strings, bools rejected),
`0 ≤ amount ≤ 10^15` for invoices/period sales, `≥ 1` for
payments/credit notes/promises.

### Invoice
`id` (unique), `customer_id`, `currency`, `amount_cents`, `issue_date`,
`status` ∈ {`open`, `partially_paid`, `paid`, `void`, `written_off`,
`disputed`}, and `due_date` and/or `terms_days` (int 0–3650;
due = issue + terms; both given must agree or `terms-due-mismatch` FAIL,
non-waivable; the derived due date must stay within 2000–2100 or it is an
input error). Effective terms (due − issue) over policy `terms_warn_days`
(default 180) → `extreme-terms` warn.
Optional `promises`: ≤ 20 × {`id` (unique per invoice, default `p<n>`),
`date`, `amount_cents` ≥ 1}.

### Payment / credit note
`id` (unique within its list), `customer_id`, `currency`,
`amount_cents` ≥ 1, `date`, `invoice_id` (string or `null`/absent =
unallocated). A reference to an unknown invoice, or one whose customer or
currency differs, is an input error (fail closed) — money is never
silently re-routed or converted.

### Period sales
{`currency`, `period_credit_sales_cents` ≥ 0, `period_days` 1–3660},
unique per currency. This is the *only* basis for DSO.

## 2. Allocation and outstanding

1. Direct payments/credits dated ≤ `as_of` allocate to their invoice
   (including a disputed invoice — an explicit reference is explicit).
   Dated after `as_of`: excluded, `future-dated-payment` /
   `future-dated-credit-note` warning (non-waivable). Dated before the
   invoice issue date: counted, `payment-before-issue` /
   `credit-before-issue` warning (non-waivable).
2. Unallocated items (≤ `as_of`) allocate FIFO within same customer **and**
   currency, invoices ordered by (due date, issue date, id), skipping
   void/written-off, **disputed**, and future-issued invoices, each up to
   its remaining balance — unallocated money never silently settles a
   frozen disputed invoice. Items are processed in (date, id, kind)
   order. Each FIFO allocation is subject to the same before-issue check
   as a direct payment, so a backdated unallocated payment cannot yield a
   clean PASS. Targets are grouped and sorted once per
   customer+currency with a monotonic pointer (remaining balances only
   decrease), so allocation is near-linear at the 10k/20k limits.
   Remainder: `unallocated-credit` warning with the exact cents, listed
   in `unallocated_remainder`. Escalation: if the total remainder for a
   customer+currency exceeds both `small_balance_threshold_cents` and
   everything that customer still owes in that currency (outstanding
   after allocation), `unallocated-credit-excess` FAIL (waivable —
   documented prepayment is legitimate; a small or covered credit balance
   stays a warning). This is the symmetric counterpart of the direct
   `overpayment` FAIL: money with nowhere legitimate to go.
3. `outstanding = max(0, amount − payments − credits)`; void, written-off,
   and future-issued invoices have outstanding 0. Excess over the amount:
   `overpayment` FAIL (non-waivable) with excess cents. Credits alone
   exceeding the amount: `credit-exceeds-invoice` FAIL (non-waivable).
4. Status cross-check (issued ≤ `as_of`, not void/written-off):
   outstanding 0 → expected `paid` (zero-amount invoices too);
   settled > 0 and outstanding > 0 → `partially_paid` or `disputed`;
   settled = 0 → `open` or `disputed`. Otherwise `status-mismatch` FAIL
   (non-waivable). Void/written-off with any allocated money:
   `void-with-payments` / `written-off-with-payments` FAIL (non-waivable).
5. `due-before-issue` FAIL (non-waivable); `zero-amount-invoice` warning;
   `future-dated-invoice` warning; `disputed-outstanding` warning;
   `extreme-terms` warning; `empty-export` warning when `invoices` is
   empty (never a clean PASS — an empty book cannot be distinguished from
   a broken export); `near-duplicate-customer` warning when customer ids
   collide after lower-casing and stripping non-alphanumerics.

## 3. Aging, concentration, DSO (per currency)

Days overdue = `as_of − due_date`. Buckets: `current` ≤ 0 (due today is
current), `d1_30`, `d31_60`, `d61_90`, `d91_180`, `d181_plus`. Each bucket:
amount, invoice count, `share_bps = amount × 10000 // total` (floor;
`null` when total is 0), denominator stated as
`share_denominator_cents`. Disputed outstanding is included in aging and
also subtotalled. Overdue share above policy → `overdue-share-high` warn
(compared exactly by cross-multiplication, not via the floored share).

Lifecycle totals per currency (`aging[cur].lifecycle`, face amounts,
invoices issued ≤ `as_of` only): `paid` / `void` / `written_off`
{invoice_count, amount_cents}, `gross_issued_cents` (face amount of every
issued invoice in the currency, all statuses — the denominator),
`void_written_off_cents` / `_count` / `_share_bps` (floored display,
`null` when gross is 0). Void+written-off share of gross above policy
`void_written_off_share_max_bps` (default 2000) →
`void-written-off-share-high` warn; above twice the policy share → FAIL
(exact cross-multiplied comparison). Huge void/write-off books are
therefore never invisible behind a clean PASS.

Concentration aggregates outstanding **by customer** (invoice splitting
cannot dodge it): top-1/top-3 cents and floored share bps, customer count,
`HHI = Σ(customer_cents²) × 10000 // total²` (0–10000). Findings:
`concentration-top1` FAIL, `concentration-top3` FAIL (only evaluated with
> 3 customers — with ≤ 3 the top-3 share is trivially 100%),
`hhi-high` warn. All threshold comparisons are exact (cross-multiplied),
including HHI: a true HHI of 3500.93 displays floored as 3500 but still
trips `hhi_max` 3500.

DSO per currency: only with a `period_sales` entry and sales > 0:
`dso_days_x100 = outstanding × period_days × 100 // period_credit_sales`
(floor to 0.01 day), reported as `dso_days` string with formula and
inputs. Otherwise `computable: false` with reason. `dso-high` warn when
policy `max_dso_days` is set and exceeded — compared exactly
(`outstanding × period_days > max_dso_days × sales`), so a true DSO of
30.001 days displays 30.00 but still trips a 30-day policy. No countback
variant is offered; there is exactly one labelled formula.

## 4. Promises and forecast

Broken promise: promise date < `as_of` (due today is not broken), money
still outstanding at `as_of`, and payments allocated to the invoice with
date **on/after** the promise date do not cover it (paying on the promise
date counts). Settled by any means — paid in full before the promise
date, or settled by credit note after it — means outstanding is 0 and the
promise is never broken. Coverage is sequential: promises in (date, id)
order each consume eligible payments first, so one payment cannot cover
two promises; the shortfall cents are reported. Partial credit notes do
not cover a promise (a promise is to *pay*); only full settlement clears
it via the outstanding-0 rule. Void/written-off and future-issued
invoices never accrue broken promises. Promise amount > invoice amount,
or promises due today/later totalling > outstanding:
`promise-exceeds-outstanding` warn; forecast caps.

Forecast weeks: week *w* (1-based) covers `as_of + 7(w−1) + 1 … as_of + 7w`
inclusive; `forecast_weeks` from policy (default 8, hard cap 26). Per
currency, per week: `scheduled_cents` + `expected_overdue_cents` =
`total_cents`; plus `unscheduled_cents` and `beyond_horizon_cents`.
Per open, non-disputed invoice, in order:
1. Promises due today or later (date ≥ `as_of`, sorted) take
   `min(remaining, promise)` into the promise date's week — a promise due
   today is scheduled cash in week 1, neither broken nor invisible — or
   beyond-horizon.
2. Remaining not-yet-due (days overdue ≤ 0; due today counts as week 1)
   is scheduled in full at its due week (or beyond-horizon).
3. Remaining overdue: with user `collection_rates_bps` (all five overdue
   buckets required, each int 0–10000, else input error; increasing with
   age → `collection-rates-nonmonotonic` warn), expected =
   `remaining × rate_bps // 10000` (floor per invoice) lands at the bucket
   lag week — d1_30→1, d31_60→2, d61_90→3, d91_180→4, d181_plus→6 — or
   beyond-horizon if the horizon is shorter; the rest is unscheduled.
   Without rates, all remaining overdue is unscheduled and labelled
   "no rates invented".
Disputed outstanding is entirely unscheduled (frozen). Invariant:
scheduled + expected + unscheduled + beyond = outstanding, per currency,
and no invoice contributes more than its outstanding. The forecast
currency set is identical to aging/concentration/DSO/chase: currencies
with zero outstanding (or only period sales) appear with zero weeks.

## 5. Chase plan (per currency)

Candidates: outstanding > 0, not disputed, and (days overdue ≥ 1 or a
broken promise — a not-yet-due invoice with a broken promise stays
listed). Balances ≤ `small_balance_threshold_cents` (default 500)
are excluded but reported as count + total. Score =
`outstanding × (10000 + max(0,min(days_overdue,365))×50 + broken×5000) // 10000`
(the overdue weight is floored at 0, so the score can never go negative).
Sort: score desc, outstanding desc, due date asc, invoice id asc; ranks
assigned. Reason codes: `OVERDUE_1_30` / `OVERDUE_31_90` /
`OVERDUE_90_PLUS`, `BROKEN_PROMISE`, `LARGE_BALANCE_10PCT_PLUS`
(≥ 10% of the currency's outstanding, exact comparison). Disputed
invoices are listed separately as frozen. No free-text customer data is
ever echoed; only opaque ids (or hashes when masked).

## 6. Policy and hard floors

Defaults: `max_export_age_days` 7, `forecast_weeks` 8,
`concentration_top1_max_bps` 5000, `concentration_top3_max_bps` 8000,
`hhi_max` 3500, `overdue_share_max_bps` 5000,
`small_balance_threshold_cents` 500, `max_dso_days` null,
`collection_rates_bps` null, `void_written_off_share_max_bps` 2000,
`terms_warn_days` 180.

Hard limits (weakening past them = `policy-weakening` FAIL, non-waivable,
effective value clamped and reported in `policy_effective`):
max_export_age_days ≤ 30, forecast_weeks ≤ 26, top1 ≤ 8000 bps,
top3 ≤ 9500 bps, hhi_max ≤ 7000, overdue_share ≤ 9000 bps,
small_balance_threshold ≤ 1,000,000 cents, max_dso_days ≤ 365,
void_written_off_share_max_bps ≤ 4000, terms_warn_days ≤ 365.
Collection rates > 10000 bps are an input error, not a clamp. Every text
report discloses the effective thresholds on a `policy:` line, so a
policy sitting at its hard limit is visible, never silent.

Stale export: age = `as_of − exported_at`; age > max → `stale-export`
warn, age > `max(2×max, max+1)` → FAIL (max=7: warn >7, fail >14;
max=0 means same-day only: age 1 warns, age ≥ 2 fails);
`exported_at` after `as_of` → `future-export` warn.

## 7. Waivers

{`id` unique, `finding_code`, `scope_type` ∈ invoice/customer/currency/
global, `scope_id` (required except global; currency code for currency
scope), `requester`, `approver`, `reason_code` ∈ {`customer_agreement`,
`known_dispute_resolution`, `seasonal_terms`, `data_migration`,
`executive_approval`}, `expires_on`}. Waivers apply in canonical order
(finding_code, scope_type, scope_id, waiver id), so the order of waivers
in the export cannot change the outcome — matching the order-insensitive
fingerprint. Invalid waivers never apply and are
findings themselves: unknown code, non-waivable code, approver =
requester **after case/separator normalization** (`alice` vs `Alice`,
`alice-1` vs `alice_1` are self-approval), or expiry more than 366 days
after `as_of` → `invalid-waiver` FAIL; `expires_on ≤ as_of` →
`expired-waiver` warn; matching no unwaived finding → `unmatched-waiver`
warn. Non-waivable codes: `status-mismatch`, `overpayment`,
`void-with-payments`, `written-off-with-payments`,
`future-dated-payment`, `future-dated-credit-note`,
`credit-exceeds-invoice`, `due-before-issue`, `terms-due-mismatch`,
`payment-before-issue`, `credit-before-issue`, `policy-weakening`,
`invalid-waiver`. Waived findings remain in the report with `waived_by`.

## 8. Verdict, exit codes, commands

`check`: FAIL (3) if any unwaived FAIL finding; else PASS_WITH_WARNINGS
(2) if any unwaived warning **or any waived finding**; else PASS (0).
Input error → 1 for every command, with errors on stderr (JSON with
`--json`), never a PASS. CLI usage errors also exit 1, never 2 (2 means
PASS_WITH_WARNINGS). Deeply nested JSON is a clean input error (exit 1),
never a traceback. `aging` / `forecast` / `chase` print that
section and exit 0 on success — display commands whose exit code does not
encode the verdict — but their output always carries the verdict +
findings summary (text header line; JSON wrapper
`{verdict, exit_code, findings_summary, section}`), so a section is never
caveat-free. `validate`
is schema-only (findings do not affect it). `fingerprint` prints the
SHA-256 of the canonicalized input (keys sorted, lists sorted by their
canonical JSON), stable under key/list reordering, sensitive to any value
change; it validates first. JSON output uses sorted keys and stable
finding order (code, currency, customer, invoice, message).

`--masked` (report commands only; on `fingerprint`/`validate` it is an
input error, never silently ignored) requires `--salt` or env
`INVOICE_GUARD_SALT` — unsalted hashes are refused because opaque ids are
low-entropy and reversible. **Every** id-shaped value is replaced:
customer/invoice ids become `cust-<10 hex>` / `inv-<10 hex>`, waiver ids
in `waived_by` become `waiver-<10 hex>`, payment/credit-note ids in
`unallocated_remainder` (and any other `id`/`*_id` field) become
`id-<10 hex>`, all of `sha256(salt + ":" + id)`; finding
messages are replaced by their code (messages may embed ids). Input
errors under `--masked` are scrubbed to a generic code + error count —
raw ids, unknown keys, and duplicate ids from the input are never echoed.
The salt is never stored or printed.

`--bucket-amounts` (with `--masked`) floors amounts to a multiple of
10000 cents and derives consistent values from the bucketed components:
forecast week `total_cents` = bucketed scheduled + bucketed expected;
aging total = sum of bucketed buckets; overdue = sum of bucketed overdue
buckets; bucket/overdue/top-1/top-3/void-written-off shares recomputed
from bucketed amounts; concentration and DSO outstanding set to the
bucketed aging total; chase `score` floored to the same 10000 granularity
(so score + days_overdue + broken_promises cannot recover the exact
balance); DSO floored to whole days; HHI floored to the nearest 500.
Subset subtotals (disputed, top-1/top-3, small balances) are capped at
the bucketed total. Policy thresholds in `policy_effective` are **not**
bucketed — they are policy, not balances, and bucketing them would
misrepresent the gate. Sums of independently floored components can
differ from a floored grand total by less than 10000 cents per component;
that coarseness is the point of bucketing.

## 9. Limitations

One snapshot: payments/disputes/renames absent from the export are
invisible. Near-duplicate detection catches case/separator variants only;
a wholly renamed customer cannot be detected offline. Collection rates
and promises are user assumptions, weighted and audited, not validated
for realism. No late fees, interest, tax, FX conversion, reminder
sending, or accounting-system integration. Amounts are cents of the
stated currency; sub-cent or non-decimal currencies must be scaled by
the exporter consistently.
