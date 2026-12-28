"""Owner Admin Dashboard data: server-verified roles, audited access.

Role model (enforced here, never by hiding UI):
* **owner** — fixed by server config (``OWNER_EMAILS`` verified by an IdP,
  or ``OWNER_USER_IDS``); see ``app.identity``. Not a stored role, so no
  API call or DB role edit can mint, demote or disable the owner.
* **admin** — stored ``users.role='admin'``, granted/revoked by the owner
  only. Admins see stats/users/conversations (audited) and may disable or
  revoke sessions of *regular* users only. Admins cannot grant roles,
  touch owner/admin accounts, or read the audit log / security alerts.
* **user** — every ``/api/admin/*`` call is 403, including direct API use,
  and the attempt itself is audit-logged as a security event.

Every dashboard access (overview, user list/search, a user's account,
conversations, message content, audit, alerts, role/status/session
changes, and refused attempts) is written to the hash-chained audit log
with actor/role/target/reason — never message content or passwords.
Passwords are PBKDF2 hashes and are never selected or returned.

Privacy is declared, not secret: registration, guest entry, identity and
``docs/privacy.md`` tell users administration may access accounts and
conversations for operation, security and support, and that every access
is logged. Viewing message content additionally requires a stated reason.
"""

from __future__ import annotations

import hashlib
import time

from . import identity, supabase_client
from .db import connect

PRIVACY_NOTICE_AR = (
    "تنبيه خصوصية: إدارة خدمة X AI (صاحب المشروع يوسف والمشرفون اللي "
    "بيعينهم) قد تطلع على حسابك ومحادثاتك وسجل استخدامك لأغراض التشغيل "
    "والأمان والدعم، وكل اطلاع من الإدارة بيتسجل في سجل تدقيق. "
    "ما تشاركش أسرار ما تحبش الإدارة تشوفها.")
PRIVACY_NOTICE_EN = (
    "Privacy notice: X AI service administration (the project owner and "
    "admins he appoints) may access your account, conversations and usage "
    "record for operation, security and support, and every admin access "
    "is written to an audit log. Do not share secrets you do not want "
    "administration to see.")

PERMISSIONS = {
    "owner": ["overview", "users", "user_detail", "conversations",
              "messages", "usage", "manage_regular_users",
              "manage_admins", "grant_admin", "audit_log",
              "security_alerts"],
    "admin": ["overview", "users", "user_detail", "conversations",
              "messages", "usage", "manage_regular_users"],
    "user": [],
}


class NotOwner(PermissionError):
    """Non-owner reached an owner-only action (API: 403)."""


class NotAdmin(NotOwner):
    """Regular/anonymous user reached the dashboard (API: 403)."""


class ForbiddenAction(PermissionError):
    """Admin tried an action outside the admin permission set (403)."""


def _stored_row(user: dict | None) -> dict | None:
    """Re-load the account row; never trust a caller-supplied role."""
    if not user or user.get("id") is None:
        return None
    try:
        uid = int(user["id"])
    except (TypeError, ValueError):
        return None
    with connect() as c:
        row = c.execute(
            "SELECT id, username, email, display_name, age, role, status,"
            " created_at, last_login_at, last_seen_at FROM users WHERE id=?",
            (uid,)).fetchone()
    return dict(row) if row else None


def actor(user: dict | None) -> dict:
    """Authenticated actor with server-derived effective role.

    When a stored row exists it wins for every identity field, not
    only role/status: a caller-supplied email/username/supabase_id
    must never be able to dress a regular account as the verified
    owner. The Supabase id is derived from the stored ``sb:<uuid>``
    username (written only after JWT verification), never trusted
    from the caller's dict.
    """
    row = _stored_row(user)
    if row:
        merged = dict(row)
        username = str(row.get("username") or "")
        if username.startswith("sb:"):
            merged["supabase_id"] = username[3:]
        else:
            merged.pop("supabase_id", None)
        merged["role"] = row.get("role") or "user"
        merged["status"] = row.get("status") or "active"
    else:
        merged = dict(user or {})
    merged["effective_role"] = identity.effective_role(merged)
    merged["is_owner"] = merged["effective_role"] == "owner"
    return merged


