# MenuDesk — Functional Specification

## Definitions
- **Ingredient**: name (unique, case-insensitive), unit (`kg`,
  `liter`, `unit`), price per purchased unit (>= 0), waste percent
  (0 <= w < 100).
- **Effective unit cost** = `price / (1 - waste/100)` — the cost of
  one usable unit.
- **Dish**: name (unique), category, sale price **before VAT**,
  optional per-dish target percent, recipe lines.
- **Recipe line**: ingredient + quantity in that ingredient's unit,
  meaning the usable amount on the plate; quantity > 0. One line per
  ingredient per dish; re-adding replaces the quantity.
- **Dish cost** = sum of `quantity x effective unit cost`, always
  recomputed from live ingredient prices (never stored).
- **Food-cost %** = `dish cost / sale price ex-VAT x 100`; undefined
  (shown as n/a) when the price is 0.
- **Recommended price ex-VAT** = `dish cost / (target/100)`;
  **incl-VAT** = ex-VAT x 1.18. VAT rate is fixed at 18%.
- **Over target** iff food-cost % is strictly greater than the
  effective target (per-dish override, else global, default 30%).
  A free dish (price 0) with positive cost is over target.
- **Gross profit** = sale price ex-VAT - dish cost.
  **Margin %** = gross profit / sale price ex-VAT x 100.

## Interfaces
### CLI (`menudesk [--db PATH] <command>`)
`init`, `seed-demo`, `dashboard`, `report [--sort profit|margin|
food-cost|name]`, `alerts`, `settings [--set-target PCT]`,
`ingredient add|list|show|price|update|delete`,
`dish add|list|show|update|delete|add-line|remove-line`,
`export DIR`, `import DIR`, `serve`, `token`.
Dish prices accept `--price` (ex-VAT) or `--price-incl-vat`.
Errors print `error: ...` to stderr and exit 1.

### Web UI
Hebrew RTL pages: dashboard, ingredients (add, update price),
dishes (add, add recipe line), menu report (over-target rows red),
alerts, global target setting. Token login; see SECURITY.md.

## CSV format
Export writes `ingredients.csv`, `dishes.csv`, `recipes.csv` and a
computed `menu-report.csv`. Import reads the first three, validates
everything before writing, upserts by name, and aborts unchanged on
any bad row (unknown dish/ingredient, duplicate name, bad number).

## Validation rules
Names non-empty (max 120 chars, whitespace normalized); floats are
rejected at the domain boundary; money/percent inputs must be finite
decimal text; an ingredient used by any dish cannot be deleted;
deleting a dish deletes its recipe lines.

## Persistence
One SQLite file; Decimals stored as exact TEXT; WAL journaling;
database file chmod 0600 where supported.
