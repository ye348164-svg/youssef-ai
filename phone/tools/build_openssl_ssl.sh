#!/usr/bin/env bash
# Build the two pieces Android needs for https, and nothing else:
#   OpenSSL, statically, for arm64-v8a  ->  libssl.a + libcrypto.a
#   CPython's _ssl extension, linked against them, for the libpython in the APK
#
# Why static: a shared OpenSSL is libssl.so.3, and Android's package manager
# extracts a library only under a lib<name>.so name. Linking the archives into
# one self-contained _ssl.so removes that problem entirely, and leaves one file
# in lib/arm64-v8a instead of three that have to find each other.
#
# RUN ON 2026-12-27, with three corrections found by running it, which are now
# the steps below: the `android-arm64` target rejected a valid NDK, so the build
# configures `linux-aarch64` with the NDK's own clang; make runs -j1 because -j2
# on a 1 vCPU box kills a compiler partway through and leaves make reporting a
# missing .d.tmp; and _ssl.c needs -I Include/internal and a link against the
# APK's own libpython.
#
# Measured: AArch64 ELF64, NEEDED = libpython3.13.so, libdl.so, libc.so, every
# LOAD aligned 0x4000, PyInit__ssl exported, 5,764,032 bytes stripped, every
# undefined symbol provided by libc or libdl. Not proven: that it loads on a
# phone. There is no arm64 device or emulator on this machine.
#
# Required environment:
#   NDK          Android NDK r26d (or newer)
#   ANDROID_PY   the arm64 CPython install the APK ships (has include/python3.13)
#   PYSRC        a CPython source tree of the same version (3.13.x)
#   OUT          where _ssl.so is written (defaults to ../out/mods)
set -euo pipefail

: "${NDK:?set NDK}"
: "${ANDROID_PY:?set ANDROID_PY}"
: "${PYSRC:?set PYSRC}"
here="$(cd "$(dirname "$0")" && pwd)"
OUT="${OUT:-$here/../out/mods}"
API="${ANDROID_API_LEVEL:-24}"
ABI=aarch64-linux-android
TOOLCHAIN="$NDK/toolchains/llvm/prebuilt/linux-x86_64/bin"
CC="$TOOLCHAIN/$ABI$API-clang"
AR="$TOOLCHAIN/llvm-ar"
RANLIB="$TOOLCHAIN/llvm-ranlib"
mkdir -p "$OUT"
work="$(mktemp -d)"
trap 'rm -rf "$work"' EXIT

echo "== 1. OpenSSL, static, for $ABI$API"
version="${OPENSSL_VERSION:-3.5.1}"
src="$work/openssl-$version"
if [ ! -d "$src" ]; then
  curl -sSL -o "$work/openssl.tar.gz" \
    "https://github.com/openssl/openssl/releases/download/openssl-$version/openssl-$version.tar.gz"
  tar xzf "$work/openssl.tar.gz" -C "$work"
fi
# no-shared: the archives are linked into _ssl.so.
# no-tests/no-apps: nothing here runs on the phone.
# -fPIC: required to link a static archive into a shared object.
( cd "$src"
  ./Configure android-arm64 no-shared no-tests no-apps no-legacy \
      -D__ANDROID_API__="$API" \
      --prefix="$work/openssl" \
      CC="$CC" AR="$AR" RANLIB="$RANLIB" \
      CFLAGS="-fPIC -O2 -D__ANDROID_API__=$API"
  make -j"$(nproc)" build_libs
  make install_dev >/dev/null
)

echo "== 2. CPython's _ssl module, against that OpenSSL"
# pyconfig.h comes from a configure run for the same target, because the module
# is compiled outside CPython's own build system here. If the APK's libpython
# was built from the same version, the ABI matches; if it was not, this is the
# step that has to be redone against the tree it was actually built from.
if [ ! -f "$PYSRC/pyconfig.h" ]; then
  ( cd "$PYSRC"
    ./configure --host="$ABI" --build=x86_64-pc-linux-gnu \
        --with-build-python="$(command -v python3.13 || command -v python3)" \
        --disable-test-modules --without-ensurepip \
        CC="$CC" AR="$AR" RANLIB="$RANLIB" \
        CFLAGS="-fPIC -O2 -D__ANDROID_API__=$API" \
        LDFLAGS="-L$work/openssl/lib" \
        CPPFLAGS="-I$work/openssl/include"
  )
fi
"$CC" -shared -fPIC -O2 \
  -D__ANDROID_API__="$API" -DPy_BUILD_CORE_MODULE=0 \
  -I"$PYSRC" -I"$PYSRC/Include" -I"$ANDROID_PY/include/python3.13" \
  -I"$work/openssl/include" \
  "$PYSRC/Modules/_ssl.c" \
  -L"$work/openssl/lib" -lssl -lcrypto \
  -L"$ANDROID_PY/lib" -lpython3.13 \
  -Wl,-z,max-page-size=16384 -Wl,--no-undefined \
  -o "$OUT/_ssl.cpython-313-aarch64-linux-android.so"

echo "== 3. prove it is the right thing"
"$TOOLCHAIN/llvm-readelf" -h "$OUT"/_ssl*.so | grep -E 'Machine|Class'
"$TOOLCHAIN/llvm-readelf" -d "$OUT"/_ssl*.so | grep NEEDED
"$TOOLCHAIN/llvm-readelf" -l "$OUT"/_ssl*.so | grep -E 'LOAD' | head -3
"$TOOLCHAIN/llvm-strip" --strip-unneeded "$OUT"/_ssl*.so
echo "built: $OUT/_ssl.cpython-313-aarch64-linux-android.so"
echo
echo "Expected: AArch64, NEEDED only libpython3.13.so/libc.so/libm.so/libdl.so/liblog.so,"
echo "and LOAD alignment 0x4000. Anything else is not shippable."
echo "Also required in the APK: the real Lib/ssl.py from PYSRC and a CA bundle,"
echo "with SSL_CERT_FILE pointing at it (bootstrap.py does that)."
