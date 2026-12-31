---
name: dashboard-density-review
description: Review a data-dense dashboard for hierarchy and scanning order. Check what the first screen says, which number is primary, how cards rank, what the phone shows first, and where the density is hiding the answer.
---

# Dashboard Density Review

Use on a dashboard or overview screen that shows many numbers at once, before a redesign and after every new widget. This reviews hierarchy and density. It does not review chart honesty or the visual theme.

1. Write the question a person opens this screen to answer, in one sentence. A dashboard that answers three questions at once answers none of them on the first screen.
2. Check the first screen at phone height: what is visible without scrolling, and does it contain the answer to that question. A live 3D scene above the one number the user came for is a choice, and usually the wrong one.
3. Check for one primary number. If six cards are equally sized, equally colored and equally weighted, none of them is primary and the user reads all six every time.
4. Check the card ranking: a deliberate order from the primary metric down to the detail, with size, position and color following that order. Alphabetical or arrival-order cards are the default that nobody chose.
5. Check density where it costs: rows of identical cards for values that belong in one table, one card per single number, and large empty areas inside cards that make the useful rows scroll.
6. Check the phone order: a desktop grid that stacks in source order often puts the least important widget first, because the markup was written for the wide layout.
7. Check progressive disclosure: the summary on the card, the detail one tap away, and no dashboard that shows everything at once and answers nothing quickly.
8. Return `screen or widget | problem | what the user sees first | fix`, label each finding `confirmed`, `possible` or `not checked`, and attach the phone screenshot you judged it from.

## Worked checks

- Six equally weighted cards fill the first phone screen, and the number the user opens the app for is in the fifth. Make one card primary and move the other five below it.
- A live 3D scene takes 330 pixels of a 844-pixel phone screen above the one counter that matters, so the answer needs a scroll. Collapse the scene to a strip with a single tap to expand.
- Ten single-value cards repeat what one table would show in ten rows, and the page is 5800 pixels tall because of it. One table with a highlighted row is denser and faster to scan.
- The phone stack follows the desktop source order, so the settings widget appears before the feed. Order the stack for the phone, not for the wide grid.