def require_admin(user: dict | None) -> dict:
    a = actor(user)
    if a["effective_role"] not in {"owner", "admin"}:
        raise NotAdmin("admin only")
    if str(a.get("status") or "active") != "active" and not a["is_owner"]:
        raise NotAdmin("account disabled")
    return a


def require_owner(user: dict | None) -> dict:
    a = actor(user)
    if a["effective_role"] != "owner":
        raise NotOwner("owner only")
    return a


def _audit(user: dict, action: str, target: str, outcome: str = "ok",
           *, required: bool = False) -> None:
    """Write the audit row. ``required`` reads fail closed: message
    content is not disclosed when its access cannot be recorded."""
    try:
        from .services import audit

        who = str(user.get("email") or user.get("username")
                  or user.get("id") or "anonymous")
        role = user.get("effective_role") or identity.effective_role(user)
        audit.record(action, actor=f"{who}({role})", outcome=outcome,
                     detail=f"target={target}"[:480])
    except Exception:
        if required:
            raise
        import sys
        print(f"admin-audit failed: {action} {target}", file=sys.stderr)


def audit_refused(user: dict | None, path: str, client: str = "") -> None:
    """Security event: unauthorized dashboard attempt (direct API too)."""
    a = actor(user) if user else {"effective_role": "anonymous"}
    ip_hash = hashlib.sha256((client or "").encode()).hexdigest()[:12]
    _audit(a, "admin_access_refused", f"path={path} client_hash={ip_hash}",
           outcome="refused")


def _like(term: str) -> str:
    """A LIKE pattern where % and _ in the search are literal text."""
    escaped = (term.replace("\\", "\\\\").replace("%", "\\%")
               .replace("_", "\\_"))
    return f"%{escaped}%"


def _page(page: int, per_page: int) -> tuple[int, int, int]:
    page = max(1, min(int(page), 1_000_000))
    per_page = max(1, min(int(per_page), 100))
    return page, per_page, (page - 1) * per_page


def _email_of(row: dict) -> str | None:
    if row.get("email"):
        return row["email"]
    username = row.get("username") or ""
    return username if "@" in username else None


def _public_user(row: dict) -> dict:
    out = dict(row)
    out["email"] = _email_of(out)
    probe = {"id": out["id"], "username": out.get("username"),
             "email": out["email"] or "",
             "supabase_id": (out["username"][3:]
                             if str(out.get("username") or "").startswith("sb:")
                             else None),
             "role": out.get("role"), "status": out.get("status")}
    out["effective_role"] = identity.effective_role(probe)
    out["is_owner"] = out["effective_role"] == "owner"
    out["is_guest"] = str(out.get("username") or "").startswith("guest_")
    out.pop("password_hash", None)
    out.pop("salt", None)
    return out


_USER_SELECT = """
    SELECT u.id, u.username, u.email, u.display_name, u.age, u.role,
           u.status, u.created_at, u.last_login_at, u.last_seen_at,
      (SELECT COUNT(*) FROM conversations cv WHERE cv.user_id=u.id)
          AS conversations,
      (SELECT COUNT(*) FROM messages m JOIN conversations cv2
          ON cv2.id=m.conversation_id WHERE cv2.user_id=u.id) AS messages,
      (SELECT COUNT(*) FROM usage_events ue WHERE ue.user_id=u.id)
          AS requests,
      (SELECT COUNT(*) FROM tasks t WHERE t.user_id=u.id) AS tasks,
      (SELECT COUNT(*) FROM user_sessions s WHERE s.user_id=u.id
          AND s.expires_at > strftime('%s','now')) AS active_sessions
    FROM users u"""


