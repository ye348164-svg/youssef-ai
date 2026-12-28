"""Per-user usage ledger (kind + path only, never content)."""
from __future__ import annotations
from .db import connect

_SKIP = ("/api/health", "/api/users/me", "/api/identity", "/api/admin",
         "/api/phone/poll", "/static")


def kind_for(path: str) -> str:
    if path.startswith("/api/chat"):
        return "chat"
    if path.startswith("/api/agent"):
        return "agent"
    if path.startswith("/api/tools"):
        return "tool"
    if path.startswith("/api/voice"):
        return "voice"
    if path.startswith("/api/files"):
        return "file"
    if path.startswith("/api/projects"):
        return "project"
    if path.startswith("/api/users") or path.startswith("/api/supabase/auth"):
        return "auth"
    if path.startswith("/api/phone") or path.startswith("/api/devices"):
        return "device"
    return "api"


def record(user_id, method: str, path: str) -> None:
    if user_id is None or not path.startswith("/api/"):
        return
    if any(path.startswith(p) for p in _SKIP):
        return
    try:
        with connect() as c:
            c.execute("INSERT INTO usage_events(user_id, kind, path)"
                      " VALUES (?,?,?)",
                      (int(user_id), kind_for(path),
                       f"{method} {path}"[:160]))
    except Exception:
        pass  # usage stats must never break a request
