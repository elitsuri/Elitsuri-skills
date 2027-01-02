---
name: client-state-review
description: Review where a web app keeps its state and who owns it. Check server data in a client store, duplicated copies, derived values recomputed by hand, state that outlives its screen, and the one source of truth for a value.
---

# Client State Review

Use when a feature needs the same data in three places, when two screens disagree, and before adding a state library. This reviews where state lives and who owns it; the cost of re-rendering after a change belongs to the render performance review.

1. List the values the client holds and sort them into three buckets: server data, UI state, and derived values. Most "state management problems" are server data being treated as UI state.
2. Check for two copies of one fact: a user object in the store and in a component, a list fetched by two screens, a count kept alongside the list it counts. Each copy is a future disagreement.
3. Check what is derived and computed by hand: totals, filtered lists, unread counts. Derive them from the source at render, or memoize them from the source, never store them as a fourth copy that someone must remember to update.
4. Check the owner of each piece: the screen, the route, the whole app, or the URL. A filter that lives in the app store outlives the screen that set it; a filter in the URL can be shared.
5. Check the lifetime: state that survives navigation when it should reset, and state that resets when it should persist. A draft that vanishes on a tab switch and a modal that reopens are the same bug in opposite directions.
6. Check the write path: three components writing the same value, an effect that syncs two stores, and a callback that updates a parent that updates a sibling. Name the single writer for each value.
7. Check what the store does on failure: an optimistic write with no rollback, a cache entry that never invalidates, and an error that leaves the store in a half-updated shape.
8. Return `value | where it lives | who writes it | problem | fix`, label each finding `confirmed`, `possible` or `not checked`, and say how many components read the value you are proposing to move.

## Worked checks

- The unread count is stored next to the message list and updated by hand in four places, so after a reconnect the badge says 14 and the list shows 9. Derive the count from the list.
- The same agent roster is fetched by the home screen and the comms screen into two stores, so a status change on one screen is invisible on the other. One server cache keyed by the resource.
- A search filter lives in the app store, so it persists after the user leaves the screen and the next visit shows a filtered list with no visible cause. Scope it to the screen or put it in the URL.
- A profile edit writes to the store and then refetches, so a failed refetch leaves the optimistic value in place forever. Invalidate the cache entry on failure.
