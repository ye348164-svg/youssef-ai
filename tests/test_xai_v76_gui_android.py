"""v7.6: Chromium GUI virtual computer, Android probe, eFootball coach."""
import os
import stat
import uuid


def _register(client, prefix):
    username = f"{prefix}-{uuid.uuid4().hex[:8]}"
    r = client.post("/api/users/register",
                    json={"username": username, "password": "password-123"})
    assert r.status_code == 200, r.text
    return {"Authorization": f"Bearer {r.json()['token']}"}


def test_probe_reports_gui_and_android_alternatives(client):
    probe = client.get("/api/devices/capabilities").json()
    browser = probe["virtual_computer"]["browser"]
    assert "chromium_binary" in browser
    assert "gui_interactive" in browser
    assert "xdotool" in probe["virtual_computer"]["x11_framebuffer"]
    android = probe["virtual_phone_android"]
    assert set(android["alternative_runtimes"]) == {"redroid", "waydroid"}
    assert "binder_device" in android


def test_gui_url_validation_blocks_private(client, monkeypatch):
    from app import virtual_runtime as vr
    import pytest
    for url in ("http://127.0.0.1/admin", "http://10.0.0.5/",
                "http://169.254.169.254/latest/meta-data",
                "http://localhost:8000/", "file:///etc/passwd"):
        with pytest.raises(vr.Blocked):
            vr.ComputerSession.validate_public_url(url)
    monkeypatch.setattr(
        vr.socket, "getaddrinfo",
        lambda host, port: [(2, 1, 6, "", ("93.184.216.34", 0))])
    assert vr.ComputerSession.validate_public_url(
        "https://example.com/page") == "https://example.com/page"


def test_chromium_gui_launch_and_xdotool_input(client, monkeypatch, tmp_path):
    """Fake chromium/xdotool binaries record argv; Xvfb is real here
    when present, otherwise the session display is faked too. This
    proves launch + input wiring; real Chromium rendering is proven
    only where the binary exists (Docker image), not claimed here."""
    from app import config, virtual_runtime as vr
    bindir = tmp_path / "bin"
    bindir.mkdir()
    log = tmp_path / "argv.log"
    for name in ("chromium", "xdotool"):
        script = bindir / name
        script.write_text(
            f"#!/bin/sh\necho {name} \"$@\" >> {log}\n"
            + ("sleep 30\n" if name == "chromium" else ""))
        script.chmod(script.stat().st_mode | stat.S_IEXEC)
    monkeypatch.setenv("PATH", f"{bindir}:{os.environ['PATH']}")
    monkeypatch.setattr(config, "VIRTUAL_BROWSER_ENABLED", True)
    monkeypatch.setattr(config, "VIRTUAL_X11_ENABLED", True)
    monkeypatch.setattr(
        vr.socket, "getaddrinfo",
        lambda host, port: [(2, 1, 6, "", ("93.184.216.34", 0))])
    start = client.post("/api/devices/virtual/computer/runtime/start",
                        json={}).json()
    sid = start["id"]
    try:
        r = client.post(
            f"/api/devices/virtual/computer/runtime/{sid}/browser/start",
            json={"url": "https://example.com/"})
        assert r.status_code == 200, r.text
        assert r.json()["chromium_gui"]["running"] is True
        click = client.post(
            f"/api/devices/virtual/computer/runtime/{sid}/browser/input",
            json={"type": "click", "x": 100, "y": 120})
        assert click.status_code == 200, click.text
        typed = client.post(
            f"/api/devices/virtual/computer/runtime/{sid}/browser/input",
            json={"type": "text", "text": "hello"})
        assert typed.status_code == 200
        lines = log.read_text()
        assert "chromium" in lines and "https://example.com/" in lines
        assert "xdotool mousemove 100 120" in lines
        assert "xdotool click 1" in lines
        assert "xdotool type" in lines and "hello" in lines
        # Private URL refused even for the owner GUI.
        bad = client.post(
            f"/api/devices/virtual/computer/runtime/{sid}/browser/start",
            json={"url": "http://127.0.0.1/"})
        assert bad.status_code == 409
    finally:
        client.delete(f"/api/devices/virtual/computer/runtime/{sid}")


def test_gui_not_for_regular_public_user(client, monkeypatch):
    from app import config
    monkeypatch.setattr(config, "VIRTUAL_BROWSER_ENABLED", True)
    monkeypatch.setattr(config, "VIRTUAL_X11_ENABLED", True)
    headers = _register(client, "gui-user")
    sid = client.post("/api/devices/virtual/computer/runtime/start",
                      headers=headers, json={}).json()["id"]
    try:
        assert client.post(
            f"/api/devices/virtual/computer/runtime/{sid}/browser/start",
            headers=headers, json={}).status_code == 403
        assert client.post(
            f"/api/devices/virtual/computer/runtime/{sid}/browser/input",
            headers=headers,
            json={"type": "click", "x": 1, "y": 1}).status_code == 403
    finally:
        client.delete(f"/api/devices/virtual/computer/runtime/{sid}",
                      headers=headers)


def test_efootball_arabic_coaching_and_confidence(client):
    r = client.post("/api/efootball/analyze", json={
        "labels": ["Division", "Phase", "Promotion"]}).json()
    assert r["analysis"]["screen_state"] == "division"
    assert r["analysis"]["confidence"] in ("medium", "high")
    assert r["analysis"]["next_human_step_ar"]
    assert r["study"]["advice_for_human_ar"]
    assert r["analysis"]["independent_play"] is False


def test_android_source_observe_and_wake_fixes():
    from pathlib import Path
    root = Path(__file__).resolve().parents[1]
    control = (root / "android-app/app/src/main/java/com/youssefai/app"
               "/ControlService.java").read_text()
    # Valid JSON always: drop whole labels, never cut the string.
    assert "labels.remove(labels.length() - 1)" in control
    assert 'substring(0, 3500)' not in control
    assert "exact.size() > 1" in control  # ambiguous tap refused
    wake = (root / "android-app/app/src/main/java/com/youssefai/app"
            "/WakeWordService.java").read_text()
    assert "createOnDeviceSpeechRecognizer" in wake
    assert "EXTRA_PREFER_OFFLINE" in wake
    assert "ERROR_CLIENT" in wake
