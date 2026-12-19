# Walkthrough (as of 2026-12-19)

## Healthy inventory

```bash
python3 scripts/inventory_guard.py check examples/inventory-healthy.json --as-of 2026-12-19
# Inventory gate as of 2026-12-19: PASS (2 items, 0 breaking, 0 warnings)
# - GADGET-200: available 55, position 55, cover 27.5d, ROP 28, order-up-to 42, recommended 0
# - WIDGET-100: available 180, position 180, cover 18.0d, ROP 69, order-up-to 141, recommended 0
```

WIDGET-100 sells 10/day (sd 2) with a 5-day lead time (sd 1) reviewed
weekly at a 95% service level: ROP 69, order-up-to 141, safety stock
21. Position 180 sits above the reorder point, so nothing is ordered.

## At-risk inventory

```bash
python3 scripts/inventory_guard.py check examples/inventory-at-risk.json --as-of 2026-12-19
# exit 3, FAIL: 6 breaking, 2 warnings
```

- MILK-1L: 40 units already expired (13.3% of on-hand), and FEFO
  forecasts 140 of the remaining 260 units expiring before demand at
  20/day can absorb them — discount or transfer now, do not reorder.
- PART-X9: 10 available units at 3/day run out 2026-12-22, inside the
  14-day lead time and before the 2027-01-05 delivery; the critical
  item also has no owner. Recommended order is 55 units.
- OLD-PHONE-CASE: discontinued, 450 units, no sale in 293 days —
  clearance, not storage.
- The recommended orders total 1,375,000 cents against a 100,000-cent
  budget, so `plan` marks PART-X9 UNFUNDED: a human must raise the
  budget, expedite a smaller order, or accept the stockout explicitly.
