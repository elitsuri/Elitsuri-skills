# Review cases

## A1. Segment mix reversal

Fictional class registrations. Every eligible attendee belongs to exactly one segment per weekly cohort. Both weeks have full follow-up. The dashboard claims "conversion got worse in every segment."

| Week | Intro registered / eligible | Advanced registered / eligible |
| --- | --- | --- |
| A | 40 / 50 | 10 / 50 |
| B | 9 / 10 | 27 / 90 |

Expected: A overall 50/100 = 50%; B overall 36/100 = 36%, a decrease of 14 percentage points. Intro rises from 80% to 90%; Advanced rises from 20% to 30%. The claim about every segment is contradicted. The share of eligible attendees in the lower-converting segment changed from 50% to 90%. Do not average the two percentages and report an overall increase.

## A2. Zero denominator

An eligible segment has 0 attendees and 0 registrations. Expected: `not applicable (0 eligible)`, not 0%.

## A3. Incomplete cohort

Three days have passed since cohort entry, but the metric counts registration within seven days. The comparison cohort already has seven days of observations. Expected: `insufficient data` for the seven-day comparison; either wait or recompute both cohorts at three days and relabel the metric.
