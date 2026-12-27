#!/usr/bin/env bash
# Build the phone APK: the backend, the interpreter and the model runner in one
# package, with a WebView in front. No Gradle: aapt2 -> javac -> d8 -> zip ->
# zipalign -> apksigner, the same chain ondevice/build_android.sh proved here.
#
# Required environment:
#   NDK          Android NDK (r26d tested)
#   BUILD_TOOLS  build-tools directory (34.0.0 tested)
#   PLATFORM_JAR android.jar of the platform to compile against (35 tested)
#   JAVA_HOME    a JDK 11 or 17
#   ANDROID_PY   the arm64 CPython install (prefix used for --host=aarch64-linux-android)
#   DEPS         directory of pure-Python dependencies (fastapi 0.116, pydantic 1.10, uvicorn, httpx, ...)
#   LLAMA_ARM64  cmake build of llama.cpp for arm64-v8a
#   SQLITE_MOD   _sqlite3*.so built for arm64 (or built here if SQLITE_SRC is set)
set -euo pipefail

here="$(cd "$(dirname "$0")" && pwd)"
repo="$(dirname "$here")"
: "${NDK:?set NDK}"
: "${BUILD_TOOLS:?set BUILD_TOOLS}"
: "${PLATFORM_JAR:?set PLATFORM_JAR}"
: "${JAVA_HOME:?set JAVA_HOME}"
: "${ANDROID_PY:?set ANDROID_PY}"
: "${DEPS:?set DEPS}"
: "${LLAMA_ARM64:?set LLAMA_ARM64}"
: "${EXTRA_MODS:?set EXTRA_MODS to the directory holding the arm64 _sqlite3 and youssef_llama modules}"
OUT="${OUT:-$here/out}"
ABI=arm64-v8a
MIN_SDK=24
TARGET_SDK=34
PKG=com.youssefai.phone
TOOLCHAIN="$NDK/toolchains/llvm/prebuilt/linux-x86_64/bin"
CLANGXX="$TOOLCHAIN/aarch64-linux-android$MIN_SDK-clang++"
STRIP="$TOOLCHAIN/llvm-strip"

# One key, forever. A key generated per build makes every build a different
# application as far as Android is concerned: an update over the previous install
# is refused, and the only way forward is an uninstall that wipes his data. A real
# phone taught this lesson with "Installation failed. Please try again."
: "${SIGNING_KEY:=/workspace/keys/youssef-ai-release.jks}"
: "${SIGNING_KEY_ALIAS:=youssef-ai}"
: "${SIGNING_KEYSTORE_PASS_FILE:=/workspace/keys/pass.txt}"
if [ ! -f "$SIGNING_KEY" ]; then
  echo "FAIL the signing key is missing: $SIGNING_KEY" >&2
  echo "     Create it once with tools/make_signing_key.sh and keep it. A new key" >&2
  echo "     means every future update needs a full uninstall on the phone." >&2
  exit 1
fi
if [ -n "${SIGNING_KEYSTORE_PASS:-}" ]; then
  KS_PASS="$SIGNING_KEYSTORE_PASS"
elif [ -f "$SIGNING_KEYSTORE_PASS_FILE" ]; then
  KS_PASS="$(cat "$SIGNING_KEYSTORE_PASS_FILE")"
else
  echo "FAIL the signing key exists but its password does not" >&2
  exit 1
fi
PATH="$JAVA_HOME/bin:$PATH"
rm -rf "$OUT"
mkdir -p "$OUT"/{stage,assets,gen,classes,dex,pkg,lib/$ABI}

