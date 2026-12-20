# Walkthrough — hand-verified arithmetic

Every number below was recomputed by hand and then confirmed by running
the tool. Reproduce with:

```bash
python3 scripts/discount_guard.py check examples/price-book-healthy.json    # exit 0
python3 scripts/discount_guard.py check examples/price-book-unhealthy.json  # exit 3
python3 scripts/discount_guard.py check templates/price-book-template.json  # exit 0
python3 scripts/discount_guard.py fingerprint examples/price-book-healthy.json
# f8be4134a9a04a6ab6c8f1131d697f1fe34b5a4377d2c276dfb48f64f5a38cff
```

## Healthy → PASS (exit 0)

- **quote-1 (USD)**: prod-a, qty 10 → tier unit price 9,000 (min_qty 10).
  Percent promotion promo-10 (1,000 bps): subtract
  `floor(9000 * 1000 / 10000) = 900` → effective **8,100**/unit, line total
  **81,000**, matching the declared values. List total 100,000, discount
  19,000 cents = **1,900 bps**. That exceeds the 1,500 bps approval
  threshold, and a valid approval exists (mgr-1 ≠ rep-1, approved
  2026-12-14, expires 2027-01-31, quote dated 2026-12-15); 1,900 ≤ 3,000
  senior threshold. Margin `(8100-4000)*10000//8100 = 5,061 bps` ≥ 1,000.
- **quote-2 (EUR)**: prod-b, qty 2 × 5,000 = **10,000** list = effective,
  discount 0. EUR is reported separately, never added to USD.
- **Parity**: prod-a USD web 10,000 vs direct 10,200 → spread
  `200*10000//10000 = 200 bps` ≤ 500 tolerance. Pairs flagged **0/1**.
- **Tax**: web price is tax-exclusive at 1,000 bps: gross =
  `10000 + floor(10000*1000/10000) = 11,000`, net 10,000 — matches the
  declared amounts. Tax entries checked: **1**.
- **Freshness**: price book updated 2026-12-18, as_of 2026-12-20 → age
  **2 days** ≤ 30.
- **Price points**: 5 list/tier points checked (prod-a web list + 2 tiers,
  prod-a direct list, prod-b list), 0 below cost, 0 below min margin.
- Verdict **PASS**, 0 findings. Per currency: EUR list/effective 10,000;
  USD list 100,000, effective 81,000, discount 19,000 (1,900 bps),
  below-cost lines 0/1, money at risk 0.

## Unhealthy → FAIL (exit 3), 25 findings: 20 unwaived FAIL, 5 warnings

Policy in the export tries to weaken two hard floors and is clamped:
`min_margin_bps` 100 → **500**, `max_total_discount_bps` 9000 → **7000**
(two `policy-weakening` FAILs). Price book age: 2026-10-01 → 2026-12-20 =
**80 days** > `max(2*30, 31)` → `stale-price-book` FAIL.

**quote-9 line 1 (prod-a, qty 10, web USD)** — the expensive line:

- Tier unit price 6,000 (min_qty 10). Percent promo-old (2,000 bps):
  subtract `floor(6000*2000/10000) = 1,200` → 4,800. Fixed promo-fixed:
  subtract 500 → effective **4,300**/unit, line total **43,000**.
  Declared 9,999 / 99,990 → `effective-price-mismatch` +
  `line-total-mismatch` (both non-waivable).
- Cost is 8,000 → **below cost** by 3,700/unit × 10 = **37,000 cents at
  risk**. The waiver targeting `below-cost` is refused
  (`waiver-invalid` warning) — below cost can never be waived.
- promo-old ended 2026-06-30, quote dated 2026-12-15 → `promo-expired`;
  it is non-stackable yet combined → `promo-not-stackable`;
  `prior_redemptions` 1 + 1 use > `max_redemptions` 1 →
  `promo-redemptions-exceeded`; pre-promotion subtotal is
  `6000*10 + 5000*1 = 65,000` < minimum 999,999 →
  `promo-min-subtotal-not-met`.
