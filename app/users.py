"""Multi-user accounts for the public-server mode.

Local mode stays single-owner (no account needed on your own phone).
Public mode (`AUTH_MODE=public`) is for a server anyone can use: each
person registers, gets a session token, and their tasks, memories,
projects, conversations and workspace files are isolated by user_id.

Passwords are PBKDF2-HMAC-SHA256 hashes with per-user salts. Session
tokens are random and stored only as hashes. No secret lives in the
client beyond the person's own session token, and none in the repo.
"""

import contextvars
import hashlib
import hmac
import re
import secrets
import sqlite3
import time

from . import config
from .db import connect

_CURRENT_USER: contextvars.ContextVar[int | None] = contextvars.ContextVar(
    "youssef_current_user", default=None
)

USERNAME_RE = re.compile(r"^[A-Za-z0-9_.-]{3,40}$")
EMAIL_RE = re.compile(r"^[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}$")


def _normalize(username: str) -> str:
    """Emails are stored lower-cased so OWNER_EMAILS matches exactly."""
    name = (username or "").strip()
    return name.lower() if "@" in name else name


class AccountDisabled(PermissionError):
    """Correct password, but the owner/admin disabled this account."""


def _public(row_id, username, token, display_name=None, age=None,
            role="user", status="active"):
    from . import identity
    user = {"id": row_id, "username": username,
            "email": username if "@" in username else None,
            "display_name": display_name, "age": age, "token": token,
            "role": role, "status": status}
    user["is_owner"] = identity.is_owner(user)
    user["effective_role"] = identity.effective_role(user)
    # Declared privacy policy, shown to every account at entry.
    from .admin import PRIVACY_NOTICE_AR, PRIVACY_NOTICE_EN
    user["privacy_notice_ar"] = PRIVACY_NOTICE_AR
    user["privacy_notice_en"] = PRIVACY_NOTICE_EN
    return user


def _touch(user_id: int, *, login: bool = False) -> None:
    try:
        with connect() as c:
            if login:
                c.execute("UPDATE users SET last_login_at=CURRENT_TIMESTAMP,"
                          " last_seen_at=CURRENT_TIMESTAMP WHERE id=?",
                          (user_id,))
            else:
                # Throttled: at most one write per minute per user.
                c.execute("UPDATE users SET last_seen_at=CURRENT_TIMESTAMP"
                          " WHERE id=? AND (last_seen_at IS NULL OR"
                          " last_seen_at < datetime('now','-60 seconds'))",
                          (user_id,))
    except Exception:
        pass  # activity stamp must never break auth
SESSION_DAYS = 30


def set_current_user(user_id: int | None):
    return _CURRENT_USER.set(user_id)


def current_user_id() -> int | None:
    return _CURRENT_USER.get()


def _hash_password(password: str, salt: bytes) -> str:
    return hashlib.pbkdf2_hmac(
        "sha256", password.encode("utf-8"), salt, 200_000
    ).hex()


def register(username: str, password: str, display_name: str = "",
             age: int | None = None) -> dict:
    name = _normalize(username)
    if not (USERNAME_RE.fullmatch(name) or EMAIL_RE.fullmatch(name)):
        raise ValueError("اكتب إيميل صحيح أو اسم مستخدم 3-40 حرف")
    if len(password or "") < 8:
        raise ValueError("password must be at least 8 characters")
    from . import identity

    if "@" in name and identity.is_owner_email(name):
        # A local account proves nothing about owning this inbox, so
        # registering the owner's email here must never mint the owner
        # role. The owner signs in through the verified provider
        # (Supabase) or an explicit OWNER_USER_IDS entry instead.
        raise ValueError(
            "الإيميل ده محجوز لصاحب المشروع ومش بيتسجل محليًا؛ "
            "سجل دخولك من مزود موثق.")
    if not config.ALLOW_REGISTRATION:
        raise ValueError("registration is closed on this server")
    salt = secrets.token_bytes(16)
    with connect() as c:
        existing = c.execute(
            "SELECT id FROM users WHERE username=? COLLATE NOCASE", (name,)
        ).fetchone()
        if existing:
            raise ValueError("username is already taken")
        try:
            cur = c.execute(
                "INSERT INTO users(username, password_hash, salt, display_name, age,"
                " last_login_at, last_seen_at)"
                " VALUES (?, ?, ?, ?, ?, CURRENT_TIMESTAMP, CURRENT_TIMESTAMP)",
                (name, _hash_password(password, salt), salt.hex(),
                 " ".join((display_name or "").split())[:60],
                 age if isinstance(age, int) and 5 <= age <= 120 else None),
            )
        except sqlite3.IntegrityError:
            # Lost a registration race for the same name: a clean 400,
            # not a 500 from the UNIQUE constraint.
            raise ValueError("username is already taken")
        user_id = cur.lastrowid
    return _public(user_id, name, _issue_session(user_id),
                   " ".join((display_name or "").split())[:60],
                   age if isinstance(age, int) and 5 <= age <= 120 else None)


