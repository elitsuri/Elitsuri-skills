---
name: ui-state-coverage-review
description: Review whether every data-driven screen has a designed state for loading, empty, error, partial and stale. Check what the user sees when the request is slow, fails, returns nothing, or returns old data.
---

# UI State Coverage Review

Use on a dashboard, list, detail page or any component that fetches. This reviews the states a screen can be in. It does not review the happy path's layout or the API contract behind it.

1. List the fetches each screen makes, including the second and third request a screen fires after the first one renders, and the ones that only run on a tab switch.
2. For each fetch, name five states: loading, empty, error, partial and stale. A screen missing any of them will show a blank box, a zero, or yesterday's numbers, and the user cannot tell which.
3. Check the loading state: a skeleton that matches the final layout beats a spinner in the middle of an empty page, and a spinner that replaces content the user was reading causes a jump. Anything over a second needs a state; anything under a few hundred milliseconds needs none.
4. Check the empty state: it says what is empty, why, and what the user can do next. An empty list and a failed request must not look the same, and an empty state must not read as a loading state.
5. Check the error state: the message says what failed in the user's terms, offers a retry that repeats the same request, and keeps the last good data visible instead of blanking the screen.
6. Check partial and stale: one widget failing while the page works, a refresh that returns cached numbers, and a timestamp on the data. Show the age, and mark the numbers as stale rather than presenting them as current.
7. Check the transitions: loading to empty, error to loading on retry, and a route change that shows the previous screen's data for a frame. A state that exists but is unreachable in a preview is a state nobody tested.
8. Return `screen | fetch | missing state | what the user sees now | fix`. Label each finding `confirmed`, `possible` or `not checked`, and say how you reached the state, such as a throttled network, an offline toggle or a forced error.

## Worked checks

- A feed that fails shows the same empty box as a feed with no messages, so the user waits for data that will never arrive. The error state needs its own copy and a retry.
- The dashboard renders zeros while the first request is in flight, and a user reads "0 calls today" as a fact. Zeros and loading must be different states.
- A retry button re-mounts the component, which clears the error and shows a spinner for the same request that just failed. Retry has to keep the context and the attempt count.
- A refresh returns cached numbers with no timestamp, so stale data looks live. A relative age next to the number is the cheapest fix.
