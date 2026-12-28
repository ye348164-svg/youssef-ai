#!/usr/bin/env bash
# Manual debug APK build (no Gradle wrapper): aapt2 -> javac -> d8 -> zipalign -> apksigner.
set -euo pipefail
ROOT="$(cd "$(dirname "$0")" && pwd)"
TOOLS="${YOUSSEF_TOOLS:-$HOME/workspace/tools}"
# Prefer Android 15 (SDK 35) when installed, else fall back to 34.
# The app pads every screen by system-bar/IME insets either way.
TARGET_SDK="${XAI_TARGET_SDK:-}"
if [ -z "$TARGET_SDK" ]; then
  if [ -f "$TOOLS/android-sdk/platforms/android-35/android.jar" ]; then
    TARGET_SDK=35
  else
    TARGET_SDK=34
  fi
fi
case "$TARGET_SDK" in
  34|35) ;;
  *) echo "ERROR: XAI_TARGET_SDK must be 34 or 35" >&2; exit 1 ;;
esac
# Prefer build-tools matching the target (35.0.0 for Android 15);
# a newer/older stray install must not silently change the toolchain.
if [ -d "$TOOLS/android-sdk/build-tools/$TARGET_SDK.0.0" ]; then
  BT="$TOOLS/android-sdk/build-tools/$TARGET_SDK.0.0"
else
  BT="$(ls -d "$TOOLS"/android-sdk/build-tools/* | sort -V | tail -1)"
fi
JAR="$TOOLS/android-sdk/platforms/android-$TARGET_SDK/android.jar"
if [ ! -f "$JAR" ] || [ ! -x "$BT/aapt2" ] || [ ! -x "$BT/d8" ]; then
  echo "ERROR: Android SDK $TARGET_SDK / build-tools not found under $TOOLS" >&2
  echo "       Install platforms;android-$TARGET_SDK + build-tools;$TARGET_SDK.0.0" >&2
  echo "       from dl.google.com into ~/workspace/tools/android-sdk" >&2
  exit 1
fi
echo "Building with targetSdk $TARGET_SDK (build-tools: $BT)"
export JAVA_HOME="$TOOLS/jdk17"
export PATH="$JAVA_HOME/bin:$PATH"
OUT="$ROOT/build/manual"
rm -rf "$OUT"; mkdir -p "$OUT/gen/com/youssefai/app" "$OUT/classes" "$OUT/dex"
# Production endpoint is injected at build time, never a source literal:
#   XAI_SERVER_URL=https://your-host bash build-apk.sh
# Without it, upgraded installs keep their saved endpoint and fresh
# installs ask for an HTTPS endpoint in the app.
XAI_SERVER_URL="${XAI_SERVER_URL:-}"
case "$XAI_SERVER_URL" in
  ""|https://*) ;;
  *) echo "ERROR: XAI_SERVER_URL must start with https://" >&2; exit 1 ;;
esac
if [ -z "$XAI_SERVER_URL" ]; then
  echo "WARNING: XAI_SERVER_URL not set; no production endpoint injected." >&2
  echo "         Existing installs keep their saved endpoint; fresh" >&2
  echo "         installs will ask for an HTTPS endpoint in the app." >&2
fi
ESCAPED_URL="$(printf '%s' "$XAI_SERVER_URL" | sed 's/\\/\\\\/g; s/"/\\"/g')"
cat > "$OUT/gen/com/youssefai/app/BuildConfig.java" <<EOF
package com.youssefai.app;
public final class BuildConfig {
    public static final String DEFAULT_SERVER_URL = "$ESCAPED_URL";
    private BuildConfig() {}
}
EOF
SRC="$ROOT/app/src/main"
# aapt2 needs package= in the manifest for manual builds (Gradle injects it).
sed 's/<manifest /<manifest package="com.youssefai.app" /' "$SRC/AndroidManifest.xml" > "$OUT/AndroidManifest.xml"
"$BT/aapt2" compile --dir "$SRC/res" -o "$OUT/res.zip"
"$BT/aapt2" link -o "$OUT/unsigned.apk" -I "$JAR" --manifest "$OUT/AndroidManifest.xml" \
  --java "$OUT/gen" --min-sdk-version 26 --target-sdk-version "$TARGET_SDK" "$OUT/res.zip"
find "$SRC/java" "$OUT/gen" -name '*.java' > "$OUT/sources.txt"
javac -encoding UTF-8 -Xlint:deprecation -source 17 -target 17 -cp "$JAR" -d "$OUT/classes" @"$OUT/sources.txt"
"$BT/d8" --lib "$JAR" --min-api 26 --output "$OUT/dex" $(find "$OUT/classes" -name '*.class')
cd "$OUT/dex" && zip -q "$OUT/unsigned.apk" classes.dex && cd - >/dev/null
"$BT/zipalign" -f 4 "$OUT/unsigned.apk" "$OUT/aligned.apk"
# Signing: release key only from the environment (never in the repo):
#   XAI_KEYSTORE_PATH, XAI_KEYSTORE_PASSWORD, XAI_KEY_ALIAS, XAI_KEY_PASSWORD
# Without them this signs with the local debug keystore and says so.
OUT_APK="${OUT_APK:-$ROOT/build/outputs/apk/debug/x-ai-debug.apk}"
mkdir -p "$(dirname "$OUT_APK")"
# Partial release-signing env is an error, never a silent debug APK.
SIGNING_SET=0
for var in XAI_KEYSTORE_PATH XAI_KEYSTORE_PASSWORD XAI_KEY_ALIAS XAI_KEY_PASSWORD; do
  if [ -n "${!var:-}" ]; then SIGNING_SET=$((SIGNING_SET + 1)); fi
done
if [ "$SIGNING_SET" -ne 0 ] && [ "$SIGNING_SET" -ne 4 ]; then
  echo "ERROR: release signing needs all of XAI_KEYSTORE_PATH," >&2
  echo "       XAI_KEYSTORE_PASSWORD, XAI_KEY_ALIAS, XAI_KEY_PASSWORD" >&2
  exit 1
fi
# Passwords go through env: so they never appear in the process list.
if [ "$SIGNING_SET" -eq 4 ]; then
  if [ ! -f "$XAI_KEYSTORE_PATH" ]; then
    echo "ERROR: XAI_KEYSTORE_PATH does not exist" >&2; exit 1
  fi
  echo "Signing with release keystore from environment"
  "$BT/apksigner" sign --ks "$XAI_KEYSTORE_PATH" \
    --ks-pass env:XAI_KEYSTORE_PASSWORD \
    --ks-key-alias "$XAI_KEY_ALIAS" \
    --key-pass env:XAI_KEY_PASSWORD \
    --out "$OUT_APK" "$OUT/aligned.apk"
else
  echo "WARNING: no release key in environment; signing with DEBUG key"
  XAI_DEBUG_PASS=android "$BT/apksigner" sign --ks "$TOOLS/debug.keystore" \
    --ks-pass env:XAI_DEBUG_PASS --key-pass env:XAI_DEBUG_PASS \
    --out "$OUT_APK" "$OUT/aligned.apk"
fi
"$BT/apksigner" verify --verbose "$OUT_APK"
"$BT/aapt" dump badging "$OUT_APK" | head -8
ls -l "$OUT_APK"
