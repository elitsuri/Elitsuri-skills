---
name: chart-axis-honesty-check
description: Review a chart or dashboard panel before publishing or sending it. Check the axis, baseline, window and scale against the claim the chart makes, and say what a reader would wrongly conclude.
---

# Chart Axis Honesty Check

Use before a chart goes into a report, a deck or a public post, and when a chart looks more dramatic than the numbers feel. This reviews whether the picture matches the data. It is not a visual-design or brand review.

1. Write the claim the chart makes in one sentence, with the comparison it implies: "up", "higher than", "faster than", "most of". A chart that cannot be reduced to one claim is usually several charts, and each one needs its own check.
2. Check the vertical axis. A bar chart whose baseline is not zero exaggerates differences, because the reader compares bar lengths. A line chart may start above zero when the change, not the level, is the subject, but then the axis has to be labelled and the zero point stated in the caption.
3. Check the window against the claim. A seven-day window cannot support "growth" when the same period last year fell, and a window that starts at a trough or ends at a peak is a choice worth stating. Use the same window for every series: one that starts later or ends earlier is a different comparison.
4. Check the scale and the units. Two vertical axes on one chart let the author choose where the lines cross, so either split the chart or state the dual scale and why. Percentage and count series on one axis invite the reader to compare lengths that mean different things. A log axis changes the shape of the line and has to be labelled.
5. Check aggregation and denominators. A total that adds rates, an average of averages, a percentage whose denominator changed mid-window, or a subset presented as the whole all produce a picture that cannot be reproduced from the underlying numbers. Name the denominator in the caption when it is not obvious.
6. Check what the chart leaves out: a series with missing periods drawn as one continuous line, an excluded outlier that changes the shape, a category dropped because it is small, or an "other" bucket that hides the second largest group. Annotate the gap instead of interpolating through it.
7. Check the reader's likely conclusion. Write the sentence a careful reader would take away and compare it with the claim from step 1. If they differ, fix the chart or the claim; do not fix the reader with a footnote.
8. Return `element | what the chart does | what the reader concludes | claim it supports or undercuts | required change`. Label each finding `confirmed`, `possible` or `not checked`. Keep the caption and the underlying data consistent with the change.

## Worked checks

- Two bars show 4.1 and 4.3 percent adoption with the axis starting at 4.0. The bars differ about threefold in height while the values differ by 0.2 points. Either start at zero or use a form that does not encode value as length.
- Revenue is plotted monthly for 18 months and the claim is "growth since launch", but the last two months are partial and drawn as if complete, so the final points dip for a reason that is not in the data. Mark partial periods or drop them.
- A dual-axis chart puts cost on the left and revenue on the right so the lines cross at the point the report calls break-even. The crossing is an artefact of two chosen scales. Split it into panels or index both series to a common base.
- A percentage series is shown with a denominator that changed when a large customer churned, so the rate rises while the count falls. Show both series or annotate the denominator change.
