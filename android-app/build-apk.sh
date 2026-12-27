#!/usr/bin/env bash
# Manual debug APK build (no Gradle wrapper): aapt2 -> javac -> d8 -> zipalign -> apksigner.
set -euo pipefail
ROOT="$(cd "$(dirname "$0")" && pwd)"
TOOLS="${YOUSSEF_TOOLS:-$HOME/workspace/tools}"
BT="$TOOLS/android-sdk/build-tools/34.0.0"
JAR="$TOOLS/android-sdk/platforms/android-34/android.jar"
export JAVA_HOME="$TOOLS/jdk17"
export PATH="$JAVA_HOME/bin:$PATH"
OUT="$ROOT/build/manual"
rm -rf "$OUT"; mkdir -p "$OUT/gen" "$OUT/classes" "$OUT/dex"
SRC="$ROOT/app/src/main"
# aapt2 needs package= in the manifest for manual builds (Gradle injects it).
sed 's/<manifest /<manifest package="com.youssefai.app" /' "$SRC/AndroidManifest.xml" > "$OUT/AndroidManifest.xml"
"$BT/aapt2" compile --dir "$SRC/res" -o "$OUT/res.zip"
"$BT/aapt2" link -o "$OUT/unsigned.apk" -I "$JAR" --manifest "$OUT/AndroidManifest.xml" \
  --java "$OUT/gen" --min-sdk-version 26 --target-sdk-version 34 "$OUT/res.zip"
find "$SRC/java" "$OUT/gen" -name '*.java' > "$OUT/sources.txt"
javac -encoding UTF-8 -source 17 -target 17 -cp "$JAR" -d "$OUT/classes" @"$OUT/sources.txt"
"$BT/d8" --lib "$JAR" --min-api 26 --output "$OUT/dex" $(find "$OUT/classes" -name '*.class')
cd "$OUT/dex" && zip -q "$OUT/unsigned.apk" classes.dex && cd - >/dev/null
"$BT/zipalign" -f 4 "$OUT/unsigned.apk" "$OUT/aligned.apk"
mkdir -p "$ROOT/build/outputs/apk/debug"
"$BT/apksigner" sign --ks "$TOOLS/debug.keystore" --ks-pass pass:android \
  --key-pass pass:android --out "$ROOT/build/outputs/apk/debug/youssef-ai-debug.apk" \
  "$OUT/aligned.apk"
"$BT/apksigner" verify --verbose "$ROOT/build/outputs/apk/debug/youssef-ai-debug.apk"
"$BT/aapt" dump badging "$ROOT/build/outputs/apk/debug/youssef-ai-debug.apk" | head -8
ls -l "$ROOT/build/outputs/apk/debug/youssef-ai-debug.apk"
