# X AI 7.8 — Virtual Android readiness (honest)

## Host probe (this environment, 2026-12-28)
- /dev/kvm: absent. /dev/binder*: absent. adb/emulator/docker: not installed.
- RAM ~8GB total but nearly fully used; Railway free trial ~0.5GB, no KVM/binder.
- Conclusion: real Android cannot boot here or on current hosting. Not claimed.

## Hosting researched
- GitHub Actions ubuntu x64: /dev/kvm present on free runners, but jobs are
  ephemeral CI (hours) — proves boot/install/screenshot, not a persistent
  phone. This repo's GitHub App also lacked workflows permission earlier.
- Oracle Always Free Ampere A1 (ARM): no nested virtualization/KVM; signup
  previously blocked at card verification.
- Railway free trial (current): container, no KVM/binder.
- Persistent real route: VPS/bare-metal with nested virt enabled (paid
  plans found; no free+no-card option verified).

## Minimum requirements (in probe API)
/dev/kvm rw, x86_64/arm64 4 vCPU, 4GB RAM, 10GB disk, JDK17, Android SDK
+ emulator + platform-tools + system image + AVD, VIRTUAL_ANDROID_ENABLED=1.

## Implemented in 7.8
- Probe: minimum_requirements + hosting_options_researched.
- Persistent virtual-Android session state on disk (survives restart):
  GET /api/devices/virtual/android/session
- Boot check: GET /api/devices/virtual/android/boot (sys.boot_completed)
- Real APK install via adb (owner only, workspace-confined):
  POST /api/devices/virtual/android/install
- eFootball compatibility assessment (installed check when device ready,
  ARM/Play-services/RAM requirements, independent_online_play=false):
  GET /api/devices/virtual/android/efootball-compatibility
- Android settings button for the compatibility check.
- Test flake fix: suite-wide register/guest rate caps raised in conftest
  (limit tests still monkeypatch down); full suite now deterministic.

## Tested actually
- Full suite (excl. environmental LAN socket): 1071 passed, 5 skipped, 0 failed.
- Saved-session persistence across fresh read; install blocked without device;
  eFootball compat honest when no device.
- APK built, DEX contains efootball-compatibility.

## Not tested / not complete
- No Android boot, app install, screenshot, or eFootball run: no KVM host.
- No Realme C67/Android 15 device, no release keystore, Cloudflare live,
  adult keys, Supabase — unchanged external blockers.
