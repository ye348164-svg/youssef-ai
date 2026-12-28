"""v7.6: real virtual computer, Android probe, unified agent, eFootball."""

import shutil
import struct
import time
import uuid

import pytest


def _register(client, prefix):
    username = f"{prefix}-{uuid.uuid4().hex[:8]}"
    r = client.post("/api/users/register",
                    json={"username": username, "password": "password-123"})
    assert r.status_code == 200, r.text
    return {"Authorization": f"Bearer {r.json()['token']}"}


def test_capabilities_probe_is_explicit(client):
    probe = client.get("/api/devices/capabilities").json()
    vc = probe["virtual_computer"]
    assert vc["software_framebuffer"] is True
    assert "gate" in vc["terminal_pty"]
    android = probe["virtual_phone_android"]
    assert isinstance(android["possible"], bool)
    assert android["partial_available"]
    if not android["possible"]:
        assert android["blockers"]  # named reasons, never a fake phone
    assert probe["paid_services_required"] == []


def test_framebuffer_real_pixels_and_interaction(client, monkeypatch):
    from app import config
    monkeypatch.setattr(config, "VIRTUAL_TERMINAL_ENABLED", True)
    # No auth header = local single-owner mode: terminal allowed.
    start = client.post("/api/devices/virtual/computer/runtime/start",
                        json={"width": 1280, "height": 720})
    assert start.status_code == 200, start.text
    sid = start.json()["id"]
    try:
        frame = client.get(
            f"/api/devices/virtual/computer/runtime/{sid}/frame.png")
        assert frame.status_code == 200
        assert frame.headers["content-type"].startswith("image/png")
        assert frame.content.startswith(b"\x89PNG")
        width, height = struct.unpack(">II", frame.content[16:24])
        assert (width, height) == (1280, 720)
        first = frame.content

        # Real PTY: run a command, see its actual output.
        client.post(
            f"/api/devices/virtual/computer/runtime/{sid}/terminal/input",
            json={"type": "text", "text": "echo vr-marker-42\n"})
        deadline = time.time() + 5
        tail = ""
        while time.time() < deadline:
            tail = client.get(
                f"/api/devices/virtual/computer/runtime/{sid}"
                "/terminal/output").json()["terminal_tail"]
            if "vr-marker-42" in tail:
                break
            time.sleep(0.1)
        assert "vr-marker-42" in tail

        # Clicking the Browser taskbar button switches the real view
        # and changes the actual pixels.
        clicked = client.post(
            f"/api/devices/virtual/computer/runtime/{sid}/input",
            json={"type": "click", "x": 265, "y": 693})
        assert clicked.json()["view"] == "browser"
        frame2 = client.get(
            f"/api/devices/virtual/computer/runtime/{sid}/frame.png")
        assert frame2.content != first
    finally:
        client.delete(f"/api/devices/virtual/computer/runtime/{sid}")


def test_terminal_not_for_regular_public_user(client, monkeypatch):
    from app import config
    monkeypatch.setattr(config, "VIRTUAL_TERMINAL_ENABLED", True)
    headers = _register(client, "vr-user")
    start = client.post("/api/devices/virtual/computer/runtime/start",
                        headers=headers, json={})
    assert start.status_code == 200, start.text
    sid = start.json()["id"]
    try:
        assert start.json()["terminal"]["running"] is False
        assert "owner" in start.json()["terminal"]["error"]
        r = client.post(
            f"/api/devices/virtual/computer/runtime/{sid}/terminal/input",
            headers=headers, json={"type": "text", "text": "id\n"})
        assert r.status_code == 409
        # But the framebuffer itself is viewable for their own session.
        assert client.get(
            f"/api/devices/virtual/computer/runtime/{sid}/frame.png",
            headers=headers).status_code == 200
        # Another user cannot see this session.
        other = _register(client, "vr-other")
        assert client.get(
            f"/api/devices/virtual/computer/runtime/{sid}",
            headers=other).status_code == 400
    finally:
        client.delete(f"/api/devices/virtual/computer/runtime/{sid}",
                      headers=headers)


def test_browser_navigate_really_fetches(client, monkeypatch):
    import app.tools.web as web
    monkeypatch.setattr(web, "fetch_url", lambda url: {
        "url": url, "status": 200, "content_type": "text/html",
        "title": "Example Title", "text": "real fetched body text",
        "bytes": 123, "truncated": False})
    headers = _register(client, "vr-browser")
    sid = client.post("/api/devices/virtual/computer/runtime/start",
                      headers=headers, json={}).json()["id"]
    try:
        r = client.post(
            f"/api/devices/virtual/computer/runtime/{sid}/browser/navigate",
            headers=headers, json={"url": "https://example.com/page"})
        assert r.status_code == 200, r.text
        assert r.json()["fetched"] is True
        assert r.json()["title"] == "Example Title"
        assert "real fetched" in r.json()["text_excerpt"]
        # Credentialed URLs still refused.
        assert client.post(
            f"/api/devices/virtual/computer/runtime/{sid}/browser/navigate",
            headers=headers,
            json={"url": "https://u:p@example.com"}).status_code == 400
    finally:
        client.delete(f"/api/devices/virtual/computer/runtime/{sid}",
                      headers=headers)


@pytest.mark.skipif(not (shutil.which("Xvfb") and shutil.which("ffmpeg")),
                    reason="Xvfb/ffmpeg not installed on this host")
