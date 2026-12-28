"""Multi-device: virtual computer/phone state, commands, eFootball gate."""

import uuid


def _register(client, prefix):
    username = f"{prefix}-{uuid.uuid4().hex[:8]}"
    r = client.post("/api/users/register",
                    json={"username": username, "password": "password-123"})
    assert r.status_code == 200, r.text
    data = r.json()
    return data, {"Authorization": f"Bearer {data['token']}"}


def test_registry_separates_virtual_and_physical(client):
    _user, headers = _register(client, "vd")
    registry = client.get("/api/devices/registry", headers=headers).json()
    assert registry["virtual_computer"]["kind"] == "computer"
    assert registry["virtual_phone"]["kind"] == "phone"
    assert registry["virtual_phone"]["emulation"] is False
    assert registry["physical_phones"] == []
    assert registry["virtual_phone"]["blockers"]
    # Stable across calls (persisted, one per kind).
    again = client.get("/api/devices/registry", headers=headers).json()
    assert again["virtual_phone"]["id"] == registry["virtual_phone"]["id"]


def test_virtual_computer_sessions_files_and_isolation(client):
    _alice, ah = _register(client, "vc-alice")
    _bob, bh = _register(client, "vc-bob")
    marker = uuid.uuid4().hex[:8]
    # File in Alice's workspace via upload, visible in her file view only.
    up = client.post(
        "/api/files/upload", headers=ah,
        files={"file": (f"note-{marker}.txt", b"hello virtual", "text/plain")})
    assert up.status_code == 200, up.text
    path = up.json()["path"]
    read = client.get("/api/devices/virtual/computer/files/read",
                      params={"path": path}, headers=ah)
    assert read.status_code == 200 and "hello virtual" in read.json()["content"]
    assert client.get("/api/devices/virtual/computer/files/read",
                      params={"path": path}, headers=bh).status_code == 400
    assert client.get("/api/devices/virtual/computer/files/read",
                      params={"path": "../etc/passwd"},
                      headers=ah).status_code == 400

    browser = client.post(
        "/api/devices/virtual/computer/sessions", headers=ah,
        json={"kind": "browser", "title": "research",
              "state": {"current_url": "https://example.com"}})
    assert browser.status_code == 200, browser.text
    session_id = browser.json()["id"]
    nav = client.post(
        f"/api/devices/virtual/computer/sessions/{session_id}/navigate",
        headers=ah, json={"url": "https://example.org/page"})
    assert nav.status_code == 200, nav.text
    assert nav.json()["rendered"] is False
    assert nav.json()["fetched"] is False
    assert nav.json()["session"]["state"]["current_url"] == \
        "https://example.org/page"
    assert nav.json()["session"]["state"]["history"] == ["https://example.com"]
    # Bob cannot see or drive Alice's session.
    assert client.get(
        f"/api/devices/virtual/computer/sessions/{session_id}",
        headers=bh).status_code == 404
    # Credentialed / non-http URLs refused.
    assert client.post(
        f"/api/devices/virtual/computer/sessions/{session_id}/navigate",
        headers=ah,
        json={"url": "https://user:pass@example.com"}).status_code == 400
    # Persistence: listed again, heartbeat, close.
    listed = client.get("/api/devices/virtual/computer/sessions",
                        headers=ah).json()["sessions"]
    assert any(s["id"] == session_id for s in listed)
    assert client.post(
        f"/api/devices/virtual/computer/sessions/{session_id}/heartbeat",
        headers=ah).status_code == 200
    assert client.delete(
        f"/api/devices/virtual/computer/sessions/{session_id}",
        headers=ah).status_code == 200
    assert client.get(
        f"/api/devices/virtual/computer/sessions/{session_id}",
        headers=ah).json()["status"] == "closed"


def test_virtual_code_session_is_approval_gated(client):
    _user, headers = _register(client, "vc-code")
    session = client.post(
        "/api/devices/virtual/computer/sessions", headers=headers,
        json={"kind": "code", "title": "dev", "state": {}}).json()
    r = client.post(
        f"/api/devices/virtual/computer/sessions/{session['id']}/code/run",
        headers=headers, json={"command": "echo should-not-run-yet"})
    assert r.status_code == 409, r.text
    assert r.json()["approval"]["tool"] == "shell_run"
    saved = client.get(
        f"/api/devices/virtual/computer/sessions/{session['id']}",
        headers=headers).json()
    assert saved["state"]["history"][0]["command"] == \
        "echo should-not-run-yet"


