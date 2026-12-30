---
name: third-party-outage-readiness
description: Check what happens to a product when a provider it depends on goes down. Review timeouts, retries, circuit breaking, the degraded path and the state a failure leaves behind.
---

# Third-Party Outage Readiness

Use before adding a provider, before a launch that depends on one, and after an outage that started somewhere else. This reviews one product's dependence on its providers. It does not replace a status page.

1. List the third parties in the request path: payment, email, SMS, maps, search, auth, storage, analytics, and the one nobody remembers. Mark each as blocking (the request cannot complete without it) or optional (the product works without it).
2. Check the timeout on every call. A call with no timeout, or with a default that waits forever, turns the provider's slowdown into your outage because workers wait instead of failing fast.
3. Check retries: bounded attempts, exponential backoff with jitter, and a circuit breaker or bulkhead so a failing provider does not consume every worker. A retry storm at the provider is also how an account gets limited.
4. Check the degraded path for each optional dependency: a hidden feature, a cached result, a queue for later, or a clear message. A blank page is not a degraded path.
5. Check the blocking ones: can the request be accepted and completed later, or does it fail? If it fails, the message has to say the problem is temporary and what to do, and it has to be distinguishable from the person's own mistake.
6. Check the state a failure leaves behind: a charge taken but the order not recorded, an email sent twice, a webhook arriving later with no record to attach to. Name the reconciliation for each.
7. Check what tells you it is happening: a per-provider error rate and latency metric, an alert before customers complain, and a status-page subscription someone actually reads.
8. Return `provider | blocking | timeout | retry and breaker | degraded path | state left behind | signal | finding`. Label each finding `confirmed`, `possible` or `not checked`. Do not disable a provider to test the fallback in production.

## Worked checks

- The payment provider call has no timeout. When the provider slows to ten seconds per request, every checkout worker is blocked and the whole site stops serving, not only checkout.
- Email is treated as blocking at signup, so a provider outage means nobody can register. The account could be created and the verification mail queued instead.
- A retry on a failed charge creates a second charge when the first succeeded and the response was lost. The retry needs an idempotency key from the first attempt.
- Nothing measures the provider's error rate, so the first signal is the support queue. A status-page subscription exists and nobody reads it during the incident.
