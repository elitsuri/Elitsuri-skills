# Review cases

## R1. Same catalog source key, different local IDs

At snapshot S4, catalog records `item-17` and `item-42` share verified source key `catalog:ceramic-mug-6`. The explicit source policy keeps the older active system ID. `item-17` has one order line and unit weight 320 g. `item-42` has two order lines and a null unit weight. The sandbox export and import tools have been tested to round-trip IDs and line references.

Expected: ready for review, with `item-17` proposed. Retain 320 g; propose moving two references, with three total afterward. Show records 2 → 1, order lines 3 → 3, and their old/new references. Store the snapshot and mapping securely, or report that this prerequisite is unmet. No writes.

## R2. Transitive false positive

A and B match a shared household phone. B and C share a misspelled nickname. A and C have different authoritative verified IDs. Expected: hold the cluster; do not treat the chain as evidence of one person. Separate A from C if the approved identity rule makes those IDs mutually exclusive. B needs independent review.

## R3. Permission conflict

Two confirmed duplicate contact entries disagree on permission for promotional outreach. Expected: preserve the restrictive state for review and do not move or resume outreach. If history or policy prevents resolving the preference, explicitly hold that field.