def login(username: str, password: str) -> dict | None:
    with connect() as c:
        row = c.execute(
            "SELECT * FROM users WHERE username=? COLLATE NOCASE",
            (_normalize(username),),
        ).fetchone()
    if row is None:
        # Same work, same answer: no username oracle.
        _hash_password(password or "", b"\x00" * 16)
        return None
    candidate = _hash_password(password or "", bytes.fromhex(row["salt"]))
    if not hmac.compare_digest(candidate, row["password_hash"]):
        return None
    if str(row["status"] or "active") != "active":
        raise AccountDisabled("الحساب ده موقوف من الإدارة")
    _touch(row["id"], login=True)
    return _public(row["id"], row["username"], _issue_session(row["id"]),
                   row["display_name"], row["age"],
                   role=row["role"] or "user", status=row["status"] or "active")


def _issue_session(user_id: int) -> str:
    token = secrets.token_urlsafe(32)
    with connect() as c:
        c.execute(
            "INSERT INTO user_sessions(token_hash, user_id, expires_at) VALUES (?, ?, ?)",
            (hashlib.sha256(token.encode()).hexdigest(), user_id,
             int(time.time()) + SESSION_DAYS * 86400),
        )
    return token


def resolve_token(token: str | None) -> dict | None:
    if not token:
        return None
    digest = hashlib.sha256(token.encode()).hexdigest()
    with connect() as c:
        row = c.execute(
            "SELECT u.id, u.username, u.display_name, u.age, u.email,"
            " u.role, u.status FROM user_sessions s"
            " JOIN users u ON u.id=s.user_id "
            "WHERE s.token_hash=? AND s.expires_at>?"
            " AND COALESCE(u.status,'active')='active'",
            (digest, int(time.time())),
        ).fetchone()
    if row is None:
        return None
    _touch(row["id"])
    user = dict(row)
    if not user.get("email") and "@" in (user.get("username") or ""):
        user["email"] = user["username"]
    return user


def logout(token: str | None) -> bool:
    if not token:
        return False
    digest = hashlib.sha256(token.encode()).hexdigest()
    with connect() as c:
        cur = c.execute("DELETE FROM user_sessions WHERE token_hash=?", (digest,))
    return cur.rowcount > 0


def token_from_request(request) -> str | None:
    header = request.headers.get("authorization") or ""
    if header.lower().startswith("bearer "):
        return header[7:].strip()
    cookie = request.headers.get("cookie") or ""
    for part in cookie.split(";"):
        name, _, value = part.strip().partition("=")
        if name == "youssef_user":
            return value
    return None


def user_from_request(request) -> dict | None:
    return resolve_token(token_from_request(request))


# Supabase JWT verification is an outbound call; doing it in the auth
# middleware, the request dependency AND the endpoint (the old shape)
# tripled that cost and let unauthenticated fake JWTs amplify into
# outbound requests. Verified results are cached briefly by token hash;
# failures are cached shorter. The local shadow row's status is still
# checked on every cache hit, so disabling an account bites at once.
_SUPABASE_CACHE: dict[str, tuple[float, dict | None]] = {}
_SUPABASE_CACHE_LOCK = __import__("threading").Lock()
_SUPABASE_OK_TTL = 60.0
_SUPABASE_FAIL_TTL = 10.0


