# Android AI Company

Original Android apps/games studio. Built 2026-12-24.
Truth rule: no invented downloads, revenue, agents, or progress. A product is
"published" only when it is live on Google Play.

## Products
| # | Product | Genre | Status |
|---|---------|-------|--------|
| 1 | Orbital Forge | Merge + idle | Rejected by Eli 2026-12-24, superseded by Nitzotz |
| 1b | Nitzotz: Nebula Guardians (ניצוץ) | Merge strategy, Hebrew RTL | APK + AAB built (target API 36), 26/26 tests, NOT published |
| 2 | Daily Logic + Focus | Daily puzzle + utility | Planned next |
| 3 | Stackline | One-thumb arcade stacker | Planned, experiment only |

## Reality check (2026-12-24, updated)
- Nitzotz: Nebula Guardians rebuilt 2026-12-24 evening from the GPT spec after
  Eli rejected Orbital Forge: 12 levels, light-pulse mechanic, daily
  challenge + missions, collection/themes, tutorial, original WebAudio music.
  `products/nitzotz-nebula-guardians/release/nitzotz-nebula-debug.apk` (101K,
  apksigner verify OK) + `nitzotz-nebula.aab` (97K, bundletool validate OK),
  package com.nitzotz.nebula, minSdk 24, targetSdk 36, debug-signed only,
  no INTERNET permission. 26/26 logic tests; real renders at 1080x1920,
  1080x2400, 720x1280. NOT published, no real-device test yet.
- Free toolchain installed in `toolchain/` (not in Git): Temurin JDK 17,
  Android SDK platform 34+36, build-tools 34+36, Gradle 8.7, bundletool.
  sdkmanager could not use the machine proxy, so SDK packages were fetched
  directly; Gradle daemon communication is blocked on this machine, so the
  build uses aapt2+javac+d8+apksigner+bundletool via
  `products/orbital-forge/build-android.sh`.
- Built and verified: `products/orbital-forge/release/orbital-forge-debug.apk`
  (apksigner verify OK) and `release/orbital-forge.aab` (bundletool validate
  OK), package com.orbitalforge.game, version 1.0, minSdk 24, targetSdk 36.
  Both are signed with a debug key only — Play upload needs Eli's own
  release/upload key (Play App Signing) before submission.
- Store assets ready: icon-512.png, screenshots 1080x1920 + 1080x2400
  (real browser renders of the game), privacy-policy.html ready to host.
- No Google Play developer account is known/paid. Publishing requires Eli's
  explicit approval and Google's one-time US$25 developer fee, identity
  verification, and (personal accounts) 12 closed testers for 14 days.
- No AdMob account/units configured. Ad code is placeholder-only, no keys.
- Revenue so far: 0. Downloads: 0. Published apps: 0.

## Layout
- company/ — market research, roadmap, dashboard
- products/orbital-forge/ — rejected first game (kept for reference)
- products/nitzotz-nebula-guardians/ — current game, android-app, build script, release, store
