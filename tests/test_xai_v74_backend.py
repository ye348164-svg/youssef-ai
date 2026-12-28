"""X AI 7.4 backend audit regressions (auth/control/persistence/agent)."""

import time
import uuid

from app import config
from app.db import connect


def _register(client, prefix):
    username = f"{prefix}-{uuid.uuid4().hex[:8]}"
    r = client.post("/api/users/register",
                    json={"username": username, "password": "password-123"})
    assert r.status_code == 200, r.text
    data = r.json()
    return data, {"Authorization": f"Bearer {data['token']}"}


def test_milestone_update_is_owner_scoped(client):
    _alice, ah = _register(client, "ms-alice")
    _bob, bh = _register(client, "ms-bob")
    project = client.post("/api/projects", json={"name": "p"}, headers=ah).json()
    milestone = client.post(
        f"/api/projects/{project['id']}/milestones",
        json={"title": "m"}, headers=ah).json()
    # Bob knows both ids; that must not let him change Alice's milestone.
    r = client.patch(
        f"/api/projects/{project['id']}/milestones/{milestone['id']}",
        json={"status": "done"}, headers=bh)
    assert r.status_code == 404
    r = client.patch(
        f"/api/projects/{project['id']}/milestones/{milestone['id']}",
        json={"status": "done"}, headers=ah)
    assert r.status_code == 200 and r.json()["status"] == "done"


def test_public_mode_server_internals_are_owner_only(client, monkeypatch):
    _user, headers = _register(client, "pub")
    monkeypatch.setattr(config, "AUTH_MODE", "public")
    for path in ("/api/auth/status", "/api/auth/sessions",
                 "/api/runtime/status", "/api/devices/status",
                 "/api/devices/check", "/api/worker/status",
                 "/api/settings/providers"):
        assert client.get(path, headers=headers).status_code == 403, path
    assert client.post("/api/auth/logout-all",
                       headers=headers).status_code == 403
    # Privacy notice is public; refresh is reachable with an expired
    # access token (503 unconfigured here, never "login required").
    assert client.get("/api/privacy").status_code == 200
    r = client.post("/api/supabase/auth/refresh",
                    json={"refresh_token": "expired-session-refresh"})
    assert r.status_code != 401, r.text


def test_pair_lockout_refuses_before_checking_token(client, monkeypatch):
    from app import auth

    monkeypatch.setattr(config, "AUTH_MODE", "lan")
    token = auth.set_pairing_token("right-token-v74")
    auth.clear_failures("testclient")
    client.cookies.clear()
    for _ in range(config.AUTH_MAX_FAILURES):
        auth.note_failure("testclient")
    try:
        r = client.get("/pair", params={"t": token})
        assert r.status_code == 429
        assert auth.cookie_name() not in client.cookies
    finally:
        auth.clear_failures("testclient")
        client.cookies.clear()


def test_revoke_current_requires_the_secret(client):
    from app import auth

    session = auth.create_session(device="v74")
    sid = session["id"]
    assert auth.revoke_current(f"{sid}.wrong-secret") is False
    assert auth.read_session(session["value"]) is not None
    assert auth.revoke_current(session["value"]) is True
    assert auth.read_session(session["value"]) is None


def test_continue_latest_finds_local_owner_conversation(client, monkeypatch):
    monkeypatch.setattr(config, "AUTH_MODE", "loopback")
    first = client.post("/api/chat", json={"message": "hello v74 continue"})
    assert first.status_code == 200, first.text
    cid = first.json()["conversation_id"]
    second = client.post(
        "/api/chat",
        json={"message": "hello again v74", "continue_latest": True})
    assert second.status_code == 200, second.text
    assert second.json()["conversation_id"] == cid


