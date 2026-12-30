---
name: api-error-contract-review
description: Review the errors an API returns before clients depend on them. Check status codes against causes, a stable machine-readable code, the retry signal, and what an error body leaks.
---

# API Error Contract Review

Use before publishing an endpoint, when a client library has to handle failures, and after an incident caused by a misunderstood error. This reviews the error contract. It does not change a public shape without a deprecation path.

1. Collect the error responses of every endpoint: status codes, body shape, error codes, and what the client is meant to do with each. A contract that is only a status code leaves the client guessing.
2. Check status codes against causes: 400 for a malformed request, 401 for missing or invalid credentials, 403 for authenticated but not allowed, 404 for a missing resource the caller may know about, 409 for a state conflict, 422 for validation, 429 for rate limiting, and 5xx only for the server's own failure. A 200 with a success flag hides the failure from every proxy and client library.
3. Check the body: a stable machine-readable code, a human message that leaks nothing internal, field paths for validation errors, and a correlation id the person can quote. The shape has to be the same across endpoints so one client handler works everywhere.
4. Check the retry signal: the client has to know whether a retry can help, and `Retry-After` where the server knows. A retry on a 400 loops forever; no retry on a 503 gives up on a temporary failure.
5. Check what leaks: stack traces, SQL, internal hostnames, upstream provider messages passed through verbatim, and the difference between "user not found" and "wrong password" on a login endpoint.
6. Check the idempotency and conflict semantics: what a repeated create returns, what a stale update returns, and whether a conflict tells the client the current version.
7. Check the documentation against the code: every documented code exists and every error the code can return is documented. An undocumented 409 is a client bug waiting to be filed.
8. Return `endpoint | condition | status | code | body | retryable | finding`. Label each finding `confirmed`, `possible` or `not checked`. Do not change a public error shape without a deprecation path.

## Worked checks

- A validation failure returns 200 with a success flag set to false. Every client library, proxy and retry policy treats it as success, and the caller parses a string to find out what happened.
- A login endpoint returns "user not found" for an unknown address and "wrong password" for a known one, which turns the API into an account enumeration tool. One message and one code for both.
- A rate limit returns 429 without `Retry-After`. The client retries immediately, which extends the limit and looks like an attack.
- A 500 returns the upstream provider's error text verbatim, including its internal request id and a hint about the account. The client sees infrastructure it should never see.
