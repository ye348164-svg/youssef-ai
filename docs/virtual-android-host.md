# Real Virtual Android host setup (X AI 7.8 source patch)

The current X AI application already has owner-gated Android start/stop,
ADB screenshot, input and APK-install endpoints. Those endpoints cannot
create hardware virtualization or install a system image on a restricted
container host. A real persistent virtual phone needs a Linux host with
usable `/dev/kvm`, enough RAM/disk, Android SDK tools and a persistent disk.

## Provision a qualified host

Run as a normal Linux user with sudo access:

```bash
./scripts/provision_virtual_android.sh
```

Defaults are Android API 35 and the Google Play x86_64 image. Override with:

```bash
ANDROID_API=35 \
ANDROID_SYSTEM_IMAGE='system-images;android-35;google_apis_playstore;x86_64' \
ANDROID_AVD_NAME='xai_android_35' \
./scripts/provision_virtual_android.sh
```

The script refuses to proceed if `/dev/kvm` is missing or inaccessible. It
does not install a privileged container runtime, change host security policy,
or claim that an emulator can run eFootball.

## Configure X AI

Set these server environment values:

```env
ANDROID_HOME=/home/your-user/android-sdk
ANDROID_SDK_ROOT=/home/your-user/android-sdk
VIRTUAL_ANDROID_ENABLED=1
ANDROID_AVD_NAME=xai_android_35
```

The X AI server process must run as the same OS user that owns the SDK/AVD,
or have explicit filesystem permissions. If X AI runs in Docker, the host's
`/dev/kvm`, SDK directory, AVD directory and Android user home must be
mounted into the container; the container must have KVM device access. The
existing lightweight Dockerfile intentionally does not bundle a multi-GB
Android SDK/emulator and cannot manufacture KVM on a host that lacks it.

## Start and verify

Owner-only API endpoints:

- `GET /api/devices/virtual/phone/android/probe`
- `POST /api/devices/virtual/phone/android/start` with `{"avd":"xai_android_35"}`
- `GET /api/devices/virtual/phone/android/screenshot.png`
- `POST /api/devices/virtual/phone/android/input`
- `POST /api/devices/virtual/phone/android/stop`
- `GET /api/devices/virtual/android/efootball-compatibility`

X AI 7.10 controls only `emulator-NNNN` ADB serials; physical/remote devices
are ignored. If more than one emulator is online, set `ANDROID_SERIAL` to the
exact intended emulator serial.

Additional owner-only endpoints:

- `POST /api/devices/virtual/android/wait-for-boot`
- `POST /api/devices/virtual/android/efootball/launch` (launch-command
  acceptance only; not proof of menu/gameplay)

## eFootball caveat

The compatibility endpoint checks the actual device ABI list, Google Play
Services, Play Store and installed package. A passing check is a readiness
signal, not a guarantee that the game launches or performs well. The default
x86_64 image may not support the game's ARM64 native code. Do not automate
competitive online matches, bypass anti-cheat, or automate actions prohibited
by the game's rules. Account login remains a user-performed action on-device.