def test_stream_foreign_conversation_is_404_not_broken_stream(client):
    _alice, ah = _register(client, "st-alice")
    _bob, bh = _register(client, "st-bob")
    cid = client.post("/api/chat", json={"message": "hello stream v74"},
                      headers=ah).json()["conversation_id"]
    r = client.post("/api/chat/stream",
                    json={"message": "hi", "conversation_id": cid},
                    headers=bh)
    assert r.status_code == 404


def test_phone_pairing_code_collision_never_steals(monkeypatch):
    from app import phone_control

    codes = iter([111111, 111111, 222222])
    monkeypatch.setattr(phone_control.secrets, "randbelow",
                        lambda _n: next(codes))
    first = phone_control.create_pairing("v74-user-a")
    second = phone_control.create_pairing("v74-user-b")
    assert first["code"] == "111111"
    assert second["code"] == "222222"  # re-minted, not REPLACE-stolen
    paired = phone_control.pair_device("111111", "phone-a")
    devices = phone_control.list_devices("v74-user-a")
    assert any(d["id"] == paired["device_id"] for d in devices)
    assert phone_control.list_devices("v74-user-b") == []


def test_phone_confirm_extends_and_delivered_expires():
    from app import phone_control

    user = f"v74-phone-{uuid.uuid4().hex[:8]}"
    code = phone_control.create_pairing(user)["code"]
    device = phone_control.pair_device(code, "v74")
    cmd = phone_control.enqueue(
        user, device["device_id"], "send_message",
        {"app": "whatsapp", "contact": "x", "text": "hi"})
    assert cmd["status"] == "awaiting_confirmation"
    with connect() as c:  # confirm at the last second
        c.execute("UPDATE phone_commands SET expires_at=? WHERE id=?",
                  (time.time() + 1, cmd["command_id"]))
    confirmed = phone_control.confirm(user, cmd["command_id"], True)
    assert confirmed["status"] == "pending"
    with connect() as c:
        expires = c.execute(
            "SELECT expires_at FROM phone_commands WHERE id=?",
            (cmd["command_id"],)).fetchone()["expires_at"]
    assert expires > time.time() + 60

    opened = phone_control.enqueue(
        user, device["device_id"], "open_app", {"app": "tiktok"})
    polled = phone_control.poll(device["device_token"])["commands"]
    assert any(c["id"] == opened["command_id"] for c in polled)
    with connect() as c:  # phone dies after delivery
        c.execute("UPDATE phone_commands SET expires_at=? WHERE id=?",
                  (time.time() - 1, opened["command_id"]))
    assert phone_control.command_status(
        user, opened["command_id"])["status"] == "expired"
    try:
        phone_control.ack(device["device_token"], opened["command_id"], True)
        raise AssertionError("expired command must not ack as done")
    except phone_control.PhoneControlError:
        pass


def test_expired_approval_cannot_be_approved_and_expires_for_all_users():
    from app.agent import approvals
    from app.users import set_current_user

    set_current_user(999001)
    try:
        approval = approvals.create(None, None, "workspace_write",
                                    {"path": "v74.txt", "content": "x"})
    finally:
        set_current_user(None)
    with connect() as c:
        c.execute("UPDATE approvals SET created_at=datetime('now','-2 days') "
                  "WHERE id=?", (approval["id"],))
    updated, won = approvals.decide_once(approval["id"], "approved", "user")
    assert won is False and updated["status"] == "pending"
    # Boot-time expire (no current user) reaches other users' approvals.
    assert approvals.expire_stale() >= 1
    assert approvals.get(approval["id"])["status"] == "expired"


