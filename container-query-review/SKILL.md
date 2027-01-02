---
name: container-query-review
description: Review components that must fit wherever they are placed. Check container queries over page media queries, the width a component actually gets, breakpoints inside a component, and the same card in a sidebar and in a full-width grid.
---

# Container Query Review

Use on a design system whose components appear in several layouts, and when a card looks right in one place and broken in another. This reviews components that must fit the space they are given; page-level breakpoints, overflow and touch targets belong to the responsive breakpoint review.

1. Find the components that appear in more than one container: a card in a sidebar and in a grid, a table in a panel and full width, a stat tile in a row of four and in a row of one. Those are the ones that need container awareness.
2. Check what the component measures against: the viewport, the container, or nothing. A card that switches layout at a viewport width looks wrong the moment it is placed in a narrow column on a wide screen.
3. Check the container definition: `container-type: inline-size` on the wrapper, a named container where several are nested, and no container-type on an element whose height matters to its content.
4. Check the breakpoints inside the component: two or three states at widths the component actually receives, derived from its content rather than copied from the page's breakpoints.
5. Check the fallback: browsers without container queries get the narrow layout, which is the safe default, rather than a broken wide one.
6. Check the effects of containment: a container with `container-type` becomes a containment context, so a sticky or fixed child inside it may stop working. Verify the ones that exist.
7. Check the grid and flex parents: a component that assumes it can shrink, a min-width that prevents it, and a text block that needs `min-width: 0` to truncate inside a flex row.
8. Return `component | container it breaks in | what happens | fix`, label each finding `confirmed`, `possible` or `not checked`, and screenshot the same component in at least two real containers.

## Worked checks

- The stat card switches from one column to two at a 768-pixel viewport, so in a 320-pixel sidebar on a 1440-pixel screen it still renders two columns and clips its numbers. A container query on the card's own width fixes it.
- A table component sets `min-width: 900px` to protect its columns, so in a panel it forces the whole page to scroll sideways. Make the table scroll inside its own container instead.
- A card's title truncates everywhere except inside a flex row, where it pushes the row wider instead of clipping, because the flex child has no `min-width: 0`.
- A sticky header inside a container with `container-type: inline-size` stops sticking, because containment creates a new containing block. Move the container to a wrapper without the sticky child.
