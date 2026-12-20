# Discount & Margin Pricing Guard — protocol

This document is the contract: input schema, deterministic pricing math,
finding codes with severities and waivability, policy defaults and hard
limits, waiver rules, masking, fingerprint, exit codes, and limits.
The tool is read-only, offline, stdlib-only (Python 3.10+), and writes
nothing; all output is stdout (errors to stderr).

## 1. Input schema

One JSON object. Duplicate JSON keys anywhere are rejected. Unknown keys
at any level are rejected. Optional fields must be omitted when absent —
`null` (or any wrong type, e.g. `"policy": false/0/null`,
`"promotion_ids": null`, `"senior_approver_ids": null`,
`"approval": null`) is an input error, never a silent default. Hostile
JSON (integer literals beyond the parser digit limit, extreme nesting)
is a clean input error with no traceback, so `--masked` scrubbing cannot
be bypassed. Secret-like keys (`password`, `secret`,
`token`, `api_key`, `private_key`, `credential`, `auth`, case-insensitive)
are rejected with a dedicated message.

| Key | Type | Required | Notes |
|---|---|---|---|
| `schema_version` | int | yes | must be exactly `1` |
| `as_of` | ISO date | yes | audit date; datetimes rejected |
| `price_book_updated_at` | ISO date | yes | freshness gate input |
| `products` | array | yes | ≤ 5,000 |
| `promotions` | array | yes | ≤ 5,000 |
| `quotes` | array | yes | ≤ 10,000 |
| `policy` | object | no | see §5 |
| `waivers` | array | no | ≤ 5,000, see §6 |

**Ids** (`id`, `customer_id`, `requester_id`, `approver_id`, `channel`,
product/promotion references) must match
`^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$` — opaque ids only; emails and spaces
are rejected. Format-only: a name-shaped token passes, so exporters must
use genuinely opaque ids.

**Dates** are `YYYY-MM-DD` real calendar dates, years 2000–2100.
**Currencies** are uppercase 3-letter codes (`USD`, `EUR`). **Money** is
integer cents, `0 .. 10^15`; floats, strings, and bools are rejected
wherever an integer is required. **Percentages** are integer basis points
(bps), `0 .. 10000` unless a policy range says otherwise.

### Product

```json
{"id": "prod-a", "cost_cents": 4000, "cost_currency": "USD",
 "prices": [{"channel": "web", "currency": "USD", "list_price_cents": 10000,
             "tiers": [{"min_qty": 1, "unit_price_cents": 10000},
                       {"min_qty": 10, "unit_price_cents": 9000}],
             "tax_inclusive": false, "tax_bps": 1000,
             "declared_net_cents": 10000, "declared_gross_cents": 11000}]}
```

- At least one price; `(channel, currency)` pairs are unique per product.
- `tiers` (optional, ≤ 50): `min_qty` strictly increasing — duplicate or
  unsorted thresholds are **input errors** (rejected, not silently sorted).
- Tax fields are all optional; see §4.9.

### Promotion

```json
{"id": "promo-10", "kind": "percent", "value_bps": 1000,
 "starts_on": "2026-01-01", "ends_on": "2026-12-31", "stackable": true,
 "eligible_product_ids": ["prod-a"], "eligible_channels": ["web"],
 "eligible_currencies": ["USD"], "max_redemptions": 100,
 "prior_redemptions": 3, "min_subtotal_cents": 50000,
 "min_subtotal_currency": "USD"}
```

- `kind: "percent"` requires `value_bps` and forbids
  `amount_cents`/`currency`; `kind: "fixed"` requires `amount_cents` +
  `currency` and forbids `value_bps`. Fixed amounts are **per unit**.
- `ends_on >= starts_on` or input error.
- Eligibility lists: absent means "all"; a present list restricts
  (`null` is rejected). References to unknown products/channels/
  currencies are `promo-eligible-unknown-*` warnings (§4.4).
- `min_subtotal_cents` and `min_subtotal_currency` appear together or
  not at all.

### Quote

```json
{"id": "quote-1", "customer_id": "cust-a", "date": "2026-12-15",
 "channel": "web", "currency": "USD", "requester_id": "rep-1",
 "approval": {"approver_id": "mgr-1", "approved_on": "2026-12-14",
              "expires_on": "2027-01-31"},
 "lines": [{"product_id": "prod-a", "quantity": 10,
            "promotion_ids": ["promo-10"],
            "declared_effective_unit_price_cents": 8100,
            "declared_line_total_cents": 81000}]}
```

