#!/usr/bin/env bash
# The WebView app of CI's emulator acceptance, built from the Android SDK's own
# tools as the runner has them -- aapt2, javac, d8, zipalign, apksigner -- with
# no Gradle and no third-party code, signed with a key made for this build.
#
#     bash test/testandroid/webview_app/build.sh build/webview-app.apk
set -euo pipefail

here=$(cd "$(dirname "$0")" && pwd)
out=${1:?usage: build.sh OUT.apk}
sdk=${ANDROID_HOME:?ANDROID_HOME is not set}
tools=$(ls -d "$sdk"/build-tools/* | sort -V | tail -n 1)
jar=$(ls -d "$sdk"/platforms/android-* | sort -V | tail -n 1)/android.jar
work=$(mktemp -d)
trap 'rm -rf "$work"' EXIT

"$tools/aapt2" link -o "$work/app.apk" --manifest "$here/AndroidManifest.xml" -I "$jar"
mkdir -p "$work/classes"
javac -nowarn -source 8 -target 8 -bootclasspath "$jar" -classpath "$jar" -d "$work/classes" \
  $(find "$here/src" -name '*.java')
"$tools/d8" --lib "$jar" --min-api 24 --output "$work" $(find "$work/classes" -name '*.class')
(cd "$work" && zip -q app.apk classes.dex)
"$tools/zipalign" -f 4 "$work/app.apk" "$work/aligned.apk"
keytool -genkeypair -keystore "$work/key.jks" -storepass android -keypass android -alias test \
  -keyalg RSA -keysize 2048 -validity 1 -dname 'CN=ipandora acceptance' > /dev/null 2>&1
mkdir -p "$(dirname "$out")"
"$tools/apksigner" sign --ks "$work/key.jks" --ks-pass pass:android --key-pass pass:android \
  --out "$out" "$work/aligned.apk"
echo "built $out with $(basename "$tools") against $(basename "$(dirname "$jar")")"
