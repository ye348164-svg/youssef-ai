"""X AI 7.10 virtual Android isolation and readiness tests."""
import subprocess

import pytest

from app import virtual_runtime as vr


def test_virtual_serial_selects_only_emulator():
    devices = [
        {"serial": "R58N123", "state": "device"},
        {"serial": "emulator-5554", "state": "device"},
    ]
    assert vr._virtual_serial(devices) == "emulator-5554"


def test_physical_device_is_never_selected():
    with pytest.raises(vr.Blocked, match="no online virtual Android"):
        vr._virtual_serial([{"serial": "R58N123", "state": "device"}])


def test_configured_serial_must_be_emulator(monkeypatch):
    monkeypatch.setenv("ANDROID_SERIAL", "R58N123")
    with pytest.raises(vr.Blocked, match="must identify an Android Emulator"):
        vr._virtual_serial([{"serial": "R58N123", "state": "device"}])


def test_multiple_emulators_require_explicit_serial(monkeypatch):
    monkeypatch.delenv("ANDROID_SERIAL", raising=False)
    devices = [
        {"serial": "emulator-5554", "state": "device"},
        {"serial": "emulator-5556", "state": "device"},
    ]
    with pytest.raises(vr.Blocked, match="multiple Android emulators"):
        vr._virtual_serial(devices)
    monkeypatch.setenv("ANDROID_SERIAL", "emulator-5556")
    assert vr._virtual_serial(devices) == "emulator-5556"


def test_adb_commands_are_pinned_to_virtual_emulator(monkeypatch):
    calls = []

    class Result:
        returncode = 0
        stdout = b"ok"
        stderr = b""

    monkeypatch.delenv("ANDROID_SERIAL", raising=False)
    monkeypatch.setattr(vr.shutil, "which", lambda name: "/usr/bin/adb")
    monkeypatch.setattr(vr, "_adb_devices", lambda timeout=10:
                      "List of devices attached\nemulator-5554\tdevice\n")
    monkeypatch.setattr(vr.subprocess, "run",
                        lambda command, **kwargs: calls.append(command) or Result())
    result = vr._adb("shell", "getprop", "sys.boot_completed")
    assert result["returncode"] == 0
    assert calls[0][:3] == ["/usr/bin/adb", "-s", "emulator-5554"]


def test_android_status_ignores_physical_device(monkeypatch):
    monkeypatch.setattr(vr, "probe", lambda: {"virtual_phone_android": {
        "adb": "/usr/bin/adb", "blockers": ["no KVM"]}})
    monkeypatch.setattr(vr, "_adb_devices", lambda timeout=10:
                      "List of devices attached\nR58N123\tdevice\n")
    status = vr.android_status()
    assert status["selected_serial"] is None
    assert status["virtual_emulator_devices"] == []
    assert "no online virtual Android" in status["selection_error"]


def test_wait_for_boot_is_bounded(monkeypatch):
    states = iter([
        {"boot_completed": False, "devices": []},
        {"boot_completed": True, "devices": []},
    ])
    monkeypatch.setattr(vr, "android_boot_completed", lambda: next(states))
    monkeypatch.setattr(vr.time, "sleep", lambda _seconds: None)
    result = vr.android_wait_for_boot(timeout_seconds=2, poll_interval=0.25)
    assert result["boot_completed"] is True
    assert result["timed_out"] is False


def test_wait_for_boot_times_out(monkeypatch):
    monkeypatch.setattr(vr, "android_boot_completed",
                        lambda: {"boot_completed": False, "devices": []})
    monkeypatch.setattr(vr.time, "monotonic", iter([0, 0, 0, 3]).__next__)
    monkeypatch.setattr(vr.time, "sleep", lambda _seconds: None)
    result = vr.android_wait_for_boot(timeout_seconds=1, poll_interval=0.25)
    assert result["boot_completed"] is False
    assert result["timed_out"] is True


def test_efootball_launch_requires_installed_package(monkeypatch):
    monkeypatch.setattr(vr, "android_status", lambda: {
        "selected_serial": "emulator-5554"})
    monkeypatch.setattr(vr, "_adb", lambda *args, **kwargs: {
        "returncode": 0, "stdout": "package:com.android.vending", "stderr": ""})
    with pytest.raises(vr.Blocked, match="eFootball is not installed"):
        vr.android_launch_efootball()


def test_efootball_launch_does_not_claim_gameplay(monkeypatch, tmp_path):
    monkeypatch.setattr(vr, "android_status", lambda: {
        "selected_serial": "emulator-5554"})
    calls = []

    def fake_adb(*args, **kwargs):
        calls.append(args)
        if args[:3] == ("shell", "pm", "list"):
            return {"returncode": 0, "stdout": "package:jp.konami.pesam", "stderr": ""}
        return {"returncode": 0, "stdout": "Events injected: 1", "stderr": ""}

    monkeypatch.setattr(vr, "_adb", fake_adb)
    monkeypatch.setenv("VIRTUAL_ANDROID_STATE_DIR", str(tmp_path))
    result = vr.android_launch_efootball()
    assert result["launch_command_accepted"] is True
    assert result["gameplay_automated"] is False
    assert calls[-1][0:3] == ("shell", "monkey", "-p")