- At least one line; ≤ 200 lines/quote; ≤ 20 promotions/line, no
  duplicates within a line; `quantity` is `1 .. 1,000,000`.
- `approval` is optional (omit it when there is none; `null` is
  rejected).
- Declared effective price / line total are optional; when present they
  are cross-checked exactly.

### Structural integrity = input error (exit 1, no verdict)

Duplicate product/promotion/quote/waiver ids; a line referencing an
unknown product or promotion; a product with no price for the quote's
`channel` + `currency` (unknown channel or currency mismatch — the tool
cannot price the line honestly); duplicate `(channel, currency)` prices;
duplicate/unsorted tier thresholds. Everything else that is wrong with
the *pricing* is a finding (§4), not an input error.

## 2. Deterministic effective price

Per quote line, per unit, in this exact order:

1. **Tier unit price**: the tier with the highest `min_qty <= quantity`;
   if no tier applies (no tiers, or quantity below the first tier), the
   list price.
2. **Percent promotions** in the order declared in `promotion_ids`: each
   step subtracts `floor(price * value_bps / 10000)`, floored at 0.
3. **Fixed promotions** in declared order: subtract `amount_cents`
   (per unit), floored at 0 after each step.

Rounding is **floor, per step** — e.g. 10% off 9,999 cents subtracts
`floor(999.9) = 999`, giving 9,000. Line total = effective unit price ×
quantity (no further rounding). Invalid-but-applied promotions (expired,
ineligible) still count in the recomputation, because that is what the
customer would be charged; validity is flagged separately. The one
exception is a fixed promotion whose currency differs from the quote
currency: it is **not applied** (amounts are never converted) and is
flagged `promo-ineligible-currency`.

Derived quantities (all integer math):

- Margin bps = `(effective - cost) * 10000 // effective` (floor division;
  negative margins floor toward −∞). Not computable when cost is 0 or
  effective is 0 with zero cost, or when cost currency ≠ quote currency.
- Line/quote discount bps = `(list_total - effective_total) * 10000 //
  list_total`; not computable when list total is 0.
- **Reported bps are floored; threshold decisions are exact.** Discount
  cap, approval, senior, margin, and parity comparisons are
  cross-multiplied integer comparisons with no floored-bps slack:
  discount exceeds `T` bps iff `discount_cents * 10000 > T * list_cents`;
  margin is below `M` bps iff `(price - cost) * 10000 < M * price`;
  parity spread exceeds `T` bps iff `(hi - lo) * 10000 > T * lo`.
  Exactly at a threshold does not exceed it, and a reported (floored)
  bps equal to the threshold can still be a finding when the exact
  value crosses it.
- Minimum price for a margin floor = smallest `p` with margin ≥ policy:
  `ceil(cost * 10000 / (10000 - min_margin_bps))`. Used for money at risk.
- Money at risk: below cost → `(cost - effective) * quantity`;
  below min margin → `(min_price_for_margin - effective) * quantity`;
  tier cliff → `total_before - total_at`. Product-level price-point
  findings (§4.1) carry the per-unit shortfall (no quantity is known)
  and are not added into per-currency quote totals. Always per
  currency, never summed across currencies.

## 3. Verdict and exit codes

| Verdict | Meaning | `check` exit |
|---|---|---|
| `PASS` | no findings | 0 |
| `PASS_WITH_WARNINGS` | warnings and/or waived findings only | 2 |
| `FAIL` | ≥ 1 unwaived FAIL finding | 3 |
| — | input/gate error (incl. CLI usage errors) | 1 |

`report` prints the same report (verdict included) but exits 0 unless the
input is malformed. `validate` and `validate-template` check schema only
(exit 0/1). `fingerprint` prints the canonical hash (exit 0/1).
`--json` is available on `check`/`report`; JSON keys are sorted and the
output is deterministic for a given input.

## 4. Findings

