# System Business Automation Audit & Quote

Use this skill when a business lead describes a manual process, asks "what can you automate for me?", or needs a priced proposal after a diagnosis. It turns a messy description into a scored audit and a tiered quote. It complements lead follow-up: that skill gets the reply, this one prices the work.

## Collect the baseline first — no baseline, no ROI

Ask, and record the answers verbatim:
1. How many times a week does this process happen, and how many minutes each time?
2. Where do things fall today — delays, duplicates, customers nobody got back to?
3. Which systems are already in use (WhatsApp, spreadsheets, CRM, accounting), is there API/export access, and who will operate the automation?

Never quote setup before API/access is known. If the baseline is missing, sell the diagnosis, not the build.

## Score each opportunity (a filter, not a precise calculation)

`monthly_hours = frequency_per_month × minutes_each / 60`
`opportunity_value_ils = monthly_hours × hourly_cost_ils × (1 + error_rate × pain_multiplier)`

Pain multiplier: 0 = inconvenience, 0.5 = delay, 1 = lost customer/money, 2 = serious operational/regulatory risk.
Also record readiness (access, data quality, operator) as low/medium/high. High value + low readiness = pilot first, not full build.
Use `scripts/audit_scorer.py` so the arithmetic is reproducible; show inputs next to every output.

## Present ROI conservatively

- Always a range (low–high), with assumptions stated. Never a single promised saving or a percentage promise.
- Net monthly saving = captured saving − maintenance − API/tool costs, where captured saving assumes only 60%–90% of gross value is actually captured (a stated working assumption, never 100%). Include those costs explicitly.
- Payback months = setup cost / net monthly saving.
- Decision bands: do now = best-case payback ≤ 3 months, pain multiplier ≥ 1 and readiness not low (show the full payback range, e.g. 2.65–5.62); later = best-case payback 3–6 months, low readiness (pilot first) or external dependency; not worth it = > 6 months or saving below maintenance. Say "not worth it" plainly when true, and always show the do-nothing alternative.

## Build the tiered proposal (Hebrew, anonymous)

Three tiers: (1) diagnosis — fixed price, credited toward setup if closing within the stated window; (2) pilot/MVP — one process, fixed scope, fixed price; (3) expansion + monthly maintenance — with exit terms.
Each tier: scope in, scope out, deliverable, timeline, price, what the client must provide. No tier without an out-of-scope line.
Never expose the owner's real name, employer or internal systems; never invent testimonials, client names or results. Label examples as illustrations.
Any price/package not already approved, and any spending, needs the owner's explicit approval with the exact figure before it is sent.

## Hand over

Report a qualified, priced opportunity to the owner immediately with: baseline facts, scores, ROI range, proposed tier, and the one next step. Do not send the proposal until approved if it contains a new price.
