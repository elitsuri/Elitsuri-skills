# Nitzotz: Nebula Guardians (ניצוץ: שומרי הערפילית)

Original Hebrew RTL merge-strategy game. Rebuilt 2026-12-24 from the GPT spec
after Eli rejected Orbital Forge. Game UI is Hebrew RTL; this doc is English.

## Game
- 4x4 board, swipe to slide, identical stars merge into bigger stars
  (11 tiers, from ניצוץ to לב הערפילית). Glowing original orbs, no emoji tiles,
  truly square board with equal cells at any screen size, safe-area padding.
- Unique mechanic: every merge fills the light-energy meter; when full, the
  player taps a star and a light pulse moves it into an adjacent empty cell.
- 12 levels with targets, move limits, blocked cells, star ratings (1-3),
  stardust rewards; deterministic daily challenge; daily missions.
- Screens: home (continue / levels / daily / missions / collection / settings),
  level map, game (target, moves left, score, energy meter, pause), result,
  collection (discovered stars + nebula themes bought with stardust), settings.
- 3-step tutorial on first launch (replayable from settings).
- Original WebAudio ambient pad music + slide/merge/pulse/win/lose effects,
  volume sliders, short vibration with off switch.
- Versioned local save, atomic-ish write (tmp key -> main -> clear),
  corrupt-save fallback. Fully offline: no INTERNET permission, only VIBRATE.
- Monetization: isolated disabled interface only. No ads, no purchases,
  no SDK, no keys, nothing rendered in the UI.

## Build
- `bash build-android.sh` — aapt2 + javac + d8 + zipalign + apksigner +
  bundletool with the shared toolchain in `../../toolchain/`
  (Gradle daemon is blocked on this machine).
- Output: `release/nitzotz-nebula-debug.apk` (101K, apksigner verify OK) and
  `release/nitzotz-nebula.aab` (97K, bundletool validate OK).
  Package `com.nitzotz.nebula`, version 1.0, minSdk 24, targetSdk 36.
  Debug-signed only — Play upload needs Eli's own release/upload key.

## Tests
- `node tests/test-logic.js` — 26/26 passed (merge rules, blocked cells,
  tile-identity moves, energy, pulse, win/lose/stars, daily determinism,
  save validation + atomic write, disabled monetization, 235-move random
  play invariants across 4 levels).
- Real headless-Chrome renders at 1080x1920, 1080x2400 and 720x1280 in
  `store/screenshots/` (home, game, level map, collection, missions).
  Board verified square with equal cells in all three aspect ratios.

## Not published — missing for Google Play
1. Play developer account (one-time US$25 + identity verification) — Eli's
   explicit approval required; nothing paid.
2. Eli's release/upload signing key (Play App Signing) instead of debug key.
3. Privacy policy public URL (draft in `store/`), Data Safety + content
   rating forms in Play Console.
4. New personal account: 12 closed testers for 14 days before production.
5. Real-device test (not done yet — renders verified in headless Chrome only).
6. AdMob account/units only if ads are ever wanted; currently none.