def overview(user: dict) -> dict:
    a = require_admin(user)
    with connect() as c:
        def one(sql, args=()):
            row = c.execute(sql, args).fetchone()
            return int(row[0]) if row and row[0] is not None else 0

        stats = {
            "total_users": one("SELECT COUNT(*) FROM users"),
            "email_users": one("SELECT COUNT(*) FROM users WHERE username LIKE '%@%' OR email<>''"),
            "guest_users": one("SELECT COUNT(*) FROM users WHERE username LIKE 'guest_%'"),
            "admins": one("SELECT COUNT(*) FROM users WHERE role='admin'"),
            "disabled_users": one("SELECT COUNT(*) FROM users WHERE status<>'active'"),
            "active_24h": one("SELECT COUNT(*) FROM users WHERE last_seen_at >= datetime('now','-1 day')"),
            "active_7d": one("SELECT COUNT(*) FROM users WHERE last_seen_at >= datetime('now','-7 days')"),
            "active_30d": one("SELECT COUNT(*) FROM users WHERE last_seen_at >= datetime('now','-30 days')"),
            "new_today": one("SELECT COUNT(*) FROM users WHERE date(created_at)=date('now')"),
            "new_7d": one("SELECT COUNT(*) FROM users WHERE created_at >= datetime('now','-7 days')"),
            "conversations": one("SELECT COUNT(*) FROM conversations"),
            "messages": one("SELECT COUNT(*) FROM messages"),
            "messages_today": one("SELECT COUNT(*) FROM messages WHERE date(created_at)=date('now')"),
            "requests_total": one("SELECT COUNT(*) FROM usage_events"),
            "requests_today": one("SELECT COUNT(*) FROM usage_events WHERE date(created_at)=date('now')"),
            "requests_7d": one("SELECT COUNT(*) FROM usage_events WHERE created_at >= datetime('now','-7 days')"),
            "tasks_total": one("SELECT COUNT(*) FROM tasks"),
            "active_sessions": one(
                "SELECT COUNT(*) FROM user_sessions WHERE expires_at > ?",
                (int(time.time()),)),
            "failed_logins_24h": one(
                "SELECT COUNT(*) FROM auth_attempts WHERE at > ? "
                "AND outcome IN ('failure', 'login_failure_account')",
                (int(time.time()) - 86400,)),
        }
        by_kind = [dict(r) for r in c.execute(
            "SELECT kind, COUNT(*) n FROM usage_events"
            " WHERE created_at >= datetime('now','-7 days')"
            " GROUP BY kind ORDER BY n DESC")]
        daily = [dict(r) for r in c.execute(
            "SELECT date(created_at) day, COUNT(*) requests,"
            " COUNT(DISTINCT user_id) active_users FROM usage_events"
            " WHERE created_at >= datetime('now','-14 days')"
            " GROUP BY day ORDER BY day")]
        top = [dict(r) for r in c.execute(
            "SELECT ue.user_id, u.username, u.display_name, COUNT(*) requests"
            " FROM usage_events ue LEFT JOIN users u ON u.id=ue.user_id"
            " WHERE ue.created_at >= datetime('now','-7 days')"
            " GROUP BY ue.user_id ORDER BY requests DESC LIMIT 10")]
    _audit(a, "admin_overview", "dashboard")
    return {"stats": stats, "requests_by_kind_7d": by_kind,
            "daily_14d": daily, "top_users_7d": top,
            "your_role": a["effective_role"],
            "permissions": PERMISSIONS[a["effective_role"]],
            "privacy_notice_ar": PRIVACY_NOTICE_AR}


def list_users(user: dict, *, q: str = "", page: int = 1,
               per_page: int = 50, sort: str = "created_at",
               role: str = "", status: str = "") -> dict:
    """Search by name (e.g. محمد), email, username or numeric id."""
    a = require_admin(user)
    page, per_page, offset = _page(page, per_page)
    order = {"created_at": "u.created_at DESC",
             "username": "u.username ASC",
             "last_seen": "u.last_seen_at DESC",
             "conversations": "conversations DESC",
             "requests": "requests DESC"}.get(sort, "u.created_at DESC")
    clauses, args = [], []
    if q.strip():
        like = _like(q.strip())
        clauses.append("(u.username LIKE ? ESCAPE '\\' OR u.display_name LIKE ? ESCAPE '\\'"
                       " OR u.email LIKE ? ESCAPE '\\' OR CAST(u.id AS TEXT)=?)")
        args += [like, like, like, q.strip()]
    if role in {"admin", "user"}:
        clauses.append("u.role=?")
        args.append(role)
    if status in {"active", "disabled"}:
        clauses.append("u.status=?")
        args.append(status)
    where = ("WHERE " + " AND ".join(clauses)) if clauses else ""
    with connect() as c:
        total = c.execute(f"SELECT COUNT(*) n FROM users u {where}",
                          args).fetchone()["n"]
        rows = c.execute(f"{_USER_SELECT} {where} ORDER BY {order}"
                         " LIMIT ? OFFSET ?",
                         (*args, per_page, offset)).fetchall()
    _audit(a, "admin_list_users",
           f"page={page} q={'yes' if q else 'no'} role={role or '-'}"
           f" status={status or '-'}")
    return {"users": [_public_user(dict(r)) for r in rows], "total": total,
            "page": page, "per_page": per_page, "source": "local",
            "your_role": a["effective_role"]}


