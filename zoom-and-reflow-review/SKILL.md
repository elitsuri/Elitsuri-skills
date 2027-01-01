---
name: zoom-and-reflow-review
description: Review a screen at 200 percent zoom and at 320 pixels wide, and with text enlarged only. Check that content reflows instead of clipping, that nothing needs horizontal scrolling, and that controls stay reachable.
---

# Zoom and Reflow Review

Use before a release on any layout that uses fixed widths, side panels or a data-dense grid, and whenever a user reports that the app "breaks when zoomed". This reviews reflow under magnification; breakpoints, phone-first layout and touch target sizes belong to the responsive breakpoint review.

1. Set browser zoom to 200 percent at a 1280-pixel window and look at the first screen. The requirement is not that it looks the same; it is that nothing is cut off and nothing needs horizontal scrolling.
2. Repeat at a 320-pixel viewport, which is the same layout pressure as 400 percent zoom on a desktop. Note the first thing that clips.
3. Check the containers with fixed widths: a sidebar with a pixel width, a card grid with fixed columns, a table with a min-width, and a modal with a fixed width. Each one decides whether the page reflows or scrolls.
4. Check text-only enlargement: set the root font size to 200 percent without zooming. A layout in rem survives; a layout in pixels with fixed line heights clips its own text.
5. Check truncation under magnification: labels that ellipsize, buttons whose text no longer fits, and icon buttons whose meaning was carried by the label.
6. Check the sticky and fixed chrome: a header that takes a third of the screen at 200 percent, a bottom bar that covers the content, and a floating action button over the text.
7. Check the interaction targets that shrink: a close button pinned to a corner, a control inside a scaled container, and a canvas that does not resize with the zoom.
8. Return `element | at which zoom or width | what breaks | fix`, label each finding `confirmed`, `possible` or `not checked`, and state the exact zoom level and viewport you tested.

## Worked checks

- The settings panel has a fixed 420-pixel sidebar, so at 200 percent zoom the main content gets 220 pixels and every card clips. Make the panel collapse into the flow below a breakpoint.
- The table sets `min-width: 900px`, so at 320 pixels the whole page scrolls sideways and the header scrolls away from the rows. Let the table become cards, or scroll the table alone.
- Line heights are set in pixels, so text enlarged to 200 percent overlaps the line below it and the label becomes unreadable. Use unitless line heights.
- The bottom tab bar is fixed at 111 pixels, which is a quarter of the screen at 200 percent zoom, so the content behind it is unreachable. Let the bar shrink to icons at that size.
