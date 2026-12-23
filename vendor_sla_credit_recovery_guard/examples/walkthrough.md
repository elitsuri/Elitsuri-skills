# Walkthrough

Both examples are evaluated at a pinned instant so results reproduce:

```bash
python3 scripts/vendor_sla_guard.py check examples/healthy.json \
    --now 2026-12-20T12:00:00+00:00
python3 scripts/vendor_sla_guard.py check examples/breaking.json \
    --now 2026-12-20T12:00:00+00:00
```

## Healthy → PASS (exit 0)

Two vendors in different currencies (USD, EUR — money is never mixed).
Vendor A breached in November 2026: gross downtime 200 minutes, 50
excluded as evidenced maintenance, effective 150 of 43,200 minutes =
99.6528% availability against a 99.9% target. The below-99.9 tier pays
10% of the 100,000-cent fee = 10,000 cents, which was claimed and
credited in full before the deadline. Counted incidents union to the
150 effective minutes; the excluded incident unions to the 50 excluded
minutes. Vendor B had 10 minutes of downtime, no breach, no credit owed.
Declared availability/credit/summary all match recomputation. Both
vendors have evaluated periods and both periods ended before the
pinned evaluation instant, so neither `vendor-without-periods` nor
`period-not-ended` fires. Skipped checks (e.g. vendor concentration
with one vendor per currency) are listed with reasons — skipped is
reported, never silently passed.

## Breaking → FAIL (exit 1)

One vendor, three periods, and most of the rule book firing: attempted
policy weakening (clamped) plus an unknown embedded policy field; a
tier table with a duplicate tier, a tier above target, a non-monotonic
credit, and a 120% tier over the 50% cap; duplicate vendor and period
ids; exclusions that do not sum, use a disallowed reason, lack evidence,
and exclude 90% of gross downtime; downtime with no incidents; declared
availability/credit/summary all disagreeing with recomputation
(unwaivable integrity failures); a 20,000-cent credit never claimed past
its deadline with no owner (`lost-credit`); a late, stale, under-claimed
filing; incidents counted-and-excluded, uncounted-unexplained, outside
the period, and not reconciling by union; excluded minutes exceeding
gross downtime; a denial with no reason; chronic breach meeting the
supplied threshold while the auto-renewal notice deadline has passed;
and a self-approved filler-reason waiver trying to waive an integrity
finding. The remediation plan orders the fixes by deadline urgency,
then cents at risk.

Try `--format json`, `--format md`, and `--masked` (vendor/period ids,
names, reasons, and unknown fields become `redacted-N`; amounts,
currencies, and rule ids stay) on either example.