def user_detail(user: dict, user_id: int) -> dict:
    a = require_admin(user)
    with connect() as c:
        row = c.execute(f"{_USER_SELECT} WHERE u.id=?", (user_id,)).fetchone()
        if row is None:
            raise LookupError("user not found")
        usage_by_kind = [dict(r) for r in c.execute(
            "SELECT kind, COUNT(*) n, MAX(created_at) last_at"
            " FROM usage_events WHERE user_id=? GROUP BY kind ORDER BY n DESC",
            (user_id,))]
        recent_usage = [dict(r) for r in c.execute(
            "SELECT kind, path, created_at FROM usage_events"
            " WHERE user_id=? ORDER BY id DESC LIMIT 50", (user_id,))]
        sessions = [dict(r) for r in c.execute(
            "SELECT created_at, expires_at FROM user_sessions"
            " WHERE user_id=? ORDER BY created_at DESC LIMIT 20", (user_id,))]
        tasks = [dict(r) for r in c.execute(
            "SELECT id, status, kind, created_at FROM tasks"
            " WHERE user_id=? ORDER BY id DESC LIMIT 20", (user_id,))]
    _audit(a, "admin_view_user", f"user_id={user_id}")
    return {"user": _public_user(dict(row)), "usage_by_kind": usage_by_kind,
            "recent_usage": recent_usage, "sessions": sessions,
            "recent_tasks": tasks, "your_role": a["effective_role"],
            "privacy_notice_ar": PRIVACY_NOTICE_AR}


def user_conversations(user: dict, user_id: int, *, q: str = "",
                       page: int = 1, per_page: int = 50) -> dict:
    a = require_admin(user)
    page, per_page, offset = _page(page, per_page)
    where, args = "cv.user_id = ?", [user_id]
    if q:
        where += " AND cv.title LIKE ? ESCAPE '\\'"
        args.append(_like(q))
    with connect() as c:
        target = c.execute(
            "SELECT id, username, email, display_name, role, status,"
            " created_at, last_login_at, last_seen_at FROM users WHERE id=?",
            (user_id,)).fetchone()
        if target is None:
            raise LookupError("user not found")
        total = c.execute(
            f"SELECT COUNT(*) n FROM conversations cv WHERE {where}",
            args).fetchone()["n"]
        rows = c.execute(
            f"""SELECT cv.id, cv.title, cv.created_at,
                (SELECT COUNT(*) FROM messages m
                  WHERE m.conversation_id = cv.id) AS messages,
                (SELECT MAX(m2.created_at) FROM messages m2
                  WHERE m2.conversation_id = cv.id) AS last_message_at
                FROM conversations cv WHERE {where}
                ORDER BY cv.created_at DESC LIMIT ? OFFSET ?""",
            (*args, per_page, offset)).fetchall()
    _audit(a, "admin_view_user_conversations", f"user_id={user_id}")
    return {"user": _public_user(dict(target)),
            "conversations": [dict(r) for r in rows], "total": total,
            "page": page, "per_page": per_page, "source": "local"}