def _shadow_row(remote: dict) -> dict | None:
    username = f"sb:{remote['id']}"
    # An unconfirmed Supabase email is not identity proof: never store
    # it as the shadow row's verified email (owner-email takeover).
    confirmed = bool(remote.get("email_confirmed"))
    email = (remote.get("email") or "").strip().lower() if confirmed else ""
    with connect() as c:
        row = c.execute(
            "SELECT id, username, role, status FROM users WHERE username=?",
            (username,)).fetchone()
        if row is not None and str(row["status"] or "active") != "active":
            return None
        if row is None:
            try:
                cur = c.execute(
                    "INSERT INTO users(username, password_hash, salt, email) "
                    "VALUES (?, ?, ?, ?)",
                    (username, "supabase-external", "",
                     email))
            except sqlite3.IntegrityError:
                # A concurrent first request created the shadow row.
                row = c.execute(
                    "SELECT id, username, role, status FROM users "
                    "WHERE username=?", (username,)).fetchone()
                if row is None or str(row["status"] or "active") != "active":
                    return None
                return {"id": row["id"],
                        "username": email or username,
                        "email": email, "email_confirmed": confirmed,
                        "supabase_id": remote["id"],
                        "role": row["role"], "status": row["status"]}
            return {"id": cur.lastrowid,
                    "username": email or username,
                    "email": email, "email_confirmed": confirmed,
                    "supabase_id": remote["id"]}
        c.execute("UPDATE users SET email=?,"
                  " last_seen_at=CURRENT_TIMESTAMP WHERE id=?",
                  (email, row["id"]))
    return {"id": row["id"], "username": email or username,
            "email": email, "email_confirmed": confirmed,
            "supabase_id": remote["id"],
            "role": row["role"], "status": row["status"]}


def supabase_shadow_user(request) -> dict | None:
    """Resolve a Supabase JWT to a local shadow user, or None.

    Only when Supabase is explicitly enabled+configured and a Bearer
    JWT is present. The shadow row (``sb:<uuid>``) can never log in
    locally: its stored hash is a marker, not a password hash.
    """
    from . import supabase_client

    if not supabase_client.load_config().configured:
        return None
    token = token_from_request(request)
    if not token or token.count(".") != 2 or len(token) > 4096:
        return None
    digest = hashlib.sha256(token.encode()).hexdigest()
    now = time.monotonic()
    with _SUPABASE_CACHE_LOCK:
        cached = _SUPABASE_CACHE.get(digest)
    if cached is not None and cached[0] > now:
        remote = cached[1]
        return _shadow_row(remote) if remote else None
    try:
        remote = supabase_client.client().user(token)
    except supabase_client.SupabaseError:
        remote = None
    ttl = _SUPABASE_OK_TTL if remote else _SUPABASE_FAIL_TTL
    with _SUPABASE_CACHE_LOCK:
        if len(_SUPABASE_CACHE) > 512:
            _SUPABASE_CACHE.clear()
        _SUPABASE_CACHE[digest] = (now + ttl, remote)
    return _shadow_row(remote) if remote else None


def tasks_today(user_id: int) -> int:
    with connect() as c:
        row = c.execute(
            "SELECT COUNT(*) AS n FROM tasks WHERE user_id=? "
            "AND date(created_at)=date('now')",
            (user_id,),
        ).fetchone()
    return int(row["n"])


def guest(display_name: str, age: int) -> dict:
    """Create a guest account from a name + age (Android first launch).

    The username and password are random and never shown; the session token
    is the only credential the phone keeps. Same isolation as any account.
    """
    name = " ".join((display_name or "").split())[:60]
    if len(name) < 2:
        raise ValueError("اكتب اسمك الأول")
    if not isinstance(age, int) or age < 5 or age > 120:
        raise ValueError("اكتب سن صحيح")
    if not config.ALLOW_REGISTRATION:
        raise ValueError("registration is closed on this server")
    salt = secrets.token_bytes(16)
    with connect() as c:
        # Retry on the (rare) random-username collision instead of 500.
        for _attempt in range(5):
            username = "guest_" + secrets.token_hex(6)
            try:
                cur = c.execute(
                    "INSERT INTO users(username, password_hash, salt, display_name, age,"
                    " last_login_at, last_seen_at)"
                    " VALUES (?, ?, ?, ?, ?, CURRENT_TIMESTAMP, CURRENT_TIMESTAMP)",
                    (username, _hash_password(secrets.token_urlsafe(32), salt),
                     salt.hex(), name, age),
                )
                break
            except sqlite3.IntegrityError:
                continue
        else:
            raise ValueError("could not create a guest account; try again")
        user_id = cur.lastrowid
    out = _public(user_id, username, _issue_session(user_id), name, age)
    out["guest"] = True
    out["email"] = None
    return out
