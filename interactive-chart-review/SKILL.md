---
name: interactive-chart-review
description: Review a chart that lives inside a product screen and gets tapped, filtered and resized. Check what it does on the smallest screen, how color encodes, RTL axis direction, number and date formatting, tooltips on touch, degenerate data, render cost and the non-visual path.
---

# Interactive Chart Review

Use on a chart in a dashboard, a report panel or a widget that people interact with. This reviews how the chart renders and behaves. It does not review whether the chart's claim is honest, and it is not a palette review.

1. Start with the smallest screen: can a person read one value, compare two series and find the extreme without a cursor? A chart that only answers on hover answers on the wrong device.
2. Check the color encoding: a categorical scale distinguishable at a glance, a sequential scale that stays ordered for color-blind readers, and never color as the only channel. Labels, dashes or direct value labels must carry the same information.
3. Check direction: a time axis in an RTL page runs right to left with the newest on the left, or the chart declares itself left to right and says so in the axis title. Either choice works; an unmarked one makes a Hebrew reader read the newest point as the oldest.
4. Check number and date formatting: one precision for the axis and one for the tooltip, the right currency symbol and separators, and dates in the user's language. An axis reading 12.5K above a tooltip reading 12,483 is two vocabularies in one chart.
5. Check the tooltip and the touch path: a tap that pins the nearest point, a tooltip that stays inside the viewport, and no information that exists only on hover.
6. Check the degenerate data: zero rows, a single point, all values equal, a gap in the series, and a range so wide that one series flattens against the baseline. Each needs a state, not an empty axis.
7. Check resize and render cost: a redraw on every resize event, a DOM tree with tens of thousands of nodes, a canvas that ignores devicePixelRatio, and an entrance animation that replays on every filter change.
8. Check the non-visual path: a one-sentence summary of the trend, a table view or accessible description, keyboard access to the data points, and a legend that is text rather than a row of colored squares.

## Worked checks

- Every number in the chart is reachable only by hovering a 4-pixel point, so on a phone the chart shows a shape and no values. A 44-pixel tap target that pins the nearest point, plus a table view, is the fix.
- Two series are red and green with no second channel, so a reader with deuteranopia sees one line. A dashed line for the second series carries the same information without color.
- The time axis runs left to right inside an RTL page with no direction marker, so the newest point reads as the oldest. Mirror the axis or label its direction.
- The chart rebuilds a 40,000-node SVG on every resize event and drops frames while the window is dragged. Debounce the resize and move to canvas above a few thousand points.
