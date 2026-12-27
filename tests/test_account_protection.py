"""Account protection: per-device sessions, expiry, logout-all and a lockout.

The old layer had one shared token and a self-signed cookie: any device that
ever paired kept working, and there was no way to end one device. What is proven
here is the replacement, and that it did not open the doors that were already
closed:

* pairing mints a session row for that device, and two devices are independent;
* a session expires, and a forged secret for a real session is refused;
* logout ends one device, logout-all ends every device, rotation ends all of
  them too;
* repeated failures lock the client out for a while, and the count survives in
  the database rather than in one process's memory;
* a paired device is still served while another client is locked out;
* the loopback refusal and the LAN pairing path behave exactly as before.
"""

import pytest

from app import auth, config
from app.db import connect


@pytest.fixture(autouse=True)
def _clean_failures():
    """No test may leave a lockout behind for the next file's client."""
    auth.clear_failures("testclient")
    yield
    auth.clear_failures("testclient")


def _lan(monkeypatch, token="pair-me-123"):
    monkeypatch.setattr(config, "AUTH_MODE", "lan")
    auth.set_pairing_token(token)
    return token


def _cookie(response) -> str:
    raw = response.headers.get("set-cookie", "")
    return raw.split(";")[0]


def _pair(client, token: str, device: str) -> str:
    response = client.get("/pair", params={"t": token, "device": device})
    assert response.status_code == 200, response.text
    return _cookie(response)


def _get(client, path: str, cookie: str | None = None):
    headers = {"Cookie": cookie} if cookie else {}
    return client.get(path, headers=headers)


# ----------------------------------------------------------------- sessions
def test_pairing_mints_a_session_for_that_device(client, monkeypatch):
    token = _lan(monkeypatch)
    client.cookies.clear()
    cookie = _pair(client, token, "هاتف يوسف")

    sessions = client.get("/api/auth/sessions").json()
    assert sessions["count"] >= 1
    mine = [item for item in sessions["sessions"] if item["device"] == "هاتف يوسف"]
    assert mine, "the device name must be recorded with the session"
    assert mine[0]["active"] is True
    assert sessions["current"] == mine[0]["id"]

    status = client.get("/api/auth/status").json()
    assert status["paired"] is True
    assert status["device"] == "هاتف يوسف"
    assert status["sessions"] >= 1
    assert cookie.startswith(auth.cookie_name() + "=")


def test_two_devices_are_independent(client, monkeypatch):
    token = _lan(monkeypatch)
    client.cookies.clear()
    phone = _pair(client, token, "phone")
    laptop = _pair(client, token, "laptop")
    client.cookies.clear()

    assert _get(client, "/api/conversations", phone).status_code == 200
    assert _get(client, "/api/conversations", laptop).status_code == 200

    ended = client.post("/api/auth/logout", headers={"Cookie": phone})
    assert ended.status_code == 200 and ended.json()["logged_out"] is True

    assert _get(client, "/api/conversations", phone).status_code == 401, "this device is ended"
    assert _get(client, "/api/conversations", laptop).status_code == 200, "the other one still works"


def test_a_forged_secret_for_a_real_session_is_refused(client, monkeypatch):
    token = _lan(monkeypatch)
    client.cookies.clear()
    cookie = _pair(client, token, "phone")
    sid = cookie.split("=", 1)[1].split(".", 1)[0]
    forged = f"{auth.cookie_name()}={sid}.not-the-secret"
    assert _get(client, "/api/conversations", forged).status_code == 401


def test_an_expired_session_is_refused(client, monkeypatch):
    _lan(monkeypatch)
    client.cookies.clear()
    session = auth.create_session(device="old-phone")
    cookie = f"{auth.cookie_name()}={session['value']}"
    assert _get(client, "/api/conversations", cookie).status_code == 200

    with connect() as c:
        c.execute("UPDATE auth_sessions SET expires_at=1 WHERE id=?", (session["id"],))
    assert _get(client, "/api/conversations", cookie).status_code == 401


def test_logout_all_ends_every_session(client, monkeypatch):
    token = _lan(monkeypatch)
    client.cookies.clear()
    phone = _pair(client, token, "phone")
    laptop = _pair(client, token, "laptop")
    client.cookies.clear()

    response = client.post("/api/auth/logout-all", headers={"Cookie": phone})
    assert response.status_code == 200
    assert response.json()["revoked"] >= 2
    assert auth.active_session_count() == 0

    assert _get(client, "/api/conversations", phone).status_code == 401
    assert _get(client, "/api/conversations", laptop).status_code == 401


def test_rotation_ends_every_session(client, monkeypatch):
    _lan(monkeypatch)
    client.cookies.clear()
    first = auth.create_session(device="one")
    second = auth.create_session(device="two")
    assert auth.active_session_count() >= 2

    auth.rotate()

    assert auth.active_session_count() == 0
    for session in (first, second):
        cookie = f"{auth.cookie_name()}={session['value']}"
        assert _get(client, "/api/conversations", cookie).status_code == 401


def test_the_session_secret_is_never_returned(client, monkeypatch):
    token = _lan(monkeypatch)
    client.cookies.clear()
    _pair(client, token, "phone")

    body = client.get("/api/auth/sessions")
    assert body.status_code == 200
    assert "secret" not in body.text.lower()
    for item in body.json()["sessions"]:
        assert "secret_hash" not in item


