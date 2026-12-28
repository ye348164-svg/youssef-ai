"""v7.8: honest Virtual Android readiness, persistence, eFootball compat."""
import os
from app import virtual_runtime as vr


def test_probe_minimum_requirements_and_hosting():
    info = vr.probe()["virtual_phone_android"]
    assert info["minimum_requirements"]["ram_gb"] >= 4
    opts = {o["option"]: o for o in info["hosting_options_researched"]}
    assert any(o["kvm"] and not o["persistent"] for o in opts.values())
    assert any(o["persistent"] and not o["kvm"] for o in opts.values())
    if not os.path.exists("/dev/kvm"):
        assert info["possible"] is False
        assert any("kvm" in b.lower() for b in info["blockers"])


def test_saved_session_survives_restart(tmp_path, monkeypatch):
    monkeypatch.setenv("VIRTUAL_ANDROID_STATE_DIR", str(tmp_path))
    vr._save_android_state({"avd": "xai_avd", "running": True})
    # fresh read = server restart
    saved = vr.android_saved_session()
    assert saved["avd"] == "xai_avd" and saved["running"] is True


def test_install_blocked_without_device():
    try:
        vr.android_install_apk("whatever.apk")
        assert False, "must block without a ready device"
    except vr.Blocked as exc:
        assert exc.blockers


def test_efootball_compatibility_honest():
    compat = vr.efootball_compatibility()
    assert compat["independent_online_play"] is False
    assert compat["requirements"]
    if not compat["device_ready"]:
        assert compat["efootball_installed"] is None


def test_android_version_78():
    from pathlib import Path
    assert 'versionName "7.10"' in Path(
        "android-app/app/build.gradle").read_text()
    java = Path("android-app/app/src/main/java/com/youssefai/app/"
                "MainActivity.java").read_text()
    assert "efootball-compatibility" in java and "X AI 7.10" in java


def test_adb_rejects_ambiguous_multiple_devices(monkeypatch):
    import subprocess

    class Result:
        stdout = b"List of devices attached\nemulator-5554\tdevice\n127.0.0.1:5555\tdevice\n"

    monkeypatch.delenv("ANDROID_SERIAL", raising=False)
    monkeypatch.setattr(vr.shutil, "which", lambda name: "/usr/bin/adb")
    monkeypatch.setattr(vr, "_adb_devices", lambda timeout=10:
                        "List of devices attached\nemulator-5554\tdevice\n"
                        "emulator-5556\tdevice\n")
    try:
        vr._adb("shell", "getprop", "sys.boot_completed")
        assert False, "ambiguous devices must be rejected"
    except vr.Blocked as exc:
        assert "multiple Android emulators" in str(exc)


def test_adb_honors_explicit_serial(monkeypatch):
    class Result:
        returncode = 0
        stdout = b"ok"
        stderr = b""

    calls = []
    monkeypatch.setenv("ANDROID_SERIAL", "emulator-5556")
    monkeypatch.setattr(vr.shutil, "which", lambda name: "/usr/bin/adb")
    monkeypatch.setattr(vr, "_adb_devices", lambda timeout=10:
                        "List of devices attached\nemulator-5556\tdevice\n")
    monkeypatch.setattr(vr.subprocess, "run",
                        lambda command, **kw: calls.append(command) or Result())
    result = vr._adb("shell", "getprop", "sys.boot_completed")
    assert result["returncode"] == 0
    assert calls[0][:3] == ["/usr/bin/adb", "-s", "emulator-5556"]
