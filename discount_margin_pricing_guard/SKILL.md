---
name: discount-margin-pricing-guard
description: Audit a price-book and quote JSON export offline before quotes go out or a price book publishes — deterministic effective-price recomputation (quantity tier, then percent promotions in declared order, then fixed promotions, floor per step), margin floor on quote lines and every list/tier price point with non-waivable below-cost findings, max-discount cap and policy hard floors the export cannot weaken, approval tiers with self-approval and expiry checks, promotion validity (dates, eligibility, stackability, redemption caps, min subtotal), quantity-tier sanity including total-price cliffs, channel price parity, exact tax net/gross consistency, stale price-book gate, audited expiring waivers, a prioritized remediation plan with money at risk per currency, and a masked shareable report. Integer cents and basis points only, currencies never mixed or converted, read-only, no API keys, no network.
version: 1.1.0
---

# Discount & Margin Pricing Guard

Use this skill when a business exports its price book (products, costs,
per-channel list prices, quantity tiers, promotions) plus pending quotes,
and needs an honest gate before those quotes go out or the price book
publishes: which lines are secretly below cost once tiers and stacked
coupons land, which discounts never got a real approval, which promotions
are expired or ineligible but still applied, and where the tier table lets
a customer pay less in total by buying more. Pricing tools show the price
you typed; they rarely recompute the price the customer actually gets.
This skill audits one JSON export, offline and read-only. It never connects
to a commerce platform, never changes a price, never converts currencies,
and never writes a file.

## The hard gate: what is never done

- **No verdict on a malformed export.** `check` exit `0` is PASS, `2` is
  PASS_WITH_WARNINGS (including any waived finding — never a clean PASS),
  `3` is FAIL, `1` means the gate itself failed: duplicate JSON keys,
  unknown keys at any level, floats/strings/bools as cents, negative or
  absurd amounts, datetimes instead of ISO dates, secret-like keys,
  email-shaped ids, lowercase currency codes, duplicate product/promotion/
  quote ids, `null` (or any wrong type) for an optional object/array field
  — omit the key instead, `null` is never a silent default — hostile JSON
  (oversized integer literals, extreme nesting) as a clean input error
  with no traceback, quote lines referencing unknown products/promotions, a product
  with no price for the quote's channel+currency (unknown channel or
  currency mismatch), and duplicate or unsorted tier thresholds — all fail
  closed. Ids must match an opaque-id format (`prod-a`, `quote-1`);
  emails/spaces are rejected. That check is format-only — a name-shaped
  token (`JohnSmith`) passes it, so the exporter must use genuinely opaque
  ids; the tool cannot detect names.
- **Money is integer cents, percentages are integer basis points, per
  currency, always.** Every total, discount, and money-at-risk figure is
  computed separately per currency. Nothing is ever summed, converted, or
  netted across currencies; a fixed promotion or a cost in another currency
  is flagged, never converted.
- **The effective price is recomputed, not trusted.** Per quote line, per
  unit: (1) quantity-tier unit price (highest tier with `min_qty <=
  quantity`, else list), (2) percent promotions in the order declared on
  the line, each subtracting `floor(price * value_bps / 10000)`, (3)
  fixed-amount promotions in declared order (per unit), floored at 0 after
  every step. Floor-per-step rounding makes the result reproducible to the
  cent. A declared effective unit price or line total that disagrees is a
  non-waivable FAIL. Invalid-but-applied promotions (expired, ineligible)
  still count in the recomputation — that is what the customer would be
  charged — and their validity is flagged separately; only a
  currency-mismatched fixed promotion is skipped (it cannot be applied
  without conversion) and flagged.
- **Below cost can never be waived — on quote lines and in the price book
  itself.** Effective price below cost is a FAIL with the loss in cents
  (`(cost - effective) * quantity`). Every list price and every tier price
  is also checked against cost, quoted or not (subjects
  `product/channel/currency` and `.../tier-<min_qty>`, per-unit shortfall
  as money at risk, price-point denominators reported), so a below-cost
  price book cannot pass just because no quote touches it yet. Margin is
  `(effective - cost) * 10000 // effective` bps (floored, for reporting);
  below the policy minimum margin is a (waivable, exact-subject) FAIL.
  Cost of 0 or a cost currency different from the price/quote currency
  means margin is *not computable* — reported as a warning with the
  denominator, never treated as infinite or assumed.
- **Threshold comparisons are exact, with no floored-bps slack.** Discount
  cap, approval, senior, margin, and parity decisions use cross-multiplied
  integer comparisons (e.g. `discount_cents * 10000 > cap_bps *
  list_cents`); reported bps are floored and may equal the threshold while
  the exact value exceeds it. Exactly at a threshold does not exceed it.