echo "== 1. the interpreter tree that ships as assets"
stage="$OUT/stage"
mkdir -p "$stage/lib/python3.13" "$stage/lib/python3.13/site-packages"
# The stdlib, minus what a phone never runs.
# The complete standard library. No module is dropped because a measurement said
# it was unused: a module nobody imported in a test can be the one that matters on
# a phone, and a few megabytes cost nothing. The only files left out are the ones
# that cannot work here at all (ssl.py needs _ssl, and there is no OpenSSL on this
# target), and caches, which CPython regenerates.
# ssl.py and _ssl ship now: the app talks to cloud providers over https, and a
# shim that raises on every TLS call is not a substitute for OpenSSL.
(cd "$ANDROID_PY/lib/python3.13" && tar cf - \
    --exclude='__pycache__' --exclude='*.pyc' --exclude='lib-dynload' .) \
  | (cd "$stage/lib/python3.13" && tar xf -)
cp -r "$DEPS"/. "$stage/lib/python3.13/site-packages/"
find "$stage/lib/python3.13/site-packages" -maxdepth 1 -name '*.dist-info' -prune -exec rm -rf {} +
mkdir -p "$stage/lib/python3.13/lib-dynload"
# Copy the contents, never the directory: "cp -r src dir" nests a second copy
# when dir already exists, and a nested profile/ means the app cannot find
# bootstrap.py on the phone while every file is still "present".
mkdir -p "$stage/app" "$stage/static" "$stage/profile"
cp -r "$repo/app/." "$stage/app/"
cp -r "$repo/static/." "$stage/static/"
cp -r "$here/profile/." "$stage/profile/"
# The CA bundle TLS trusts. Android's own store is not readable by OpenSSL, and
# without a bundle every https request fails verification.
cp "$here/profile/cacert.pem" "$stage/cacert.pem"

# The layout the phone depends on, checked here rather than discovered on his
# phone as a blank screen.
for required in profile/bootstrap.py app/main.py static/index.html lib/python3.13/os.py; do
  if [ ! -f "$stage/$required" ]; then
    echo "FAIL the staged tree is missing $required" >&2
    exit 1
  fi
done
if [ -d "$stage/profile/profile" ]; then
  echo "FAIL the profile was copied into itself" >&2
  exit 1
fi
find "$stage" -name '__pycache__' -type d -prune -exec rm -rf {} +
echo "   app tree: $(du -sh "$stage" | cut -f1)"

