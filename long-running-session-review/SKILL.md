---
name: long-running-session-review
description: Review what happens to a browser tab that stays open for hours. Check memory and timer growth, token refresh, reconnection after sleep, the expired session, and the numbers that quietly go stale.
---

# Long Running Session Review

Use on a dashboard, a live feed or an operations screen that people leave open all day. This reviews the tab over hours; retry policy, timeouts and offline handling for one request belong to the network resilience review.

1. Leave the app open for the length of a real shift with the screen visible, then with the tab hidden, and note what changed: memory, timers, socket state, and what the numbers on screen claim.
2. Check the growth: a feed that appends forever, a chart that keeps every point, an array of log lines, and a listener added on every re-render. Watch the heap over an hour rather than a minute.
3. Check the timers: one interval per row for relative time, a poll that never stops when the tab is hidden, and a clock that drifts after the machine sleeps.
4. Check the connection: whether the socket reconnects with backoff after a laptop wakes, whether the app shows that it is disconnected, and whether the backlog replays without duplicates.
5. Check the session: an access token that expires while the tab is idle, a refresh that fails at 3 a.m., and what the user sees in the morning. A modal asking them to sign in again over stale numbers is the honest answer.
6. Check what the numbers mean after hours: a counter labeled "today" that crosses midnight, a "live" badge with a dead socket behind it, and a total that never re-fetches.
7. Check the wake path: after sleep, does the app refetch on visibility change, resume the stream, and drop the requests it queued while offline.
8. Return `area | what happens over time | what the user sees | fix`, label each finding `confirmed`, `possible` or `not checked`, and state how long you left it open and whether the tab was visible.

## Worked checks

- The feed appends every message and never trims, so after a shift the tab holds 40,000 rows and scrolling stutters. Cap the list and page older items on demand.
- Each row starts its own interval for its relative timestamp, so after two hours the tab runs about 700 timers and the battery drains. One shared ticker updating all labels fixes it.
- The socket reconnects silently after a laptop wakes, but the "live" badge stays green while the stream is dead, so the user reads stale numbers as current. Tie the badge to the connection state.
- The access token expires during the night and the refresh fails, so the morning view shows yesterday's numbers with no sign of the failure. Show an expired session state and stop presenting the data as current.