- **Policy has hard floors.** Export policy may tighten but never weaken
  past built-in limits: `min_margin_bps` floor 500, `max_total_discount_bps`
  cap 7000, `approval_required_above_bps` cap 4000,
  `senior_approval_above_bps` cap 6000, `channel_parity_tolerance_bps` cap
  2000, `max_price_book_age_days` cap 90, `max_quote_age_days` cap 90.
  Attempting to weaken is a non-waivable `policy-weakening` FAIL and the
  value is clamped. A senior threshold below the approval threshold is
  incoherent: non-waivable `policy-incoherent` FAIL. Defaults: margin
  1000, discount cap 4000, approval above 1500, senior above 3000, parity
  tolerance 500, price-book age 30 days, quote age 30 days.
- **Approvals are audited, not assumed, and the two tiers are checked
  independently.** Quote-level discount (list total vs effective total)
  above the approval threshold requires a recorded approval; above the
  senior threshold a listed senior approver is required whether or not
  the approval threshold was crossed (no approval at all above the senior
  threshold is `senior-approval-required`, in addition to
  `missing-approval` when that threshold is also crossed). If
  `policy.senior_approver_ids` is empty the senior tier is not configured
  and is skipped — stated in the report via `senior_approver_count`. Self-approval (requester == approver after
  case/separator normalization, so `rep-1` vs `Rep_1` still counts) is a
  non-waivable FAIL. Expired approvals and approvals dated after the quote
  fail.
- **Promotions must be valid where applied.** Expired or not-yet-started
  on the quote date, applied to an ineligible product/channel/currency,
  a non-stackable promotion combined with others, redemptions
  (`prior_redemptions` + uses in quotes) beyond `max_redemptions`, and a
  pre-promotion quote subtotal below `min_subtotal_cents` are all FAILs.
  Catalog hygiene warns too: eligibility references to unknown
  products/channels/currencies (`promo-eligible-unknown-*`) and expired
  promotions no quote uses (`promo-unused-expired`).
- **Tier tables must make sense.** Unit price rising with quantity or a
  tier above list price fails; a total-price cliff (buying `min_qty` costs
  less in total than `min_qty - 1`, including the list-price to first-tier
  boundary) and a first tier starting above quantity 1 (smaller
  quantities silently fall back to list) warn.
- **Channel parity and tax are checked exactly, or said unchecked.** Same
  product+currency list prices across channels spreading beyond tolerance
  warn, with the comparable-pair denominator stated. Tax is checked only
  when `tax_inclusive`, `tax_bps`, and a declared net or gross amount are
  supplied: exclusive → `gross = net + floor(net * tax_bps / 10000)`;
  inclusive → `net = floor(gross * 10000 / (10000 + tax_bps))`. Partial
  tax fields warn as `tax-incomplete`; absent fields are counted as not
  checked, never assumed.
- **A stale price book — or a stale quote — is a finding.**
  `price_book_updated_at` older than policy max warns, beyond
  `max(2*max, max+1)` days fails; future-dated price books fail and
  future-dated quotes warn. A quote dated more than `max_quote_age_days`
  (default 30) before `as_of` warns as `stale-quote` (promotion/approval
  validity is judged on the quote date, so long-pending quotes can look
  valid on stale terms). An export with no products and no quotes is an
  `empty-export` warning — never a clean PASS.
- **Waivers are audited, expiring, and bounded.** A waiver names a finding
  code and the exact subject id, a requester and a *different* approver
  (normalization applies), a reason code from a fixed enum (no free text),
  and an expiry after `as_of` and within 180 days of it. Expired, over-long,
  self-approved, unused, or non-waivable-target waivers are not applied and
  are themselves warnings. Non-waivable codes: `below-cost`,
  `policy-weakening`, `self-approval`, `effective-price-mismatch`,
  `line-total-mismatch`, `policy-incoherent`, and the waiver-integrity
  codes. Waiver `subject_id` must be slash-joined id components —
  whitespace/control characters anywhere are an input error. Waived findings
  stay listed; the verdict is never clean PASS when a waiver was applied.
- **Shareable reports are masked.** `--masked` replaces every component
  of every user-derived finding/remediation subject (product, quote,
  promotion, channel, currency token, tier, waiver) with salted SHA-256
  pseudonyms (salt from `--salt` or `DISCOUNT_GUARD_SALT`, never stored;
  unsalted masking is refused) — including user ids that collide with the
  synthetic labels `policy`/`price_book`/`export`, which pass through only
  when structurally synthetic (flagged on the finding, never string
  matched). Finding messages are replaced by their code, and input-error
  and CLI usage-error output is scrubbed to a generic line (the offending
  argument is never echoed). The separate currency field stays readable.
  `--masked` on `validate`/`fingerprint` is an error, never silently
  ignored.

## Input schema (summary)