def test_the_owner_can_see_which_session_is_asking(client, monkeypatch):
    token = _lan(monkeypatch)
    client.cookies.clear()
    _pair(client, token, "phone")
    body = client.get("/api/auth/sessions").json()
    current = [item for item in body["sessions"] if item["id"] == body["current"]]
    assert len(current) == 1
    assert current[0]["device"] == "phone"


# ------------------------------------------------------------------ lockout
def test_repeated_failures_lock_the_client_out(client, monkeypatch):
    _lan(monkeypatch)
    client.cookies.clear()
    auth.clear_failures("testclient")

    statuses = [client.get("/api/conversations").status_code for _ in range(11)]
    assert statuses[0] == 401
    assert statuses[-1] == 429, "a guessing loop must be refused, not answered forever"

    locked = client.get("/api/conversations")
    assert locked.status_code == 429
    assert locked.json()["retry_after_seconds"] > 0
    assert int(locked.headers["retry-after"]) > 0


def test_the_lockout_is_in_the_database_not_in_one_process(client, monkeypatch):
    """A restart must not hand the attacker a fresh count."""
    _lan(monkeypatch)
    client.cookies.clear()
    auth.clear_failures("testclient")
    for _ in range(config.AUTH_MAX_FAILURES):
        auth.note_failure("testclient")
    assert auth.lockout_remaining("testclient") > 0

    # A new middleware instance is what a restarted process looks like.
    from app.security import PairingAuthMiddleware

    fresh = PairingAuthMiddleware(app=None)
    assert fresh.max_failures is None, "the limit comes from the settings, not from memory"
    assert auth.lockout_remaining("testclient") > 0


def test_a_paired_device_is_served_while_the_client_is_locked_out(client, monkeypatch):
    token = _lan(monkeypatch)
    client.cookies.clear()
    cookie = _pair(client, token, "phone")
    client.cookies.clear()

    for _ in range(config.AUTH_MAX_FAILURES + 1):
        auth.note_failure("testclient")
    assert auth.lockout_remaining("testclient") > 0
    assert _get(client, "/api/conversations").status_code == 429
    assert _get(client, "/api/conversations", cookie).status_code == 200, "the paired device must not be locked out"


def test_a_correct_pairing_clears_the_failures(client, monkeypatch):
    token = _lan(monkeypatch)
    client.cookies.clear()
    auth.clear_failures("testclient")
    for _ in range(3):
        auth.note_failure("testclient")
    assert auth.failure_count("testclient") == 3

    _pair(client, token, "phone")
    assert auth.failure_count("testclient") == 0


def test_a_wrong_pairing_token_counts_toward_the_lockout(client, monkeypatch):
    _lan(monkeypatch, "right-token")
    client.cookies.clear()
    auth.clear_failures("testclient")

    statuses = [client.get("/pair", params={"t": "wrong-token"}).status_code for _ in range(11)]
    assert statuses[0] == 401
    assert 429 in statuses, "guessing the pairing token must be cut off too"
    assert auth.cookie_name() not in " ".join(client.cookies.keys())


# ------------------------------------------------- unchanged protections
def test_lan_mode_with_a_token_lets_a_remote_client_reach_the_pairing_gate(monkeypatch):
    """LAN mode with a token is the documented way in from a phone.

    The loopback guard steps aside only for that case; the pairing layer is then
    the door, and it refuses a client without a session.
    """
    from fastapi.testclient import TestClient

    from app.main import app

    _lan(monkeypatch)
    session = auth.create_session(device="phone")
    cookie = f"{auth.cookie_name()}={session['value']}"

    with TestClient(app, client=("203.0.113.9", 50000)) as remote:
        without = remote.get("/api/conversations")
        with_session = remote.get("/api/conversations", headers={"Cookie": cookie})

    assert without.status_code == 401, "the pairing gate answers, not the loopback guard"
    assert with_session.status_code == 200, "a paired device on the network is served"


def test_a_remote_client_is_refused_when_lan_mode_is_off(monkeypatch):
    """The default stays closed: no LAN mode, no way in from another machine."""
    from fastapi.testclient import TestClient

    from app.main import app

    monkeypatch.setattr(config, "AUTH_MODE", "loopback")
    session = auth.create_session(device="phone")
    cookie = f"{auth.cookie_name()}={session['value']}"

    with TestClient(app, client=("203.0.113.9", 50000)) as remote:
        without = remote.get("/api/health")
        with_session = remote.get("/api/conversations", headers={"Cookie": cookie})

    assert without.status_code == 403
    assert "غير محلية" in without.json()["detail"]
    assert with_session.status_code == 403, "a session must not open the network by itself"


def test_lan_mode_without_a_token_still_refuses_to_start(client, monkeypatch):
    monkeypatch.setattr(config, "AUTH_MODE", "lan")
    with connect() as c:
        c.execute("DELETE FROM meta WHERE key='auth_token_hash'")
    monkeypatch.setattr(config, "AUTH_TOKEN", "")
    with pytest.raises(auth.AuthRefused):
        auth.require_configured()
