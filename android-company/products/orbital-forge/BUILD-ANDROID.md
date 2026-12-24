# Building Orbital Forge for Android

State 2026-12-24: APK and AAB built and verified on this machine.
- release/orbital-forge-debug.apk — apksigner verify OK
- release/orbital-forge.aab — bundletool validate OK
- package com.orbitalforge.game, versionCode 1, versionName 1.0,
  minSdk 24, targetSdk 36. Debug-signed only.

## Rebuild
`./build-android.sh` (toolchain in ../../toolchain, not in Git:
JDK 17 + Android SDK + bundletool, all free, installed 2026-12-24).
Gradle daemon communication is blocked on this machine, so the script
builds with aapt2 + javac + d8 + zipalign + apksigner + bundletool.
android-app/ also holds a standard Gradle project for Android Studio.

## Missing for publication
- Google Play developer account: one-time US$25 fee + identity verification
  (Eli approval + payment; personal accounts also need 12 closed testers
  for 14 consecutive days before production)
- Eli's own release/upload key + Play App Signing enrollment
- Privacy policy hosted at a public URL (store/privacy-policy.html ready)
- Data Safety + content rating forms in Play Console
- AdMob account + app/unit IDs if ads are enabled (placeholder code only)
