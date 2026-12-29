---
name: mobile-release-readiness-check
description: Check a mobile app build before it goes to a store or a staged rollout. Match permissions and privacy declarations to what the code does, verify versioning, and plan the rollout and the rollback.
---

# Mobile Release Readiness Check

Use before uploading a build to a store, before a staged rollout, and after adding a third-party SDK. This checks one release. It does not submit anything to a store.

1. Fix the release identity: bundle id or application id, version name and version code or build number, signing key, and the track it targets (internal, beta, staged, production). A repeated build number is rejected, and the wrong signing key ships under another identity.
2. Match declared permissions and capabilities to the code: every permission requested is used, every capability used is declared, and nothing was added by a dependency the store will ask about. An unused camera permission is a review question and a privacy liability.
3. Check the privacy declarations against actual collection: what is collected, whether it is linked to the person, whether it is used for tracking, and which SDKs collect on their own. The store form and the app's behavior have to agree, and a third-party SDK can break that agreement in an update.
4. Check the store metadata: screenshots of the current screens, a description that matches the build, content rating, support contact, and the data-safety answers that changed with this release.
5. Check the rollout plan: percentage per day, the crash and ANR thresholds that pause it, the audience excluded, and who watches the dashboard. A staged rollout without a pause criterion is a slow full release.
6. Check the rollback: whether the store allows one for this change, whether the app's own data migration can be reversed, and whether a server-side flag can disable the feature without a new build. A migration inside the app is the part that cannot be rolled back.
7. Check the build itself: a release build and not a debug one, no test endpoints or verbose logging, no embedded keys beyond those that must ship, and the size against the store's limits.
8. Return `item | declared | actual | store requirement | finding | action`. Label each finding `confirmed`, `possible` or `not checked`. Do not submit the build as part of this review.

## Worked checks

- The app requests background location, the code only uses location while a screen is open, and the data-safety form says "approximate location, not collected". Three statements and three different answers.
- Version code 41 was already uploaded to the internal track, so the upload is rejected. The build number has to exceed anything already accepted, not just the last production release.
- A staged rollout reaches 100 percent on the first day because the pause criteria were never configured. The plan has to name the crash threshold that stops it.
- An analytics SDK updated in this release starts collecting an identifier the privacy form does not mention. The declaration changes with the dependency, not with the next release.
