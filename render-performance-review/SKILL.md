---
name: render-performance-review
description: Review the main-thread cost of a data-dense interface at the code level. Check long tasks, layout thrash, re-render storms, list virtualization, per-route bundle size and the work a filter change triggers.
---

# Render Performance Review

Use when a screen feels sluggish without a slow network, after a feature adds a heavy widget, and before a launch on a mid-range phone. This reviews code-level rendering cost. Field metrics and budgets belong to the performance budget review.

1. Record a profile of the slowest interaction on a mid-range phone, not a laptop: open the screen, change a filter, scroll the list. Name the longest task and what it renders.
2. Check for layout thrash: a loop that reads a layout property and then writes a style, an animation that sets a layout property, and a measurement taken after every scroll event.
3. Check the re-render path: a state change at the top of the tree that re-renders a feed of hundreds of rows, a new object or callback prop on every render, and a memo that compares the wrong thing.
4. Check long lists: whether the list renders every row, the row height, and whether virtualization or pagination is used above a few hundred rows. A list of two thousand rows rendered eagerly is a two-second freeze.
5. Check what one filter change does: every widget refetching, a chart rebuilding its whole SVG, and a table re-sorting on each keystroke instead of on a debounce.
6. Check the bundle per route: what the first screen imports that only a later screen needs, a charting library loaded for one sparkline, and a date library pulled in for one format call.
7. Check the third parties: analytics and chat widgets that run on the main thread before the first interaction, and any script that installs a scroll listener.
8. Return `interaction | measured cost | cause in code | fix`, label each finding `confirmed`, `possible` or `not checked`, and state the device class, the throttling and the row count you measured with.

## Worked checks

- Typing in the search box re-sorts a 1200-row table on every keystroke, and each keystroke blocks the main thread for 180 milliseconds. A 200-millisecond debounce and a precomputed sort key remove the stall.
- The feed subscribes to a store at the top of the tree, so one new message re-renders every row and the profile shows a 90-millisecond commit per message. Subscribe per row, or memoize the row on its item id.
- A scroll handler reads `getBoundingClientRect` on forty elements per frame, so scrolling runs at 30 frames per second on a mid-range phone. Measure once on resize and read the cached values on scroll.
- The route bundle is 780 KB because the 3D library and a charting library are imported by the home screen, and the first interaction waits for both. Import the scene lazily and load the chart with the panel that uses it.
