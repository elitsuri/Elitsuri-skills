---
name: secrets-rotation-review
description: Plan and verify the rotation of a credential or key before and after it changes. Check who holds it, the overlap that keeps the service up, how the new value is proven and the old one revoked, and what breaks when a rotation is missed.
---

# Secrets Rotation Review

Use before rotating a credential, when a credential may have leaked, and when an audit asks whether rotation actually happens. This reviews one credential's rotation. It does not store, print or transmit the credential itself.

1. Name the credential precisely: what it authenticates, which systems accept it, where it is stored, who and what can read it, and the blast radius if it leaks. "The API key" is usually several keys with different scopes and different holders.
2. Inventory every holder before rotating: application instances, cron jobs, CI secrets, a vendor's configuration, a developer's local environment, a support tool, a printed runbook. A rotation that misses one holder produces an outage at the next restart, sometimes days later.
3. Choose the pattern the system supports: two valid keys with an overlap, a versioned secret with a grace period, or a hard cutover with a maintenance window. Record the overlap window and how it is bounded, because an overlap nobody closes is the same as never rotating.
4. Sequence it: create the new credential, distribute it to every holder, verify each holder uses it, then revoke the old one after the last holder has switched and anything signed with it has expired. For signed tokens, the old verification key stays published until the longest token lifetime has passed.
5. Verify with evidence rather than a green deploy: a call that only the new credential can make, the old credential's last-used timestamp falling to zero, and the audit log showing the old one revoked. Record the timestamps.
6. Handle the awkward holders explicitly: a vendor who has to change their side, a mobile app with a shipped key, an integration that cannot do zero downtime, a device that is offline. Each gets an owner and a date, not a hope.
7. Set the interval from the risk and the effort, and put the next rotation date somewhere that will actually fire. Check it against the provider's maximum credential lifetime: a 90-day policy on a credential that expires in 30 days is a rotation you are already missing.
8. Return `credential | holders | pattern and overlap window | verification evidence | old credential revoked at | next rotation date and owner | risk if missed`. Label each finding `confirmed`, `possible` or `not checked`. Never paste a credential value into the review.

## Worked checks

- A key is rotated in the CI secret and the application restarts cleanly, but a nightly report job reads the same key from its own configuration and fails at 02:00. The holder inventory was incomplete, and the failure arrives hours after the change looked successful.
- Two valid keys are issued with a two-week overlap and the old key still works four months later. The overlap was never closed, so the rotation achieved nothing: an old leaked copy still works.
- A token-signing key is replaced and the old public key is removed from the verification set immediately. Tokens issued before the change fail for the rest of their lifetime, which logs out every active user. Keep the old key published until the longest token lifetime has passed.
- The provider caps a credential's lifetime at 30 days while the internal policy says 90. The policy is the finding: the credential expires first, so the real interval is 30 days and the calendar has to say so.
