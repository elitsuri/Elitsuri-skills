# Walkthrough

## Healthy: `roster-healthy.json`

Seven engineers rotate 12-hour primary shifts over 21 days; the secondary
is always three steps away in the rotation, so nobody is their own
escalation and everyone gets at least 24h between commitments. Because
seven is odd, day and night blocks alternate per person instead of the
same half of the team owning every night.

```bash
python3 scripts/oncall_guard.py check examples/roster-healthy.json
```

Result: `PASS`, 100% primary and secondary coverage, load ratios
0.98–1.03 of the fair share, Gini 0.01, worst rolling 7 days 48h against
a 60h cap, 6 night shifts per 28 days against a cap of 8. Exit 0.

Try moving one shift to the person who takes the next block:

```bash
python3 scripts/oncall_guard.py simulate examples/roster-healthy.json \
  --shift-id s00p --to-member eng-2
```

Result: exit 3 — the move introduces `rest-below-absolute-floor` (0h rest
between the two blocks). `simulate` compares breaking-finding signatures,
so a move that trades one breaking finding for another still fails.

## Unhealthy: `roster-unhealthy.json`

Two people, one 48-hour primary shift that runs into booked PTO, the same
person as their own secondary, a part-timer assigned a skill they do not
hold, and most of the window uncovered.

```bash
python3 scripts/oncall_guard.py check examples/roster-unhealthy.json
```

Result: `FAIL` (exit 3) with `primary-coverage-gap`,
`secondary-coverage-gap`, `double-booked`, `unavailable-overlap`,
`excessive-shift-length`, `rolling-hours-7d`, `missing-skill`,
`horizon-short` and `small-roster`. Note what a waiver cannot do here:
coverage gaps, double-booking, PTO collisions, missing skills and the
absolute shift cap are unwaivable — the fix is a real roster, not
paperwork. Fix order: coverage first, then people (rest, PTO, skills),
then fairness.