- promo-fixed is eligible only for prod-b on channel direct, but is
  applied to prod-a on web → `promo-ineligible-product` +
  `promo-ineligible-channel`.

**quote-9 line 2 (prod-b, qty 1)**: effective 5,000 = list, margin
`(5000-1000)*10000//5000 = 8,000 bps` — clean. Its tier table is not:
unit price rises 5,000 → 5,500 at min_qty 10 (`tier-price-increase`) and
5,500 > list 5,000 (`tier-above-list`).

**Quote level**: list total `10000*10 + 5000 = 105,000`, effective
`43,000 + 5,000 = 48,000`, discount 57,000 = `57000*10000//105000 =
5,428 bps`. Approver `Rep_1` normalizes to the requester `rep-1` →
`self-approval` (non-waivable); approval expired 2026-12-01 <
2026-12-15 → `approval-expired`; 5,428 > 3,000 senior threshold and the
approver is not vp-1 → `senior-approval-required`. (5,428 ≤ clamped
7,000 discount cap, so no `discount-over-cap`.)

**Product level**:

- prod-a price points vs cost 8,000: web list 10,000 and direct list
  13,000 are fine, but tier prices 7,000 (min_qty 5, subject
  `prod-a/web/USD/tier-5`, per-unit shortfall 1,000) and 6,000 (min_qty
  10, `.../tier-10`, shortfall 2,000) are below cost → two more
  non-waivable `below-cost` FAILs. Price points below cost: **2/7**
  (prod-a web list + 2 tiers + direct list, prod-b list + 2 tiers).
- prod-a tiers: first tier starts at qty 5 → `tier-gap` warning; cliff at
  the list→first-tier boundary: `5*7000 = 35,000 < 4*10000 = 40,000` →
  `tier-total-cliff` warning, 5,000 cents at risk; and at min_qty 10:
  `10*6000 = 60,000 < 9*7000 = 63,000` → another `tier-total-cliff`
  warning, 3,000 cents at risk.
- prod-a parity: web 10,000 vs direct 13,000 → spread
  `3000*10000//10000 = 3,000 bps` > 500 → `channel-parity` warning,
  pairs flagged **1/1**.
- prod-a web tax: inclusive at 2,000 bps → net =
  `floor(10000*10000/12000) = 8,333`, declared 9,000 →
  `tax-inconsistent` FAIL. Tax entries checked: **1**.

Totals: USD 1 quote, 2 lines, list 105,000, effective 48,000, discount
57,000 (5,428 bps), below-cost lines **1/2**, below-min-margin lines
0/2, money at risk **37,000 cents** (quote lines; the product-level
per-unit shortfalls of 2,000 + 1,000 are reported on their findings, not
added into the quote total). Verdict **FAIL**, exit 3. The remediation
plan lists the below-cost line first (FAIL + highest money at risk),
then the two below-cost tier prices, the remaining FAILs, then warnings.

## Template → PASS (exit 0)

`templates/price-book-template.json` is the smallest honest export: one
product (cost 4,000, list 10,000, tax-exclusive 1,000 bps with declared
net 10,000 / gross 11,000), one unused promotion, one quote at list
price. Margin `(10000-4000)*10000//10000 = 6,000 bps`, discount 0,
parity pairs 0/0, tax entries checked 1, price points below cost 0/3,
price book age 1 day. Copy it
and replace the example ids/amounts with a real export.

## Masked report

```bash
DISCOUNT_GUARD_SALT=demo python3 scripts/discount_guard.py check --masked \
  examples/price-book-unhealthy.json
```

Same verdict and numbers; every component of every user-derived subject
becomes a salted pseudonym (e.g. `below-cost
id-e661ea4a558a/id-d36fe2b246ce`, tier subject
`id-d36fe2b246ce/id-c1ee7f4f2372/id-043d05113712/id-a705727ee86e`) and
finding messages collapse to their code, so no raw product/quote/
promotion id appears; only the structurally synthetic subjects
(`policy`, `price_book`) stay readable. Without a salt the command
refuses (exit 1).
