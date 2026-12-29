---
name: screen-reader-name-review
description: Review a screen for the names, roles and structure a screen reader announces before shipping. Check labels, alternative text, heading order, landmarks, and controls that look labeled but announce nothing.
---

# Screen Reader Name Review

Use before shipping a screen or a component, after a redesign, and when a screen-reader user reports a control they cannot identify. This reviews what is announced. Keyboard order, contrast and pointer targets belong to their own reviews.

1. Walk the screen in reading order, not in visual order, and write down what a screen reader would announce for each control and each region. The gap between the two lists is the review.
2. Check every control's accessible name: a visible label that is not programmatically associated, a placeholder used as the only label (it disappears once typing starts), an icon-only button with no name, and a button whose name is "×" or "→". A visible label that is not associated is a finding even when it looks correct.
3. Check images and media: a decorative image announcing a file name, an informative image with no alternative, an icon that carries meaning with no text alternative, a chart with no description, and video without captions.
4. Check the structure: one main landmark, headings in order without skipping a level, lists marked up as lists, a table with header cells, and a fieldset with a legend where several inputs answer one question.
5. Check what is hidden and what is not: `aria-hidden` on a control that still takes focus, a modal that leaves the page behind it readable, an error that appears visually but is not announced, and a status change with no live region.
6. Check names that depend on context: a list of links that all announce "Edit", a repeated "Read more" with no subject, and a table of buttons whose names do not include the row they belong to.
7. Check how state is announced: a toggle with no pressed state, an expanded section with no `aria-expanded`, a required field announced as optional, and an error tied to its field by proximity only.
8. Return `element | announced name and role | intended meaning | problem | fix`. Label each finding `confirmed`, `possible` or `not checked`. Verify on the built screen with a real screen reader, not only by reading the markup.

## Worked checks

- An input has a `<label>` beside it that is not linked by `for`/`id`, so the field announces as "edit text, blank". The label is visible and the accessible name is empty.
- A toolbar of icon buttons announces "button, button, button" because each icon is an inline SVG with no title and no `aria-label`. The icons are obvious visually and meaningless audibly.
- A page runs `h1`, then `h3`, then `h2` because the visual sizes were mapped to heading levels. Someone navigating by heading hears a structure that does not exist.
- Every row of an invoice table has a "Download" button whose name is just "Download". With ten rows there are ten identical controls, so the invoice number belongs in the name.
