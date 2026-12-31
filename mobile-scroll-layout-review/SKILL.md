---
name: mobile-scroll-layout-review
description: Review how a phone screen scrolls, what sits under the fixed bars, and where the safe areas are. Check nested scroll containers, content hidden behind a tab bar, the notch and home indicator, and viewport height on a real device.
---

# Mobile Scroll Layout Review

Use on any phone-first app with a fixed header, a bottom tab bar, a feed or a chat panel. This reviews the scroll surface and the fixed chrome. It does not review the type scale or the color palette.

1. Count the scroll surfaces on one screen: the page, plus every `overflow: auto` container with more content than height. Two nested scrollers inside a long page is a trap, because the user cannot tell which one will move.
2. Check what sits under the fixed chrome. Measure the last content element's bottom against the top of the fixed bar, and check the page's bottom padding. Content that ends under the bar is content the user cannot read.
3. Check the safe areas: the viewport meta needs `viewport-fit=cover`, and the fixed bars need `env(safe-area-inset-bottom)` and `env(safe-area-inset-top)`. Without them the tab labels sit in the home indicator's gesture area.
4. Check viewport height: `100vh` is taller than the visible area when the browser toolbar is out on iOS and Android, so a full-height layout hides its own bottom row. Use `100dvh` or `svh`, or size the shell with `position: fixed` and insets.
5. Check the on-screen keyboard: a composer or search field focused at the bottom is covered unless the layout follows the visual viewport. Test with the keyboard open, not just with a short page.
6. Check scroll restoration: a route change that keeps the old scroll position, a back navigation that lands mid-list, and a filter change that does not return to the top.
7. Check the gestures that fight the page: a 3D canvas or map with `touch-action: auto` captures drags the user meant as scroll, and a pull-to-refresh on a page whose top is a scrollable panel fires by accident.
8. Return `screen | surface or bar | problem | measured | fix`. Label each finding `confirmed`, `possible` or `not checked`, and record the device, viewport size and orientation you tested, because a desktop window resized narrow does not reproduce iOS scroll behavior.

## Worked checks

- A 300-pixel chat panel holds 1747 pixels of feed inside a 5813-pixel page, so the inner panel and the page both scroll. One surface per screen, or an explicit "show more" instead of an inner scroller.
- The last feed line ends 8 pixels below the top of the fixed tab bar and the page has no bottom padding, so the newest message is unreadable until the user scrolls past the end.
- The viewport meta sets `viewport-fit=cover` and no rule uses `env(safe-area-inset-bottom)`, so the tab labels sit under the home indicator on a notched phone.
- A 3D scene has `touch-action: auto`, so a drag that starts on the canvas scrolls the page instead of orbiting the scene. `touch-action: none` on the canvas and `pan-y` around it separates the two.
