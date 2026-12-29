---
name: dependency-major-upgrade-plan
description: Plan a major version upgrade of a dependency before starting it. Inventory the breaking changes against the code that uses them, stage the rollout, and decide the rollback before the first commit.
---

# Dependency Major Upgrade Plan

Use before a major version bump, when an upgrade has been deferred for months, and when a security or support deadline forces one. This plans one upgrade. It does not perform it.

1. Pin what is being upgraded and why: the current version, the target, the reason (security, end of support, a needed feature), and the deadline that makes it urgent. An upgrade with no deadline loses to every other task.
2. Read the release notes for every major version in between, not only the target. Collect the breaking changes into a list with the API or behavior each one touches, and mark the ones this project uses.
3. Find the usages in the code: call sites of changed APIs, configuration keys that moved, removed defaults, changed error types and changed serialization. A symbol search is a start; a type check after the bump finds the rest.
4. Check the transitive effect: a shared library that still depends on the old major, a plugin ecosystem that lags, a framework that pins the version, and a peer range that forbids the target. An upgrade blocked by a peer range is a coordination task, not a code change.
5. Plan the order of work: bump and fix on a branch, run the suite, then ship behind a flag or to staging before production. Name the parts that cannot be staged, such as a database format change or a serialized payload already in the wild.
6. Decide the rollback before starting: the previous version pinned, whether the new version writes data the old one cannot read, and how long the rollback stays possible. A rollback that loses everything written after the upgrade is not a rollback.
7. Check what the upgrade costs after the merge: deprecated APIs the project now depends on, new warnings, a bundle or image size change, and a license change between the versions.
8. Return `breaking change or risk | where it is used | work required | stage | rollback impact | owner`. Label each finding `confirmed`, `possible` or `not checked`. Do not start the upgrade with an unknown list of breaking changes.

## Worked checks

- The notes for two skipped majors remove a method the project calls in 14 places. A symbol search finds 11 and the type checker finds the other three, which is why the bump runs before the count is trusted.
- A plugin ecosystem has no release compatible with the new major and its peer range forbids it. The plan is coordination with that release, not a code change.
- The new version changes the on-disk format of a cache the old version cannot read. Rolling back after an hour in production loses that hour of cached state, and the rollback plan has to say so before the deploy.
- The upgrade moves the package from a permissive license to a source-available one. The license change belongs in the upgrade decision, not in a changelog footnote.