```json
{
  "schema_version": 1,
  "as_of": "2026-12-20",
  "price_book_updated_at": "2026-12-18",
  "products": [{"id": "prod-a", "cost_cents": 4000, "cost_currency": "USD",
    "prices": [{"channel": "web", "currency": "USD",
                "list_price_cents": 10000,
                "tiers": [{"min_qty": 1, "unit_price_cents": 10000},
                          {"min_qty": 10, "unit_price_cents": 9000}],
                "tax_inclusive": false, "tax_bps": 1000,
                "declared_net_cents": 10000,
                "declared_gross_cents": 11000}]}],
  "promotions": [{"id": "promo-10", "kind": "percent", "value_bps": 1000,
                  "starts_on": "2026-01-01", "ends_on": "2026-12-31",
                  "stackable": true}],
  "quotes": [{"id": "quote-1", "customer_id": "cust-a",
              "date": "2026-12-15", "channel": "web", "currency": "USD",
              "requester_id": "rep-1",
              "approval": {"approver_id": "mgr-1",
                           "approved_on": "2026-12-14",
                           "expires_on": "2027-01-31"},
              "lines": [{"product_id": "prod-a", "quantity": 10,
                         "promotion_ids": ["promo-10"],
                         "declared_effective_unit_price_cents": 8100,
                         "declared_line_total_cents": 81000}]}],
  "policy": {"senior_approver_ids": ["vp-1"]},
  "waivers": []
}
```

Full rules, finding codes, severities, policy defaults/hard limits, and
edge cases: `docs/protocol.md`. A ready template that passes cleanly is in
`templates/price-book-template.json`; CI wiring in
`templates/ci-workflow.yml`.

## Commands

```bash
python3 scripts/discount_guard.py check    price-book.json          # gate + full report
python3 scripts/discount_guard.py check    --json price-book.json   # deterministic JSON
python3 scripts/discount_guard.py report   price-book.json          # report, exit 0 unless input error
python3 scripts/discount_guard.py validate price-book.json          # schema only
python3 scripts/discount_guard.py validate-template price-book.json # schema only (alias)
python3 scripts/discount_guard.py fingerprint price-book.json       # canonical SHA-256 for CI
python3 scripts/discount_guard.py check --masked price-book.json    # salt via DISCOUNT_GUARD_SALT
```

Exit codes: `check` → 0 PASS, 2 PASS_WITH_WARNINGS, 3 FAIL, 1 input error
(including CLI usage errors — never 2). `report`/`validate`/
`validate-template`/`fingerprint` → 0 on success, 1 on input error; the
report always carries the verdict even though its exit code does not
encode it. Stdout only; the tool never writes files, never touches the
network, and needs no API keys (stdlib only, Python 3.10+).

## Worked numbers

`examples/price-book-healthy.json` → PASS: USD list 100,000, effective
81,000 cents (tier 9,000 at qty 10, then 10% promotion → 8,100/unit),
discount 1,900 bps with a valid approval, EUR kept strictly separate
(10,000 list = 10,000 effective), parity pairs flagged 0/1, tax entries
checked 1.

`examples/price-book-unhealthy.json` → FAIL: 25 findings (20 unwaived
FAIL, 5 warnings), USD list 105,000 vs effective 48,000 cents (5,428 bps
discount), 1/2 lines below cost with 37,000 cents at risk plus 2/7 price
points (the 7,000 and 6,000 tier prices vs 8,000 cost) below cost, policy
weakening clamped (margin 100→500, discount cap 9000→7000), self-approval,
expired promotion and approval, non-stackable stack, redemption cap
exceeded, tax net 9,000 declared vs 8,333 recomputed, two tier cliffs
(list-to-first-tier and tier-to-tier) and parity spread 3,000 bps, stale
price book (80 days), and a waiver against below-cost correctly refused.
Full hand-verified arithmetic: `examples/walkthrough.md`.

## Limits (documented, not hidden)

Input ≤ 5 MB, ≤ 5,000 products, ≤ 5,000 promotions, ≤ 10,000 quotes,
≤ 200 lines/quote, ≤ 20 promotions/line, ≤ 50 tiers/price, amounts
≤ 10^15 cents, quantity ≤ 1,000,000, dates 2000–2100. The tool audits one
export snapshot; it cannot see costs, promotions, or approvals the export
omits, and it does not judge whether a cost or list price is commercially
sensible — only whether the export is internally consistent and inside
policy. It computes no FX, no shipping, and no tax beyond the declared
net/gross consistency check. The fingerprint canonicalizes
order-insensitive collections (prices, eligibility lists, senior
approvers, quote lines) but preserves `promotion_ids` order, which is
semantically meaningful for stacking. Product-level money at risk is the
per-unit shortfall and is not added into per-currency quote totals.
