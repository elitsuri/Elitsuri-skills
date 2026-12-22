---
name: metric-definition-audit
description: Audit a dashboard or report metric before comparing periods or quoting results. Check numerator, denominator, entity grain, time window, data readiness and aggregation. Use for KPI rates and unexpected dashboard changes, not file-schema validation.
---

# Metric Definition Audit

Turn a named metric into a definition someone else can recompute. Work read-only. Use only the information available to you, and report missing source or access rather than confirming a number you did not check.

1. Pin the claim and its decision. Capture the exact label, displayed value, filters, period, comparison period, refresh timestamp and decision it might inform. Keep rate differences in percentage points; label relative change separately and only when its baseline supports it.
2. Write the metric contract: entity and uniqueness key; eligible population; numerator event or condition; event attribution and deduplication; start-inclusive/end-exclusive window and timezone; treatment of late records, nulls, excluded rows and zero denominators. For cohort metrics, name the entry event and maturity period. For a rate intended to be a share, check that numerator entities are also eligible denominator entities.
3. Recompute from the lowest permitted reliable grain or obtain grouped counts. Check one small slice manually. Compare counts as well as rates, and check join multiplicity when data comes from more than one table. Round only for display. Do not average segment percentages to compute an overall count-based rate: sum numerators and denominators only across disjoint, compatible segments, or count unique entities at overall grain.
4. Align the comparison: same population, definition, attribution, boundary and completeness. Split mismatches from business change. Check subgroup composition where an aggregate moves opposite to an important subgroup. Zero eligible entities produces `not applicable`, not 0%. If the comparison period is immature, either compare the same maturity or withhold the directional claim.
5. Return `verified`, `definition mismatch` or `insufficient data` for each claim. Include the corrected number if available, the counts, the period and the check still needed. Keep data-quality findings separate from business interpretation.

Output: `Claim | Metric contract | A/B counts | Computed values | Comparability | Status and next check`.

See [worked checks](examples/scenarios.md) for mix shift, empty groups and immature cohorts.