Subjects: line findings use `quote_id/product_id`, promotion-on-line
findings `quote_id/product_id/promo_id`, price findings
`product_id/channel/currency`, tier price-point findings
`product_id/channel/currency/tier-<min_qty>`, parity
`product_id/currency`, quote findings the quote id, promotion-cap and
catalog-hygiene findings the promotion id, policy findings `policy`,
freshness `price_book`. Waivers match code + subject exactly (§6).
Reports state honest denominators (below-cost lines `x/y` per currency,
price points below-cost / below-min-margin / margin-not-computable over
price points checked, parity pairs flagged/checked, tax entries
checked).

### 4.1 Margin and discount (per line and per price point)

| Code | Severity | Waivable | Rule |
|---|---|---|---|
| `below-cost` | FAIL | **no** | effective < cost (same currency); also every list price and tier price < cost, quoted or not |
| `below-min-margin` | FAIL | yes | exact margin < policy `min_margin_bps`, per line and per list/tier price point |
| `margin-not-computable` | WARN | yes | cost 0, or cost currency ≠ quote/price currency |
| `discount-over-cap` | FAIL | yes | exact line discount > `max_total_discount_bps` |
| `effective-price-mismatch` | FAIL | **no** | declared effective ≠ recomputed |
| `line-total-mismatch` | FAIL | **no** | declared line total ≠ effective × qty |

Product-level checks run on every price entry: the list price (subject
`product/channel/currency`) and each tier price (subject
`product/channel/currency/tier-<min_qty>`) against cost when the cost
currency matches the price currency. `below-min-margin` waivers scope to
exactly one such subject. When margin is not computable for a price
entry, one warning covers the entry and the not-computable denominator
counts all its price points. Denominators:
`price_points_checked` (list + tier points),
`price_points_below_cost`, `price_points_below_min_margin`,
`price_points_margin_not_computable`.

### 4.2 Policy weakening

`policy-weakening` (FAIL, non-waivable): an export policy value weaker
than its built-in hard limit (§5); the effective value is clamped to the
limit and the attempt is reported, never silently accepted.

`policy-incoherent` (FAIL, non-waivable): effective
`senior_approval_above_bps` < `approval_required_above_bps`. Approval
tiers must be ordered; the finding fires whether or not senior approvers
are configured, and the senior check itself is applied independently of
the approval threshold regardless (§4.3).

### 4.3 Approvals (per quote, on quote-level discount bps)

| Code | Severity | Waivable | Rule |
|---|---|---|---|
| `missing-approval` | FAIL | yes | exact discount > approval threshold, no approval |
| `senior-approval-required` | FAIL | yes | exact discount > senior threshold and (no approval, or approver not in `senior_approver_ids`); only when that list is non-empty, and independent of the approval threshold |
| `self-approval` | FAIL | **no** | approver == requester after lowercasing and stripping non-alphanumerics |
| `approval-expired` | FAIL | yes | `expires_on` < quote date |
| `approval-after-quote` | FAIL | yes | `approved_on` > quote date |

Exactly at a threshold needs no (senior) approval: thresholds are
"strictly above" (exact comparison, §2). The two tiers are independent:
crossing only the senior threshold still requires a senior approver, and
with no approval at all both findings fire when both thresholds are
crossed. Approval integrity findings (self/expired/after) are checked
whenever an approval is recorded, even below the threshold.

### 4.4 Promotions (per line application, plus redemption cap)

| Code | Severity | Rule |
|---|---|---|
| `promo-expired` | FAIL | quote date > `ends_on` |
| `promo-not-started` | FAIL | quote date < `starts_on` |
| `promo-ineligible-product` | FAIL | product not in `eligible_product_ids` |
| `promo-ineligible-channel` | FAIL | channel not in `eligible_channels` |
| `promo-ineligible-currency` | FAIL | currency not eligible, or fixed promo currency ≠ quote currency |
| `promo-not-stackable` | FAIL | non-stackable promo combined with ≥ 1 other on the line |
| `promo-min-subtotal-not-met` | FAIL | pre-promotion quote subtotal (tier prices × quantities, all lines) < `min_subtotal_cents`, or min-subtotal currency ≠ quote currency (unverifiable) |
| `promo-redemptions-exceeded` | FAIL | `prior_redemptions` + line uses in quotes > `max_redemptions` |

