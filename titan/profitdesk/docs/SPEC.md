# ProfitDesk - Calculation Specification

## Inputs and assumptions

All money inputs are ILS amounts as charged/paid, including VAT
where VAT is charged. The payment fee percent applies to the gross
(VAT-inclusive) amount charged, as card processors charge it. The
platform monthly fee is spread evenly over the store's monthly
orders. A returned unit is assumed resellable, so its product cost
is recovered; shipping, packaging, payment fee, platform share and
ad spend on a returned order are sunk.

## VAT treatment

- Authorized dealer (osek murshe): divisor = 1 + vat_rate/100
  (1.18 at the default 18%). Net revenue = price / divisor. Every
  VAT-bearing cost is divided by the divisor too, modelling
  reclaimable input VAT. If a cost carries no VAT (for example some
  foreign ad platforms), enter its VAT-inclusive equivalent or treat
  that line as approximate.
- Exempt dealer (osek patur): divisor = 1. Revenue and costs are
  taken at face value; no VAT is extracted or reclaimed.

## Formulas

With `r = returns_percent / 100` and each component rounded to
agorot (0.01 ILS, ROUND_HALF_UP) before summing:

    net_revenue            = round(price / divisor)
    expected_revenue       = round(net_revenue * (1 - r))
    expected_product_cost  = round(round(product_cost / divisor) * (1 - r))
    shipping               = round(shipping_cost / divisor)
    packaging              = round(packaging_cost / divisor)
    payment_fee            = round(price * payment_fee_percent/100 / divisor)
    platform_per_order     = round(round(monthly_fee / monthly_orders) / divisor)
    ad_cost                = round(ad_cost_per_sale / divisor)
    profit_per_order       = expected_revenue - expected_product_cost
                             - shipping - packaging - payment_fee
                             - platform_per_order - ad_cost
    margin_percent         = profit_per_order / expected_revenue * 100
    contribution_before_ads = profit_per_order + ad_cost
    max_ad_spend           = round(contribution_before_ads * divisor)
    min_roas               = price / max_ad_spend   (None if max <= 0)
    actual_roas            = price / ad_cost_per_sale (None if ad = 0)

`max_ad_spend` is gross (as paid), so it compares directly with the
ad cost input; it is negative when the product loses money even with
zero ad spend. ROAS is gross revenue over gross ad spend.

Traffic light: green if margin >= 20%, yellow if margin >= 5%,
otherwise red. Monthly projections multiply per-order figures by
expected monthly units.

## Worked example (hand-verified, covered by tests)

Authorized dealer, price 118.00, product cost 59.00, shipping 11.80,
packaging 5.90, ad cost 11.80, no payment fee, no platform fee, no
returns:

- Net revenue 118 / 1.18 = 100.00; costs 50.00 + 10.00 + 5.00 + 10.00.
- Profit per order = 25.00; margin = 25.00% (green).
- Contribution before ads = 35.00; max ad spend = 35 * 1.18 = 41.30.
- Minimum ROAS = 118 / 41.30 = 2.8571; actual ROAS = 118 / 11.80 = 10.
- Spending exactly 41.30 on ads breaks even (profit 0.00).

Same inputs as an exempt dealer: revenue 118.00, costs
59.00 + 11.80 + 5.90 + 11.80 = 88.50, profit 29.50, margin 25.00%,
max ad spend 41.30.

Returns example (exempt): price 100, product cost 40, shipping 10,
returns 10% gives expected revenue 90, expected product cost 36,
shipping still 10, profit 44.

## Validation rules

- Sale price must be positive; costs and percents must not be
  negative; payment fee percent <= 100; returns percent < 100.
- A platform fee above zero requires at least one monthly order.
- SKU: 1-64 chars of letters, digits, dot, underscore, hyphen.
- Floats and booleans are rejected as numeric inputs; text, int and
  Decimal are accepted. NaN/Infinity are rejected.

## CSV format v1

Optional first line `#profitdesk-settings:{json}` with the store
settings, then a header row (`sku,name,sale_price_incl_vat,
product_cost,shipping_cost,packaging_cost,payment_fee_percent,
returns_percent,ad_cost_per_sale,monthly_units`), then one row per
product. Import validates every row first and writes atomically.
