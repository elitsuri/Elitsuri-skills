---
name: risky-diff-review
description: Review a pull request diff for the changes that cause incidents later, whatever the feature is. Swallowed errors, removed timeouts, unbounded queries, moved permission checks and quiet default changes.
---

# Risky Diff Review

Use on any pull request that touches a request path, a data write or an authorization check, and when a small diff claims to be trivial. This reviews the change, not the author. It is not a style review.

1. Read the diff for intent first: what the change claims to do, which files it touches, and whether the tests changed with it. A change with no test is not automatically wrong, but it is where the review starts.
2. Look for the patterns that cause incidents later, whatever the feature: an exception swallowed, a timeout removed, a retry added, a permission check deleted or moved, a default changed, a fallback that silently returns empty, and a broad catch wrapped around a new call.
3. Check the data path: a query inside a loop, an unbounded query or list, a new endpoint without pagination, a write without a transaction where two writes must agree, and a read that assumes an index exists.
4. Check the failure path: what happens when the new dependency times out, returns an error, returns an empty body, or returns a shape the code does not expect. Name the branch, not the principle.
5. Check the security surface: a new endpoint without an authorization check, an identifier taken from the request and used without an ownership check, a log line with a value that should not be logged, and a template that renders user input.
6. Check the rollout: a migration in the same change, a flag default that changes behavior for everyone, a breaking change to a response shape, and anything that needs an order between deploy and migration.
7. Check the diff's own hygiene: commented-out code, a debug print, a TODO that should block the merge, a version bump without a changelog line, and a test disabled to make the build pass.
8. Return `file and hunk | pattern | why it matters here | question for the author | severity`. Label each finding `confirmed`, `possible` or `not checked`. Ask about the risky lines; do not rewrite the author's change.

## Worked checks

- A `try/except: pass` is added around a payment call "to stop the noise". The exception now hides a failed charge and the order looks paid. The question is which failure was being hidden.
- A 30-second timeout is removed from an HTTP client "because it was failing". Without it the request hangs until the socket gives up and the worker pool drains under load.
- A new list endpoint returns every row from a 400,000-row table. The missing pagination passes review against a test database with twelve rows.
- A permission check moves from the controller into the template, so the API path no longer enforces it. The diff is small and the effect is a broken authorization boundary.
