---
name: navigation-ia-review
description: Review the navigation of a product: what the top level contains, whether labels name destinations, how deep a screen sits, and whether the current place is always visible.
---

# Navigation and Information Architecture Review

Use when a product adds a section, when people cannot find a screen they know exists, and before a menu redesign. This reviews structure, grouping and labels; deep links, the back button and URL state belong to the SPA routing review.

1. List every destination the product has, and the path a person takes to each one. Note the screens reachable only by a link inside another screen, because those are the ones people lose.
2. Check the top level: four to seven destinations, each one a noun the user would say out loud, and no top-level item that is a setting or a help page. More than seven means the structure is not decided.
3. Check the grouping: items in one place belong to the same mental model, and an item appears in one place only. A screen reachable from two menus is a screen nobody owns.
4. Check the depth: every screen is reachable within two taps from the top level, and a screen that needs three is either promoted or folded into its parent.
5. Check the labels: they name the destination, not the implementation, and the label of the tab matches the heading of the screen it opens. "לוח בקרה" that opens a screen titled "סקירה" is a small lie told every day.
6. Check the current location: the active item is marked in the navigation, the heading confirms the place, and a deep link lands with the right item active rather than none.
7. Check the back path: from any screen, the way back is the platform's back rather than a custom arrow that goes somewhere else, and a modal or a detail view closes back to where it opened.
8. Return `destination | path | problem | fix`, label each finding `confirmed`, `possible` or `not checked`, and attach the navigation as you see it at phone width.

## Worked checks

- Settings sits in the main tab bar beside the product's three working areas, so a quarter of the phone's navigation is spent on a screen people open monthly. Move it to the header or a menu.
- A room screen is reachable only from a card on the home page, so once the user leaves it there is no way back except remembering the route. Give it a place in the navigation.
- The tab says "החברה" and the screen's heading says "אודות הצוות", so the user is never sure they arrived where they tapped. One name for one destination.
- A shared deep link opens the comms screen with no tab active, because the active state is derived from the last tap rather than the route. Derive it from the route.
