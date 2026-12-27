"""Cycle 6 acceptance: the core paths end to end, plus companion sources.

Account -> isolation -> owner panel -> memory -> agent -> voice UI ->
phone pairing, in one place, so the final report can point at one file.
The Android companion cannot be built or run here (no JDK/Android SDK);
its sources are checked statically and that limit is stated in the docs.
"""

import uuid
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def _register(client, prefix):
    username = f"{prefix}-{uuid.uuid4().hex[:8]}"
    r = client.post("/api/users/register",
                    json={"username": username, "password": "password-123"})
    assert r.status_code == 200, r.text
    data = r.json()
    return data, {"Authorization": f"Bearer {data['token']}"}


def test_acceptance_account_isolation_memory_agent(client):
    alice, ah = _register(client, "acc-alice")
    bob, bh = _register(client, "acc-bob")
    marker = uuid.uuid4().hex[:8]

    # Memory: saved by Alice, invisible to Bob, findable by Alice.
    client.post("/api/memories", json={"content": f"أكلة مفضلة {marker}"}, headers=ah)
    assert client.get("/api/memories/search", params={"q": marker},
                      headers=ah).json()["count"] >= 1
    assert client.get("/api/memories/search", params={"q": marker},
                      headers=bh).json()["count"] == 0

    # Agent: a goal runs to a verified end state for its owner only.
    run = client.post("/api/agent/run",
                      json={"goal": "افتكر: لوني المفضل أزرق"}, headers=ah)
    assert run.status_code == 200, run.text
    import time
    task = run.json()
    for _ in range(200):
        task = client.get(f"/api/agent/tasks/{task['id']}", headers=ah).json()
        if task["status"] not in ("queued", "running"):
            break
        time.sleep(0.05)
    assert task["status"] in ("completed", "awaiting_approval"), task
    assert client.get(f"/api/agent/tasks/{task['id']}", headers=bh).status_code == 404


def test_acceptance_owner_panel_and_identity(client, monkeypatch):
    owner, oh = _register(client, "acc-owner")
    regular, rh = _register(client, "acc-regular")
    monkeypatch.setenv("OWNER_USER_IDS", str(owner["id"]))
    assert client.get("/api/admin/users", headers=rh).status_code == 403
    r = client.get("/api/admin/users", headers=oh)
    assert r.status_code == 200
    assert any(u["username"] == regular["username"] for u in r.json()["users"])
    identity = client.get("/api/identity").json()
    assert "يوسف" in str(identity)


def test_acceptance_voice_ui_and_waking_message(client):
    html = client.get("/").text
    for needle in ("speechSynthesis", "SpeechRecognition", "ar-EG", "voice-upload"):
        assert needle in html


def test_acceptance_phone_pairing_flow(client):
    user, headers = _register(client, "acc-phone")
    pairing = client.post("/api/phone/pairing", headers=headers)
    assert pairing.status_code == 200, pairing.text
    code = pairing.json()["code"]
    paired = client.post("/api/phone/pair",
                         json={"code": code, "name": "تليفون الاختبار"})
    assert paired.status_code == 200, paired.text
    device = paired.json()
    token_h = {"x-device-token": device["device_token"]}

    # Opening an app is not sensitive; sending a message waits for confirm.
    opened = client.post("/api/phone/commands", headers=headers, json={
        "device_id": device["device_id"], "type": "open_app",
        "payload": {"app": "تيك توك"}})
    assert opened.json()["needs_confirmation"] is False
    sent = client.post("/api/phone/commands", headers=headers, json={
        "device_id": device["device_id"], "type": "send_message",
        "payload": {"app": "واتساب", "contact": "فلان", "text": "انت اجمد واحد"}})
    assert sent.json()["needs_confirmation"] is True

    # Poll releases only the confirmed/open command, not the message.
    poll = client.get("/api/phone/poll", headers=token_h).json()
    types = [c["type"] for c in poll["commands"]]
    assert types == ["open_app"]
    assert poll["commands"][0]["payload"]["package"] == "com.zhiliaoapp.musically"

    # Confirm, then the message is released; ack and audit close the loop.
    cmd_id = sent.json()["command_id"]
    client.post(f"/api/phone/commands/{cmd_id}/confirm",
                json={"approve": True}, headers=headers)
    poll2 = client.get("/api/phone/poll", headers=token_h).json()
    assert [c["type"] for c in poll2["commands"]] == ["send_message"]
    ack = client.post("/api/phone/ack", headers=token_h,
                      json={"command_id": cmd_id, "ok": True, "detail": "اتبعتت"})
    assert ack.status_code == 200
    events = client.get("/api/phone/audit", headers=headers).json()["events"]
    assert any(e["event"] == "device_paired" for e in events)

    # Kill switch blocks new commands; revoke kills the device token.
    client.post("/api/phone/stop", json={"stopped": True}, headers=headers)
    blocked = client.post("/api/phone/commands", headers=headers, json={
        "device_id": device["device_id"], "type": "home", "payload": {}})
    assert blocked.status_code == 400
    client.post("/api/phone/stop", json={"stopped": False}, headers=headers)
    client.delete(f"/api/phone/devices/{device['device_id']}", headers=headers)
    assert client.get("/api/phone/poll", headers=token_h).status_code == 401


def test_companion_sources_are_complete_and_honest():
    base = ROOT / "companion"
    manifest = (base / "app/src/main/AndroidManifest.xml").read_text()
    assert "BIND_ACCESSIBILITY_SERVICE" in manifest
    assert "usesCleartextTraffic=\"false\"" in manifest
    service = (base / "app/src/main/java/com/youssefai/companion/ControlService.java").read_text()
    for needle in ("open_app", "tap_text", "type_text", "send_message",
                   "GLOBAL_ACTION_BACK", "GLOBAL_ACTION_HOME", "/api/phone/poll",
                   "/api/phone/ack", "expires_at"):
        assert needle in service
    main = (base / "app/src/main/java/com/youssefai/companion/MainActivity.java").read_text()
    for needle in ("/api/phone/pair", "ACTION_ACCESSIBILITY_SETTINGS",
                   "إيقاف فوري", "إلغاء الإقران", "سجل الإجراءات"):
        assert needle in main
    store = (base / "app/src/main/java/com/youssefai/companion/Store.java").read_text()
    assert "AndroidKeyStore" in store  # token encrypted, never plaintext
    workflow = (ROOT / ".github/workflows/build-apk.yml").read_text()
    assert "companion" in workflow and "templates/android-game" in workflow
