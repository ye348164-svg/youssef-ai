"""Owner/admin panel data: only the verified owner sees everyone.

The owner is whoever the server config names (``OWNER_EMAILS`` /
``OWNER_USER_IDS``) on an authenticated account — see ``app.identity``.
A chat claim ("أنا يوسف") grants nothing; regular users get 403 from
the API layer and only ever see their own data through normal routes.

Every owner-panel access (user list, a user's conversations, a
conversation's messages) is written to the audit log with who/when/
what — target ids only, never message content. Supabase-wide access
uses the server-only secret key inside ``app.supabase_client``; the key
itself never reaches the client or the logs.

Users are told this plainly: the privacy notice shown at registration
and in ``docs/privacy.md`` says service administration may access
conversations for operation, security and support. No secret snooping.
"""

from __future__ import annotations

from . import identity, supabase_client
from .db import connect

PRIVACY_NOTICE_AR = (
    "تنبيه خصوصية: إدارة خدمة YOUSSEF AI (صاحب المشروع) قد تطلع على "
    "حسابك ومحادثاتك لأغراض التشغيل والأمان والدعم، وكل اطلاع من "
    "الإدارة بيتسجل. ما تشاركش أسرار ما تحبش الإدارة تشوفها.")
PRIVACY_NOTICE_EN = (
    "Privacy notice: YOUSSEF AI service administration (the project "
    "owner) may access your account and conversations for operation, "
    "security and support, and every admin access is logged. Do not "
    "share secrets you do not want administration to see.")


class NotOwner(PermissionError):
    """Raised when a non-owner reaches for the owner panel (API: 403)."""


def require_owner(user: dict | None) -> dict:
    if not identity.is_owner(user):
        raise NotOwner("owner only")
    return user


def _audit(user: dict, action: str, target: str) -> None:
    # Who/when/what only. Message content is never copied into the log.
    try:
        from .services import audit

        audit.record(action, actor=str(user.get("email") or user.get("username")
                                       or user.get("id")),
                     outcome="ok", detail=f"target={target}")
    except Exception:
        # Auditing must not break the panel, but a silent failure would
        # hide access; surface it in server logs via stderr.
        import sys
        print(f"owner-audit failed: {action} {target}", file=sys.stderr)


def _page(page: int, per_page: int) -> tuple[int, int, int]:
    page = max(1, page)
    per_page = max(1, min(per_page, 100))
    return page, per_page, (page - 1) * per_page


# -- Local accounts ------------------------------------------------------
def list_users(user: dict, *, q: str = "", page: int = 1,
               per_page: int = 50, sort: str = "created_at") -> dict:
    require_owner(user)
    page, per_page, offset = _page(page, per_page)
    order = {"created_at": "u.created_at DESC", "username": "u.username ASC",
             "conversations": "conversations DESC"}.get(sort, "u.created_at DESC")
    where, args = "", []
    if q:
        where = "WHERE u.username LIKE ?"
        args.append(f"%{q}%")
    with connect() as c:
        total = c.execute(f"SELECT COUNT(*) n FROM users u {where}",
                          args).fetchone()["n"]
        rows = c.execute(
            f"""SELECT u.id, u.username, u.created_at,
                (SELECT COUNT(*) FROM conversations cv
                  WHERE cv.user_id = u.id) AS conversations,
                (SELECT COUNT(*) FROM messages m
                  JOIN conversations cv2 ON cv2.id = m.conversation_id
                  WHERE cv2.user_id = u.id) AS messages
                FROM users u {where} ORDER BY {order} LIMIT ? OFFSET ?""",
            (*args, per_page, offset)).fetchall()
    _audit(user, "owner_list_users", f"page={page} q={'yes' if q else 'no'}")
    return {"users": [dict(r) for r in rows], "total": total,
            "page": page, "per_page": per_page, "source": "local"}