def conversation_messages(user: dict, conversation_id: int, *,
                          page: int = 1, per_page: int = 100,
                          reason: str = "") -> dict:
    """Message content: declared authority + stated reason + audit."""
    a = require_admin(user)
    reason = " ".join((reason or "").split())[:200]
    if len(reason) < 3:
        raise ValueError(
            "اكتب سبب الاطلاع على المحادثة (تشغيل/أمان/دعم) عشان يتسجل")
    page, per_page, offset = _page(page, per_page)
    with connect() as c:
        conv = c.execute(
            "SELECT cv.id, cv.title, cv.created_at, cv.user_id, u.username,"
            " u.email, u.display_name FROM conversations cv"
            " LEFT JOIN users u ON u.id = cv.user_id WHERE cv.id=?",
            (conversation_id,)).fetchone()
        if conv is None:
            raise LookupError("conversation not found")
        total = c.execute(
            "SELECT COUNT(*) n FROM messages WHERE conversation_id=?",
            (conversation_id,)).fetchone()["n"]
        rows = c.execute(
            "SELECT id, role, content, provider, model, created_at"
            " FROM messages WHERE conversation_id=?"
            " ORDER BY created_at ASC, id ASC LIMIT ? OFFSET ?",
            (conversation_id, per_page, offset)).fetchall()
    _audit(a, "admin_view_conversation",
           f"conversation_id={conversation_id} reason={reason}",
           required=True)
    return {"conversation": dict(conv),
            "messages": [dict(r) for r in rows], "total": total,
            "page": page, "per_page": per_page, "source": "local",
            "access_reason": reason, "privacy_notice_ar": PRIVACY_NOTICE_AR}


def _target_or_raise(user_id: int) -> dict:
    with connect() as c:
        row = c.execute(
            "SELECT id, username, email, display_name, role, status,"
            " created_at FROM users WHERE id=?", (user_id,)).fetchone()
    if row is None:
        raise LookupError("user not found")
    return _public_user(dict(row))


def set_role(user: dict, user_id: int, role: str) -> dict:
    """Owner only: grant/revoke admin. Owner role itself is immutable."""
    a = require_owner(user)
    if role not in {"admin", "user"}:
        raise ValueError("role must be admin or user")
    target = _target_or_raise(user_id)
    if target["is_owner"]:
        raise ForbiddenAction("دور المالك ثابت من إعدادات السيرفر")
    with connect() as c:
        c.execute("UPDATE users SET role=? WHERE id=?", (role, user_id))
    _audit(a, "admin_set_role", f"user_id={user_id} role={role}")
    return {"user": _target_or_raise(user_id)}


def _may_manage(a: dict, target: dict) -> None:
    if target["is_owner"]:
        raise ForbiddenAction("حساب المالك ما يتعدلش من اللوحة")
    if a["effective_role"] == "admin" and target["effective_role"] != "user":
        raise ForbiddenAction("المشرف يدير المستخدمين العاديين بس")


def set_status(user: dict, user_id: int, status: str) -> dict:
    a = require_admin(user)
    if status not in {"active", "disabled"}:
        raise ValueError("status must be active or disabled")
    target = _target_or_raise(user_id)
    _may_manage(a, target)
    with connect() as c:
        c.execute("UPDATE users SET status=? WHERE id=?", (status, user_id))
        revoked = 0
        if status == "disabled":
            revoked = c.execute(
                "DELETE FROM user_sessions WHERE user_id=?",
                (user_id,)).rowcount
    _audit(a, "admin_set_status",
           f"user_id={user_id} status={status} sessions_revoked={revoked}")
    return {"user": _target_or_raise(user_id), "sessions_revoked": revoked}


def revoke_sessions(user: dict, user_id: int) -> dict:
    a = require_admin(user)
    target = _target_or_raise(user_id)
    _may_manage(a, target)
    with connect() as c:
        revoked = c.execute("DELETE FROM user_sessions WHERE user_id=?",
                            (user_id,)).rowcount
    _audit(a, "admin_revoke_sessions",
           f"user_id={user_id} sessions_revoked={revoked}")
    return {"user_id": user_id, "sessions_revoked": revoked}


def audit_log(user: dict, *, page: int = 1, per_page: int = 50,
              q: str = "") -> dict:
    """Owner only. Hash-chained log; content is never stored in it."""
    a = require_owner(user)
    page, per_page, offset = _page(page, per_page)
    where, args = "", []
    if q.strip():
        where = "WHERE action LIKE ? ESCAPE '\\' OR actor LIKE ? ESCAPE '\\'"
        args = [_like(q.strip()), _like(q.strip())]
    with connect() as c:
        total = c.execute(f"SELECT COUNT(*) n FROM audit_log {where}",
                          args).fetchone()["n"]
        rows = c.execute(
            f"SELECT id, ts, actor, action, outcome, detail FROM audit_log"
            f" {where} ORDER BY id DESC LIMIT ? OFFSET ?",
            (*args, per_page, offset)).fetchall()
    entries = []
    for r in rows:
        e = dict(r)
        detail = e.get("detail") or ""
        if detail.startswith(("sealed:", "enc:", "v1:")) or len(detail) > 480:
            e["detail"] = "[محمي بالتشفير]"
        entries.append(e)
    _audit(a, "admin_view_audit_log", f"page={page}")
    return {"entries": entries, "total": total, "page": page,
            "per_page": per_page}


