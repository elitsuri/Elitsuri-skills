---
name: api-rate-limit-client-review
description: Review an outbound client against the rate limits of the API it calls before traffic grows. Check the limit model, retry behavior, concurrency, idempotency and what happens when the limit is hit.
---

# API Rate Limit Client Review

Use before a client's traffic grows, after a provider throttle, and when a batch job fails in the middle of the night. This reviews one client against one provider's published limits. It does not negotiate a quota increase.

1. Read the limits as they apply to this account: requests per second and per minute, burst allowance, per-endpoint limits, daily quotas, concurrency limits, and whether the limit is per key, per tenant or per IP. A limit that applies per endpoint changes the design.
2. Check what the client does on a `429`: whether it reads `Retry-After`, backs off exponentially with jitter, retries immediately, or gives up. A client that retries in a tight loop turns a throttle into an outage.
3. Check concurrency: a fixed pool larger than the allowed concurrency, an unbounded fan-out over a list, and a worker count that multiplies with instances. The provider sees every replica, so the client's own cap has to be divided by the fleet size.
4. Check idempotency before retrying: a `POST` retried without an idempotency key can create duplicates, while a `GET` retried is safe. Name which requests may be retried and which need a key or must not be retried at all.
5. Check queueing and backpressure: what happens to work when the limit is reached, whether it is buffered in memory without a bound, and whether the buffer is dropped or persisted. Unbounded in-memory buffering is a memory leak on a schedule.
6. Check the client's own accounting: whether it measures its request rate, its `429` rate and its retry rate, and whether an alert fires when the `429` rate rises. Without that, the first sign is a failed batch.
7. Check the plan for real quota exhaustion: a daily quota that waiting cannot reset, a fallback path, and a way to tell a temporary throttle from a hard limit.
8. Return `limit | client behavior | evidence | risk | fix`. Label each finding `confirmed`, `possible` or `not checked`. Report the limits you verified and where you read them.

## Worked checks

- A worker pool of 20 across four replicas sends up to 80 concurrent requests against a limit of 10 per second. The pool is per process and nobody divided it by the fleet size.
- On a `429` the client retries immediately with no delay, so a one-second throttle becomes a burst that extends the throttle. Add exponential backoff with jitter and honor `Retry-After`.
- A batch job retries `POST /orders` after a timeout without an idempotency key and creates duplicate orders. The retry policy has to name which calls are retryable.
- A daily quota of 10,000 is consumed by 09:30 and the client keeps retrying until midnight. A hard quota needs a fallback and an alert, not a retry.