def test_approval_cannot_be_spent_by_another_user():
    from app.agent import approvals
    from app.tools.executor import ExecutionRequest, ToolExecutor
    from app.tools.registry import build_default_registry
    from app.users import set_current_user

    executor = ToolExecutor(build_default_registry())
    args = {"path": f"v74-{uuid.uuid4().hex[:8]}.txt", "content": "mine"}
    set_current_user(999002)
    try:
        gated = executor.execute(ExecutionRequest(
            tool="workspace_write", args=args, user_id=999002))
    finally:
        set_current_user(None)
    assert gated.approval is not None
    approval_id = gated.approval["id"]
    approvals.decide_once(approval_id, "approved", "user:999002")
    refused = executor.execute(ExecutionRequest(
        tool="workspace_write", args=args, approval_id=approval_id,
        user_id=999003))
    assert refused.ok is False
    assert approvals.get(approval_id)["status"] == "approved"  # unspent
    done = executor.execute(ExecutionRequest(
        tool="workspace_write", args=args, approval_id=approval_id,
        user_id=999002))
    assert done.ok is True, done.error


def test_recovery_fails_running_tool_jobs_closed():
    from app.agent import recovery

    with connect() as c:
        cur = c.execute(
            "INSERT INTO tool_jobs(approval_id, tool, args, actor, status) "
            "VALUES (?, 'calculator', '{}', 'test', 'running')",
            (900000 + int(uuid.uuid4().hex[:6], 16),))
        job_id = cur.lastrowid
    result = recovery.reconcile()
    assert result["jobs"] >= 1
    with connect() as c:
        row = c.execute("SELECT status, ok FROM tool_jobs WHERE id=?",
                        (job_id,)).fetchone()
    assert row["status"] == "failed" and row["ok"] == 0


def test_multi_goal_over_limit_is_refused_not_truncated():
    from app.agent.multi import enqueue_multi, split_subgoals
    from app.agent.orchestrator import Orchestrator

    goal = "\n".join(f"goal {i}" for i in range(8))
    assert len(split_subgoals(goal)) == 8
    try:
        enqueue_multi(Orchestrator(), goal)
        raise AssertionError("over-limit multi goal must be refused")
    except ValueError:
        pass


def test_supabase_url_validation_is_strict():
    from app import keys

    for bad in ("https://x.supabase.co.attacker.example",
                "https://attacker.example/.supabase.co",
                "https://user@x.supabase.co",
                "http://x.supabase.co"):
        try:
            keys.set_key("supabase_url", bad)
            raise AssertionError(f"accepted {bad}")
        except keys.KeyError_:
            pass
    described = keys.set_key("supabase_url", "https://abc123.supabase.co/")
    assert described["present"] is True
    assert keys.get_global_key("supabase_url") == "https://abc123.supabase.co"
    keys.clear_key("supabase_url")


def test_snapshot_digest_stable_and_restore_bounded(tmp_path, monkeypatch):
    import io
    import tarfile

    from app import snapshot

    monkeypatch.setattr(config, "DATABASE_PATH", str(tmp_path / "db.sqlite"))
    monkeypatch.setattr(config, "WORKSPACE_DIR", str(tmp_path / "ws"))
    monkeypatch.setattr(config, "AUDIT_ANCHOR_PATH",
                        str(tmp_path / "anchor.jsonl"))
    monkeypatch.setattr(config, "PROVIDER_SETTINGS_PATH",
                        str(tmp_path / "settings.json"))
    monkeypatch.setattr(config, "PROVIDER_KEYS_PATH",
                        str(tmp_path / "keys.json"))
    (tmp_path / "ws").mkdir()
    (tmp_path / "ws" / "a.txt").write_text("hello")
    first = snapshot.build_snapshot()
    second = snapshot.build_snapshot()
    assert first == second  # unchanged snapshot, unchanged digest
    # Oversized member is skipped, not expanded without bound.
    monkeypatch.setattr(snapshot, "MAX_SNAPSHOT_BYTES", 1024)
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w:gz") as tar:
        info = tarfile.TarInfo("workspace/big.bin")
        payload = b"x" * 8192
        info.size = len(payload)
        tar.addfile(info, io.BytesIO(payload))
    snapshot.restore_snapshot(buf.getvalue())
    assert not (tmp_path / "ws" / "big.bin").exists()
