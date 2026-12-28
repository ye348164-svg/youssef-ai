"""Device sessions, so the phone can reach the server without opening it to anyone.

Loopback stays the default. LAN mode exists only behind this layer: the server
refuses to start in it without a pairing token, and every request must carry a
session that was minted by presenting that token once.

What a session is now: a row in the database, not a self-signed cookie. Each
pairing writes a random id and a secret whose hash is the only thing stored, the
device it was minted for, an expiry, and a revocation time. That buys:

* per-device sessions: one phone can be ended without touching the others;
* expiry, checked on every request;
* logout-all: every row is revoked at once;
* a lockout after repeated failures, stored in the database so a restart does
  not reset it, and so two processes share it.

What it is still not: a user system with roles. It protects the network path,
not the person holding the token. The loopback refusal is untouched: this layer
only ever adds a second door, it never opens the first one.
"""

import hashlib
import hmac
import secrets
import sqlite3
import time

from . import config
from .db import connect


class AuthRefused(Exception):
    """Raised when a request has not proved it may use the server."""


def _now() -> float:
    return time.time()


def _now_epoch() -> int:
    return int(time.time())


def _meta_get(key: str) -> str | None:
    with connect() as c:
        row = c.execute("SELECT value FROM meta WHERE key=?", (key,)).fetchone()
    return row["value"] if row else None


def _meta_set(key: str, value: str) -> None:
    with connect() as c:
        c.execute(
            "INSERT INTO meta(key, value) VALUES (?, ?) ON CONFLICT(key) DO UPDATE SET value=excluded.value",
            (key, value),
        )


# ------------------------------------------------------------------- token
def token_configured() -> bool:
    return bool(_meta_get("auth_token_hash") or (config.AUTH_TOKEN or ""))


def set_pairing_token(token: str | None = None) -> str:
    """Create (or replace) the pairing token and return it once.

    Only its hash is stored, so a database read does not hand out the token. The
    caller prints it to the console for the operator to type on the phone.
    """
    raw = token or secrets.token_urlsafe(32)
    _meta_set("auth_token_hash", hashlib.sha256(raw.encode()).hexdigest())
    _meta_set("auth_token_at", str(int(_now())))
    return raw


def check_token(candidate: str) -> bool:
    stored = _meta_get("auth_token_hash")
    if not stored:
        if not config.AUTH_TOKEN:
            return False
        stored = hashlib.sha256(config.AUTH_TOKEN.encode()).hexdigest()
    if not candidate:
        return False
    return hmac.compare_digest(hashlib.sha256(candidate.encode()).hexdigest(), stored)


# ----------------------------------------------------------------- sessions
def _hash_secret(secret: str) -> str:
    return hashlib.sha256(secret.encode()).hexdigest()


def create_session(device: str = "", hours: int | None = None) -> dict:
    """Mint a session for one device. Returns the value to put in the cookie once."""
    ttl = max(1, int(hours or config.AUTH_SESSION_HOURS))
    sid = secrets.token_hex(16)
    secret = secrets.token_urlsafe(32)
    now = _now_epoch()
    expires = now + ttl * 3600
    label = (device or "").strip()[:120] or "جهاز"
    with connect() as c:
        c.execute(
            "INSERT INTO auth_sessions(id, secret_hash, device, created_at, last_seen, expires_at) "
            "VALUES (?, ?, ?, CURRENT_TIMESTAMP, ?, ?)",
            (sid, _hash_secret(secret), label, now, expires),
        )
    return {
        "id": sid,
        "value": f"{sid}.{secret}",
        "device": label,
        "expires_at": expires,
        "ttl_seconds": ttl * 3600,
    }


def _session_row(sid: str):
    if not sid:
        return None
    try:
        with connect() as c:
            row = c.execute("SELECT * FROM auth_sessions WHERE id=?", (sid,)).fetchone()
    except sqlite3.Error:
        return None  # no table yet means no session, never an open door
    return dict(row) if row else None


