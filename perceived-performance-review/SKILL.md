---
name: perceived-performance-review
description: Review how fast an interface feels, separately from how fast it is. Check the first hundred milliseconds of feedback, what is prefetched on intent, when a skeleton replaces a spinner, and which waits are hidden rather than shortened.
---

# Perceived Performance Review

Use when a screen measures fine but feels sluggish, and before adding a loading state to something that should not need one. This reviews the experience of waiting, not its cost: main-thread work belongs to the render performance review and the numbers to the performance budget review.

1. Time the first response to every interaction: a press, a filter, a tab switch. Under 100 milliseconds feels instant, and anything above that needs a visible acknowledgement even if the work is not done.
2. Check press feedback: a button that changes state on press rather than on release, a row that highlights immediately, and a control that never leaves the person wondering whether the tap registered.
3. Check intent prefetching: a route or a detail view fetched on hover, on focus, or on the first sign of a scroll toward it, so the navigation itself is instant. Prefetch the likely next step, not the whole app.
4. Check the waiting shape: a skeleton that matches the final layout for content that has a known shape, a spinner only for work with no shape, and no spinner that flashes for 200 milliseconds before the content arrives.
5. Check what can be shown early: partial results as they arrive, the header and the layout before the data, and a count before the list. A screen that waits for everything to show anything feels slower than it is.
6. Check the optimistic path: the user's own action applied immediately with a quiet pending state, and a visible rollback if it fails. Do not make the user wait for the server to confirm their own typing.
7. Check the transitions between states: a route change that keeps the old screen visible with a progress line instead of a blank page, and a refresh that does not clear the content it is refreshing.
8. Return `interaction | measured or felt delay | what the user sees | fix`, label each finding `confirmed`, `possible` or `not checked`, and record the device and network you tested on.

## Worked checks

- A tab switch clears the panel and shows a spinner for 400 milliseconds on every visit, so the app feels slower than the 200-millisecond request behind it. Keep the previous panel and fade the new one in.
- A list row navigates to a detail screen that refetches data already in the list, adding a full round trip to every tap. Pass the row's data through and revalidate in the background.
- The save button shows no change until the request completes, so a slow network makes the person tap it three times. Change the button state on press and reconcile after.
- Every list item renders a spinner for the 150 milliseconds before its data arrives, so the screen strobes on load. Show the skeleton only after 300 milliseconds, and nothing before that.