def security_alerts(user: dict, *, limit: int = 50) -> dict:
    """Owner only: refused dashboard access, role/status changes,
    conversation-content views, and failed-login pressure."""
    a = require_owner(user)
    limit = max(1, min(limit, 200))
    with connect() as c:
        rows = c.execute(
            "SELECT id, ts, actor, action, outcome, detail FROM audit_log"
            " WHERE action IN ('admin_access_refused','admin_set_role',"
            " 'admin_set_status','admin_revoke_sessions',"
            " 'admin_view_conversation')"
            " ORDER BY id DESC LIMIT ?", (limit,)).fetchall()
        failed_1h = c.execute(
            "SELECT COUNT(*) n FROM auth_attempts WHERE at > ? "
            "AND outcome IN ('failure', 'login_failure_account')",
            (int(time.time()) - 3600,)).fetchone()["n"]
        refused_24h = c.execute(
            "SELECT COUNT(*) n FROM audit_log"
            " WHERE action='admin_access_refused'"
            " AND ts >= datetime('now','-1 day')").fetchone()["n"]
    alerts = []
    for r in rows:
        e = dict(r)
        e["severity"] = ("high" if e["action"] == "admin_access_refused"
                         else "medium")
        alerts.append(e)
    _audit(a, "admin_view_security_alerts", "alerts")
    return {"alerts": alerts, "failed_logins_1h": int(failed_1h),
            "refused_admin_access_24h": int(refused_24h)}


# -- Supabase accounts (server secret key; honest 503 when absent) -------
def _uuid_or_raise(value: str) -> str:
    """PostgREST filter values are syntax, not just data: only a plain
    UUID may reach an eq. filter, so commas/operators cannot widen it."""
    import uuid

    try:
        return str(uuid.UUID(str(value or "").strip()))
    except (ValueError, AttributeError):
        raise LookupError("not found")


def supabase_users(user: dict, *, page: int = 1, per_page: int = 50) -> dict:
    a = require_admin(user)
    result = supabase_client.client().admin_list_users(page, per_page)
    _audit(a, "admin_list_supabase_users", f"page={page}")
    return {**result, "source": "supabase"}


def supabase_user_conversations(user: dict, supabase_user_id: str, *,
                                page: int = 1, per_page: int = 50) -> dict:
    a = require_admin(user)
    page, per_page, offset = _page(page, per_page)
    supabase_user_id = _uuid_or_raise(supabase_user_id)
    rows = supabase_client.client().admin_select(
        "conversations", filters={"user_id": f"eq.{supabase_user_id}"},
        limit=per_page, offset=offset)
    _audit(a, "admin_view_supabase_user_conversations",
           f"user_id={supabase_user_id}")
    return {"conversations": rows, "page": page, "per_page": per_page,
            "source": "supabase"}


def supabase_conversation_messages(user: dict, conversation_id: str, *,
                                   page: int = 1, per_page: int = 100,
                                   reason: str = "") -> dict:
    a = require_admin(user)
    reason = " ".join((reason or "").split())[:200]
    if len(reason) < 3:
        raise ValueError("اكتب سبب الاطلاع على المحادثة عشان يتسجل")
    page, per_page, offset = _page(page, per_page)
    conversation_id = _uuid_or_raise(conversation_id)
    rows = supabase_client.client().admin_select(
        "messages", filters={"conversation_id": f"eq.{conversation_id}"},
        order="created_at.asc", limit=per_page, offset=offset)
    _audit(a, "admin_view_supabase_conversation",
           f"conversation_id={conversation_id} reason={reason}",
           required=True)
    return {"messages": rows, "page": page, "per_page": per_page,
            "source": "supabase", "access_reason": reason}
