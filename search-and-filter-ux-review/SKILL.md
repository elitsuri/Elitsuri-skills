---
name: search-and-filter-ux-review
description: Review search and filtering on a data-dense screen. Check what the search covers, when it runs, what an empty result says, whether applied filters are visible and removable, and whether the state survives a reload or a shared link.
---

# Search and Filter UX Review

Use on a roster, a feed, an inbox or any list people narrow down to find one item. This reviews the search and filter behavior. Where the state lives in the URL is covered by the routing review, which this one references.

1. Write the finding task: what a person types and what they expect to match. A search that only covers names when people search by status or tag is a search that fails silently.
2. Check when it runs: on submit, on a debounce, or on every keystroke, and whether a slow result can land after a newer one and overwrite it. Cancel the previous request or tag it with the query.
3. Check the empty result: it says what was searched, offers to clear the filters, and does not look like a loading state or an empty dataset. "No results" with no way out is a dead end.
4. Check the applied filters: visible as chips or a summary, removable one at a time, and clearable all at once. A filter that is applied but invisible makes the user think the data is missing.
5. Check the combination rules: does a new filter replace or add to the current one, is the result count shown before the user commits, and does an impossible combination explain itself rather than returning nothing.
6. Check the phone interaction: a search field that opens with the keyboard, a clear button inside the field, filters in a sheet rather than a cramped row, and no filter that requires a horizontal scroll to reach.
7. Check persistence: the query and filters survive a reload, a back navigation and a shared link, and the list returns to the top when the criteria change rather than staying at the old scroll offset.
8. Return `control | what it does now | what the user expects | fix`, label each finding `confirmed`, `possible` or `not checked`, and include the query you typed and the filters you applied.

## Worked checks

- Search matches names only, so a user searching a status word gets nothing while twelve rows match it. State what search covers, or search the visible columns.
- Results arrive on every keystroke with no cancellation, so a slow request for "no" lands after the fast one for "noa" and replaces the results with the wrong list. Tag each response with its query.
- Two filters can be applied at once and neither is shown anywhere, so the user believes the roster has four agents. Chips with a clear-all control make the state visible.
- The filter state lives in component memory, so a reload clears it and the narrowed view cannot be shared with a colleague. Put it in the query string, as the routing review describes.