def test_virtual_phone_permissions_commands_and_status(client):
    _user, headers = _register(client, "vp")
    phone = client.get("/api/devices/virtual/phone", headers=headers).json()
    # No permission yet: commands refused.
    r = client.post("/api/phone/commands", headers=headers, json={
        "device_id": phone["id"], "type": "open_app",
        "payload": {"app": "eFootball"}})
    assert r.status_code == 403, r.text
    assert "control_enabled" in r.json()["detail"]["missing_permissions"]
    client.patch("/api/devices/virtual/phone", headers=headers,
                 json={"control_enabled": True})
    opened = client.post("/api/phone/commands", headers=headers, json={
        "device_id": phone["id"], "type": "open_app",
        "payload": {"app": "eFootball"}})
    assert opened.status_code == 200, opened.text
    assert opened.json()["status"] == "done"
    assert "no Android UI" in opened.json()["result"]
    status = client.get(
        f"/api/phone/commands/{opened.json()['id']}", headers=headers)
    assert status.json()["target_kind"] == "virtual_phone"
    assert status.json()["status"] == "done"
    phone = client.get("/api/devices/virtual/phone", headers=headers).json()
    assert phone["state"]["current_app"] == "eFootball"
    assert phone["state"]["screen"] is None
    # Sensitive: confirmation required, then honestly blocked (no UI).
    send = client.post("/api/devices/virtual/phone/commands",
                       headers=headers, json={
                           "device_id": phone["id"], "type": "send_message",
                           "payload": {"app": "WhatsApp", "contact": "x",
                                       "text": "hi"}}).json()
    assert send["status"] == "awaiting_confirmation"
    confirmed = client.post(
        f"/api/phone/commands/{send['id']}/confirm", headers=headers,
        json={"approve": True})
    assert confirmed.json()["status"] == "blocked"
    assert "not performed" in confirmed.json()["result"]
    # Unknown app is a truthful failure, not a fake open.
    missing = client.post("/api/devices/virtual/phone/commands",
                          headers=headers, json={
                              "device_id": phone["id"], "type": "open_app",
                              "payload": {"app": "NoSuchAppXYZ"}}).json()
    assert missing["status"] == "failed"


def test_efootball_workflow_permission_and_proof_gates(client):
    _user, headers = _register(client, "ef")
    # No permissions: refused with the missing list.
    r = client.post(
        "/api/devices/virtual/phone/efootball/division-workflow",
        headers=headers, json={})
    assert r.status_code == 403
    client.patch("/api/devices/virtual/phone", headers=headers, json={
        "control_enabled": True, "screen_vision_enabled": True})
    workflow = client.post(
        "/api/devices/virtual/phone/efootball/division-workflow",
        headers=headers, json={})
    assert workflow.status_code == 200, workflow.text
    body = workflow.json()
    assert body["independent_play"] is False
    assert body["status"] == "awaiting_confirmation"
    steps = {s["step"]: s for s in body["payload"]["steps"]}
    assert steps["tap_label"]["status"] == "awaiting_confirmation"
    assert steps["stop_before_match"]["status"] == "planned"
    # Observation without the label queues no tap.
    obs = client.post(
        f"/api/devices/virtual/phone/workflows/{body['id']}/observation",
        headers=headers, json={"labels": ["Home", "Shop"]})
    assert obs.json()["target_found"] is False
    assert obs.json()["tap_command"] is None
    # Even with the label, the virtual phone cannot tap a real UI.
    obs = client.post(
        f"/api/devices/virtual/phone/workflows/{body['id']}/observation",
        headers=headers, json={"labels": ["Division", "Events"]})
    assert obs.json()["target_found"] is True
    assert obs.json()["workflow"]["status"] == "blocked"
    assert obs.json()["tap_command"] is None


def test_efootball_physical_phone_tap_only_after_observation(client):
    user, headers = _register(client, "ef-phys")
    client.patch("/api/devices/virtual/phone", headers=headers, json={
        "control_enabled": True, "screen_vision_enabled": True})
    pairing = client.post("/api/phone/pairing", headers=headers).json()
    paired = client.post("/api/phone/pair", json={
        "code": pairing["code"], "name": "real phone"}).json()
    workflow = client.post(
        "/api/devices/virtual/phone/efootball/division-workflow",
        headers=headers,
        json={"target_device_id": paired["device_id"]}).json()
    assert workflow["status"] == "awaiting_screen"
    assert workflow["payload"]["target_kind"] == "physical_phone"
    # The phone received only the open command, no tap.
    polled = client.get("/api/phone/poll", headers={
        "x-device-token": paired["device_token"]}).json()["commands"]
    assert [c["type"] for c in polled] == ["open_app"]
    obs = client.post(
        f"/api/devices/virtual/phone/workflows/{workflow['id']}/observation",
        headers=headers, json={"labels": ["eFootball Division"]}).json()
    assert obs["target_found"] is True
    assert obs["tap_command"]["status"] == "awaiting_confirmation"
    # Tap still does not reach the phone until separately confirmed.
    polled = client.get("/api/phone/poll", headers={
        "x-device-token": paired["device_token"]}).json()["commands"]
    assert polled == []
    client.post(
        f"/api/phone/commands/{obs['tap_command']['command_id']}/confirm",
        headers=headers, json={"approve": True})
    polled = client.get("/api/phone/poll", headers={
        "x-device-token": paired["device_token"]}).json()["commands"]
    assert [c["type"] for c in polled] == ["tap_text"]