def read_session(value: str | None) -> dict | None:
    """The session a cookie proves, or None. Expired and revoked are both None."""
    if not value or "." not in value:
        return None
    sid, secret = value.split(".", 1)
    if not sid or not secret:
        return None
    row = _session_row(sid)
    if row is None:
        return None
    if row.get("revoked_at"):
        return None
    if int(row.get("expires_at") or 0) <= _now_epoch():
        return None
    if not hmac.compare_digest(_hash_secret(secret), row["secret_hash"]):
        return None
    now = _now_epoch()
    # Touching on every request would write on every request; once a minute is
    # enough to say when a device was last seen.
    if now - int(row.get("last_seen") or 0) >= 60:
        with connect() as c:
            c.execute("UPDATE auth_sessions SET last_seen=? WHERE id=?", (now, sid))
    return {
        "id": sid,
        "device": row.get("device") or "",
        "iat": int(row.get("last_seen") or now),
        "exp": int(row.get("expires_at") or 0),
    }


def issue_session(hours: int | None = None) -> str:
    """The cookie value for a new session (kept for callers that only want a value)."""
    return create_session(hours=hours)["value"]


def revoke_current(value: str | None, actor: str = "user") -> bool:
    """End the session this cookie names. Other devices are untouched."""
    if not value or "." not in value:
        return False
    # The session id alone is not proof: ids are listed for the owner,
    # so revoking must require the secret half too.
    if read_session(value) is None:
        return False
    sid = value.split(".", 1)[0]
    with connect() as c:
        cur = c.execute(
            "UPDATE auth_sessions SET revoked_at=?, revoked_reason=? WHERE id=? AND revoked_at IS NULL",
            (_now_epoch(), f"logout by {actor}", sid),
        )
        won = cur.rowcount == 1
    if won:
        _audit("auth.logout", actor, "revoked", f"session {sid[:8]} ended")
    return won


def revoke_all(actor: str = "user", reason: str = "logout-all") -> int:
    """End every session on every device. Returns how many were live."""
    with connect() as c:
        cur = c.execute(
            "UPDATE auth_sessions SET revoked_at=?, revoked_reason=? WHERE revoked_at IS NULL",
            (_now_epoch(), f"{reason} by {actor}"),
        )
        count = cur.rowcount
    _audit("auth.logout_all", actor, "revoked", f"{count} session(s) ended")
    return count


def active_session_count() -> int:
    with connect() as c:
        row = c.execute(
            "SELECT count(*) AS n FROM auth_sessions WHERE revoked_at IS NULL AND expires_at > ?",
            (_now_epoch(),),
        ).fetchone()
    return int(row["n"])


def list_sessions() -> list[dict]:
    """Every session, without its secret: the hash never leaves this module."""
    with connect() as c:
        rows = c.execute(
            "SELECT id, device, created_at, last_seen, expires_at, revoked_at, revoked_reason "
            "FROM auth_sessions ORDER BY created_at DESC, rowid DESC LIMIT 100"
        ).fetchall()
    now = _now_epoch()
    items = []
    for row in rows:
        item = dict(row)
        item["active"] = not item["revoked_at"] and int(item["expires_at"]) > now
        items.append(item)
    return items


# ------------------------------------------------------------------ lockout
def _window() -> int:
    return max(1, int(config.AUTH_FAILURE_WINDOW_SECONDS))


def note_failure(identity: str, window_seconds: int | None = None) -> int:
    """Record one refused attempt. Returns how many are inside the window."""
    key = (identity or "unknown")[:120]
    now = _now_epoch()
    window = max(1, int(window_seconds or _window()))
    with connect() as c:
        c.execute("INSERT INTO auth_attempts(identity, at, outcome) VALUES (?, ?, 'failure')", (key, now))
        # Old rows are useless once they are outside the window; pruning keeps
        # the table from growing without bound.
        c.execute("DELETE FROM auth_attempts WHERE at < ?", (now - window * 4,))
        row = c.execute(
            "SELECT count(*) AS n FROM auth_attempts WHERE identity=? AND at > ?", (key, now - window)
        ).fetchone()
    return int(row["n"])


def failure_count(identity: str) -> int:
    now = _now_epoch()
    with connect() as c:
        row = c.execute(
            "SELECT count(*) AS n FROM auth_attempts WHERE identity=? AND at > ?",
            ((identity or "unknown")[:120], now - _window()),
        ).fetchone()
    return int(row["n"])