All promotion findings are waivable. Boundary dates are inclusive: a
promotion ending on the quote date is still valid. Catalog hygiene
(warnings, subject = promotion id): `promo-eligible-unknown-product` /
`-channel` / `-currency` when an eligibility list references a product,
channel, or currency with no price in the export, and
`promo-unused-expired` when a promotion ended before `as_of` and no
quote uses it.

### 4.5 Quantity tiers (per price entry)

| Code | Severity | Rule |
|---|---|---|
| `tier-price-increase` | FAIL | unit price rises vs previous tier |
| `tier-above-list` | FAIL | tier unit price > list price |
| `tier-total-cliff` | WARN | `min_qty * unit < (min_qty - 1) * prev_unit`, including the list-price → first-tier boundary (`prev_unit` = list price when the first tier starts above qty 1) |
| `tier-gap` | WARN | first tier `min_qty > 1` (smaller quantities use list) |

### 4.6 Channel parity

`channel-parity` (WARN, waivable): for each product+currency, every pair
of channels is compared; reported spread = `(hi - lo) * 10000 // lo` bps
(a zero vs non-zero pair spreads 10,000 bps). The decision is the exact
comparison `(hi - lo) * 10000 > tolerance * lo` (§2). Denominator = comparable
pairs, stated in the report. Different currencies are never compared.

### 4.7 Freshness and emptiness

| Code | Severity | Rule |
|---|---|---|
| `stale-price-book` | WARN / FAIL | age > `max_price_book_age_days` warns; age > `max(2*max, max+1)` fails (so max=0: age 1 warns, age ≥ 2 fails) |
| `future-price-book` | FAIL | `price_book_updated_at` > `as_of` |
| `future-quote` | WARN | quote date > `as_of` |
| `stale-quote` | WARN | `as_of` − quote date > `max_quote_age_days` (promotion/approval validity is quote-date-relative, so long-pending quotes are surfaced explicitly) |
| `zero-price` | WARN | list price is 0 cents |
| `empty-export` | WARN | no products and no quotes |

### 4.8 Waiver-integrity findings

`waiver-expired`, `waiver-invalid`, `waiver-unused` (all WARN,
non-waivable): see §6.

### 4.9 Tax consistency (per price entry)

Checked only when tax fields are supplied; absent = not checked (counted
in `tax_entries_checked`), never assumed.

- Partial fields (missing `tax_inclusive` or `tax_bps`, or neither
  declared amount) → `tax-incomplete` WARN.
- Complete: if `tax_inclusive`, gross = list price and
  `net = floor(gross * 10000 / (10000 + tax_bps))`; else net = list price
  and `gross = net + floor(net * tax_bps / 10000)`. A declared net/gross
  that disagrees → `tax-inconsistent` FAIL (waivable).

## 5. Policy

| Key | Default | Hard limit | Weakening direction |
|---|---|---|---|
| `min_margin_bps` | 1000 | floor 500 | lower |
| `max_total_discount_bps` | 4000 | cap 7000 | higher |
| `approval_required_above_bps` | 1500 | cap 4000 | higher |
| `senior_approval_above_bps` | 3000 | cap 6000 | higher |
| `channel_parity_tolerance_bps` | 500 | cap 2000 | higher |
| `max_price_book_age_days` | 30 | cap 90 | higher |
| `max_quote_age_days` | 30 | cap 90 | higher |
| `senior_approver_ids` | `[]` | — | empty = senior tier not configured |

Values must be integers in sane ranges (bps keys `0..10000`,
`min_margin_bps` `0..9000`, ages `0..3650`) or the export is an input
error. The effective (clamped) policy is printed in every report.
Effective `senior_approval_above_bps` below
`approval_required_above_bps` is `policy-incoherent` (§4.2).

## 6. Waivers

```json
{"id": "waiver-1", "code": "below-min-margin",
 "subject_id": "quote-1/prod-a", "requester_id": "rep-1",
 "approver_id": "mgr-1", "reason_code": "clearance",
 "expires_on": "2027-02-01"}
```

- Exact scope: finding code + subject id must match exactly; a waiver
  covers all findings with that code+subject. `subject_id` must be
  slash-joined id components
  (`^[A-Za-z0-9][A-Za-z0-9._-]*(/[A-Za-z0-9][A-Za-z0-9._-]*)*$`, ≤ 200
  chars): whitespace or control characters anywhere are an input error.
