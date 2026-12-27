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

PATH="$JAVA_HOME/bin:$PATH"
rm -rf "$OUT"
mkdir -p "$OUT"/{stage,assets,gen,classes,dex,pkg,lib/$ABI}

echo "== 1. the interpreter tree that ships as assets"
stage="$OUT/stage"
mkdir -p "$stage/lib/python3.13" "$stage/lib/python3.13/site-packages"
# The stdlib, minus what a phone never runs.
(cd "$ANDROID_PY/lib/python3.13" && tar cf - \
    --exclude='test' --exclude='tests' --exclude='idlelib' --exclude='tkinter' \
    --exclude='ensurepip' --exclude='lib2to3' --exclude='turtledemo' --exclude='pydoc_data' \
    --exclude='venv' --exclude='__pycache__' --exclude='*.pyc' --exclude='config-3.13*' \
    --exclude='lib-dynload' --exclude='lib-dynload/_test*' --exclude='lib-dynload/xxlimited*' \
    --exclude='ssl.py' --exclude='_ssl*' .) \
  | (cd "$stage/lib/python3.13" && tar xf -)
cp -r "$DEPS"/. "$stage/lib/python3.13/site-packages/"
find "$stage/lib/python3.13/site-packages" -maxdepth 1 -name '*.dist-info' -prune -exec rm -rf {} +
mkdir -p "$stage/lib/python3.13/lib-dynload"
cp -r "$repo/app" "$stage/app"
cp -r "$repo/static" "$stage/static"
cp -r "$here/profile" "$stage/profile"
find "$stage" -name '__pycache__' -type d -prune -exec rm -rf {} +
echo "   app tree: $(du -sh "$stage" | cut -f1)"

echo "== 2. extension modules (they cannot be imported from a zip)"
libs="$OUT/assets/libs"
mkdir -p "$libs"
for so in "$ANDROID_PY"/lib/python3.13/lib-dynload/*.so; do
  cp "$so" "$libs/"
  "$STRIP" --strip-unneeded "$libs/$(basename "$so")" 2>/dev/null || true
done
cp "$ANDROID_PY"/lib/libpython3.13.so "$OUT/lib/$ABI/"
"$STRIP" --strip-unneeded "$OUT/lib/$ABI/libpython3.13.so"
cp "$EXTRA_MODS"/*.so "$libs/"
echo "   $(ls "$libs" | wc -l) modules, $(du -sh "$libs" | cut -f1)"

echo "== 3. zip the python tree"
(cd "$stage" && zip -q -r -9 "$OUT/assets/pyroot.zip" .)
echo "   pyroot.zip: $(du -h "$OUT/assets/pyroot.zip" | cut -f1)"

echo "== 4. the JNI bridge"
"$CLANGXX" -shared -fPIC -O2 -std=c++17 \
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
  --version-code 1 --version-name 0.1 \
  --java "$OUT/gen" \
  "$OUT/res.zip"

echo "== 6. java"
find "$here/app/java" "$OUT/gen" -name '*.java' > "$OUT/sources.txt"
javac -encoding UTF-8 -source 8 -target 8 -Xlint:-options -classpath "$PLATFORM_JAR" \
  -d "$OUT/classes" @"$OUT/sources.txt"

echo "== 7. dex"
"$BUILD_TOOLS/d8" --release --lib "$PLATFORM_JAR" --min-api "$MIN_SDK" --output "$OUT/dex" \
  $(find "$OUT/classes" -name '*.class')

echo "== 7b. the C++ runtime the JNI bridge needs"
# libpybridge is compiled with the NDK's default STL, which is libc++_shared, so
# the APK has to carry it. A phone proved this the hard way: the first launch died
# with "library libc++_shared.so not found" before a single line of Python ran.
# The NDK lays its sysroot out by target triple, not by ABI name.
CXX_TRIPLE="aarch64-linux-android"
[ "$ABI" = "x86_64" ] && CXX_TRIPLE="x86_64-linux-android"
CXX_SHARED="$NDK/toolchains/llvm/prebuilt/linux-x86_64/sysroot/usr/lib/$CXX_TRIPLE/libc++_shared.so"
cp "$CXX_SHARED" "$OUT/lib/$ABI/libc++_shared.so"
"$STRIP" --strip-unneeded "$OUT/lib/$ABI/libc++_shared.so"
echo "   libc++_shared.so: $(du -h "$OUT/lib/$ABI/libc++_shared.so" | cut -f1)"

echo "== 8. package"
cp "$OUT/pkg/base.apk" "$OUT/unsigned.apk"
(cd "$OUT/dex" && zip -q "$OUT/unsigned.apk" classes.dex)
(cd "$OUT" && zip -q -0 unsigned.apk lib/$ABI/libpython3.13.so lib/$ABI/libpybridge.so lib/$ABI/libc++_shared.so)
"$BUILD_TOOLS/zipalign" -f -p 4 "$OUT/unsigned.apk" "$OUT/aligned.apk"
KS="$OUT/debug.keystore"
if [ ! -f "$KS" ]; then
  keytool -genkeypair -v -keystore "$KS" -storepass youssefai -keypass youssefai \
    -alias youssefai -keyalg RSA -keysize 2048 -validity 10000 \
    -dname "CN=YOUSSEF AI Phone, O=Personal, C=EG" > /dev/null 2>&1
fi
"$BUILD_TOOLS/apksigner" sign --ks "$KS" --ks-pass pass:youssefai --key-pass pass:youssefai \
  --out "$OUT/youssef-ai-phone.apk" "$OUT/aligned.apk"

echo "== 9. every dependency resolves, or the build fails"
READELF="$TOOLCHAIN/llvm-readelf" "$here/tools/check_native_deps.sh" "$OUT/youssef-ai-phone.apk"

echo "== result"
ls -l "$OUT/youssef-ai-phone.apk"
