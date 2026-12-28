"""Small DB-backed sliding-window rate limits for auth-shaped endpoints.

Buckets live in the existing ``auth_attempts`` table so a restart (or a
second process on the same database) does not hand an attacker a fresh
count. Bucket names are hashed before storage: a login bucket contains
the account identifier, and identifiers do not belong in a log-shaped
table in clear text.

Limits are read from the environment on every call so an operator can
tighten them without a code change, and a test can lower one limit
without waiting for a window to pass.
"""

from __future__ import annotations

import hashlib
import os
import time

from .db import connect

# (env var, default limit, default window seconds)
LIMITS = {
    # Failed logins: tight per account+client, looser per client so one
    # NAT/proxy address does not lock out every honest user behind it.
    "login_failure_account": ("RATE_LIMIT_LOGIN_FAILURES", 10, 900),
    "login_failure_client": ("RATE_LIMIT_LOGIN_CLIENT_FAILURES", 50, 900),
    # Account creation is the spam/abuse vector, not a credential guess.
    "register": ("RATE_LIMIT_REGISTER", 30, 3600),
    "guest": ("RATE_LIMIT_GUEST", 30, 3600),
    # Phone pairing: guessing the 6-digit code, and minting codes.
    "phone_pair_failure": ("RATE_LIMIT_PHONE_PAIR_FAILURES", 10, 900),
    "phone_pairing_create": ("RATE_LIMIT_PHONE_PAIRING_CREATE", 20, 3600),
    # Expensive public endpoints (per account, public mode only):
    # external TTS/STT, uploads, agent/tool execution, phone commands.
    # Generous for real use, bounded against quota/disk exhaustion.
    "voice_speak": ("RATE_LIMIT_VOICE_SPEAK", 600, 3600),
    "voice_preview": ("RATE_LIMIT_VOICE_PREVIEW", 120, 3600),
    "voice_transcribe": ("RATE_LIMIT_VOICE_TRANSCRIBE", 120, 3600),
    "file_upload": ("RATE_LIMIT_FILE_UPLOAD", 120, 3600),
    "agent_run": ("RATE_LIMIT_AGENT_RUN", 120, 3600),
    "tool_run": ("RATE_LIMIT_TOOL_RUN", 300, 3600),
    "phone_command": ("RATE_LIMIT_PHONE_COMMAND", 300, 3600),
    # Chat is the most expensive public endpoint (a provider call, or a
    # hedged pair of them) and was the one left unbounded.
    "chat": ("RATE_LIMIT_CHAT", 600, 3600),
    # Refused admin attempts are audit-logged; the log write itself is
    # capped per client so probing the dashboard cannot flood the
    # hash-chained log (the 403 is never capped, only the record).
    "admin_refused_audit": ("RATE_LIMIT_ADMIN_REFUSED_AUDIT", 120, 3600),
    # Supabase refresh is open in public mode (refresh token is the
    # credential); bound it per client like the other auth endpoints.
    "supabase_refresh": ("RATE_LIMIT_SUPABASE_REFRESH", 60, 3600),
}


def _limit(kind: str) -> tuple[int, int]:
    env_name, default_limit, default_window = LIMITS[kind]
    try:
        limit = int(os.getenv(env_name, "") or default_limit)
    except ValueError:
        limit = default_limit
    try:
        window = int(os.getenv(env_name + "_WINDOW_SECONDS", "") or default_window)
    except ValueError:
        window = default_window
    return max(1, limit), max(1, window)


def _bucket(kind: str, identity: str) -> str:
    digest = hashlib.sha256(f"{kind}\0{identity or 'unknown'}".encode()).hexdigest()
    return f"rl:{kind}:{digest[:40]}"


def retry_after(kind: str, identity: str) -> int:
    """Seconds until this bucket may act again, or 0 when it may act now."""
    limit, window = _limit(kind)
    now = int(time.time())
    with connect() as c:
        rows = c.execute(
            "SELECT at FROM auth_attempts WHERE identity=? AND at>? "
            "ORDER BY at DESC LIMIT ?",
            (_bucket(kind, identity), now - window, limit),
        ).fetchall()
    if len(rows) < limit:
        return 0
    oldest_counted = int(rows[-1]["at"])
    return max(1, oldest_counted + window - now)


def record(kind: str, identity: str) -> None:
    """Count one attempt/failure in this bucket, pruning old rows."""
    _limit_value, window = _limit(kind)
    now = int(time.time())
    bucket = _bucket(kind, identity)
    with connect() as c:
        c.execute(
            "INSERT INTO auth_attempts(identity, at, outcome) VALUES (?, ?, ?)",
            (bucket, now, kind),
        )
        c.execute(
            "DELETE FROM auth_attempts WHERE identity=? AND at<?",
            (bucket, now - window * 2),
        )


def check_and_record(kind: str, identity: str) -> int:
    """Record the attempt unless already limited. Returns retry-after.

    The check and the insert run in one immediate transaction so a
    parallel burst cannot all read "under the limit" at once.
    """
    limit, window = _limit(kind)
    now = int(time.time())
    bucket = _bucket(kind, identity)
    conn = connect()
    try:
        conn.isolation_level = None
        conn.execute("BEGIN IMMEDIATE")
        rows = conn.execute(
            "SELECT at FROM auth_attempts WHERE identity=? AND at>? "
            "ORDER BY at DESC LIMIT ?",
            (bucket, now - window, limit),
        ).fetchall()
        if len(rows) >= limit:
            conn.execute("ROLLBACK")
            return max(1, int(rows[-1]["at"]) + window - now)
        conn.execute(
            "INSERT INTO auth_attempts(identity, at, outcome) VALUES (?, ?, ?)",
            (bucket, now, kind),
        )
        conn.execute(
            "DELETE FROM auth_attempts WHERE identity=? AND at<?",
            (bucket, now - window * 2),
        )
        conn.execute("COMMIT")
        return 0
    finally:
        conn.close()


def clear(kind: str, identity: str) -> None:
    with connect() as c:
        c.execute("DELETE FROM auth_attempts WHERE identity=?",
                  (_bucket(kind, identity),))