- `reason_code` is a fixed enum — `strategic-account`, `clearance`,
  `contract-commitment`, `competitive-match`, `launch-promotion`,
  `documented-exception` — no free text (unknown code/reason = input
  error).
- Approver must differ from requester (normalized comparison), expiry
  must be after `as_of` and within **180 days** of it.
- A waiver that is self-approved, expired, over-long, targets a
  non-waivable code, or matches no unwaived finding is **not applied**
  and produces a `waiver-invalid` / `waiver-expired` / `waiver-unused`
  warning. Waivers apply in waiver-id order, so export ordering cannot
  change the outcome.
- Non-waivable codes: `below-cost`, `policy-weakening`,
  `policy-incoherent`, `self-approval`, `effective-price-mismatch`,
  `line-total-mismatch`, `waiver-invalid`, `waiver-expired`,
  `waiver-unused`.
- Waived findings stay listed (marked with the waiver id) and the verdict
  is never a clean PASS when any waiver was applied.

## 7. Masked reports

`check --masked` / `report --masked` require a salt (`--salt` or
`DISCOUNT_GUARD_SALT`); unsalted masking is refused (exit 1) and the salt
is never stored or printed. Every component of every user-derived
finding and remediation subject (product, quote, promotion, channel,
currency token, tier token, waiver id) is replaced by
`id-<first 12 hex of SHA-256(salt + NUL + component)>`, consistently, so
the same component pseudonymizes identically across the report while
subject structure (`quote/product/promo`) stays readable. The synthetic
subjects `policy`, `price_book`, and `export` pass through only when
structurally synthetic (flagged on the finding, never matched by
string), so a user id equal to one of those words is masked like any
other. Finding messages are replaced by their code (messages can embed
ids), and input-error and CLI usage-error output is scrubbed to a
generic line — the offending argument is never echoed. Amounts, the
separate currency field, policy, and counts are not masked (a currency
token inside a subject is pseudonymized like any other component).
`--masked` on `validate` / `validate-template` / `fingerprint` is an
error, never silently ignored.

## 8. Fingerprint

`fingerprint` prints the SHA-256 of the canonical JSON (sorted keys,
compact separators) of the normalized model: dates as ISO strings,
products/promotions/quotes/waivers sorted by id, each product's prices
sorted by (channel, currency) and tiers by `min_qty`, eligibility lists
and senior approver ids sorted, quote lines sorted by their canonical
JSON, raw policy values included. Same export → same fingerprint
regardless of key order or the order of those order-insensitive
collections. A line's `promotion_ids` order is preserved exactly and is
never sorted: percent promotions stack in declared order with
floor-per-step rounding, so reordering them is a pricing-relevant change
and changes the fingerprint. Intended for CI change tracking.

## 9. Remediation plan

Every unwaived finding becomes a remediation item with a concrete action,
ordered by severity (FAIL first), then money at risk descending, then
code and subject — the same order as the findings list. Money at risk is
stated with its currency and never summed across currencies.

## 10. Limits

Input ≤ 5 MB; ≤ 5,000 products; ≤ 5,000 promotions; ≤ 10,000 quotes;
≤ 50 prices/product; ≤ 50 tiers/price; ≤ 200 lines/quote; ≤ 20
promotions/line; ≤ 5,000 waivers; amounts ≤ 10^15 cents; quantity
≤ 1,000,000; dates 2000–2100.

## 11. Known limitations (documented, not hidden)

- One snapshot: costs, promotions, approvals, or redemptions the export
  omits are invisible. `prior_redemptions` is trusted as supplied.
- Id format checks cannot detect name-shaped ids; exporters must use
  opaque ids. Customer ids are validated but not otherwise audited.
- The senior-approval tier is inactive when `senior_approver_ids` is
  empty (reported via `senior_approver_count`); an incoherent
  senior-below-approval threshold pair is still flagged.
- Product-level money at risk is a per-unit shortfall, not a forecast of
  units sold; it is excluded from per-currency quote totals.
- Ghost-eligibility and unused-expired promotion warnings judge the
  catalog against this export only; a promotion staged for a product or
  channel not yet exported will warn until it appears.
- Tax checking covers declared net/gross consistency on list prices only;
  it does not compute tax on discounted prices or validate tax rates.
- No FX, shipping, payment fees, or commercial-sense judgment: a
  consistently wrong cost passes if it is inside policy.