echo "== 2. extension modules live in lib/, where Android lets them load"
# Android 10 and later refuse to dlopen a library from the app's own data
# directory for an app targeting API 29+, and this app targets 34. So the
# extension modules cannot be extracted from assets: they have to be inside
# lib/<abi>/ in the APK, where the package manager puts them in the app's native
# library directory. The file has to be named lib<module>.so to be extracted at
# all, so the module name is what the file name is built from, and the finder in
# profile/native_finder.py maps a module name back to that file.
cp "$ANDROID_PY"/lib/libpython3.13.so "$OUT/lib/$ABI/"
"$STRIP" --strip-unneeded "$OUT/lib/$ABI/libpython3.13.so"
libs="$OUT/assets/libs"
mkdir -p "$libs"
module_name() {
  # _sqlite3.cpython-313-aarch64-linux-android.so -> _sqlite3
  local base
  base="$(basename "$1")"
  printf '%s' "${base%%.*}"
}
for so in "$ANDROID_PY"/lib/python3.13/lib-dynload/*.so; do
  name="$(module_name "$so")"
  cp "$so" "$OUT/lib/$ABI/lib$name.so"
  "$STRIP" --strip-unneeded "$OUT/lib/$ABI/lib$name.so" 2>/dev/null || true
done
for so in "$EXTRA_MODS"/*.so; do
  name="$(module_name "$so")"
  cp "$so" "$OUT/lib/$ABI/lib$name.so"
  "$STRIP" --strip-unneeded "$OUT/lib/$ABI/lib$name.so" 2>/dev/null || true
done
rmdir "$libs" 2>/dev/null || true
echo "   $(ls "$OUT/lib/$ABI" | grep -c '^lib.*\.so$') libraries in lib/$ABI, $(du -sh "$OUT/lib/$ABI" | cut -f1)"

echo "== 3. zip the python tree"
(cd "$stage" && zip -q -r -9 "$OUT/assets/pyroot.zip" .)
echo "   pyroot.zip: $(du -h "$OUT/assets/pyroot.zip" | cut -f1)"

echo "== 4. the JNI bridge"
# -static-libstdc++: the NDK's libc++_shared.so is built for 4 KB pages, and on a
# 16 KB page device it will not load. Static removes the dependency entirely, so
# there is one less library to get wrong.
# -Wl,-z,max-page-size=16384: Android 15 can run devices with 16 KB pages, and a
# library whose LOAD segments are aligned to 4 KB fails to load there.
"$CLANGXX" -shared -fPIC -O2 -std=c++17 -Wl,-z,max-page-size=16384 -static-libstdc++ \
  -I"$ANDROID_PY/include/python3.13" \
  "$here/app/jni/pybridge.cpp" \
  -L"$OUT/lib/$ABI" -lpython3.13 -llog \
  -o "$OUT/lib/$ABI/libpybridge.so"
"$STRIP" --strip-unneeded "$OUT/lib/$ABI/libpybridge.so"
echo "   libpybridge.so: $(du -h "$OUT/lib/$ABI/libpybridge.so" | cut -f1)"

echo "== 5. resources and manifest"
"$BUILD_TOOLS/aapt2" compile --dir "$here/app/res" -o "$OUT/res.zip"
"$BUILD_TOOLS/aapt2" link -o "$OUT/pkg/base.apk" \
  -I "$PLATFORM_JAR" \
  --manifest "$here/app/AndroidManifest.xml" \
  -A "$OUT/assets" \
  --min-sdk-version "$MIN_SDK" --target-sdk-version "$TARGET_SDK" \
  --version-code "${VERSION_CODE:-2}" --version-name "${VERSION_NAME:-1.0}" \
  --java "$OUT/gen" \
  "$OUT/res.zip"

echo "== 6. java"
find "$here/app/java" "$OUT/gen" -name '*.java' > "$OUT/sources.txt"
javac -encoding UTF-8 -source 8 -target 8 -Xlint:-options -classpath "$PLATFORM_JAR" \
  -d "$OUT/classes" @"$OUT/sources.txt"

echo "== 7. dex"
"$BUILD_TOOLS/d8" --release --lib "$PLATFORM_JAR" --min-api "$MIN_SDK" --output "$OUT/dex" \
  $(find "$OUT/classes" -name '*.class')

echo "== 8. package"
cp "$OUT/pkg/base.apk" "$OUT/unsigned.apk"
(cd "$OUT/dex" && zip -q "$OUT/unsigned.apk" classes.dex)
# Compressed, with extractNativeLibs=true in the manifest: the package manager
# unpacks them into the app's native library directory at install time, which is
# exactly the directory Android lets this app load them from.
(cd "$OUT" && zip -q -9 unsigned.apk lib/$ABI/*.so)
"$BUILD_TOOLS/zipalign" -f -p 4 "$OUT/unsigned.apk" "$OUT/aligned.apk"
"$BUILD_TOOLS/apksigner" sign --ks "$SIGNING_KEY" --ks-key-alias "$SIGNING_KEY_ALIAS" \
  --ks-pass "pass:$KS_PASS" --key-pass "pass:$KS_PASS" \
  --out "$OUT/youssef-ai-phone.apk" "$OUT/aligned.apk"
echo "   signed with:"
"$BUILD_TOOLS/apksigner" verify --print-certs "$OUT/youssef-ai-phone.apk" | sed -n 's/^Signer #1 certificate SHA-256 digest: /   sha256 /p'
"$BUILD_TOOLS/apksigner" verify --print-certs "$OUT/youssef-ai-phone.apk" | sed -n 's/^Signer #1 certificate DN: /   subject /p'

echo "== 9. every dependency resolves, or the build fails"
READELF="$TOOLCHAIN/llvm-readelf" "$here/tools/check_native_deps.sh" "$OUT/youssef-ai-phone.apk"

echo "== result"
ls -l "$OUT/youssef-ai-phone.apk"
