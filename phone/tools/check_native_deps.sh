#!/usr/bin/env bash
# Fail the build if a shipped library needs something the phone will not have.
#
# A real phone crashed on the first launch with
#   UnsatisfiedLinkError: dlopen failed: library "libc++_shared.so" not found
# because libpybridge.so carried a DT_NEEDED the APK did not ship. That is not a
# mistake one can see by looking at the file list: it only shows up when the
# linker tries to resolve it, on the device, at launch. This script resolves every
# DT_NEEDED of every .so in the APK against what the APK ships plus what Android
# guarantees, and refuses the build when one is missing.
#
#   ./check_native_deps.sh out/youssef-ai-phone.apk
set -uo pipefail

apk="${1:?usage: check_native_deps.sh <apk>}"
readelf="${READELF:-readelf}"
abi="${ABI:-arm64-v8a}"

# Libraries every Android device provides, per the NDK's stable public surface.
GUARANTEED="libc.so libm.so libdl.so liblog.so libz.so libandroid.so libstdc++.so
libjnigraphics.so libEGL.so libGLESv1_CM.so libGLESv2.so libOpenSLES.so
libOpenMAXAL.so libmediandk.so libcamera2ndk.so libvulkan.so libnativewindow.so
libsync.so libneuralnetworks.so libaaudio.so libbinder_ndk.so libnativehelper.so"

work="$(mktemp -d)"
trap 'rm -rf "$work"' EXIT
unzip -q -o "$apk" "lib/$abi/*" 'assets/libs/*' -d "$work" || true

shipped_libs=()
while IFS= read -r file; do
  shipped_libs+=("$file")
done < <(find "$work" -name '*.so' | sort)

if [ ${#shipped_libs[@]} -eq 0 ]; then
  echo "FAIL no native libraries found inside $apk"
  exit 1
fi

# What the APK provides, by file name and by soname.
declare -A provided=()
for file in "${shipped_libs[@]}"; do
  provided["$(basename "$file")"]=1
  soname="$("$readelf" -d "$file" 2>/dev/null | sed -n 's/.*SONAME.*\[\(.*\)\]/\1/p')"
  if [ -n "$soname" ]; then
    provided["$soname"]=1
  fi
done
for name in $GUARANTEED; do
  provided["$name"]=1
done

status=0
printf '%-56s %-10s %-8s %s\n' "library" "machine" "pages" "unresolved dependencies"
printf '%.0s-' {1..110}; echo
for file in "${shipped_libs[@]}"; do
  machine="$("$readelf" -h "$file" 2>/dev/null | sed -n 's/^ *Machine: *//p')"
  # Android 15 can run on 16 KB pages, and a library whose LOAD segments are
  # aligned to 4 KB does not load there. Every shipped library must be at least
  # 16 KB aligned.
  align="$("$readelf" -l "$file" 2>/dev/null | awk '/LOAD/{print $NF}' | sort -u | tail -1)"
  pages="ok"
  if [ -n "$align" ]; then
    value=$((align))
    if [ "$value" -lt 16384 ]; then
      pages="4K!"
      status=1
    fi
  fi
  missing=""
  while IFS= read -r need; do
    [ -z "$need" ] && continue
    if [ -z "${provided[$need]:-}" ]; then
      missing+="$need "
      status=1
    fi
  done < <("$readelf" -d "$file" 2>/dev/null | sed -n 's/.*Shared library: \[\(.*\)\]/\1/p')
  printf '%-56s %-10s %-8s %s\n' "$(basename "$file")" "${machine:-?}" "$pages" "${missing:-ok}"
done

echo
if [ "$status" -ne 0 ]; then
  echo "FAIL a shipped library needs something the APK does not carry and Android does not guarantee, or is not 16 KB page aligned"
  exit 1
fi
echo "OK every dependency of every shipped library resolves"
