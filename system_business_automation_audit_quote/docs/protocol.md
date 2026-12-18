# Protocol — decision bands & guardrails

## Inputs (all required before scoring)
frequency_per_month, minutes_each, hourly_cost_ils, error_rate (0–1), pain_multiplier (0/0.5/1/2), readiness (low/medium/high), setup_cost_ils, monthly_maintenance_ils, monthly_tool_cost_ils.

## Formula
monthly_hours = frequency × minutes / 60
gross_value = monthly_hours × hourly_cost × (1 + error_rate × pain)
conservative gross = 60% of gross_value; optimistic gross = 90% (automation never captures 100%).
net range = gross range − maintenance − tool costs.
payback range = setup / net (best case uses high net).

## Bands
- do_now: best-case payback ≤ 3 and pain ≥ 1
- later: payback ≤ 6, or readiness = low (pilot first)
- not_worth_it: net_high ≤ 0 or payback > 6

## Guardrails
- No baseline → sell diagnosis only. No API/access check → no setup quote.
- ROI always a range with assumptions; never a promised percentage.
- Anonymous material only; no invented testimonials/results; examples labelled.
- New prices need owner approval with exact figure before sending.