def lockout_remaining(identity: str, max_failures: int | None = None, window_seconds: int | None = None) -> int:
    """Seconds this client is locked out for, or 0.

    The lock starts when the threshold is crossed and lasts AUTH_LOCKOUT_SECONDS
    from that moment. Nothing about it is permanent: once the window passes, the
    failures age out and the client may try again.
    """
    limit = max(1, int(max_failures or config.AUTH_MAX_FAILURES))
    lock = max(1, int(config.AUTH_LOCKOUT_SECONDS))
    window = max(1, int(window_seconds or _window()))
    now = _now_epoch()
    with connect() as c:
        rows = c.execute(
            "SELECT at FROM auth_attempts WHERE identity=? AND at > ? ORDER BY at DESC LIMIT ?",
            ((identity or "unknown")[:120], now - window, limit),
        ).fetchall()
    if len(rows) < limit:
        return 0
    crossed_at = int(rows[-1]["at"])
    return max(0, crossed_at + lock - now)


def clear_failures(identity: str) -> None:
    with connect() as c:
        c.execute("DELETE FROM auth_attempts WHERE identity=?", ((identity or "unknown")[:120],))


def client_identity(request) -> str:
    """Who to count a failure against: the socket peer, never a header."""
    peer = getattr(request, "client", None)
    return (getattr(peer, "host", "") or "unknown")[:120]


def _audit(action: str, actor: str, decision: str, detail: str) -> None:
    try:
        from .services import audit

        audit.record(action, actor=actor, decision=decision, outcome="recorded", detail=detail)
    except Exception:  # noqa: BLE001 - a logging failure must not open a door
        pass


# ------------------------------------------------------------------- cookie
def rotate() -> str:
    """Replace the token, end every session, and return the new token.

    Rotating only the token would leave paired devices working, because their
    sessions live in their own table. Both change here, so rotation means: pair
    again, on every device.
    """
    revoked = revoke_all(actor="rotate", reason="token rotation")
    _meta_set("auth_session_secret", secrets.token_urlsafe(32))
    token = set_pairing_token()
    _audit("auth.rotate", "operator", "rotated", f"{revoked} session(s) ended")
    return token


def cookie_name() -> str:
    return "yai_session"


def session_cookie(token: str = "", hours: int | None = None, device: str = "") -> str:
    """The Set-Cookie value for a paired device.

    `token` is accepted for callers that already hold it (the /pair endpoint);
    the session itself is minted here and its value is what the cookie carries.
    """
    session = create_session(device=device, hours=hours)
    ttl = int(session["ttl_seconds"])
    value = session["value"]
    return (
        f"{cookie_name()}={value}; Path=/; Max-Age={ttl}; HttpOnly; SameSite=Strict"
        + ("; Secure" if config.AUTH_COOKIE_SECURE else "")
    )


def lan_mode() -> bool:
    return (config.AUTH_MODE or "loopback").strip().lower() == "lan"


def require_configured() -> None:
    """LAN mode without a token is a refusal to start, not an open server."""
    if lan_mode() and not token_configured():
        raise AuthRefused(
            "AUTH_MODE=lan needs a pairing token; run `python -m app.auth pair` once to create one"
        )


def _main(argv=None) -> int:
    """`python -m app.auth pair` prints a fresh token once and stores its hash."""
    import sys

    from .db import init_db

    args = list(argv if argv is not None else sys.argv[1:])
    init_db()
    if args[:1] == ["pair"]:
        token = rotate()
        print("Pairing token (shown once, store it nowhere public):")
        print(token)
        print(f"On the phone open: http://<this-machine>:8000/pair?t={token}")
        return 0
    if args[:1] == ["status"]:
        print(f"mode: {config.AUTH_MODE}")
        print(f"token configured: {token_configured()}")
        print(f"live sessions: {active_session_count()}")
        return 0
    if args[:1] == ["sessions"]:
        rows = list_sessions()
        print(f"live sessions: {active_session_count()}")
        for row in rows:
            state = "live" if row["active"] else "ended"
            print(f"  {row['id']}  {state:5}  {row['device']}  created {row['created_at']}")
        return 0
    if args[:1] == ["logout-all"]:
        print(f"ended {revoke_all(actor='operator', reason='operator logout-all')} session(s)")
        return 0
    print("usage: python -m app.auth pair | status | sessions | logout-all")
    return 2


if __name__ == "__main__":
    raise SystemExit(_main())
