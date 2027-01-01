---
name: pagination-infinite-scroll-review
description: Review how a long list is paged or extended. Check the loading trigger, position restore, the end state, duplicate and skipped rows, keyboard and screen-reader behavior, and whether infinite scroll makes the footer unreachable.
---

# Pagination and Infinite Scroll Review

Use on a feed, an inbox, a search result set or any list that outgrows one screen. This reviews how the list extends; row layout, column priority and sticky headers belong to the data table review.

1. Decide which mechanism the task needs: a numbered pager for a list people return to and reference, "load more" for a list people scan, and infinite scroll only for a feed where position does not matter.
2. Check the loading trigger: a sentinel with an observer rather than a scroll handler measuring offsets on every frame, a prefetch margin of about one screen, and no second request while one is in flight.
3. Check position restore: returning from a detail view puts the user back at the same row, and a page refresh does not silently reset to the top of a long list.
4. Check duplicates and skips: cursor paging on a stable key, not an offset, so a new item arriving at the top does not shift the next page. Say what happens when a row is deleted between pages.
5. Check the end state: the list says it is finished rather than silently stopping, and the last page with fewer items than expected is not treated as an error.
6. Check the count: a total that is shown must be honest, and a total that changes as the user scrolls is worse than no total at all.
7. Check accessibility: new items are not announced one by one, a "load more" control is a real button reachable by keyboard, and the list exposes how many items are loaded.
8. Check the collateral damage: an infinite scroll that makes the footer unreachable, breaks the back button, or loses the user's place when the tab is restored.

## Worked checks

- The next page is fetched by an offset, so a new message arriving at the top shifts every page by one and the user sees a duplicate row on each load. Use a cursor on a stable key.
- The feed loads forever and the footer with the legal links is never reachable, because the list keeps growing as the user approaches it. Load more on a button, or keep the footer reachable.
- Returning from a detail view rebuilds the list from the first page, so the user scrolls back through 200 rows to the one they opened. Restore the scroll position and the loaded pages.
- A screen reader user gets nothing when ten more items load, and the "load more" button is a div with a click handler. Use a button and announce the new count once.
