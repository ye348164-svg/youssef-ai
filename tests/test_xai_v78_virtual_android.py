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
    assert 'versionName "7.8"' in Path(
        "android-app/app/build.gradle").read_text()
    java = Path("android-app/app/src/main/java/com/youssefai/app/"
                "MainActivity.java").read_text()
    assert "efootball-compatibility" in java and "X AI 7.8" in java
