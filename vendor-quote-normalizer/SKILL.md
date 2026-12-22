---
name: vendor-quote-normalizer
description: Compare vendor quotes for the same requirements over a common cost horizon. Separate confirmed costs, missing taxes and fees, credits, exclusions and exit terms before recommending a shortlist. Does not purchase or negotiate.
---

# Vendor Quote Normalizer

Use when a headline price does not tell you which vendor covers the job. The output supports a choice; it is not authority to contact a vendor or commit money.

1. Freeze a comparison basis: quantities, required features/service level, site or market, cost horizon, currency and tax basis. Record the quote version, date and expiry. Mark alternative quantities or currencies as separate scenarios unless a sourced conversion or pricing rule makes them comparable.
2. Read each quote line by line. Separate upfront, recurring, metered, required add-on and one-time credit amounts. Include freight, required labor and tax in the agreed basis; distinguish confirmed zero from no quote. Write down what "included" covers, any usage cap, and the term during which a discount applies.
3. Verify required coverage, commercial terms and current eligibility. Capture minimum commitment, renewal rate or notice, exit fees and implementation dependencies separately. If an upfront price only applies with purchase of a longer term, reflect the actual obligation; do not compare the first month alone. Do not assume a tax or an exchange rate.
4. Price a complete uniform scenario. For missing cash amounts, return the known subtotal plus the missing items, not a total. Do not recommend an incomplete or requirement-failing quote as the cheapest conforming choice. Expired or otherwise unavailable offers are historical, not actionable.
5. Report the leading comparable choice, unresolved costs or coverage, and the smallest clarification that could change the decision. Keep non-price tradeoffs visible.

Output: `Vendor | source/version | as of | coverage | in-horizon total or known subtotal | taxes/fees | commitment/exit | gaps | recommendation`.

## Optional local calculator

Use [example JSON](examples/quotes.json) with the standard-library Python 3.9+ checker: `python3 scripts/compare_quotes.py examples/quotes.json`. Supply finalized, in-horizon amounts for the same currency and scope. Use this checker only for currencies or scenarios reported to at most two decimal places. Use decimal strings, including `"0.00"` when confirmed zero, and `null` for unknowns. A negative one-time adjustment is represented as a positive credit amount. `line_items` carry total amounts across the horizon, not rates. Set `scope_matches`, `currency_matches` and `terms_verified` only after checking the evidence; the latter covers current validity and actual commercial obligation. Add any unresolved assumptions to `gaps`. The checker only sorts complete supplied figures. It does not verify sources, currency, dates, quote semantics or tax rules.
Run `python3 -m unittest discover -s tests` from this skill folder. Exit 0 means a report was produced, even if no quote is comparable; exit 2 means invalid input or an unreadable file.

See [worked checks](examples/scenarios.md) for annual pricing, unknown costs and exclusions.