def user_conversations(user: dict, user_id: int, *, q: str = "",
                       page: int = 1, per_page: int = 50) -> dict:
    require_owner(user)
    page, per_page, offset = _page(page, per_page)
    where, args = "cv.user_id = ?", [user_id]
    if q:
        where += " AND cv.title LIKE ?"
        args.append(f"%{q}%")
    with connect() as c:
        target = c.execute("SELECT id, username, created_at FROM users "
                           "WHERE id=?", (user_id,)).fetchone()
        if target is None:
            raise LookupError("user not found")
        total = c.execute(
            f"SELECT COUNT(*) n FROM conversations cv WHERE {where}",
            args).fetchone()["n"]
        rows = c.execute(
            f"""SELECT cv.id, cv.title, cv.created_at,
                (SELECT COUNT(*) FROM messages m
                  WHERE m.conversation_id = cv.id) AS messages
                FROM conversations cv WHERE {where}
                ORDER BY cv.created_at DESC LIMIT ? OFFSET ?""",
            (*args, per_page, offset)).fetchall()
    _audit(user, "owner_view_user_conversations", f"user_id={user_id}")
    return {"user": dict(target),
            "conversations": [dict(r) for r in rows], "total": total,
            "page": page, "per_page": per_page, "source": "local"}


def conversation_messages(user: dict, conversation_id: int, *,
                          page: int = 1, per_page: int = 100) -> dict:
    require_owner(user)
    page, per_page, offset = _page(page, per_page)
    with connect() as c:
        conv = c.execute(
            "SELECT cv.id, cv.title, cv.user_id, u.username "
            "FROM conversations cv LEFT JOIN users u ON u.id = cv.user_id "
            "WHERE cv.id=?", (conversation_id,)).fetchone()
        if conv is None:
            raise LookupError("conversation not found")
        total = c.execute(
            "SELECT COUNT(*) n FROM messages WHERE conversation_id=?",
            (conversation_id,)).fetchone()["n"]
        rows = c.execute(
            "SELECT id, role, content, provider, model, created_at "
            "FROM messages WHERE conversation_id=? "
            "ORDER BY created_at ASC, id ASC LIMIT ? OFFSET ?",
            (conversation_id, per_page, offset)).fetchall()
    _audit(user, "owner_view_conversation",
           f"conversation_id={conversation_id}")
    return {"conversation": dict(conv),
            "messages": [dict(r) for r in rows], "total": total,
            "page": page, "per_page": per_page, "source": "local"}


# -- Supabase accounts (server secret key; honest 503 when absent) -------
def supabase_users(user: dict, *, page: int = 1, per_page: int = 50) -> dict:
    require_owner(user)
    result = supabase_client.client().admin_list_users(page, per_page)
    _audit(user, "owner_list_supabase_users", f"page={page}")
    return {**result, "source": "supabase"}


def supabase_user_conversations(user: dict, supabase_user_id: str, *,
                                page: int = 1, per_page: int = 50) -> dict:
    require_owner(user)
    page, per_page, offset = _page(page, per_page)
    rows = supabase_client.client().admin_select(
        "conversations", filters={"user_id": f"eq.{supabase_user_id}"},
        limit=per_page, offset=offset)
    _audit(user, "owner_view_supabase_user_conversations",
           f"user_id={supabase_user_id}")
    return {"conversations": rows, "page": page, "per_page": per_page,
            "source": "supabase"}


def supabase_conversation_messages(user: dict, conversation_id: str, *,
                                   page: int = 1,
                                   per_page: int = 100) -> dict:
    require_owner(user)
    page, per_page, offset = _page(page, per_page)
    rows = supabase_client.client().admin_select(
        "messages", filters={"conversation_id": f"eq.{conversation_id}"},
        order="created_at.asc", limit=per_page, offset=offset)
    _audit(user, "owner_view_supabase_conversation",
           f"conversation_id={conversation_id}")
    return {"messages": rows, "page": page, "per_page": per_page,
            "source": "supabase"}
