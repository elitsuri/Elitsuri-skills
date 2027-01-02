---
name: color-encoding-review
description: Review what color carries in an interface. Check whether status, category and selection survive without it, whether the palette is ordered for color-blind readers, and where two meanings collide in one hue.
---

# Color Encoding Review

Use on a dashboard, a board, a status list or a legend, and before a palette refresh. This reviews what color is being used to say; contrast ratios for text belong to the contrast and target review, and depth in a dark theme belongs to the dark interface review.

1. List every place color means something: status dots, badges, priority, chart series, selection, validation, and the difference between a link and a button. Write the meaning next to the hue.
2. Check for a second channel on each meaning: a label, an icon shape, a pattern, a border or a position. Red and green alone fails for roughly one man in twelve, and a dashboard of colored dots is unreadable for them.
3. Check the hue budget: how many distinct meanings share the palette. Six statuses in four hues means two pairs that nobody can tell apart at a glance, especially at 10 pixels.
4. Check the sequential and diverging scales: whether they stay ordered when converted to greyscale, whether the midpoint of a diverging scale is meaningful, and whether the scale is used for values that are not actually ordered.
5. Check where one hue carries two meanings: a brand color used for both "primary action" and "warning", a red used for both an error and a destructive button, a blue that means both a link and a selected tab.
6. Check the states of the same element: hover, focus, selected, disabled and pressed must differ from each other in a way that survives a screenshot in greyscale, not only in a saturated color shift.
7. Check the color against its background at the size it renders: a 10-pixel dot and a 14-pixel label are different tests, and a status color chosen against the card background often fails on the page background.
8. Return `element | meaning | how it is encoded | what fails | fix`, label each finding `confirmed`, `possible` or `not checked`, and attach a greyscale screenshot of the screen as evidence.

## Worked checks

- Six agent statuses are six colored dots with no label, and three of the hues are indistinguishable in greyscale, so the roster reads as "some dots". Add a label or an icon per status and keep the color as reinforcement.
- Red marks both "error" and "delete" on the same screen, so a destructive button looks like a failure state. Give destruction its own treatment and reserve red for errors.
- The selected tab and the primary action are the same blue, so a selected tab looks clickable as an action. Differentiate selection with a surface change and a border rather than the accent hue.
- A chart's sequential scale runs light to dark blue for a metric where higher is worse, so the darkest band reads as the most important rather than the worst. Invert the scale or label the direction.
