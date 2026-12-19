# Inventory Reorder & Stockout Guard

Stop stockouts and dead stock before they cost sales. One offline,
read-only Python tool checks a JSON inventory against policy:
reorder points and order-up-to levels from demand and lead-time
variability at a chosen service level, stockout projection that
simulates dated inbound deliveries, FEFO expiry-waste forecasting,
expired/dead/excess stock flags, and a budget-allocated purchase plan
ordered by stockout urgency.

No API keys, no network, no writes. Python 3.9+ standard library only.

## Quick start

```bash
python3 scripts/inventory_guard.py check examples/inventory-healthy.json --as-of 2026-12-19
python3 scripts/inventory_guard.py check examples/inventory-at-risk.json --as-of 2026-12-19
python3 scripts/inventory_guard.py plan  examples/inventory-at-risk.json --as-of 2026-12-19
python3 scripts/inventory_guard.py explain examples/inventory-healthy.json WIDGET-100 --as-of 2026-12-19
python3 -m unittest discover -s tests
```

Exit codes: `0` PASS, `2` PASS_WITH_WARNINGS, `3` FAIL, `1` input or
gate error (fail closed).

## Layout

- `SKILL.md` — agent-facing instructions and the hard gate
- `docs/protocol.md` — full schema, formulas, severity table
- `scripts/inventory_guard.py` — the tool (`check`, `plan`, `explain`, `fingerprint`)
- `examples/` — healthy and at-risk inventories plus a walkthrough
- `templates/` — starter inventory and a CI workflow
- `tests/` — 68 unit tests covering math, findings, plan, masking, validation

## Why

A fixed reorder threshold ignores sales velocity, demand variability,
and supplier reliability — the three things that decide whether the
shelf empties before the truck arrives. This guard computes the
threshold per SKU, proves when stock runs out given what is already
inbound, prices the expiry waste hiding in the lots, and turns the
result into a purchase plan that fits the budget, most urgent first.
