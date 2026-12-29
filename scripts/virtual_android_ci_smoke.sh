#!/usr/bin/env bash
set -uo pipefail
O="${GITHUB_WORKSPACE:-$PWD}/artifacts/virtual-android-smoke";mkdir -p "$O"
res(){ printf 'status=%s\nemulator_serial=%s\ndevice_model=%s\nandroid_api=%s\nabi_list=%s\nnonblack_pixel_ratio=%s\nefootball_installed=false\nefootball_launch_tested=false\npersistent_host=false\n' "$1" "${S:-}" "${M:-}" "${A:-}" "${B:-}" "${R:-0}" >"$O/RESULT.txt";cat "$O/RESULT.txt"; }
S="";for i in $(seq 1 40);do S=$(adb devices|awk '$2=="device"&&$1~/^emulator-/{print $1;exit}');[ -n "$S" ]&&break;sleep 3;done
[ -n "$S" ]||{ res NO_EMULATOR;exit 1; }
boot=0;for i in $(seq 1 80);do [ "$(adb -s "$S" shell getprop sys.boot_completed|tr -d '\r')" = 1 ]&&{ boot=1;break;};sleep 3;done
M=$(adb -s "$S" shell getprop ro.product.model|tr -d '\r');A=$(adb -s "$S" shell getprop ro.build.version.sdk|tr -d '\r');B=$(adb -s "$S" shell getprop ro.product.cpu.abilist|tr -d '\r')
adb -s "$S" shell getprop >"$O/getprop.txt";[ "$boot" = 1 ]||{ res BOOT_TIMEOUT;exit 1; }
wake(){ adb -s "$S" shell svc power stayon true;adb -s "$S" shell input keyevent 224;adb -s "$S" shell wm dismiss-keyguard;adb -s "$S" shell input keyevent 82;adb -s "$S" shell input swipe 540 1800 540 700 300;adb -s "$S" shell input keyevent 3;adb -s "$S" shell am start -a android.intent.action.MAIN -c android.intent.category.HOME; } >/dev/null 2>&1
ratio(){ python3 -c 'import sys;d=open(sys.argv[1],"rb").read()[16:];p=[max(d[i:i+3]) for i in range(0,len(d)-3,64)];r=sum(x>16 for x in p)/max(len(p),1);print(f"{r:.4f}");sys.exit(r<0.01)' "$1"; }
ok=0;R=0
for i in $(seq 1 15);do wake;sleep 3;adb -s "$S" exec-out screencap >"$O/raw" 2>/dev/null;if R=$(ratio "$O/raw");then ok=1;break;fi;sleep 2;done
adb -s "$S" exec-out screencap -p >"$O/boot-screen.png";rm -f "$O/raw"
adb -s "$S" shell dumpsys power >"$O/power.txt" 2>&1;adb -s "$S" shell dumpsys display >"$O/display.txt" 2>&1;adb -s "$S" shell dumpsys window windows >"$O/window.txt" 2>&1;adb -s "$S" logcat -d -t 300 >"$O/logcat.txt" 2>&1
echo "nonblack_pixel_ratio=$R" >"$O/screenshot-check.txt";[ "$ok" = 1 ]&&[ -s "$O/boot-screen.png" ]||{ res SCREEN_BLACK;exit 1; }
res PASS