def test_x11_framebuffer_real_capture(client, monkeypatch):
    from app import config
    monkeypatch.setattr(config, "VIRTUAL_X11_ENABLED", True)
    monkeypatch.setattr(config, "VIRTUAL_TERMINAL_ENABLED", True)
    start = client.post("/api/devices/virtual/computer/runtime/start",
                        json={}).json()
    sid = start["id"]
    try:
        assert start["x11"]["display"] is not None, start
        frame = client.get(
            f"/api/devices/virtual/computer/runtime/{sid}/frame.png",
            params={"source": "x11"})
        assert frame.status_code == 200, frame.text
        assert frame.content.startswith(b"\x89PNG")
    finally:
        client.delete(f"/api/devices/virtual/computer/runtime/{sid}")


def test_android_probe_and_honest_block(client):
    probe = client.get("/api/devices/virtual/phone/android/probe").json()
    assert "blockers" in probe and "devices" in probe
    if not probe["possible"]:
        r = client.post("/api/devices/virtual/phone/android/start",
                        json={})
        assert r.status_code == 409
        assert r.json()["detail"]["blockers"]
        assert client.get(
            "/api/devices/virtual/phone/android/screenshot.png"
        ).status_code == 409


def test_efootball_screen_understanding_and_stops(client):
    # Division target with coordinates from a supplied observation.
    r = client.post("/api/efootball/analyze", json={
        "elements": [{"label": "Division", "bbox": [100, 200, 300, 280]},
                     {"label": "Events"}],
        "screen": {"width": 1000, "height": 500}}).json()
    assert r["analysis"]["target_found"] is True
    assert r["analysis"]["target"]["center"] == {"x": 0.2, "y": 0.48}
    assert r["analysis"]["independent_play"] is False
    assert r["study"]["automation_policy"]["independent_play"] is False

    # In-match and purchase screens are hard stops.
    for labels in (["Kick Off", "Division"], ["Buy Coins", "Division"]):
        r = client.post("/api/efootball/analyze",
                        json={"labels": labels}).json()
        assert r["analysis"]["recommended_action"] == "stop", labels

    # Workflow: in-match observation blocks it, no tap queued.
    headers = _register(client, "ef-stop")
    client.patch("/api/devices/virtual/phone", headers=headers, json={
        "control_enabled": True, "screen_vision_enabled": True})
    workflow = client.post(
        "/api/devices/virtual/phone/efootball/division-workflow",
        headers=headers, json={}).json()
    obs = client.post(
        f"/api/devices/virtual/phone/workflows/{workflow['id']}/observation",
        headers=headers, json={"labels": ["Half Time", "Division"]})
    assert obs.json()["workflow"]["status"] == "blocked"
    assert obs.json()["tap_command"] is None
    assert obs.json()["analysis"]["screen_state"] == "in_match"


def test_efootball_screenshot_pixel_analysis(client):
    from app import virtual_runtime as vr
    # A mostly-green frame: pitch heuristic fires, labelled as such.
    width, height = 64, 64
    green = bytes((30, 160, 40)) * (width * height)
    png = vr.encode_png(width, height, green)
    r = client.post("/api/efootball/analyze-screenshot",
                    files={"file": ("shot.png", png, "image/png")})
    assert r.status_code == 200, r.text
    body = r.json()
    assert (body["width"], body["height"]) == (64, 64)
    assert body["green_pitch_ratio"] > 0.9
    assert body["likely_in_match_heuristic"] is True
    assert body["independent_play"] is False
    assert isinstance(body["ocr"]["available"], bool)
    # Garbage is refused, not guessed at.
    assert client.post(
        "/api/efootball/analyze-screenshot",
        files={"file": ("x.png", b"not a png", "image/png")}
    ).status_code == 400


def test_unified_agent_routes_across_devices(client, monkeypatch):
    import app.tools.web as web
    monkeypatch.setattr(web, "fetch_url", lambda url: {
        "url": url, "status": 200, "content_type": "text/html",
        "title": "T", "text": "body", "bytes": 4, "truncated": False})
    headers = _register(client, "ua")

    # eFootball without permissions: blocked with the missing list.
    r = client.post("/api/agent/unified", headers=headers,
                    json={"intent": "روح eFootball Division"}).json()
    assert r["action"] == "efootball_division"
    assert r["status"] == "blocked"
    assert r["result"]["missing_permissions"]

    # Open app on the virtual phone after explicit permission.
    client.patch("/api/devices/virtual/phone", headers=headers,
                 json={"control_enabled": True,
                       "screen_vision_enabled": True})
    r = client.post("/api/agent/unified", headers=headers, json={
        "action": "open_app", "target": "virtual_phone",
        "args": {"app": "eFootball"}}).json()
    assert r["status"] == "done"
    assert r["result"]["target_kind"] == "virtual_phone"
    assert "no Android UI" in r["steps"][0]["proof"]

    # Browser on the virtual computer, with fetch proof.
    r = client.post("/api/agent/unified", headers=headers, json={
        "intent": "افتح موقع https://example.com"}).json()
    assert r["action"] == "browser_navigate"
    assert r["status"] == "done"
    assert "HTTP 200" in r["steps"][0]["proof"]
    client.delete(
        "/api/devices/virtual/computer/runtime/"
        f"{r['result']['session_id']}", headers=headers)

    # Screenshot proof is the hash of the real pixel buffer.
    r = client.post("/api/agent/unified", headers=headers,
                    json={"action": "screenshot"}).json()
    assert r["status"] == "done"
    assert len(r["result"]["frame_sha256"]) == 64
    client.delete(
        "/api/devices/virtual/computer/runtime/"
        f"{r['result']['session_id']}", headers=headers)

    # Runs are persisted and listed for this user only.
    runs = client.get("/api/agent/unified/runs",
                      headers=headers).json()["runs"]
    assert len(runs) >= 4
    other = _register(client, "ua-other")
    assert client.get("/api/agent/unified/runs",
                      headers=other).json()["runs"] == []
