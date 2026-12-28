#!/usr/bin/env bash
set -Eeuo pipefail
OUT="${GITHUB_WORKSPACE:-$PWD}/artifacts/virtual-android-smoke"
mkdir -p "$OUT"
fail() { printf 'FAILED: %s\n' "$*" | tee "$OUT/RESULT.txt" >&2; exit 1; }
command -v adb >/dev/null 2>&1 || fail "adb is not installed"
serial=""; deadline=$((SECONDS + 120))
while (( SECONDS < deadline )); do
  serial="$(adb devices | awk 'NR>1 && $2=="device" && $1 ~ /^emulator-/ {print $1; exit}')"
  [[ -n "$serial" ]] && break; sleep 3
done
[[ -n "$serial" ]] || fail "No online emulator-* ADB device was found"
deadline=$((SECONDS + 240)); booted=0
while (( SECONDS < deadline )); do
  state="$(adb -s "$serial" shell getprop sys.boot_completed 2>/dev/null | tr -d '\r' || true)"
  anim="$(adb -s "$serial" shell getprop init.svc.bootanim 2>/dev/null | tr -d '\r' || true)"
  if [[ "$state" == "1" && ( -z "$anim" || "$anim" == "stopped" ) ]]; then booted=1; break; fi
  sleep 3
done
[[ "$booted" == "1" ]] || fail "Android did not finish booting within 240 seconds"
abi="$(adb -s "$serial" shell getprop ro.product.cpu.abilist | tr -d '\r')"
model="$(adb -s "$serial" shell getprop ro.product.model | tr -d '\r')"
sdk="$(adb -s "$serial" shell getprop ro.build.version.sdk | tr -d '\r')"
packages="$(adb -s "$serial" shell pm list packages)"
play_services="false"; play_store="false"
grep -q '^package:com.google.android.gms$' <<<"$packages" && play_services="true"
grep -q '^package:com.android.vending$' <<<"$packages" && play_store="true"
adb -s "$serial" shell getprop > "$OUT/getprop.txt"
adb -s "$serial" shell pm list packages > "$OUT/packages.txt"
adb -s "$serial" shell df -h > "$OUT/disk.txt"
wake_unlock_home() {
  adb -s "$serial" shell svc power stayon true >/dev/null 2>&1 || true
  adb -s "$serial" shell settings put system screen_off_timeout 2147483647 >/dev/null 2>&1 || true
  adb -s "$serial" shell input keyevent 224 >/dev/null 2>&1 || true
  adb -s "$serial" shell wm dismiss-keyguard >/dev/null 2>&1 || true
  adb -s "$serial" shell input keyevent 82 >/dev/null 2>&1 || true
  adb -s "$serial" shell input swipe 540 1800 540 700 300 >/dev/null 2>&1 || true
  adb -s "$serial" shell input keyevent 3 >/dev/null 2>&1 || true
  adb -s "$serial" shell am start -a android.intent.action.MAIN -c android.intent.category.HOME >/dev/null 2>&1 ||
