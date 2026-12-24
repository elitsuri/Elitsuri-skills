#!/usr/bin/env bash
# Build Nitzotz Nebula Guardians APK (debug-signed) + AAB without Gradle.
# Toolchain lives in ../../toolchain (JDK 17 + Android SDK, installed 2026-12-24).
# Gradle daemon communication is blocked on this machine, so this script uses
# aapt2 + javac + d8 + zipalign + apksigner + bundletool directly.
set -euo pipefail
cd "$(dirname "$0")"
export JAVA_HOME="$HOME/workspace/android-company/toolchain/jdk"
export PATH="$JAVA_HOME/bin:$PATH"
SDK="$HOME/workspace/android-company/toolchain/android-sdk"
BT="$SDK/build-tools/36.0.0"
API=36
cp www/index.html www/game-logic.js android-app/app/src/main/assets/www/
rm -rf build-manual/gen build-manual/classes build-manual/dex build-manual/aab
mkdir -p build-manual/gen build-manual/classes build-manual/dex build-manual/aab
"$BT/aapt2" compile --dir android-app/app/src/main/res -o build-manual/res.zip
"$BT/aapt2" link -o build-manual/app-unsigned.apk -I "$SDK/platforms/android-$API/android.jar" \
  --manifest android-app/app/src/main/AndroidManifest.xml -A android-app/app/src/main/assets \
  --java build-manual/gen --min-sdk-version 24 --target-sdk-version $API \
  --version-code 1 --version-name 1.0 build-manual/res.zip
javac -source 17 -target 17 -cp "$SDK/platforms/android-$API/android.jar" \
  -d build-manual/classes android-app/app/src/main/java/com/nitzotz/nebula/MainActivity.java
"$BT/d8" --lib "$SDK/platforms/android-$API/android.jar" --output build-manual/dex \
  build-manual/classes/com/nitzotz/nebula/MainActivity.class
(cd build-manual && zip -q app-unsigned.apk -j dex/classes.dex)
"$BT/zipalign" -f 4 build-manual/app-unsigned.apk build-manual/app-aligned.apk
if [ ! -f build-manual/debug.keystore ]; then
  keytool -genkeypair -keystore build-manual/debug.keystore -storepass android -keypass android \
    -alias androiddebugkey -keyalg RSA -keysize 2048 -validity 10000 -dname "CN=Android Debug,O=Android,C=US"
fi
"$BT/apksigner" sign --ks build-manual/debug.keystore --ks-pass pass:android --key-pass pass:android \
  --out release/nitzotz-nebula-debug.apk build-manual/app-aligned.apk
# AAB
"$BT/aapt2" link --proto-format -o build-manual/aab/base.zip -I "$SDK/platforms/android-$API/android.jar" \
  --manifest android-app/app/src/main/AndroidManifest.xml -A android-app/app/src/main/assets \
  --min-sdk-version 24 --target-sdk-version $API --version-code 1 --version-name 1.0 build-manual/res.zip
(cd build-manual/aab && unzip -q -o base.zip && rm base.zip && mkdir -p manifest dex \
  && mv AndroidManifest.xml manifest/ && cp ../dex/classes.dex dex/ \
  && zip -qr ../base-module.zip manifest dex res assets resources.pb)
java -jar "$HOME/workspace/android-company/toolchain/bundletool.jar" build-bundle \
  --modules=build-manual/base-module.zip --output=release/nitzotz-nebula.aab --overwrite
jarsigner -keystore build-manual/debug.keystore -storepass android -keypass android \
  release/nitzotz-nebula.aab androiddebugkey >/dev/null
"$BT/apksigner" verify release/nitzotz-nebula-debug.apk
java -jar "$HOME/workspace/android-company/toolchain/bundletool.jar" validate --bundle=release/nitzotz-nebula.aab >/dev/null
ls -lh release/; sha256sum release/*
