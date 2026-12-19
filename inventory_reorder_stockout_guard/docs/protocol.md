# Protocol: schema, formulas, severities

## Input file

```json
{
  "policy": { "...": "optional, see Policy" },
  "items": [ { "...": "one object per SKU" } ]
}
```

Unknown keys anywhere are an input error (exit 1). The gate fails
closed: it never guesses at a misspelled field.

### Item fields

Required:

| Field | Type | Meaning |
|---|---|---|
| `sku` | string | Unique, case-insensitive |
| `name` | string | Human label |
| `currency` | string | 3-letter uppercase code |
| `unit_cost_cents` | int >= 0 | Cost per unit, integer cents |
| `on_hand` | int >= 0 | Physical units |
| `reserved` | int >= 0 | Allocated to orders; must be <= on_hand |
| `daily_demand_mean` | number >= 0 | Average units sold per day |
| `daily_demand_stddev` | number >= 0 | Stddev of daily demand |
| `demand_history_days` | int >= 0 | Days of sales behind the estimate |
| `lead_time_days` | int >= 0 | Supplier lead time, days |
| `lead_time_stddev_days` | number >= 0 | Stddev of lead time |
| `pack_size` | int >= 1 | Orders round up to a multiple |
| `min_order_qty` | int >= 0 | Supplier minimum order quantity |

Optional: `supplier`, `owner` (strings), `status`
(`active`|`discontinued`, default active), `criticality`
(`low`|`normal`|`high`|`critical`, default normal),
`review_period_days` (int >= 0, overrides policy), `max_stock`
(int >= 0, shelf/storage cap on inventory position),
`last_sale_date` (ISO date, not after as-of),
`incoming` (list of `{qty, eta_date}`, qty >= 1),
`lots` (list of `{lot_id, qty, expiry_date}`; when present, lot
quantities must sum exactly to `on_hand`).

### Policy fields (defaults)

| Field | Default | Notes |
|---|---|---|
| `service_level_percent` | 95 | Must be > 50 and < 100 |
| `review_period_days` | 7 | Order review cadence |
| `max_cover_days` | 90 | Overstock threshold |
| `expiry_waste_warn_percent` | 10 | Of unreserved, unexpired stock |
| `expiry_waste_break_percent` | 25 | Must be >= warn percent |
| `dead_stock_days` | 180 | No-sale threshold |
| `min_demand_history_days` | 14 | Demand-data trust floor |
| `budget_cents_by_currency` | {} | Per-currency order budget |

## Formulas

Notation: `mu` daily demand mean, `sd` daily demand stddev, `L` lead
time days, `lead_sd` lead-time stddev, `R` review period,
`z = NormalDist().inv_cdf(service_level_percent / 100)`.

- `available = max(0, on_hand - reserved - expired_lot_qty)`
- `inventory_position = available + sum(non-overdue incoming qty)`;
  overdue deliveries are excluded everywhere except the
  `overdue-incoming` warning and discontinued-item checks
- `ROP = ceil(mu*L + z*sqrt(L*sd^2 + mu^2*lead_sd^2))`
- `safety_stock = ceil(z*sqrt((L+R)*sd^2 + mu^2*lead_sd^2))`
- `order_up_to S = ceil(mu*(L+R) + z*sqrt((L+R)*sd^2 + mu^2*lead_sd^2))`
- `cover_days = available / mu` (null when mu = 0)
- Projected stockout: simulate demand at `mu`/day against available
  stock, adding each non-overdue delivery on its ETA; the first
  moment stock reaches zero is the exhaustion point, and the stockout
  date is `as_of + floor(exhaustion_days)` (null when mu = 0 or
  exhaustion is beyond a 100-year horizon). Overdue deliveries are
  excluded — they have not arrived. Slack before each delivery is
  tracked; under one day warns as `incoming-arrives-at-stockout`.
- Order trigger (active items, mu > 0), any of: position <= ROP;
  projected inventory position at the next review (position -
  mu*review) <= ROP while position < S; or stock exhausts
  before an inbound delivery lands (bridge order).
