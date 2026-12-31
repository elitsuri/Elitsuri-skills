---
name: responsive-breakpoint-review
description: Review a phone-first web app at the widths people actually use. Check the breakpoints, horizontal overflow, touch targets, the on-screen keyboard, safe areas and orientation changes.
---

# Responsive Breakpoint Review

Use before shipping a mobile layout, after a redesign, and when a page scrolls sideways on a phone. This reviews the layout at real viewports. It does not review the visual design.

1. Fix the baseline device: the smallest width the product supports, the viewport meta tag, and whether the layout is designed from the phone up or the desktop down. A phone-first app that hides half its features below 768px is a desktop app with a broken phone view.
2. Check the breakpoints: how many, where they come from (content or device), and whether a component breaks between two of them. Breakpoints chosen per device leave gaps at the sizes between.
3. Check horizontal overflow at each width: long unbroken strings, Hebrew text mixed with Latin identifiers, wide tables, fixed-width children inside a flex row, and a canvas that keeps its desktop size.
4. Check touch targets at the phone width: 44px minimum for anything tappable, enough gap between adjacent controls, and no hover-only affordance for something that needs a tap.
5. Check the on-screen keyboard: an input near the bottom, a fixed footer over it, and a layout that scrolls to the wrong place when the keyboard opens. Test on a real phone, not a resized desktop window.
6. Check safe areas on notched phones: `env(safe-area-inset-*)` for a fixed header, a bottom bar and the chat composer.
7. Check orientation changes: a canvas that does not resize, a scroll position that no longer exists, and a modal taller than the new viewport.
8. Return `viewport | element | what breaks | evidence | fix`. Label each finding `confirmed`, `possible` or `not checked`. Report the viewport size with every finding.

## Worked checks

- At 360px the roster card has a fixed 340px width plus padding and overflows the page, so the whole app scrolls sideways. One fixed width inside a flex row is enough.
- The chat composer sits at the bottom of the viewport and the on-screen keyboard covers it, so the person types blind. The layout has to follow the visual viewport, not only the window.
- A long Hebrew agent name containing a Latin ticker does not wrap because the container has `white-space: nowrap`, and it pushes the timestamp off screen.
- The 3D canvas keeps its desktop pixel size after a rotation, so half the office is off screen and the rest is stretched.
