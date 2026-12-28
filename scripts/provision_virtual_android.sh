#!/usr/bin/env bash
# Provision a real, headless Android Emulator on a KVM-capable Ubuntu host.
# This is an operator-run host setup script, not something the app runs itself.
set -Eeuo pipefail

SDK_ROOT="${ANDROID_HOME:-${ANDROID_SDK_ROOT:-$HOME/android-sdk}}"
CMDLINE_TOOLS_URL="${ANDROID_CMDLINE_TOOLS_URL:-https://dl.google.com/android/repository/commandlinetools-linux-11076708_latest.zip}"
ANDROID_API="${ANDROID_API:-35}"
ANDROID_IMAGE="${ANDROID_SYSTEM_IMAGE:-system-images;android-${ANDROID_API};google_apis_playstore;x86_64}"
AVD_NAME="${ANDROID_AVD_NAME:-xai_android_${ANDROID_API}}"

fail() { echo "ERROR: $*" >&2; exit 1; }
need_cmd() { command -v "$1" >/dev/null 2>&1 || fail "Required command missing: $1"; }

[[ "$(uname -s)" == "Linux" ]] || fail "This provisioner currently supports Linux hosts only."
[[ "$(uname -m)" == "x86_64" || "$(uname -m)" == "aarch64" ]] || fail "Unsupported host architecture: $(uname -m)"
[[ -c /dev/kvm ]] || fail "/dev/kvm is absent. Use a VPS/bare-metal host with KVM or nested virtualization enabled."
[[ -r /dev/kvm && -w /dev/kvm ]] || fail "/dev/kvm exists but is not readable/writable by $(id -un). Grant KVM access and log in again."

if [[ "$(id -u)" -eq 0 ]]; then
  fail "Run as a normal user with sudo access, not as root."
fi
need_cmd sudo
sudo apt-get update
sudo apt-get install -y openjdk-17-jdk curl unzip ca-certificates libstdc++6 libc6 libgcc-s1

mkdir -p "$SDK_ROOT/cmdline-tools"
TMP_DIR="$(mktemp -d)"
trap 'rm -rf "$TMP_DIR"' EXIT
curl --fail --location --retry 3 "$CMDLINE_TOOLS_URL" -o "$TMP_DIR/cmdline-tools.zip"
unzip -q "$TMP_DIR/cmdline-tools.zip" -d "$TMP_DIR"
[[ -d "$TMP_DIR/cmdline-tools" ]] || fail "Android command-line tools archive has unexpected layout."
rm -rf "$SDK_ROOT/cmdline-tools/latest"
mv "$TMP_DIR/cmdline-tools" "$SDK_ROOT/cmdline-tools/latest"

export ANDROID_HOME="$SDK_ROOT"
export ANDROID_SDK_ROOT="$SDK_ROOT"
export PATH="$SDK_ROOT/cmdline-tools/latest/bin:$SDK_ROOT/platform-tools:$SDK_ROOT/emulator:$PATH"

yes | sdkmanager --sdk_root="$SDK_ROOT" --licenses >/dev/null || true
sdkmanager --sdk_root="$SDK_ROOT" \
  "platform-tools" "emulator" "platforms;android-${ANDROID_API}" "$ANDROID_IMAGE"

if ! avdmanager list avd | grep -q "Name: ${AVD_NAME}$"; then
  echo "no" | avdmanager create avd --force --name "$AVD_NAME" \
    --package "$ANDROID_IMAGE" --device "pixel_2"
fi

AVD_CONFIG="$HOME/.android/avd/${AVD_NAME}.avd/config.ini"
[[ -f "$AVD_CONFIG" ]] || fail "AVD config was not created: $AVD_CONFIG"
cat >> "$AVD_CONFIG" <<'CFG'
hw.ramSize=4096
hw.cpu.ncore=4
hw.gpu.enabled=yes
hw.gpu.mode=swiftshader_indirect
disk.dataPartition.size=8G
CFG

PROFILE_LINE="export ANDROID_HOME='$SDK_ROOT' ANDROID_SDK_ROOT='$SDK_ROOT'"
PATH_LINE="export PATH=\"\$ANDROID_HOME/cmdline-tools/latest/bin:\$ANDROID_HOME/platform-tools:\$ANDROID_HOME/emulator:\$PATH\""
if ! grep -Fq "$PROFILE_LINE" "$HOME/.profile" 2>/dev/null; then
  printf '\n%s\n%s\n' "$PROFILE_LINE" "$PATH_LINE" >> "$HOME/.profile"
fi

cat <<SUMMARY

Android SDK and AVD provisioned.
  SDK:       $SDK_ROOT
  AVD:       $AVD_NAME
  Image:     $ANDROID_IMAGE
  API:       $ANDROID_API

Next steps:
  1. Set VIRTUAL_ANDROID_ENABLED=1 in the X AI server environment.
  2. Set ANDROID_HOME=$SDK_ROOT.
  3. If multiple ADB devices exist, set ANDROID_SERIAL to the intended serial.
  4. Restart X AI, then call POST /api/devices/virtual/phone/android/start
     with {"avd":"$AVD_NAME"}.
  5. Poll GET /api/devices/virtual/phone/android/probe until boot is complete.

IMPORTANT: The default x86_64 Google Play image does not prove eFootball
compatibility. Check /api/devices/virtual/android/efootball-compatibility.
The game may require ARM64 native support that this image does not provide.
SUMMARY
