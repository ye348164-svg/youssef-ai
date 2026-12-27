"""Execution environments and devices: what this agent can actually reach.

The agent runs somewhere — a phone, a computer, a free server — and that
somewhere decides what it can honestly do. This module probes the real
environment (binaries present, paired devices, an emulator answering adb)
instead of assuming. A capability is reported available only when the
probe found it; a task that needs a missing device is refused with the
reason, never silently pretended.
"""

import os
import platform
import shutil
import subprocess
import sys

from . import config


def _which(name: str) -> bool:
    return shutil.which(name) is not None


def _adb_devices() -> list[str]:
    if not _which("adb"):
        return []
    try:
        out = subprocess.run(
            ["adb", "devices"], capture_output=True, text=True, timeout=5,
            env={"PATH": os.environ.get("PATH", "/usr/bin:/bin")},
        )
    except (OSError, subprocess.TimeoutExpired):
        return []
    devices = []
    for line in (out.stdout or "").splitlines()[1:]:
        parts = line.split()
        if len(parts) >= 2 and parts[1] == "device":
            devices.append(parts[0])
    return devices


def _paired_devices() -> int:
    try:
        from . import auth

        return auth.active_session_count()
    except Exception:  # noqa: BLE001 - a probe must not crash the status
        return 0


def environment_status() -> dict:
    """The truth about this runtime, probed now."""
    adb_devices = _adb_devices()
    emulators = [d for d in adb_devices if d.startswith("emulator-")]
    phones = [d for d in adb_devices if not d.startswith("emulator-")]
    paired = _paired_devices()
    return {
        "runtime": {
            "kind": os.getenv("YOUSSEF_RUNTIME", "computer"),
            "platform": platform.system(),
            "machine": platform.machine(),
            "python": sys.version.split()[0],
            "auth_mode": config.AUTH_MODE,
        },
        "computer": {
            "available": True,
            "note": "the agent process itself: files, tools and tests run here",
        },
        "tools": {
            "ffmpeg": _which("ffmpeg"),
            "java": _which("java"),
            "adb": _which("adb"),
            "emulator_binary": _which("emulator"),
            "git": _which("git"),
            "node": _which("node"),
        },
        "phone": {
            "paired_sessions": paired,
            "adb_devices": phones,
            "available": bool(phones),
            "note": ("a phone the agent can drive needs adb/emulator access; "
                     "a paired browser session is not device control"),
        },
        "emulator": {
            "running": emulators,
            "available": bool(emulators),
            "note": "an Android emulator needs KVM, RAM and disk a free server "
                    "usually does not give; it is available only when one is "
                    "actually running and answering adb",
        },
        "android_build": {
            "available": _which("java") and bool(os.getenv("ANDROID_HOME") or os.getenv("ANDROID_SDK_ROOT")),
            "note": "building an APK needs JDK + Android SDK/NDK (docs/android-build.md)",
        },
        "video": {
            "available": _which("ffmpeg"),
            "note": "local video assembly uses ffmpeg; generated video needs a provider",
        },
    }


NEEDS = ("computer", "phone", "emulator", "android_build", "video")


def check_need(need: str) -> dict:
    """Can a task that needs this environment run here? Say why not, plainly."""
    if need not in NEEDS:
        return {"need": need, "available": False,
                "reason": f"unknown environment need; known: {', '.join(NEEDS)}"}
    status = environment_status()
    if need == "computer":
        return {"need": need, "available": True, "reason": "this runtime is the computer"}
    section = status[need]
    available = bool(section.get("available"))
    reasons = {
        "phone": "no phone is connected over adb; pair/connect a device or use an emulator",
        "emulator": "no Android emulator is running here; a free server usually cannot host one",
        "android_build": "no JDK/Android SDK here; build where the toolchain exists (docs/android-build.md)",
        "video": "ffmpeg is not installed here; install it or use a video provider",
    }
    return {"need": need, "available": available,
            "reason": "available in this runtime" if available else reasons[need]}
