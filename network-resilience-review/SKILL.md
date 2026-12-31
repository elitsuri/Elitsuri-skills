---
name: network-resilience-review
description: Review how a client behaves when the network is slow, flaky or gone. Check timeouts, retries with backoff, duplicate requests, offline detection and what the user is told, plus how an optimistic update is rolled back.
---

# Network Resilience Review

Use on any screen that calls an API from a phone, and after the first report of "it just spun". This reviews the client's behavior under a bad network. Server-side cache keys and server retry policy are a different review.

1. List the requests one screen makes, and for each one the timeout, the retry policy and what the user sees while it waits. A request with no timeout is a spinner with no end.
2. Check retries: an exponential backoff with jitter, a cap on attempts, and retries only for idempotent or safe requests. A retried payment is a second payment.
3. Check duplicate requests: the same call fired by a double tap, by two components mounting at once, or by a retry that raced the original. Deduplicate in flight and disable the control while it is pending.
4. Check the offline path: whether the client notices it is offline, whether the banner says what still works, and whether a request made offline is queued or dropped with a clear message.
5. Check optimistic updates: what the user sees before the server confirms, and what happens when the confirmation never comes. An optimistic insert with no rollback leaves a message that does not exist.
6. Check the stale path: what is shown from cache, how old it is, and whether the user can tell. A cached number with no timestamp is a wrong number presented as current.
7. Check the slow-network experience: skeletons that match the final layout, a progress signal for anything over a second, and a cancel that actually aborts the request.
8. Return `request or flow | condition | what happens now | what the user sees | fix`, label each finding `confirmed`, `possible` or `not checked`, and say how you produced the condition, such as throttling, offline mode or a forced 500.

## Worked checks

- The save button stays enabled while the request is in flight, so a double tap sends two writes and the second one wins. Disable it and deduplicate in flight.
- A retry policy retries a POST three times with no idempotency key, so a timeout on a slow network creates three orders. Retry only safe methods, or send a key the server can deduplicate on.
- An optimistic message appears in the feed and the request fails, so the message stays on screen and never reaches the server. Roll it back with a visible failed state and a retry.
- The client keeps showing cached counters with no timestamp after the socket drops, so a stale number reads as live. Mark the data stale and show its age the moment the connection drops.
