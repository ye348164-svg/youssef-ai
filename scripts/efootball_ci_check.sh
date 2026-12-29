#!/usr/bin/env bash
# Temporary CI only. Official install route is Google Play; this script never
# downloads APKs from mirrors, never enters credentials, and never automates
# gameplay, login, purchases, or anti-cheat/protection bypass.
set -uo pipefail
O="${GITHUB_WORKSPACE:-$PWD}/artifacts/efootball-check"; mkdir -p "$O"
PKG="jp.konami.pesam"
res(){ printf 'status=%s\nemulator_serial=%s\ndevice_model=%s\nandroid_api=%s\nabi_list=%s\nram_kb=%s\nfree_data_kb=%s\ngoogle_play_services=%s\ngoogle_play_store=%s\nefootball_installed=%s\nefootball_launch_tested=%s\nofficial_source=google_play\npersistent_host=false\n' "$1" "${S:-}" "${M:-}" "${A:-}" "${B:-}" "${RAM:-0}" "${FREE:-0}" "${GMS:-false}" "${STORE:-false}" "${INST:-false}" "${LAUNCH:-false}" >"$O/RESULT.txt"; cat "$O/RESULT.txt"; }
S=""; for i in $(seq 1 40); do S=$(adb devices|awk '$2=="device"&&$1~/^emulator-/{print $1;exit}'); [ -n "$S" ]&&break; sleep 3; done
[ -n "$S" ] || { res NO_EMULATOR; exit 1; }
boot=0; for i in $(seq 1 80); do [ "$(adb -s "$S" shell getprop sys.boot_completed|tr -d '\r')" = 1 ]&&{ boot=1;break; }; sleep 3; done
M=$(adb -s "$S" shell getprop ro.product.model|tr -d '\r'); A=$(adb -s "$S" shell getprop ro.build.version.sdk|tr -d '\r'); B=$(adb -s "$S" shell getprop ro.product.cpu.abilist|tr -d '\r')
RAM=$(adb -s "$S" shell cat /proc/meminfo|awk '/MemTotal/{print $2}'|tr -d '\r')
FREE=$(adb -s "$S" shell df -k /data|awk 'NR==2{print $4}'|tr -d '\r')
adb -s "$S" shell getprop >"$O/getprop.txt"; adb -s "$S" shell pm list packages >"$O/packages.txt"; adb -s "$S" shell df -h >"$O/disk.txt"; adb -s "$S" shell cat /proc/meminfo >"$O/meminfo.txt"
grep -q '^package:com.google.android.gms$' "$O/packages.txt" && GMS=true || GMS=false
grep -q '^package:com.android.vending$' "$O/packages.txt" && STORE=true || STORE=false
grep -q "^package:$PKG$" "$O/packages.txt" && INST=true || INST=false
adb -s "$S" shell dumpsys package com.google.android.gms >"$O/play-services.txt" 2>&1 || true
adb -s "$S" shell dumpsys package com.android.vending >"$O/play-store.txt" 2>&1 || true
[ "$boot" = 1 ] || { res BOOT_TIMEOUT; exit 1; }
wake(){ adb -s "$S" shell svc power stayon true; adb -s "$S" shell input keyevent 224; adb -s "$S" shell wm dismiss-keyguard; adb -s "$S" shell input keyevent 82; adb -s "$S" shell input swipe 540 1800 540 700 300; } >/dev/null 2>&1
shot(){ wake; sleep 4; adb -s "$S" exec-out screencap -p >"$O/$1"; adb -s "$S" shell uiautomator dump /sdcard/window_dump.xml >/dev/null 2>&1; adb -s "$S" exec-out cat /sdcard/window_dump.xml >"$O/${1%.png}.xml" 2>/dev/null || true; }
if [ "$INST" = true ]; then
  adb -s "$S" shell monkey -p "$PKG" -c android.intent.category.LAUNCHER 1 >"$O/launch.txt" 2>&1 || true
  sleep 20; shot efootball-screen.png; LAUNCH=true
  adb -s "$S" shell dumpsys window windows >"$O/window.txt" 2>&1; adb -s "$S" logcat -d -t 500 >"$O/logcat.txt" 2>&1
  if grep -q "$PKG" "$O/window.txt"; then res PASS_INSTALLED_AND_LAUNCHED; exit 0; fi
  res LAUNCH_NOT_PROVEN; exit 1
fi
# Not installed: open only the official Play listing. Installation itself
# requires the device owner to sign in to Google Play; CI has no account and
# this script must not receive or enter one.
adb -s "$S" shell am start -a android.intent.action.VIEW -d "market://details?id=$PKG" >"$O/play-listing-open.txt" 2>&1 || true
sleep 12; shot play-store-screen.png
adb -s "$S" shell dumpsys window windows >"$O/window.txt" 2>&1; adb -s "$S" logcat -d -t 500 >"$O/logcat.txt" 2>&1
if [ "$STORE" != true ]; then res BLOCKED_NO_PLAY_STORE; exit 1; fi
if grep -qiE 'sign in|تسجيل الدخول' "$O/play-store-screen.xml" 2>/dev/null; then res BLOCKED_GOOGLE_SIGNIN_REQUIRED; exit 2; fi
res BLOCKED_INSTALL_NOT_COMPLETED; exit 2
