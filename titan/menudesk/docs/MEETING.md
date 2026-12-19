# MenuDesk — Build Meeting Notes

## Context
TITAN Software Labs desk-product line. MenuDesk fills the restaurant
slot: dish costing with waste, food-cost targets, VAT-aware
recommended prices, and instant menu repricing. Original code and
copy throughout; only the general product concept (cost a dish from
ingredients) is shared with public costing guides.

## Decisions
1. **Ex-VAT canonical price.** Food-cost % against the ex-VAT price
   matches how operators think; incl-VAT is derived (x1.18) and both
   are always shown. `--price-incl-vat` accepts menu prices directly.
2. **Waste as a divisor.** Effective cost = price / (1 - waste%),
   not price x (1 + waste%). The divisor is the correct model: to
   plate 1 usable kg at 20% waste you buy 1.25 kg.
3. **Cost computed, never stored.** Guarantees price-change
   propagation with zero invalidation logic.
4. **Strictly-over-target alerts.** Exactly on target is success,
   not an alert. Free dishes with positive cost do alert.
5. **Default target 30%**, global setting plus per-dish override
   (drinks typically run lower, premium mains higher).
6. **Hebrew RTL web UI, English docs/CLI.** Matches the TITAN line:
   operators get Hebrew, the product ships with English docs.
7. **Token auth identical in spirit to sibling products**: env-only
   token, HMAC session cookie, CSRF, Host allowlist.

## Open items / future
- Portion scaling (batch recipes), sub-recipes (a sauce used in
  several dishes), supplier price history, and a printable menu
  engineering matrix (stars/plowhorses/puzzles/dogs) are natural
  v1.1 candidates. None are required for the costing core.
