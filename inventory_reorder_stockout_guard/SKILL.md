---
name: inventory-reorder-stockout-guard
description: Stop stockouts and dead stock before they cost sales — compute reorder points and order-up-to levels from demand and lead-time variability at a chosen service level, project stockout dates including dated inbound deliveries, forecast FEFO expiry waste, flag expired, dead and excess stock, and build a budget-allocated purchase plan ordered by stockout urgency. Offline, read-only, no API keys, no network.
version: 1.0.0
---

# Inventory Reorder & Stockout Guard

Use this skill for any shop, warehouse, clinic, kitchen, or e-commerce
operation that holds stock. Stock pain comes in two directions at once:
the fast mover that empties three days before the truck arrives, and
the slow mover quietly expiring or tying up cash for a year. A fixed
"reorder at 20 units" rule cannot see either, because it ignores how
fast an item sells, how variable that demand is, and how unreliable
the supplier's lead time is.

This skill keeps one JSON inventory and checks it against policy
**before** the shelf empties. It never connects to a POS, ERP, or
supplier, never places an order, and never writes a file.

## The hard gate: what is never done

- **No order on anything but a checked plan.** `check` exit `0` is
  PASS, `2` is PASS_WITH_WARNINGS, `3` is FAIL (breaking findings),
  `1` means the gate itself failed — malformed inventory, unknown
  keys, duplicate SKUs, lots that do not sum to on-hand, reserved
  over on-hand — fail closed.
- **Safety stock comes from variability, not vibes.** Reorder point
  and order-up-to use the standard normal approximation over both
  demand and lead-time variance at the policy service level:
  `ROP = ceil(mu*L + z*sqrt(L*sd^2 + mu^2*lead_sd^2))` and
  `S = ceil(mu*(L+R) + z*sqrt((L+R)*sd^2 + mu^2*lead_sd^2))`.
- **Inbound only counts when it lands in time.** Stockout projection
  simulates demand against available stock plus each dated delivery.
  Overdue deliveries are flagged and excluded from both the
  projection and inventory position — a late truck must never
  suppress a needed order. A large delivery landing after the shelf
  empties triggers an expedited bridge order for the gap.
- **The review cadence is part of the math.** An item above its
  reorder point today still triggers an order when projected stock
  at the next review is at/below the reorder point; waiting for the
  review would spend the lead time. Run `check` at the review
  cadence you configured.
- **Money is integer cents, per currency.** Order totals and budgets
  never mix currencies and never use floats.
- **Weakening policy is visible.** A service level below 90%, a
  cover cap past 180 days, a demand-history floor below 7 days, an
  expiry-waste break threshold above 50%, a review period past
  30 days, or a dead-stock threshold past 365 days surfaces as a
  `policy-weakened` warning, and the
  fingerprint covers policy so CI pinning detects silent weakening.

## The flow

```text
export/record inventory (on hand, reserved, demand mean+stddev, lead time, lots)
  -> check    daily or weekly in cron/CI; FAIL means a gap or waste is locked in
  -> plan     purchase plan by stockout urgency, allocated against budget
  -> explain  show the math for any SKU before defending the order
  -> order    a human places the funded orders with suppliers
  -> update   record the deliveries as incoming with ETAs; repeat
```

## Commands

Offline Python 3.9+, standard library only:

```bash
S=scripts/inventory_guard.py
python3 $S check examples/inventory-healthy.json --as-of 2026-12-19   # exit 0
python3 $S check examples/inventory-at-risk.json --as-of 2026-12-19   # exit 3
python3 $S check inventory.json --json
python3 $S check inventory.json --fail-on-warning                     # strict CI
python3 $S check inventory.json --shareable                           # masked report
python3 $S plan inventory.json                                        # by stockout date
python3 $S explain inventory.json WIDGET-100                          # show the math
python3 $S fingerprint inventory.json                                 # canonical SHA-256
```

`--as-of` pins the evaluation date for reproducible CI and tests.
`--shareable` masks SKU, name, supplier, and owner so a report can go
to an accountant or partner without exposing the catalog.
Full schema and severity table in `docs/protocol.md`, worked examples
in `examples/`, copy-ready templates in `templates/`.

## Policy (defaults, all overridable in the inventory)

- `service_level_percent: 95` — target probability of not stocking
  out during the protection period; drives the z-score.
- `review_period_days: 7` — how often orders are reviewed (per-item
  override available).
- `max_cover_days: 90` — position cover beyond this warns; beyond 3x
  it breaks.
- `expiry_waste_warn_percent: 10`, `expiry_waste_break_percent: 25` —
  FEFO-forecast waste share of unreserved stock.
- `dead_stock_days: 180` — no sale for longer than this warns.
- `min_demand_history_days: 14` — thinner demand history warns; zero
  history breaks.
- `budget_cents_by_currency: {}` — per-currency purchase budget;
  recommended orders over budget break, at 90% they warn, and orders
  in a currency with no budget warn.

Breaking findings: out of stock, stockout inside the lead time or
before the next delivery, reorder point breached (now or projected
by the next review) on a high/critical item, expired stock at 10%+
of on-hand (or on a high/critical item), FEFO waste forecast at the
break threshold, severe overstock, inventory position already over
the max-stock cap, discontinued item still inbound, ownerless
high/critical item, reserved-plus-expired
exceeding on-hand, a max-stock cap that leaves no placeable
(pack/MOQ-valid) order, zero demand history, and recommended orders
over budget. Warnings cover the approach to each, plus overdue
deliveries, bridge orders, dead stock, thin or volatile demand data,
volatile lead times, zero unit cost, orders that would breach the
cover cap, and weakened policy.

## Limits, stated plainly

- The normal approximation assumes roughly bell-shaped daily demand
  and independence between demand and lead time. Intermittent,
  seasonal, or promotion-driven demand needs a different model; the
  gate flags CV > 1 demand as volatile instead of pretending.
- Demand mean/stddev are inputs, not computed here: feed them from
  real sales history, excluding stockout days (which understate
  demand), and refresh them as seasons change.
- Expiry waste is a forecast at average demand with FEFO picking and
  reserved units allocated first; a promotion or a demand dip moves
  the real number.
- It checks recorded counts, not the physical shelf. Cycle-count
  regularly; shrinkage and miscounts are invisible to any file.
