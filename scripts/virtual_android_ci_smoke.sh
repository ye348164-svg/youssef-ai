#!/usr/bin/env bash
# Temporary GitHub Actions smoke test. This runner is destroyed after the job;
# it is evidence of emulator boot only, not a persistent virtual phone.
set -Eeuo pipefail

OUT="${GITHUB_WORKSPACE:-$PWD}/artifacts/virtual-android-smoke"
mkdir -p "$OUT"

fail() {
  printf 'FAILED: %s\\n' "$*" | tee "$OUT/RESULT.txt" >&2
  exit 1
}

command -v adb >/dev/null 2>&1 || fail "adb is not installed"
# ADB isolation: only ever talk to an emulator-* serial, pinned with -s, so a
# real phone can never receive these commands.
serial=""
deadline=$((SECONDS + 120))
while (( SECONDS < deadline )); do
  serial="$(adb devices | awk 'NR>1 && $2=="device" && $1 ~ /^emulator-/ {print $1; exit}')"
  [[ -n "$serial" ]] && break
  sleep 3
done
[[ -n "$serial" ]] || fail "No online emulator-* ADB device was found (real devices are refused)"

deadline=$((SECONDS + 240))
booted=0
while (( SECONDS < deadline )); do
  state="$(adb -s "$serial" shell getprop sys.boot_completed 2>/dev/null | tr -d '\\r' || true)"
  anim="$(adb -s "$serial" shell getprop init.svc.bootanim 2>/dev/null | tr -d '\\r' || true)"
  if [[ "$state" == "1" && ( -z "$anim" || "$anim" == "stopped" ) ]]; then
    booted=1
    break
  fi
  sleep 3
done
[[ "$booted" == "1" ]] || fail "Android did not finish booting within 240 seconds"


abi="$(adb -s "$serial" shell getprop ro.product.cpu.abilist | tr -d '\\r')"
model="$(adb -s "$serial" shell getprop ro.product.model | tr -d '\\r')"
sdk="$(adb -s "$serial" shell getprop ro.build.version.sdk | tr -d '\\r')"
packages="$(adb -s "$serial" shell pm list packages)"
play_services="false"
play_store="false"
grep -q '^package:com.google.android.gms$' <<<"$packages" && play_services="true"
grep -q '^package:com.android.vending$' <<<"$packages" && play_store="true"

adb -s "$serial" shell getprop > "$OUT/getprop.txt"
adb -s "$serial" shell pm list packages > "$OUT/packages.txt"
adb -s "$serial" shell df -h > "$OUT/disk.txt"
adb -s "$serial" exec-out screencap -p > "$OUT/boot-screen.png"
file "$OUT/boot-screen.png" > "$OUT/screenshot-check.txt" 2>&1 || true
[[ -s "$OUT/boot-screen.png" ]] || fail "Screenshot is empty"
head -c 8 "$OUT/boot-screen.png" | od -An -tx1 | grep -q '89 50 4e 47' || fail "Screenshot is not a PNG"

cat > "$OUT/RESULT.txt" <<RESULT
status=PASS
emulator_serial=$serial
device_model=$model
android_api=$sdk
abi_list=$abi
google_play_services_detected=$play_services
google_play_store_detected=$play_store
efootball_installed=false
efootball_launch_tested=false
persistent_host=false
RESULT

if [[ -n "${GITHUB_STEP_SUMMARY:-}" ]]; then
  {
    echo "## X AI virtual Android smoke test"
    echo "- Android boot: **PASS**"
    echo "- Emulator serial: \`$serial\`"
    echo "- Model: \`$model\`"
    echo "- Android API: \`$sdk\`"
    echo "- ABI list: \`$abi\`"
    echo "- Google Play services detected: \`$play_services\`"
    echo "- Google Play Store detected: \`$play_store\`"
    echo "- eFootball install/launch: **NOT TESTED**"
    echo "- Persistent virtual phone: **NOT PROVIDED** (CI runner is temporary)"
  } >> "$GITHUB_STEP_SUMMARY"
fi

cat "$OUT/RESULT.txt"
