---
name: release-notes-audience-map
description: Turn release records into separate customer and support notes. Verify what shipped, who can use it, whether they must act, and what remains limited. Use for release-note drafting, not rollout approval or posting.
---

# Release Notes Audience Map

Treat the shipped state and the audience as different from the work done. Draft only; do not send, publish, announce a rollout or expose private release details.

1. Pin one release identifier, environment, observed state and observation time. Inventory evidence: release ticket or diff for intent, production rollout/config record for exposure, reproducible test or published help article for behavior. A merge or staging deploy does not prove customer availability.
2. Sort each item into `available`, `limited`, `upcoming`, or `internal only`. Name eligibility and rollout constraints when verified (e.g., plan, role, region, opt-in). If eligibility is unknown, hold the customer-facing item or draft it with an explicit placeholder, not an invented audience. Check date promises and defaults against current evidence.
3. Draft a customer entry in benefit-first terms: what changes for whom, how to find it, and whether any action is required by a confirmed date. Describe limitations plainly; don't claim measurable improvements without verified evidence. Give rollback or alternative steps only when verified and appropriate to share.
4. Draft a separate support entry if needed: eligibility checks, old/new behavior, documented workarounds and escalation triggers. Keep internal references or sensitive details out of customer notes. Don't include an unresolved vulnerability description or exploitation details in customer or support copy; refer disclosure matters to the authorized security owner.
5. Verify each user-visible sentence against a source and mark as-of time. Show held items and missing proof to the reviewer. Label both artifacts as drafts and retain the audience boundary.

Output: `Item | shipped state and as-of | eligibility | user action | customer draft | support draft | review holds`.

See [worked checks](examples/scenarios.md) for a limited release, a migration and a staging-only change.
