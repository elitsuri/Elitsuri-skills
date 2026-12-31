---
name: spa-routing-review
description: Review the navigation of a single-page app. Check that a deep link works cold, that back and forward behave, that every route has a title and a not-found state, and that filters live in the URL instead of in memory.
---

# SPA Routing Review

Use before a launch, after a router change, and whenever a shared link opens the wrong screen. This reviews routes, links and URL state. Scroll behavior and fixed chrome belong to the mobile scroll review. Scroll restoration and content hidden under fixed bars belong to the mobile scroll layout review. This review covers routes, links and URL state.

1. List every route, including the ones that only exist as a hash fragment, and mark which are reachable from the UI and which are reachable only by typing a URL. Both must render.
2. Test a cold deep link: paste a real route URL into a new tab with no session and no prior navigation. A route that only works after visiting the home screen is a broken link.
3. Check the not-found path: an unknown route renders a real screen with a way back, not a blank page or a silent redirect to home that loses the user's intent.
4. Check back and forward: each navigation adds one entry, a filter change does or does not add one by a rule you can state, and the back button never leaves the app in a state it cannot render.
5. Check the URL as state: filters, search text, the selected tab and pagination live in the query string, so a reload or a shared link reproduces the screen. State that exists only in memory cannot be shared.
6. Check the document title and the meta description per route, since a tab and a history entry both carry the title, and a screen reader announces it on navigation.
7. Check the loading and error path per route: a route that fetches shows a state, a route whose data fails offers a retry, and a slow chunk does not leave the previous screen frozen with no sign.
8. Return `route | what breaks | how you reached it | fix`, label each finding `confirmed`, `possible` or `not checked`, and include the exact URL you tested.

## Worked checks

- The comms screen is reachable only after the home screen mounts a store, so a cold link to it renders an empty shell. Load the data the route needs from the route.
- An unknown hash renders a blank page with no navigation, so a mistyped or expired link looks like a crash. A not-found route with a link home is the fix.
- A search filter is component state, so a reload clears it and the result cannot be shared. Put it in the query string and read it on mount.
- Every route keeps the same document title, so three open tabs are indistinguishable and a screen reader announces the app name on every navigation. Set the title per route.