- Recommended order: `raw = max(S - position, bridge_qty,
  min_order_qty, pack_size)` where `bridge_qty = ceil(mu * gap_days)`
  covers demand between exhaustion and the late delivery. Rounded
  up to a pack multiple, then capped so the relevant base (position,
  or available for a pure bridge order) + qty <= `max_stock` when
  set, rounded down to a pack multiple. If the cap leaves less than
  the MOQ or zero, nothing is recommended and
  `max-stock-blocks-order` breaks the gate — an order the supplier
  would reject is never presented as funded.
- FEFO expiry waste: reserved units are allocated to the earliest
  lots first. For each unexpired lot in expiry order, cumulative
  unreserved quantity is compared with `mu * days_until_expiry_inclusive`
  (a lot is sellable through its expiry date). The largest excess is
  the forecast waste; its share uses unreserved, unexpired stock as
  the denominator, and its value is waste x unit cost, half-up cents.

Worked check: mu=10, sd=2, L=5, lead_sd=1, R=7, service 95%
(z=1.6449). ROP = ceil(50 + 1.6449*sqrt(120)) = ceil(68.02) = 69.
S = ceil(120 + 1.6449*sqrt(148)) = ceil(140.01) = 141.
Safety stock = ceil(20.01) = 21.

## Findings and severities

Breaking (exit 3): `out-of-stock`, `stockout-within-lead-time`,
`stockout-before-incoming`, `reorder-now` and
`reorder-before-next-review` (high/critical only), `expired-stock`
(>=10% of on-hand or high/critical), `expiry-waste-forecast`
(>= break percent), `severe-overstock` (>3x cover cap),
`position-exceeds-max-stock`, `discontinued-still-incoming`,
`ownerless-critical-item`, `max-stock-blocks-order`,
`no-demand-history`, `reserved-plus-expired-exceeds-stock`,
`order-budget-exceeded`.

Warnings (exit 2): `reorder-now` / `reorder-before-next-review`
(low/normal), `expedite-bridge-order`,
`out-of-stock-delivery-today`, `expired-stock` (small share),
`expiry-waste-forecast` (>= warn percent), `overstock`,
`dead-stock`, `no-recent-sale`, `discontinued-stock-remains`,
`incoming-without-demand`, `overdue-incoming`,
`incoming-arrives-at-stockout`, `order-up-to-exceeds-max-stock`,
`order-capped-by-max-stock`, `recommended-order-exceeds-cover-cap`,
`thin-demand-history`, `inconsistent-demand-data`
(zero mean, positive stddev), `volatile-demand` (sd > mu),
`volatile-lead-time` (lead_sd > L), `zero-unit-cost`,
`no-budget-for-currency`, `order-budget-nearly-full` (>=90%),
`policy-weakened` (service < 90, cover cap > 180, history floor
< 7, waste break threshold > 50, review period > 30 days, or
dead-stock threshold > 365 days).

`explain` is informational: it exits 0 when the SKU is found
(case-insensitive match), 1 when it is not, regardless of findings.
Its safety-stock figure is the protection-period (L+R) component;
the ROP safety component over L alone is reported separately.

## Plan allocation

`plan` lists recommended orders sorted by exact projected exhaustion time,
then criticality (critical first), then SKU. Budget is allocated in
that order per currency: an order is funded only if its full cost
fits the remaining budget; unfunded orders stay listed so a human can
raise the budget, split the order, or accept the stockout. Orders in
a currency with no budget are marked `no budget set`, never silently
funded. Supplier totals are reported per currency.

## Shareable reports

`--shareable` replaces SKU and name with `item-NNN` (sorted by SKU)
and drops supplier and owner everywhere, including finding messages.
Quantities, dates, and money remain, so the report stays auditable.

## Fingerprint

`fingerprint` validates the inventory, then prints the SHA-256 of its
canonical JSON (sorted keys, compact separators). Pin it in CI to
detect silent inventory or policy changes between runs.
