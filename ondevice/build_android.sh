#!/usr/bin/env bash
# Build the on-device APK without Gradle.
#   aapt2 (resources) -> javac -> d8 (dex) -> zip (native libs) -> zipalign -> apksigner
#
# Required environment (no defaults, so a wrong path fails loudly):
#   LLAMA_DIR     path to a llama.cpp checkout
#   NDK           path to an Android NDK (r26d tested)
#   BUILD_TOOLS   path to Android build-tools (34.0.0 tested, must contain aapt2/d8/apksigner/zipalign)
#   PLATFORM_JAR  path to android.jar of the platform you compile against
#   JAVA_HOME     a JDK 17
# Optional:
#   OUT           output directory (default: ./out)
#   SKIP_NATIVE=1 skip cmake and take the .so files from NATIVE_ROOT/<abi>/libyoussef_llama.so
set -euo pipefail

here="$(cd "$(dirname "$0")" && pwd)"
: "${LLAMA_DIR:?set LLAMA_DIR}"
: "${NDK:?set NDK}"
: "${BUILD_TOOLS:?set BUILD_TOOLS}"
: "${PLATFORM_JAR:?set PLATFORM_JAR}"
: "${JAVA_HOME:?set JAVA_HOME}"
OUT="${OUT:-$here/out}"
ABIS="arm64-v8a x86_64"
PKG="com.youssefai.ondevice"
MIN_SDK=24
TARGET_SDK=34

PATH="$JAVA_HOME/bin:$PATH"
AAPT2="$BUILD_TOOLS/aapt2"
D8="$BUILD_TOOLS/d8"
ZIPALIGN="$BUILD_TOOLS/zipalign"
APKSIGNER="$BUILD_TOOLS/apksigner"

rm -rf "$OUT"
mkdir -p "$OUT/native" "$OUT/gen" "$OUT/classes" "$OUT/dex" "$OUT/pkg"

echo "== native (llama.cpp for $ABIS)"
NATIVE_SRC="$OUT/native"
if [ "${SKIP_NATIVE:-0}" = "1" ]; then
  : "${NATIVE_ROOT:?set NATIVE_ROOT when SKIP_NATIVE=1}"
  NATIVE_SRC="$NATIVE_ROOT"
else
  for abi in $ABIS; do
    cmake -S "$here/native" -B "$OUT/native/$abi" \
      -DLLAMA_DIR="$LLAMA_DIR" -DCMAKE_BUILD_TYPE=Release \
      -DCMAKE_TOOLCHAIN_FILE="$NDK/build/cmake/android.toolchain.cmake" \
      -DANDROID_ABI="$abi" -DANDROID_PLATFORM="android-$MIN_SDK" \
      -DGGML_NATIVE=OFF -DGGML_OPENMP=OFF > "$OUT/native/$abi.configure.log" 2>&1
    cmake --build "$OUT/native/$abi" -j1 > "$OUT/native/$abi.build.log" 2>&1
    echo "   $abi -> $(ls -l "$OUT/native/$abi/libyoussef_llama.so" | awk '{print $5}') bytes"
  done
fi

echo "== resources"
"$AAPT2" compile --dir "$here/app/res" -o "$OUT/res.zip" > /dev/null
"$AAPT2" link -o "$OUT/pkg/base.apk" \
  -I "$PLATFORM_JAR" \
  --manifest "$here/app/AndroidManifest.xml" \
  --min-sdk-version $MIN_SDK --target-sdk-version $TARGET_SDK \
  --version-code 1 --version-name 1.0 \
  --java "$OUT/gen" \
  "$OUT/res.zip" > /dev/null

echo "== java"
find "$here/app/java" "$OUT/gen" -name '*.java' > "$OUT/sources.txt"
javac -encoding UTF-8 -source 8 -target 8 -Xlint:-options -bootclasspath "$PLATFORM_JAR" \
  -d "$OUT/classes" @"$OUT/sources.txt" 2>&1 | grep -v 'warning' || true

echo "== dex"
"$D8" --release --lib "$PLATFORM_JAR" --min-api $MIN_SDK --output "$OUT/dex" \
  $(find "$OUT/classes" -name '*.class') > /dev/null

echo "== package"
cp "$OUT/pkg/base.apk" "$OUT/unsigned.apk"
cd "$OUT/dex" && zip -q "$OUT/unsigned.apk" classes.dex && cd "$here"
STRIP="$NDK/toolchains/llvm/prebuilt/linux-x86_64/bin/llvm-strip"
for abi in $ABIS; do
  mkdir -p "$OUT/lib/$abi"
  cp "$NATIVE_SRC/$abi/libyoussef_llama.so" "$OUT/lib/$abi/"
  if [ -x "$STRIP" ]; then
    "$STRIP" --strip-unneeded "$OUT/lib/$abi/libyoussef_llama.so"
  fi
  echo "   $abi stripped -> $(ls -l "$OUT/lib/$abi/libyoussef_llama.so" | awk '{print $5}') bytes"
done
cd "$OUT" && zip -q -0 unsigned.apk lib/arm64-v8a/libyoussef_llama.so lib/x86_64/libyoussef_llama.so && cd "$here"

echo "== align + sign"
"$ZIPALIGN" -f -p 4 "$OUT/unsigned.apk" "$OUT/aligned.apk"
KS="$OUT/debug.keystore"
if [ ! -f "$KS" ]; then
  keytool -genkeypair -v -keystore "$KS" -storepass youssefai -keypass youssefai \
    -alias youssefai -keyalg RSA -keysize 2048 -validity 10000 \
    -dname "CN=YOUSSEF AI On-Device, O=Personal, C=EG" > /dev/null 2>&1
fi
"$APKSIGNER" sign --ks "$KS" --ks-pass pass:youssefai --key-pass pass:youssefai \
  --out "$OUT/youssef-ai-ondevice.apk" "$OUT/aligned.apk"

echo "== result"
ls -l "$OUT/youssef-ai-ondevice.apk"
