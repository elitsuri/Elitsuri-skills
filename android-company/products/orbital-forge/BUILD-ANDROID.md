# Building Orbital Forge for Android

Current state: playable HTML5 in www/, Capacitor-ready. No APK/AAB exists yet
because the build machine has no Java/Android SDK (verified 2026-12-24).

## To build (on a machine with tooling, or after installing it)
1. Install JDK 17+, Android Studio / Android SDK, Node 20+.
2. `npm i @capacitor/core @capacitor/cli @capacitor/android`
3. `npx cap init "Orbital Forge" com.orbitalforge.game --web-dir=www`
4. `npx cap add android && npx cap sync`
5. AdMob: `npm i @capacitor-community/admob`, configure app ID + unit IDs
   from Eli's AdMob account (never commit real keys to a public repo;
   inject via local config / CI secrets).
6. Release: generate a signing keystore (store it securely, never in Git),
   build signed AAB in Android Studio: Build > Generate Signed App Bundle.
7. Upload to Play Console only after Eli's explicit publish approval.

## Missing for publication
- Google Play developer account (one-time fee; Eli approval required)
- AdMob account + app/unit IDs (Eli)
- Privacy policy hosted at a public URL
- Data Safety + content rating forms in Play Console
- Closed testing track if Google requires it for the account type
