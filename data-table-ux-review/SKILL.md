---
name: data-table-ux-review
description: Review a data table or dense list on both a phone and a wide screen. Check column priority, sort and filter affordances, sticky headers, row actions on touch, truncation, and column order in a right-to-left layout.
---

# Data Table UX Review

Use on a table, a roster, a queue or any dense list that people scan to find one row. This reviews the table as an interface. Dashboard-level hierarchy and chart honesty are separate reviews.

1. Write the row-finding task: what does a person scan for, and by which column. A table whose first column is a serial number makes every search a full sweep.
2. Check column priority: the identifying column first, the deciding column next, and the rest available rather than always visible. Six columns of equal width means no column is a priority.
3. Check the phone version: does it become a card per row with the two important fields, or a horizontally scrolling table. A table that scrolls sideways on a phone hides its own identifying column.
4. Check sort and filter: which column is sorted by default, whether the sort is visible in the header, and whether a filter is reachable without opening a panel. An unsorted list in arrival order is a decision nobody made.
5. Check the header on scroll: a sticky header for a long table, correct offsets under a fixed app bar, and a header that stays aligned with its columns when one is hidden.
6. Check row actions on touch: an action per row needs a 44-pixel target and a way to reach it without precision, and destructive actions need a confirm rather than a swipe.
7. Check truncation and long values: a name or an identifier that clips needs a rule (ellipsis with a way to see the whole value), and a numeric column needs right alignment and tabular figures.
8. Check the right-to-left layout: column order mirrors, the sticky identifier column sticks to the right edge, sort arrows and truncation point the correct way, and numbers keep their left-to-right digit order.

## Worked checks

- The first column is a row index, so finding a specific agent means scanning every row. Lead with the agent name and move the index out.
- On a phone the table scrolls horizontally, and the agent name is off screen to the right at load, so every row reads as anonymous. A card layout with the name and status is the phone answer.
- A sticky header has no offset for the fixed app bar, so the first row is hidden underneath it when the user scrolls. Add the bar height as the sticky offset.
- In RTL the sticky identifier column still sticks to the left edge and sort arrows point left-to-right, so the mirrored table reads backwards. Use logical insets and mirror the sort indicator.
