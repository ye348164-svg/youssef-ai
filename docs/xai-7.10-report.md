# X AI 7.10 — Virtual Android Engine patch

Merged the supplied 7.10 patch into 7.9 after file-by-file comparison:
`virtual_runtime.py` was an incremental diff (emulator-only ADB isolation),
`provision_virtual_android.sh` was identical, and the richer 7.9 host doc was
kept with the new endpoints documented instead of being overwritten.

## Implemented
- Virtual-phone ADB now selects only `emulator-NNNN` serials; physical/remote
  devices are ignored and never receive touch/game commands.
- Multiple emulators require explicit `ANDROID_SERIAL`; all commands pinned
  with `adb -s <emulator serial>`.
- `POST /api/devices/virtual/android/wait-for-boot` (owner-or-local, bounded).
- `POST /api/devices/virtual/android/efootball/launch` (owner-or-local; launch
  acceptance only, `gameplay_automated: false`, no online-match automation).
- Boot check also requires boot animation stopped; emulator stop via pinned
  ADB console after server restart; session state file chmod 0600.

## Tests
- Targeted (v78+v710+v75+v76+v77): 39 passed.
- Full suite excluding environmental LAN socket tests: 1081 passed, 5 skipped,
  2 failed (test_hardening2 lease tests, order-dependent); both passed on
  immediate rerun. Full suite not rerun after that.

## Not verified (no KVM host)
No `/dev/kvm`, adb, or emulator in this environment or on free Railway, so
Android boot, screenshot, test-APK install, and eFootball launch are NOT
tested. Code presence is not proof. Requires a KVM host (see
docs/virtual-android-host.md). No anti-cheat bypass or online-match automation.
