---
name: chunk-load-deploy-skew-review
description: Review what happens to an open browser tab when a new version deploys. Check stale chunk requests, the blank screen after a failed import, reload-once handling, cache headers for the entry file, and writes sent by an old client to a new API.
---

# Chunk Load and Deploy Skew Review

Use on any app that ships hashed assets behind a CDN, and after the first report of a white screen that a refresh fixes. This reviews version skew between a deployed build and a tab that is still open. Server-side cache keys and invalidation belong to the cache key review. This review covers the browser's copy of a build that has been replaced.

1. List what the entry document loads: the hashed script and style bundles, the lazily imported route chunks, and any asset referenced by a hardcoded path.
2. Check the cache headers on the entry document: it must be revalidated on every load (`no-cache` or a short max-age), while hashed assets can be immutable for a year. A cached entry document pointing at deleted chunks is the root of the whole failure.
3. Reproduce the skew: open the app, deploy a new build, then navigate to a route whose chunk no longer exists. Note exactly what the user sees: a spinner forever, a blank page, or a caught error.
4. Check the import failure path: whether a failed dynamic import is caught by an error boundary, whether the boundary offers a reload, and whether it reloads once rather than looping.
5. Check the reload-once rule: a version marker in the page, compared against the server on focus or on a failed import, with one automatic reload per version and a manual button after that. An unconditional reload on every error is a loop.
6. Check in-flight writes: a form submitted from an old client to a new API, a request with a field the new API no longer accepts, and a websocket that reconnects with an outdated protocol version.
7. Check the long-open tab: a dashboard left open overnight that keeps a stale bundle, polls a deleted endpoint, or shows numbers from a deploy ago with no sign.
8. Return `asset or flow | what the user sees | how you reproduced it | fix`, label each finding `confirmed`, `possible` or `not checked`, and state the deploy and the tab age you tested with.

## Worked checks

- Navigating to the comms route after a deploy requests a chunk the CDN no longer has, and the router renders nothing. An error boundary that offers a reload, plus a one-time automatic reload, turns a white screen into a recoverable state.
- The entry document is served with a one-hour max-age, so a tab opened before the deploy keeps loading deleted chunks for an hour. Revalidate the document on every load.
- An error boundary reloads on every caught error, so a deterministic render bug reloads the page forever. Reload once per version marker and then show the error.
- A form left open across a deploy posts a field the new API rejects with a 400 the old client does not display, so the user sees a spinner and the data is lost. Version the endpoint or handle the rejection explicitly.
