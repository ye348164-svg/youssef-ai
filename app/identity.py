"""Who X AI is, who made it, and who counts as its owner.

Two different facts, kept apart on purpose:

* **Creator knowledge** is fixed: X AI was created by Youssef,
  who owns the project. The agent says so when asked, briefly and
  without exaggeration. This lives in the base prompt too.
* **Owner verification** is an account fact, never a chat claim. A
  person typing "أنا يوسف" proves nothing. The owner role is granted
  only when the authenticated account matches server configuration:
  ``OWNER_EMAILS`` (comma-separated emails, e.g. the Supabase account
  email) or ``OWNER_USER_IDS`` (comma-separated local user ids or
  Supabase user UUIDs). No owner setting means nobody is the owner
  through the API, and no message can change that.
"""

from __future__ import annotations

import contextvars
import os

NAME = "X AI"
CREATOR_NAME = "يوسف"
CREATOR_NAME_EN = "Youssef"

_CURRENT_OWNER: contextvars.ContextVar[bool] = contextvars.ContextVar(
    "youssef_current_is_owner", default=False)


def _env_set(name: str) -> set[str]:
    return {part.strip().lower()
            for part in (os.getenv(name) or "").split(",") if part.strip()}


def owner_emails() -> set[str]:
    return _env_set("OWNER_EMAILS")


def owner_user_ids() -> set[str]:
    return _env_set("OWNER_USER_IDS")


def _email_is_verified(user: dict) -> bool:
    """An email counts only when an external IdP verified it.

    A local account's username is whatever the registrant typed: anyone
    could register the owner's email locally and claim the role, so a
    local email match is never owner proof. Supabase shadow accounts
    (``supabase_id`` set after JWT verification) and a live Supabase
    session payload are the verified shapes.
    """
    if user.get("email_confirmed") is False:
        return False
    if user.get("supabase_id"):
        return True
    return bool(
        user.get("provider") == "supabase"
        and user.get("token")
        and not user.get("needs_email_confirmation")
    )


def is_owner(user: dict | None) -> bool:
    """True only for an authenticated account the server config names."""
    if not user:
        return False
    email = str(user.get("email") or user.get("username") or "").strip().lower()
    if email and email in owner_emails() and _email_is_verified(user):
        return True
    ids = {str(user.get("id") or "").strip().lower(),
           str(user.get("supabase_id") or "").strip().lower()}
    return bool(ids & owner_user_ids())


def is_owner_email(email: str) -> bool:
    """Whether this address is configured as an owner email."""
    return (email or "").strip().lower() in owner_emails()


def owner_by_user_id(user_id) -> bool:
    """Owner check for background work that only carries a user id.

    A Supabase shadow row (username ``sb:<uuid>``) was created only
    after Supabase verified the JWT, so its stored email is verified
    identity; a plain local row's username is unverified and only an
    explicit OWNER_USER_IDS entry can make it the owner.
    """
    if user_id is None:
        return False
    try:
        from .db import connect

        with connect() as c:
            columns = {row["name"] for row in
                       c.execute("PRAGMA table_info(users)")}
            email_expr = "email" if "email" in columns else "'' AS email"
            row = c.execute(
                f"SELECT id, username, {email_expr} FROM users WHERE id=?",
                (user_id,),
            ).fetchone()
    except Exception:  # noqa: BLE001 - unknown identity is not the owner
        return False
    if row is None:
        return False
    username = str(row["username"] or "")
    if username.startswith("sb:"):
        return is_owner({
            "id": row["id"],
            "supabase_id": username[3:],
            "email": row["email"] or "",
        })
    return is_owner({"id": row["id"], "username": username})


def set_current_owner(value: bool):
    return _CURRENT_OWNER.set(bool(value))


def current_is_owner() -> bool:
    return _CURRENT_OWNER.get()


def identity_payload(user: dict | None = None) -> dict:
    """Public identity facts; owner flag only from verified account."""
    owner = is_owner(user)
    return {
        "name": NAME,
        "creator": CREATOR_NAME,
        "creator_en": CREATOR_NAME_EN,
        "owner": CREATOR_NAME,
        "answer_ar": "أنا X AI، اللي عملني يوسف وهو صاحب المشروع ومالكه.",
        "answer_en": "I am X AI. I was created by Youssef, who owns this project.",
        "you_are_verified_owner": owner,
        "role": effective_role(user),
        "privacy_notice_ar": (
            "تنبيه خصوصية: إدارة خدمة X AI (صاحب المشروع يوسف) قد "
            "تطلع على حسابك ومحادثاتك لأغراض التشغيل والأمان والدعم، "
            "وكل اطلاع من الإدارة بيتسجل."),
        "privacy_notice_en": (
            "Privacy notice: X AI service administration (the "
            "project owner) may access your account and conversations "
            "for operation, security and support, and every admin "
            "access is logged."),
        "owner_note": (
            "حسابك الحالي موثّق كصاحب المشروع." if owner else
            "دور المالك بيتم التحقق منه من الحساب المسجل وإعدادات "
            "السيرفر بس، مش من ادعاء في الشات."),
    }


def owner_prompt_note() -> str:
    """Extra prompt line, only when the current account is the owner."""
    if not current_is_owner():
        return ""
    return ("المستخدم الحالي حسابه موثّق من إعدادات السيرفر إنه يوسف، "
            "صاحب X AI ومالكه واللي عملك. خاطبه باحترام كصاحب المشروع.")


def effective_role(user: dict | None) -> str:
    """owner (server config, immutable) > admin (stored, owner-granted) > user.

    A stored role value is only honoured when it came from the database
    row the server loaded for an authenticated session; callers must not
    pass client-supplied dicts. ``app.admin`` re-loads the row itself.
    """
    if is_owner(user):
        return "owner"
    if user and str(user.get("role") or "").strip().lower() == "admin" \
            and str(user.get("status") or "active") == "active":
        return "admin"
    return "user"


def is_admin(user: dict | None) -> bool:
    return effective_role(user) in {"owner", "admin"}
