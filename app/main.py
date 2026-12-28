from contextlib import asynccontextmanager

from fastapi import Depends, FastAPI, File, Form, HTTPException, Query, Request, UploadFile
from fastapi.responses import HTMLResponse, JSONResponse, Response, StreamingResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field, field_validator
from pathlib import Path
from . import streams
from .db import init_db, connect
from .memory import add_memory, delete_memory, edit_memory, recent_memories, retrieve_memories, search_memories
from . import base_layer, lessons, lessons_text, prompt_assembly, user_context
from .memory import status as memory_status
from . import config, keys, llm, provider_settings, providers
from .llm import chat_with_provider
from .agent import approvals as approvals_store
from .agent import jobs as jobs_store
from .agent import recovery as recovery_store
from .agent.orchestrator import AWAITING, COMPLETED, FAILED, QUEUED, RUNNING, Orchestrator, TaskStateError
from .agent.worker import TaskWorker
from .agent.policy import ALLOW, DENY, REQUIRE_APPROVAL
from .security import LoopbackOnlyMiddleware, PairingAuthMiddleware, RedactResponsesMiddleware
from .services import audit, integrity
from .services.secrets import redact
from .tools.executor import ExecutionRequest, ToolExecutor
from .tools.base import RISK_CONFIRM, ToolError
from .tools import audit_log as tool_audit_log
from .tools.registry import build_default_registry

@asynccontextmanager
async def lifespan(_app: FastAPI):
    # Ephemeral free hosting (Render): restore durable state from
    # Supabase Storage before opening the local database.
    from . import snapshot as _snapshot

    _snapshot.restore_on_boot()
    init_db()
    # Refuse to serve on a log that does not verify: writing new rows on top of
    # an altered history would make the alteration look legitimate.
    integrity.enforce()
    approvals_store.expire_stale()
    # A reply that was mid-stream when the process stopped is marked partial, so
    # no client waits for an end event that will never come.
    streams.reconcile()
    # A task that stopped between two steps goes back in the queue; one that
    # stopped with a step in flight stays interrupted for a person to decide.
    recovery_store.requeue_orphans()
    if config.WORKER_ENABLED:
        WORKER.start()
    try:
        import os as _os

        if _os.getenv("XAI_DISABLE_VOICE_PREWARM") != "1":
            from . import voice as _voice

            _voice.prewarm_common_phrases_async()
    except Exception:  # noqa: BLE001 - voice warm-up never blocks boot
        pass
    _snap_task = None
    if _snapshot.enabled():
        import asyncio as _asyncio

        _snap_task = _asyncio.create_task(_snapshot.snapshot_loop())
    try:
        yield
    finally:
        if _snap_task is not None:
            _snap_task.cancel()
        # Final snapshot on graceful shutdown (Render sleep sends SIGTERM).
        _snapshot.upload_now()
        await WORKER.stop()


async def _set_user_context(request: Request):
    """Resolve the account (public mode) into the request context.

    Local single-owner mode has no account: the user is None and every
    owner-scoped query matches the local owner's NULL rows, as before.
    """
    from .tools.sandbox import set_workspace_user
    from .users import set_current_user, user_from_request

    user = user_from_request(request)
    if user is None:
        # Supabase session: verify the JWT with Supabase, then map it to a
        # local shadow account so every existing isolation rule applies.
        user = _supabase_shadow_user(request)
    set_current_user(user["id"] if user else None)
    set_workspace_user(user["id"] if user else None)
    from . import identity as _identity

    # Owner role comes only from the authenticated account matching
    # server config (OWNER_EMAILS / OWNER_USER_IDS), never from chat text.
    _identity.set_current_owner(_identity.is_owner(user))
    if user:
        from . import usage as _usage
        _usage.record(user["id"], request.method, request.url.path)
    return user


def _supabase_shadow_user(request: Request) -> dict | None:
    """Cached Supabase JWT -> shadow user (see app.users)."""
    from .users import supabase_shadow_user

    return supabase_shadow_user(request)

app = FastAPI(title="X AI", version="0.2.0", lifespan=lifespan,
              dependencies=[Depends(_set_user_context)])
# No authentication yet: refuse anything that did not arrive on loopback.
app.add_middleware(LoopbackOnlyMiddleware)
app.add_middleware(PairingAuthMiddleware)
app.add_middleware(RedactResponsesMiddleware)
BASE = Path(__file__).resolve().parent.parent
app.mount("/static", StaticFiles(directory=BASE / "static"), name="static")

async def chat(messages):
    """The endpoint's chat call: the reply and the provider that produced it.

    It is a module-level name on purpose, so a test can replace it with a
    provider that fails and check that nothing about the failure leaks out.
    """
    return await chat_with_provider(messages)



# A message that corrects the agent is a lesson, and the user is the authority on
# it: this is the one capture path that promotes straight to a rule. The phrases
# are explicit on purpose, so ordinary speech is not mistaken for a correction.
CORRECTION_MARKERS = (
    "لأ مش كده",
    "لا مش كده",
    "ده غلط",
    "دا غلط",
    "ده مش صح",
    "مش دا اللي قصدته",
    "مش ده اللي قصدته",
    "مش دا اللي انا قصده",
    "that's wrong",
    "thats wrong",
    "not what i meant",
    "you got it wrong",
)


def _current_user_id():
    from .users import current_user_id

    return current_user_id()


def _rate_limited(retry_after: int):
    return JSONResponse(
        {"detail": "محاولات كتير، استنى شوية وحاول تاني",
         "retry_after_seconds": int(retry_after)},
        status_code=429,
        headers={"retry-after": str(int(retry_after))},
    )


def _client_key(request: Request) -> str:
    from . import auth

    return auth.client_identity(request)


def _public_rate_limit(kind: str, request: Request):
    """Bound expensive endpoints per account on the public server.

    Local single-owner mode is the owner on their own machine and is
    not limited. Returns a 429 response, or None to proceed.
    """
    if config.AUTH_MODE != "public":
        return None
    from . import rate_limit

    identity = str(_current_user_id() or _client_key(request))
    retry = rate_limit.check_and_record(kind, identity)
    return _rate_limited(retry) if retry else None


def _owner_or_local(request: Request | None = None) -> None:
    """Server-wide settings: verified owner, or local single-owner mode.

    The old check (any signed-in uid -> 403) also locked the verified
    owner out of provider settings on the public server.
    """
    from . import identity as _identity

    if _current_user_id() is None:
        if config.AUTH_MODE == "public":
            raise HTTPException(401, "سجل دخول الأول.")
        return
    if _identity.current_is_owner():
        return
    raise HTTPException(403, "إعدادات المزود لصاحب السيرفر بس")


def _decided_by() -> str:
    """Approval actor from the authenticated session, never the client."""
    uid = _current_user_id()
    return f"user:{uid}" if uid is not None else "local-owner"


def _owner_only_public() -> None:
    """Audit/prompt internals: owner-only on the public server.

    Local single-owner mode (no account, not public) keeps working as
    before; a regular/guest public account gets 403 instead of other
    people's tool arguments, audit detail or the exact system prompt.
    """
    if config.AUTH_MODE != "public":
        return
    from . import identity as _identity

    if not _identity.current_is_owner():
        raise HTTPException(403, "owner only")


async def _read_upload_limited(file: UploadFile, max_bytes: int) -> bytes:
    """Read an upload with the cap enforced while streaming.

    ``await file.read()`` first and checking the size afterwards lets
    one request allocate unbounded memory; here the read stops as
    soon as the cap is crossed.
    """
    chunks: list[bytes] = []
    total = 0
    while True:
        chunk = await file.read(1024 * 1024)
        if not chunk:
            break
        total += len(chunk)
        if total > max_bytes:
            raise HTTPException(
                413, f"الملف أكبر من الحد المسموح ({max_bytes // (1024 * 1024)}MB)")
        chunks.append(chunk)
    return b"".join(chunks)


def _looks_like_correction(text: str) -> bool:
    low = (text or "").lower()
    return any(marker in low for marker in CORRECTION_MARKERS)


def _capture_correction(message: str, history_messages: list[dict], conversation_id: int) -> None:
    """Write the correction down as a confirmed lesson. Never raises."""
    previous = next(
        (str(m.get("content") or "") for m in reversed(history_messages) if m.get("role") == "assistant"),
        "",
    )
    trigger, correct = lessons_text.user_correction(message[:200])
    lessons.safe_capture(
        trigger[:200],
        correct,
        wrong=previous[:200],
        source_kind="user_correction",
        source_ref=f"conversation:{conversation_id}",
        confirmed=True,
    )


class ChatInput(BaseModel):
    message: str = Field(min_length=1, max_length=12000)
    conversation_id: int | None = None
    continue_latest: bool = False

class ConversationRenameInput(BaseModel):
    title: str = Field(min_length=1, max_length=120)

class MemoryInput(BaseModel):
    content: str = Field(min_length=1, max_length=4000)
    kind: str = Field(default="note", max_length=40)
    tags: str = Field(default="", max_length=200)


class MemoryEdit(BaseModel):
    content: str | None = Field(default=None, max_length=4000)
    kind: str | None = Field(default=None, max_length=40)
    tags: str | None = Field(default=None, max_length=200)

@app.get("/", response_class=HTMLResponse)
def home():
    return (BASE / "static" / "index.html").read_text(encoding="utf-8")

@app.get("/api/health")
def health():
    """A liveness answer. A key is reported by whether it exists, never by value."""
    from . import config as _config

    from . import supabase_client

    supa = supabase_client.status()
    if _config.AUTH_MODE == "public":
        from . import snapshot as _snapshot

        return {"status": "ok", "app": "X AI", "version": "7.10", "creator": "يوسف", "owner": "يوسف",
                "supabase_configured": supa["configured"],
                "persistence": _snapshot.status()}
    configured = [name for name in providers.KEYED if keys.get_key(name)]
    return {"status": "ok", "app": "X AI", "version": "7.10", "creator": "يوسف", "owner": "يوسف", "provider": provider_settings.choice(),
            "cloud_key_configured": bool(configured),
            "cloud_providers_with_keys": configured,
            "supabase_configured": supa["configured"]}

@app.get("/api/ready")
def ready():
    """Readiness: DB writable and model layer configured, without secrets."""
    try:
        with connect() as c:
            c.execute("SELECT 1").fetchone()
        db_ok=True
    except Exception:
        db_ok=False
    chain=[]
    try:
        chain=[p.get("name") if isinstance(p,dict) else str(p) for p in providers.chain()]
    except Exception:
        chain=[]
    return {"ready": db_ok, "app":"X AI", "version":"7.10", "db_ok":db_ok,
            "model_chain":chain, "external_keyless_enabled":providers.keyless_enabled()}

class UserInput(BaseModel):
    display_name: str | None = Field(default=None, max_length=60)
    age: int | None = Field(default=None, ge=5, le=120)
    # An email (Supabase mode) or a local username, up to a full address.
    username: str = Field(min_length=3, max_length=254)
    password: str = Field(min_length=8, max_length=200)


def _supabase_auth(action: str, body: UserInput):
    """Register/login through Supabase when configured and given an email.

    Returns None when this is not a Supabase login, so local accounts keep
    working exactly as before.
    """
    from . import supabase_client

    if "@" not in body.username or not supabase_client.load_config().configured:
        return None
    try:
        client = supabase_client.client()
        result = (client.sign_up if action == "register" else client.sign_in)(
            body.username.strip(), body.password)
    except supabase_client.SupabaseError as exc:
        raise HTTPException(exc.status, exc.message)
    result["username"] = result.get("email") or body.username.strip()
    from . import identity as _identity
    result["is_owner"] = _identity.is_owner(result)
    return result


@app.post("/api/users/register")
def users_register(body: UserInput, request: Request):
    from . import rate_limit, users as users_store

    retry = rate_limit.check_and_record("register", _client_key(request))
    if retry:
        return _rate_limited(retry)
    supa = _supabase_auth("register", body)
    if supa is not None:
        return supa
    try:
        return users_store.register(body.username, body.password,
                                    body.display_name or "", body.age)
    except ValueError as exc:
        raise HTTPException(400, str(exc))


class GuestInput(BaseModel):
    name: str = Field(min_length=2, max_length=60)
    age: int = Field(ge=5, le=120)


@app.post("/api/users/guest")
def users_guest(body: GuestInput, request: Request):
    """Android first launch: name + age -> guest account + session token."""
    from . import rate_limit, users as users_store

    retry = rate_limit.check_and_record("guest", _client_key(request))
    if retry:
        return _rate_limited(retry)

    try:
        return users_store.guest(body.name, body.age)
    except ValueError as exc:
        raise HTTPException(400, str(exc))


@app.post("/api/users/login")
def users_login(body: UserInput, request: Request):
    from . import rate_limit, users as users_store

    client = _client_key(request)
    account = f"{client}\0{(body.username or '').strip().lower()}"
    retry = max(rate_limit.retry_after("login_failure_account", account),
                rate_limit.retry_after("login_failure_client", client))
    if retry:
        return _rate_limited(retry)

    def _failed():
        rate_limit.record("login_failure_account", account)
        rate_limit.record("login_failure_client", client)

    try:
        supa = _supabase_auth("login", body)
    except HTTPException:
        _failed()
        raise
    if supa is not None:
        rate_limit.clear("login_failure_account", account)
        return supa
    try:
        result = users_store.login(body.username, body.password)
    except users_store.AccountDisabled as exc:
        raise HTTPException(403, str(exc))
    if result is None:
        _failed()
        raise HTTPException(401, "اسم المستخدم أو كلمة المرور غلط")
    rate_limit.clear("login_failure_account", account)
    return result


@app.post("/api/users/logout")
def users_logout(request: Request):
    from . import users as users_store

    return {"logged_out": users_store.logout(users_store.token_from_request(request))}


@app.get("/api/users/me")
def users_me(request: Request):
    from . import identity as _identity
    from . import users as users_store

    user = users_store.user_from_request(request) or _supabase_shadow_user(request)
    if user is None:
        raise HTTPException(401, "login required")
    return {**user, "is_owner": _identity.is_owner(user),
            "effective_role": _identity.effective_role(user)}


@app.get("/api/identity")
def identity(request: Request):
    """Who X AI is and who made it; owner flag only for a verified account."""
    from . import identity as _identity
    from . import users as users_store

    user = users_store.user_from_request(request) or _supabase_shadow_user(request)
    return _identity.identity_payload(user)


# --- Owner Admin Dashboard (server-verified roles; else 403 + audit) --
def _admin_actor_or_403(request: Request, *, owner_only: bool = False) -> dict:
    from . import admin as admin_store
    from . import users as users_store

    user = users_store.user_from_request(request) or _supabase_shadow_user(request)
    try:
        if owner_only:
            return admin_store.require_owner(user)
        return admin_store.require_admin(user)
    except (admin_store.NotOwner, admin_store.NotAdmin):
        # Direct-API attempts by regular/anonymous users are refused AND
        # recorded as a security event for the owner.
        client = request.client.host if request.client else ""
        from . import rate_limit as _rl

        if not _rl.check_and_record("admin_refused_audit", client or "unknown"):
            admin_store.audit_refused(user, request.url.path, client)
        raise HTTPException(403, "owner/admin only")


def _admin_call(fn):
    from . import admin as admin_store
    from . import supabase_client

    try:
        return fn()
    except LookupError as exc:
        raise HTTPException(404, str(exc))
    except (admin_store.ForbiddenAction, admin_store.NotOwner,
            admin_store.NotAdmin) as exc:
        raise HTTPException(403, str(exc))
    except ValueError as exc:
        raise HTTPException(400, str(exc))
    except supabase_client.SupabaseNotConfigured as exc:
        raise HTTPException(503, str(exc))
    except supabase_client.SupabaseError as exc:
        raise HTTPException(exc.status, exc.message)


@app.get("/api/admin/overview")
def admin_overview(request: Request):
    from . import admin as admin_store

    actor = _admin_actor_or_403(request)
    return _admin_call(lambda: admin_store.overview(actor))


@app.get("/api/admin/users")
def admin_users(request: Request, q: str = Query("", max_length=200), page: int = 1,
                per_page: int = 50, sort: str = "created_at",
                role: str = "", status: str = "", source: str = "local"):
    from . import admin as admin_store

    actor = _admin_actor_or_403(request)
    if source == "supabase":
        return _admin_call(lambda: admin_store.supabase_users(
            actor, page=page, per_page=per_page))
    return _admin_call(lambda: admin_store.list_users(
        actor, q=q, page=page, per_page=per_page, sort=sort,
        role=role, status=status))


@app.get("/api/admin/users/{user_id}")
def admin_user_detail(user_id: str, request: Request):
    from . import admin as admin_store

    actor = _admin_actor_or_403(request)
    if not user_id.isdigit():
        raise HTTPException(404, "user not found")
    return _admin_call(lambda: admin_store.user_detail(actor, int(user_id)))


class AdminRoleInput(BaseModel):
    role: str


class AdminStatusInput(BaseModel):
    status: str


@app.post("/api/admin/users/{user_id}/role")
def admin_set_role(user_id: str, body: AdminRoleInput, request: Request):
    """Owner only: grant/revoke admin. Owner role is config-fixed."""
    from . import admin as admin_store

    actor = _admin_actor_or_403(request, owner_only=True)
    if not user_id.isdigit():
        raise HTTPException(404, "user not found")
    return _admin_call(lambda: admin_store.set_role(
        actor, int(user_id), body.role))


@app.post("/api/admin/users/{user_id}/status")
def admin_set_status(user_id: str, body: AdminStatusInput, request: Request):
    from . import admin as admin_store

    actor = _admin_actor_or_403(request)
    if not user_id.isdigit():
        raise HTTPException(404, "user not found")
    return _admin_call(lambda: admin_store.set_status(
        actor, int(user_id), body.status))


@app.post("/api/admin/users/{user_id}/revoke-sessions")
def admin_revoke_sessions(user_id: str, request: Request):
    from . import admin as admin_store

    actor = _admin_actor_or_403(request)
    if not user_id.isdigit():
        raise HTTPException(404, "user not found")
    return _admin_call(lambda: admin_store.revoke_sessions(
        actor, int(user_id)))


@app.get("/api/admin/users/{user_id}/conversations")
def admin_user_conversations(user_id: str, request: Request,
                             q: str = Query("", max_length=200),
                             page: int = 1, per_page: int = 50,
                             source: str = "local"):
    from . import admin as admin_store

    actor = _admin_actor_or_403(request)
    if source == "supabase":
        return _admin_call(lambda: admin_store.supabase_user_conversations(
            actor, user_id, page=page, per_page=per_page))
    if not user_id.isdigit():
        raise HTTPException(404, "user not found")
    return _admin_call(lambda: admin_store.user_conversations(
        actor, int(user_id), q=q, page=page, per_page=per_page))


@app.get("/api/admin/conversations/{conversation_id}/messages")
def admin_conversation_messages(conversation_id: str, request: Request,
                                page: int = 1, per_page: int = 100,
                                reason: str = "", source: str = "local"):
    from . import admin as admin_store

    actor = _admin_actor_or_403(request)
    if source == "supabase":
        return _admin_call(lambda: admin_store.supabase_conversation_messages(
            actor, conversation_id, page=page, per_page=per_page,
            reason=reason))
    if not conversation_id.isdigit():
        raise HTTPException(404, "conversation not found")
    return _admin_call(lambda: admin_store.conversation_messages(
        actor, int(conversation_id), page=page, per_page=per_page,
        reason=reason))


@app.get("/api/admin/audit")
def admin_audit(request: Request, page: int = 1, per_page: int = 50,
                q: str = Query("", max_length=200)):
    """Owner only: the audit log itself (admins cannot read it)."""
    from . import admin as admin_store

    actor = _admin_actor_or_403(request, owner_only=True)
    return _admin_call(lambda: admin_store.audit_log(
        actor, page=page, per_page=per_page, q=q))


@app.get("/api/admin/alerts")
def admin_alerts(request: Request, limit: int = 50):
    """Owner only: security alerts."""
    from . import admin as admin_store

    actor = _admin_actor_or_403(request, owner_only=True)
    return _admin_call(lambda: admin_store.security_alerts(
        actor, limit=limit))


@app.get("/api/privacy")
def privacy_policy():
    """Declared privacy policy: admin access authority + audit logging."""
    from . import admin as admin_store

    return {"privacy_notice_ar": admin_store.PRIVACY_NOTICE_AR,
            "privacy_notice_en": admin_store.PRIVACY_NOTICE_EN,
            "admin_access": "owner and owner-appointed admins, for "
                            "operation, security and support",
            "every_admin_access_logged": True,
            "message_content_requires_reason": True}


# --- Supabase (optional data layer; honest 503 when unconfigured) -----
class SupabaseRefreshInput(BaseModel):
    refresh_token: str = Field(min_length=1, max_length=2000)


def _supa_call(fn):
    from . import supabase_client

    try:
        return fn(supabase_client.client())
    except supabase_client.SupabaseNotConfigured as exc:
        raise HTTPException(503, str(exc))
    except supabase_client.SupabaseError as exc:
        raise HTTPException(exc.status, exc.message)


def _supa_token(request: Request) -> str:
    from .users import token_from_request

    token = token_from_request(request)
    if not token:
        raise HTTPException(401, "login required")
    return token


@app.get("/api/supabase/status")
def supabase_status():
    from . import supabase_client

    return supabase_client.status()


@app.post("/api/supabase/auth/refresh")
def supabase_refresh(body: SupabaseRefreshInput, request: Request):
    # Open in public mode (the refresh token is the credential), so it
    # carries its own per-client bound against guessing/amplification.
    from . import rate_limit

    retry = rate_limit.check_and_record("supabase_refresh", _client_key(request))
    if retry:
        return _rate_limited(retry)
    return _supa_call(lambda c: c.refresh(body.refresh_token))


@app.post("/api/supabase/auth/logout")
def supabase_logout(request: Request):
    token = _supa_token(request)
    return {"logged_out": _supa_call(lambda c: c.logout(token))}


@app.get("/api/supabase/me")
def supabase_me(request: Request):
    token = _supa_token(request)
    return _supa_call(lambda c: c.user(token))


@app.post("/api/supabase/memories")
def supabase_save_memory(body: MemoryInput, request: Request):
    token = _supa_token(request)
    return _supa_call(lambda c: c.save_memory(
        c.user(token)["id"], body.content, token,
        kind=body.kind, tags=body.tags))


@app.get("/api/supabase/memories")
def supabase_search_memories(request: Request,
                             q: str = Query("", max_length=200)):
    token = _supa_token(request)
    return {"memories": _supa_call(lambda c: c.search_memories(q, token))}


@app.post("/api/supabase/files")
async def supabase_upload_file(request: Request, file: UploadFile = File(...)):
    limited = _public_rate_limit("file_upload", request)
    if limited is not None:
        return limited
    token = _supa_token(request)
    data = await _read_upload_limited(file, 50 * 1024 * 1024)
    return _supa_call(lambda c: c.upload_file(
        c.user(token)["id"], file.filename or "file", data, token,
        content_type=file.content_type or "application/octet-stream"))


@app.get("/api/supabase/files/signed-url")
def supabase_signed_url(request: Request,
                        path: str = Query(..., max_length=512)):
    token = _supa_token(request)

    def _own_signed_url(client):
        # Defense in depth: never sign another user's folder, even if
        # storage policies were misconfigured. RLS is the second layer.
        owner_id = str(client.user(token)["id"])
        if not path.startswith(owner_id + "/"):
            raise HTTPException(403, "الملف ده مش في مساحتك")
        return client.signed_url(path, token)

    return _supa_call(_own_signed_url)


@app.get("/pair")
def pair(request: Request, t: str = "", device: str = ""):
    """One-time pairing: a correct token mints a session for this device.

    Each device gets its own session row, labelled with the name it was paired
    with (or its user agent), so it can be ended on its own later. A wrong token
    counts against the caller; once the count crosses the limit the endpoint
    refuses before it even looks at the token, which is what stops a guessing
    loop. A correct token outside a lockout clears the count.
    """
    from fastapi.responses import JSONResponse as _JSON
    from fastapi.responses import Response as _Response

    from . import auth

    if not auth.lan_mode():
        raise HTTPException(status_code=404, detail="pairing is only used in lan mode")
    if not auth.token_configured():
        raise HTTPException(status_code=409, detail="no pairing token has been created")
    client = auth.client_identity(request)
    remaining = auth.lockout_remaining(client)
    if remaining:
        # Refuse before looking at the token: checking it first (the old
        # order) let a guessing loop keep testing candidates forever,
        # lockout or not, and learn the moment one was right.
        return _JSON(
            {"detail": "too many attempts, wait and try again", "retry_after_seconds": remaining},
            status_code=429,
            headers={"retry-after": str(remaining)},
        )
    if not auth.check_token(t):
        auth.note_failure(client)
        remaining = auth.lockout_remaining(client)
        if remaining:
            return _JSON(
                {"detail": "too many attempts, wait and try again", "retry_after_seconds": remaining},
                status_code=429,
                headers={"retry-after": str(remaining)},
            )
        return _JSON({"detail": "the pairing token is not correct"}, status_code=401)
    auth.clear_failures(auth.client_identity(request))
    label = (device or request.headers.get("user-agent") or "").strip()[:120]
    response = _Response(status_code=200)
    response.headers["set-cookie"] = auth.session_cookie(t, device=label)
    response.headers["content-type"] = "text/html; charset=utf-8"
    response.body = (
        "<html><body dir=rtl style='font-family:sans-serif;padding:2rem'>"
        "<h3>تم ربط الجهاز</h3><p>ارجع للتطبيق. الجلسة صالحة لهذا الجهاز.</p></body></html>"
    ).encode("utf-8")
    return response


@app.get("/api/auth/status")
def auth_status(request: Request):
    from . import auth
    _owner_only_public()

    session = auth.read_session(request.cookies.get(auth.cookie_name()))
    return {
        "mode": "lan" if auth.lan_mode() else "loopback",
        "token_configured": auth.token_configured(),
        "paired": session is not None,
        "device": (session or {}).get("device"),
        "sessions": auth.active_session_count(),
        "lockout_seconds_left": auth.lockout_remaining(auth.client_identity(request)),
    }


@app.get("/api/auth/sessions")
def auth_sessions(request: Request):
    """Every device that holds a live session, and which one is asking."""
    _owner_only_public()
    from . import auth

    session = auth.read_session(request.cookies.get(auth.cookie_name()))
    return {
        "count": auth.active_session_count(),
        "current": (session or {}).get("id"),
        "sessions": auth.list_sessions(),
    }


@app.post("/api/auth/logout")
def auth_logout(request: Request):
    """End this device's session only."""
    from . import auth
    _owner_only_public()

    revoked = auth.revoke_current(request.cookies.get(auth.cookie_name()), actor="api")
    response = JSONResponse({"logged_out": bool(revoked)})
    response.delete_cookie(auth.cookie_name())
    return response


@app.post("/api/auth/logout-all")
def auth_logout_all(request: Request):
    """End every session on every device, including this one."""
    from . import auth
    _owner_only_public()

    revoked = auth.revoke_all(actor="api")
    response = JSONResponse({"revoked": revoked})
    response.delete_cookie(auth.cookie_name())
    return response


@app.get("/api/runtime/status")
def runtime_status():
    """The real state of every provider, and which one answered last.

    Each provider is probed with a short timeout and the result is cached for a
    few seconds, so watching this page cannot turn into load on a dead engine.
    A provider that was never configured is reported as "not configured" and is
    not contacted at all.
    """
    _owner_only_public()
    return llm.runtime_status()


@app.get("/api/conversations")
def conversations():
    # Ordered by the last message, not by when the conversation was created: a
    # conversation continued today belongs at the top, and the interface opens
    # the first one, so the newest created would open the wrong thread.
    with connect() as c:
        rows = c.execute(
            # Ordered by the highest message id, which is monotonic. A timestamp
            # ties when two messages land in the same second, and the newest
            # created conversation would then win over the one used last.
            "SELECT c.id, c.title, c.created_at,"
            " COALESCE(MAX(m.created_at), c.created_at) AS last_at,"
            " COALESCE(MAX(m.id), 0) AS last_message_id"
            " FROM conversations c LEFT JOIN messages m ON m.conversation_id = c.id"
            " WHERE c.user_id IS ?"
            " GROUP BY c.id, c.title, c.created_at"
            " ORDER BY last_message_id DESC, c.id DESC LIMIT 30",
            (_current_user_id(),),
        ).fetchall()
    return [dict(r) for r in rows]

def _owned_conversation_or_404(c, conversation_id: int):
    owner = c.execute(
        "SELECT user_id FROM conversations WHERE id=?", (conversation_id,)
    ).fetchone()
    if owner is None or owner["user_id"] != _current_user_id():
        raise HTTPException(404, "المحادثة غير موجودة")
    return owner


@app.patch("/api/conversations/{conversation_id}")
def rename_conversation(conversation_id: int, body: ConversationRenameInput):
    """Rename one of the caller's own conversations (never another user's)."""
    title = " ".join(body.title.split()).strip()
    if not title:
        raise HTTPException(400, "اكتب اسم للمحادثة")
    with connect() as c:
        _owned_conversation_or_404(c, conversation_id)
        c.execute(
            "UPDATE conversations SET title=? WHERE id=?",
            (title[:120], conversation_id),
        )
    return {"id": conversation_id, "title": title[:120]}


@app.delete("/api/conversations/{conversation_id}")
def delete_conversation(conversation_id: int):
    """Delete one of the caller's own conversations and everything in it.

    Messages, saved stream events/replies and the conversation row go
    together; another user's conversation is a 404, never a delete.
    """
    with connect() as c:
        _owned_conversation_or_404(c, conversation_id)
        c.execute("DELETE FROM messages WHERE conversation_id=?",
                  (conversation_id,))
        c.execute("DELETE FROM stream_events WHERE conversation_id=?",
                  (conversation_id,))
        c.execute("DELETE FROM stream_replies WHERE conversation_id=?",
                  (conversation_id,))
        c.execute("DELETE FROM conversations WHERE id=?",
                  (conversation_id,))
    return {"deleted": True, "id": conversation_id}


@app.get("/api/conversations/{conversation_id}")
def get_conversation(conversation_id: int):
    # The provider travels with a saved reply: a conversation reloaded tomorrow
    # must say which engine answered, not only a reply that is still on screen.
    with connect() as c:
        owner = c.execute(
            "SELECT user_id FROM conversations WHERE id=?", (conversation_id,)
        ).fetchone()
        if owner is None or owner["user_id"] != _current_user_id():
            raise HTTPException(404, "المحادثة غير موجودة")
        rows = c.execute(
            "SELECT role, content, provider, model, created_at FROM messages "
            "WHERE conversation_id=? ORDER BY id",
            (conversation_id,),
        ).fetchall()
    return [dict(r) for r in rows]


# ---------------------------------------------------------- chat tool routing
_CHAT_APPROVE_WORDS = {"وافق", "موافق", "نفذ", "نفّذ", "ايوه نفذ", "أيوه نفذ", "تمام نفذ"}
_CHAT_REJECT_WORDS = {"ارفض", "لأ متعملش", "لا متعملش", "الغي", "إلغي"}


_TOOL_LABELS_AR = {
    "project_build": "بناء مشروع/لعبة/تطبيق", "project_scaffold": "إنشاء مشروع",
    "workspace_zip": "ضغط ZIP", "project_verify": "اختبار مشروع",
    "csv_create": "عمل جدول CSV", "csv_summary": "تلخيص جدول",
    "image_poster": "عمل بوستر", "chart_svg": "رسم بياني",
    "text_video": "عمل فيديو محلي", "video_create": "عمل فيديو متحرك بموسيقى وترجمة", "video_slideshow": "تجميع فيديو من صور",
    "video_generate": "توليد فيديو بمزود (مفتاح/كريديت)",
    "reminder_create": "حفظ تذكير", "reminder_list": "عرض التذكيرات",
    "web_search": "بحث على النت", "web_fetch": "جلب صفحة ويب",
    "phone_command": "أمر لتليفونك", "shell_run": "تشغيل أمر شل",
    "code_test": "تشغيل اختبارات كود", "code_search": "بحث في الكود",
    "workspace_write": "كتابة ملف (ممكن يستبدل موجود)",
    "workspace_read": "قراءة ملف", "workspace_list": "عرض الملفات",
    "memory_save": "حفظ في الذاكرة", "memory_search": "بحث في الذاكرة",
    "media_info": "فحص ملف وسائط", "text_extract": "استخراج نص",
    "device_status": "فحص الأجهزة", "calculator": "حساب",
}


def _clean_preview(preview) -> str:
    """Human lines for an approval preview — never the raw JSON payload."""
    import json as _json

    data = preview
    if isinstance(preview, str):
        try:
            data = _json.loads(preview)
        except Exception:
            return " ".join(preview.split())[:400]
    if not isinstance(data, dict):
        return "خطوة حساسة مستنية موافقتك."
    effect = data.get("effect") if isinstance(data.get("effect"), dict) else {}
    args = effect.get("arguments") if isinstance(effect.get("arguments"), dict) else {}
    merged = {**args, **{k: v for k, v in effect.items() if k != "arguments"}}
    labels = {"action": "اللي هيحصل", "folder": "المجلد", "kind": "النوع",
              "title": "العنوان", "path": "الملف", "output": "الناتج",
              "name": "الاسم", "app": "التطبيق", "contact": "الشخص",
              "text": "النص", "command": "الأمر", "url": "الرابط",
              "prompt": "الوصف", "spec": "الوصف", "seconds": "الثواني",
              "note": "ملحوظة", "files": "الملفات", "overwrites": "هيستبدل موجود"}
    lines = []
    for key, value in merged.items():
        if key in ("package_zip", "plan") or value in (None, "", False, [], {}):
            continue
        if isinstance(value, list):
            value = f"{len(value)} ملف" if key == "files" else "، ".join(
                str(v) for v in value[:5])
        if isinstance(value, bool):
            value = "أيوه" if value else "لأ"
        if isinstance(value, (str, int, float)):
            lines.append(f"- {labels.get(key, key)}: {str(value)[:200]}")
        if len(lines) >= 6:
            break
    return "\n".join(lines) or "خطوة حساسة مستنية موافقتك."


def _format_tool_task(task: dict) -> str:
    """Turn an agent task into a clean chat answer with download files.

    Step outcomes are reported in plain Arabic (done/failed per step);
    tool payloads and approval previews are never dumped as raw JSON.
    """
    import json as _json
    from urllib.parse import quote as _quote

    if not task:
        return "معرفتش أنفذ الطلب ده دلوقتي."
    steps = [st for st in (task.get("steps") or []) if st.get("action") == "tool"]
    done_steps = [st for st in steps if st.get("status") == "done"]
    failed_steps = [st for st in steps if st.get("status") == "failed"]
    if task.get("status") == AWAITING:
        approval = approvals_store.pending_for_task(task["id"])
        tool = approval.get("tool") if approval else "أداة"
        label = _TOOL_LABELS_AR.get(tool, tool)
        lines = []
        if done_steps:
            lines.append(f"نفذت {len(done_steps)} خطوة خلاص ✅، ووقفت عند خطوة حساسة:")
        lines.append(f"دي خطوة حساسة ({label}) فمحتاجة موافقتك قبل ما أنفذها:")
        lines.append(_clean_preview((approval or {}).get("preview") or ""))
        lines.append("اكتب «وافق» عشان أنفذ، أو «ارفض» عشان ألغي.")
        return "\n".join(lines)
    if task.get("status") == "rejected":
        return "تمام، لغيت التنفيذ ومفيش حاجة اتعملت."
    if task.get("status") == FAILED and not done_steps:
        reason = task.get("error") or "خطأ غير معروف"
        return f"حاولت أنفذ بأدواتي بس وقفت: {reason}"
    if failed_steps and done_steps:
        lines = [f"خلصت {len(done_steps)} من {len(steps)} خطوات ✅ "
                 "وكملت بعد اللي وقع لأنه مش حساس:"]
    elif failed_steps:
        lines = ["معرفتش أنفذ الخطوات دي:"]
    else:
        lines = ["تمام، نفذت بأدواتي فعلًا ✅"]
    files = []
    for step in steps:
        tool = step.get("tool")
        label = _TOOL_LABELS_AR.get(tool, tool)
        if step.get("status") == "failed":
            lines.append(f"❌ {label}: {step.get('error') or 'وقعت'}")
            continue
        if step.get("status") != "done":
            continue
        raw = step.get("output")
        try:
            output = _json.loads(raw) if isinstance(raw, str) and raw[:1] in "{[" else raw
        except Exception:
            output = raw
        if isinstance(output, dict):
            if tool == "web_search":
                for item in output.get("results") or []:
                    lines.append(f"- {item.get('title')}\n  {item.get('url')}\n  {item.get('snippet')}")
                if not output.get("results"):
                    lines.append("البحث رجع من غير نتائج.")
            elif tool == "web_fetch":
                lines.append(str(output.get("text") or "")[:3000])
                lines.append(f"المصدر: {output.get('url')}")
            elif tool == "project_scaffold":
                checks = output.get("checks") or []
                lines.append(
                    f"✅ عملت المشروع {output.get('folder')} ({output.get('template')}) "
                    f"— {output.get('count')} ملف، فحوص "
                    f"{sum(1 for c in checks if c.get('ok'))}/{len(checks)} عدّت.")
                if output.get("entry"):
                    files.append(output["entry"])
            elif tool == "project_build":
                stages = " ← ".join(
                    f"{stage.get('stage')}{' ✅' if stage.get('ok') else ' ❌'}"
                    for stage in output.get("stages") or [])
                checks = (output.get("tests") or {}).get("checks") or []
                lines.append(
                    f"✅ بنيت المشروع {output.get('folder')} ({output.get('kind')}) "
                    f"متعدد الملفات: {output.get('count')} ملف.\n"
                    f"المراحل: {stages}\n"
                    f"الاختبارات: {sum(1 for c in checks if c.get('ok'))}/"
                    f"{len(checks)} عدّت ✅"
                    + (f"\nإصلاحات: {', '.join(output['repairs'])}"
                       if output.get("repairs") else "")
                    + f"\nالتشغيل: {output.get('run')}")
                if output.get("entry"):
                    files.append(output["entry"])
                if output.get("zip"):
                    files.append(output["zip"])
            elif tool == "workspace_zip":
                lines.append(
                    f"✅ ضغطت {output.get('path')} في {output.get('zip')} "
                    f"({output.get('zip_count')} ملف، "
                    f"{output.get('zip_bytes')} بايت، "
                    f"SHA-256: {str(output.get('zip_sha256'))[:16]}…)")
                if output.get("zip"):
                    files.append(output["zip"])
            elif tool == "project_verify":
                checks = output.get("checks") or []
                lines.append(
                    f"✅ اختبرت {output.get('path')}: "
                    f"{sum(1 for c in checks if c.get('ok'))}/{len(checks)} "
                    f"فحص عدّى" + (" ✅" if output.get("ok") else
                                   f" — وقع: {', '.join(output.get('failures') or [])}"))
            elif tool in ("text_video", "video_create", "video_slideshow", "video_generate"):
                detail = output.get("note") or output.get("kind") or ""
                lines.append(
                    f"✅ عملت الفيديو: {output.get('output')} "
                    f"({output.get('duration_seconds') or output.get('seconds')} ثانية، "
                    f"{output.get('bytes')} بايت)"
                    + (f"\n{detail}" if detail else ""))
                if output.get("captions"):
                    files.append(output["captions"])
                if output.get("output"):
                    files.append(output["output"])
            elif tool == "reminder_create":
                lines.append(f"✅ حفظت التذكير: {output.get('title')}"
                             + (" (كان محفوظ أصلًا)" if output.get("duplicate") else ""))
            elif tool == "reminder_list":
                rows = output.get("reminders") or []
                lines.extend([f"- {r.get('title')} {r.get('due') or ''}" for r in rows] or ["مفيش مهام أو تذكيرات محفوظة."])
            elif tool == "phone_command":
                lines.append("✅ بعت الأمر لتليفونك المقترن. لو محتاج تأكيد إرسال، هيقف لحد ما تأكد.")
            elif tool == "csv_create":
                lines.append(f"✅ عملت الجدول {output.get('path')}: "
                             f"{output.get('rows')} صف × {output.get('columns')} عمود.")
                files.append(output["path"])
            elif tool in ("image_poster", "chart_svg"):
                lines.append(f"✅ عملت الصورة {output.get('path')} "
                             f"({output.get('bytes')} بايت).")
                files.append(output["path"])
            elif output.get("path"):
                lines.append(f"✅ عملت الملف: {output['path']}")
                files.append(output["path"])
            else:
                from .agent.orchestrator import Orchestrator as _Orch
                lines.append(f"✅ {label}: {_Orch._render(output)}")
        elif output not in (None, ""):
            lines.append(f"✅ {label}: {str(output)[:500]}")
    for relative in dict.fromkeys(files):
        lines.append(f"تنزيل {relative}: /api/files/download?path={_quote(str(relative))}")
    return "\n".join(lines)


# How long chat waits for the phone to confirm an open-app command before
# answering honestly that it was sent but not confirmed yet.
_PHONE_OPEN_CONFIRM_SECONDS = 6.0


def _direct_open_app_route(message: str):
    """«افتح تيكتوك» goes straight to the paired phone, never to the model.

    The user's own explicit command is the confirmation for opening an app
    (a non-sensitive action); sending/typing still waits for confirmation.
    The reply states what actually happened: opened, failed, not paired,
    or sent-but-unconfirmed (permission may be off).
    """
    from .agent.planner import parse_open_app_command

    app = parse_open_app_command(message)
    if not app:
        return None
    from . import phone_control
    from .tools import practical
    from .tools.base import ToolError

    try:
        queued = practical.phone_command("open", app=app)
    except ToolError as exc:
        return {"answer": f"معرفتش أفتح {app}: {exc}",
                "tool": "phone_command",
                "task": {"status": "failed"}, "approval": None}
    user_id = str(_current_user_id() or "local")
    command_id = queued.get("command_id") or ""
    import time as _time

    deadline = _time.monotonic() + _PHONE_OPEN_CONFIRM_SECONDS
    status = phone_control.command_status(user_id, command_id) or {}
    while status.get("status") in ("pending", "delivered") \
            and _time.monotonic() < deadline:
        _time.sleep(0.25)
        status = phone_control.command_status(user_id, command_id) or {}
    state = status.get("status")
    if state == "done":
        answer = f"تمام ✅ فتحت {app} على تليفونك."
        task_status = "completed"
    elif state == "failed":
        detail = status.get("result") or "التليفون ما قدرش ينفذ الأمر"
        answer = f"حاولت أفتح {app} بس ما نفعش: {detail}"
        task_status = "failed"
    elif state == "expired":
        answer = (f"بعت أمر فتح {app} بس صلاحيته خلصت قبل ما التليفون "
                  "ينفذه. اتأكد إن إذن التحكم مفعّل واطلب تاني.")
        task_status = "failed"
    else:
        answer = (f"تمام، بعت أمر فتح {app} لتليفونك المقترن. لو ما فتحش "
                  "خلال ثواني، اتأكد إن إذن التحكم مفعّل من إعدادات أندرويد.")
        task_status = "completed"
    return {"answer": answer, "tool": "phone_command",
            "task": {"status": task_status, "command_id": command_id},
            "approval": None}


def _chat_tool_route(message: str):
    """Run actionable chat requests through Agent tools, not model refusal."""
    text = " ".join((message or "").strip().split())
    lowered = text.lower()
    if lowered in _CHAT_APPROVE_WORDS or lowered in _CHAT_REJECT_WORDS:
        pending = approvals_store.list_all(status="pending", limit=1)
        if not pending:
            return {"answer": "مفيش خطوة مستنية موافقتك دلوقتي.", "tool": None,
                    "task": None, "approval": None}
        approval = pending[0]
        decision = "approved" if lowered in _CHAT_APPROVE_WORDS else "rejected"
        updated, won = approvals_store.decide_once(
            approval["id"], decision, "chat-user", "chat approval")
        if not won:
            return {"answer": "الموافقة دي اتحسمت قبل كده.", "tool": approval.get("tool"),
                    "task": None, "approval": updated}
        task = ORCHESTRATOR.resume(updated["task_id"]) if updated.get("task_id") else None
        return {"answer": _format_tool_task(task), "tool": updated.get("tool"),
                "task": task, "approval": updated}
    # Direct phone commands («افتح التيكتوك») execute on the paired phone
    # at once; the model is never asked and cannot claim it has no tool.
    direct = _direct_open_app_route(text)
    if direct is not None:
        return direct
    # Honest computer/phone explanation, routed to the real device probe.
    if any(word in lowered for word in ("كمبيوتر خاص", "تليفون خاص", "عندك كمبيوتر", "عندك تليفون")):
        task = ORCHESTRATOR.run("عندك كمبيوتر وتليفون؟")
        answer = (
            "بصراحة: كمبيوتري هو سيرفر Railway اللي شغال عليه ومساحة عملي الدائمة عليه، "
            "وأقدر أبحث على النت وأعمل تطبيقات وألعاب وفيديوهات وملفات هناك. "
            "تليفوني مش جهاز منفصل؛ هو تليفونك المرافق لما تقرنه وتديني إذن التحكم. "
            "مفيش جهاز تاني مستخبي.\n" + _format_tool_task(task)
        )
        return {"answer": answer, "tool": "device_status", "task": task, "approval": None}
    from .agent.planner import BasicPlanner
    try:
        steps = BasicPlanner().plan(text)
    except Exception:
        return None
    tool_steps = [step for step in steps if step.action == "tool"]
    if not tool_steps:
        # A deterministic refusal (real video without an adult key) is the
        # answer itself; never let the model improvise around it.
        from .video_provider import NO_KEY_MESSAGE
        for step in steps:
            if step.action == "answer" and step.description == NO_KEY_MESSAGE:
                return {"answer": NO_KEY_MESSAGE, "tool": "video_generate",
                        "task": None, "approval": None}
        return None
    task = ORCHESTRATOR.run(text)
    approval = approvals_store.pending_for_task(task["id"]) if task else None
    return {"answer": _format_tool_task(task), "tool": tool_steps[0].tool,
            "task": task, "approval": approval}

@app.post("/api/chat")
async def send_chat(body: ChatInput, request: Request):
    limited = _public_rate_limit("chat", request)
    if limited is not None:
        return limited
    import time as _time

    _started = _time.monotonic()
    message = body.message.strip()
    if not message:
        raise HTTPException(400, "اكتب رسالة أولاً.")
    with connect() as c:
        cid = body.conversation_id
        if cid is None and body.continue_latest:
            row=c.execute("SELECT id FROM conversations WHERE user_id IS ? ORDER BY id DESC LIMIT 1",(_current_user_id(),)).fetchone()
            cid=row["id"] if row else None
        if cid is None:
            cur = c.execute(
                "INSERT INTO conversations(title, user_id) VALUES (?, ?)",
                (message[:45], _current_user_id()),
            )
            cid = cur.lastrowid
        else:
            owner = c.execute(
                "SELECT user_id FROM conversations WHERE id=?", (cid,)
            ).fetchone()
            if owner is None or owner["user_id"] != _current_user_id():
                raise HTTPException(404, "المحادثة غير موجودة")
        history = c.execute("SELECT role, content FROM messages WHERE conversation_id=? ORDER BY id DESC LIMIT 12", (cid,)).fetchall()
        c.execute("INSERT INTO messages(conversation_id, role, content) VALUES (?, 'user', ?)", (cid, message))
    history_messages = [{"role": r["role"], "content": r["content"]} for r in reversed(history)]
    # Deterministic fast path first: identity, arithmetic (calculator
    # tool) and saved-fact recall never wait on a model, and stated
    # facts are saved to long-term memory before anything else runs,
    # so a new conversation still knows them.
    from . import fast_path

    saved_facts = fast_path.capture_facts(message)
    fast = fast_path.fast_answer(message)
    if fast is None:
        ack = fast_path.fact_acknowledgement(message, saved_facts)
        if ack:
            fast = {"answer": ack, "tool": "memory_save"}
    if fast is not None:
        with connect() as c:
            c.execute(
                "INSERT INTO messages(conversation_id, role, content, provider, model) "
                "VALUES (?, 'assistant', ?, ?, ?)",
                (cid, fast["answer"], "deterministic", fast["tool"]),
            )
        return {
            "conversation_id": cid, "answer": fast["answer"],
            "provider": "deterministic", "model": fast["tool"],
            "fell_back": False, "notice": "", "tool": fast["tool"],
            "task_id": None, "task_status": None, "approval_id": None,
            "latency_ms": int((_time.monotonic() - _started) * 1000),
        }
    # Web access at the user's explicit request (search / read a link /
    # current-info question): real search or SSRF-safe fetch, grounded
    # answer with source links, formatted results if the model is down,
    # honest failure instead of invented current facts.
    from . import web_access

    web_intent = web_access.detect_web_intent(message)
    if web_intent is not None:
        import asyncio as _asyncio

        from .tools.base import ToolError as _ToolError

        try:
            web_result = await _asyncio.to_thread(
                web_access.run_web_intent, web_intent)
        except _ToolError as exc:
            answer = web_access.failure_answer(web_intent, exc)
            web_result = None
            provider_name, model_name = "deterministic", (
                "web_fetch" if web_intent["kind"] == "fetch" else "web_search")
        if web_result is not None:
            from .conversation_summary import summary_for as _summary_for

            assembled_web = prompt_assembly.assemble(
                message, history_messages, summary=_summary_for(cid))
            prompt_messages = [
                {"role": "system", "content": assembled_web["system"]},
                *web_access.grounded_messages(
                    assembled_web["messages"], message, web_result),
            ]
            try:
                result = await chat(prompt_messages)
                answer = result.text
                if "http" not in answer:
                    answer += "\n" + web_access.sources_suffix(
                        web_result["sources"])
                provider_name, model_name = result.provider, result.model
            except Exception:  # noqa: BLE001 - results are the fallback
                answer = web_result["fallback_answer"]
                provider_name, model_name = "deterministic", web_result["tool"]
        with connect() as c:
            c.execute(
                "INSERT INTO messages(conversation_id, role, content, provider, model) "
                "VALUES (?, 'assistant', ?, ?, ?)",
                (cid, answer, provider_name, model_name),
            )
        return {
            "conversation_id": cid, "answer": answer,
            "provider": provider_name, "model": model_name,
            "fell_back": provider_name == "deterministic",
            "notice": "", "tool": model_name if provider_name == "deterministic"
            else web_result["tool"] if web_result else model_name,
            "sources": web_result["sources"] if web_result else [],
            "task_id": None, "task_status": None, "approval_id": None,
            "latency_ms": int((_time.monotonic() - _started) * 1000),
        }
    # Tool/agent/phone work is blocking (and may wait seconds on the
    # phone); running it inline froze every other request on the loop.
    import asyncio as _asyncio

    routed = await _asyncio.to_thread(_chat_tool_route, message)
    if routed is not None:
        answer = routed["answer"]
        with connect() as c:
            c.execute(
                "INSERT INTO messages(conversation_id, role, content, provider, model) VALUES (?, 'assistant', ?, ?, ?)",
                (cid, answer, "agent-tools", routed.get("tool") or "approval"),
            )
        return {
            "conversation_id": cid, "answer": answer, "provider": "agent-tools",
            "model": routed.get("tool") or "approval", "fell_back": False,
            "notice": "", "tool": routed.get("tool"),
            "task_id": (routed.get("task") or {}).get("id"),
            "task_status": (routed.get("task") or {}).get("status"),
            "approval_id": (routed.get("approval") or {}).get("id"),
            "latency_ms": int((_time.monotonic() - _started) * 1000),
        }
    if _looks_like_correction(message):
        _capture_correction(message, history_messages, cid)
    # The prompt is assembled in a fixed order with a stated budget: base rules,
    # then what is known about the user, then lessons, then the conversation.
    # Lessons are advice only; the permission gate never reads them.
    # The system prompt travels as the head of the message list, exactly as it
    # does on the streaming path, so the provider layer sends one system prompt.
    from .conversation_summary import summary_for

    assembled = prompt_assembly.assemble(
        message, history_messages, summary=summary_for(cid)
    )
    prompt_messages = [{"role": "system", "content": assembled["system"]}, *assembled["messages"]]
    try:
        result = await chat(prompt_messages)
    except providers.ProviderUnavailable as e:
        # The failure text can carry a URL or an internal detail, so it goes to
        # the server log and the client gets one short, true Arabic sentence
        # saying what happened and what to do about it.
        print(f"provider error: {type(e).__name__}: {redact(e)}", flush=True)
        raise HTTPException(503, providers.user_message(e))
    except Exception as e:  # noqa: BLE001
        print(f"provider error: {type(e).__name__}: {redact(e)}", flush=True)
        raise HTTPException(503, providers.user_message(e))
    answer = result.text
    with connect() as c:
        c.execute(
            "INSERT INTO messages(conversation_id, role, content, provider, model) "
            "VALUES (?, 'assistant', ?, ?, ?)",
            (cid, answer, result.provider, result.model),
        )
    # Which provider answered is part of the answer: a fallback must be visible.
    # The prompt report travels with it, so the size of every section and its cap
    # can be checked from the client instead of being taken on trust.
    return {
        "conversation_id": cid,
        "answer": answer,
        "provider": result.provider,
        "model": result.model,
        "fell_back": result.fell_back,
        "notice": result.notice or "",
        "prompt_report": assembled["report"],
        "latency_ms": int((_time.monotonic() - _started) * 1000),
    }

class ProviderKeyInput(BaseModel):
    # A key is short and has no spaces. The limit is a guard against pasting a
    # whole file into the field, not a rule about any provider's format.
    provider: str = Field(min_length=1, max_length=40)
    key: str = Field(min_length=1, max_length=400)


class ProviderKeysInput(BaseModel):
    """Several keys at once, which is how the phone hands them over at start-up."""

    keys: dict[str, str] = Field(default_factory=dict)


class ProviderChoiceInput(BaseModel):
    choice: str | None = Field(default=None, max_length=40)
    models: dict[str, str] | None = None


class ProviderTestInput(BaseModel):
    provider: str = Field(min_length=1, max_length=40)
    key: str | None = Field(default=None, max_length=400)
    model: str | None = Field(default=None, max_length=120)


@app.get("/api/settings/providers")
def get_provider_settings():
    """Which provider answers, and the state of every key, without any key value.

    Owner-only on the public server: the snapshot carries key hints
    (last four) and probe results for the server's global keys.
    """
    _owner_only_public()
    snapshot = providers.status_snapshot()
    return {
        "choice": snapshot["choice"],
        "chain": snapshot["chain"],
        "notice": snapshot["notice"],
        "providers": snapshot["providers"],
        "choices": [
            {"name": provider_settings.AUTO, "label": "تلقائي: Cloudflare ثم المحلي ثم الخارجي المفعّل صراحة"},
            {"name": provider_settings.LOCAL, "label": "المحلي الأول"},
            {"name": providers.CLOUDFLARE, "label": providers.SPECS[providers.CLOUDFLARE].label},
            {"name": providers.GROQ, "label": providers.SPECS[providers.GROQ].label},
            {"name": providers.OPENROUTER, "label": providers.SPECS[providers.OPENROUTER].label},
            {"name": providers.OPENAI, "label": providers.SPECS[providers.OPENAI].label},
            {"name": providers.ANTHROPIC, "label": providers.SPECS[providers.ANTHROPIC].label},
            {"name": providers.GEMINI, "label": providers.SPECS[providers.GEMINI].label},
        ],
    }


@app.put("/api/settings/providers")
def put_provider_settings(body: ProviderChoiceInput):
    _owner_or_local()
    """Remember the choice and the model names. Neither is a secret."""
    try:
        state = provider_settings.update(choice_name=body.choice, models=body.models)
    except ValueError as exc:
        raise HTTPException(400, str(exc))
    # The cached health of a provider that was just re-pointed is not about the
    # provider it now names.
    providers.clear_health_cache()
    return {"choice": state.get("choice"), "models": state.get("models") or {}}


@app.post("/api/settings/keys")
def put_provider_key(body: ProviderKeyInput):
    _owner_or_local()
    """Keep one key. The response says it was stored; it never repeats it."""
    try:
        described = keys.set_key(body.provider, body.key)
    except keys.KeyError_ as exc:
        raise HTTPException(400, str(exc))
    providers.clear_health_cache()
    return {"saved": True, **described}


class GroqKeyInput(BaseModel):
    key: str = Field(min_length=1, max_length=400)


def _save_card_key(uid, name: str, value: str) -> dict:
    """Owner keys are server-wide; everyone else's stay private.

    The verified owner (identity.current_is_owner, from OWNER_EMAILS /
    OWNER_USER_IDS server config) writes the global key every user spends.
    A normal user writes only their own scoped key and can never replace
    the global one. Local single-owner mode (uid None) is the owner.
    """
    from . import identity as _identity
    if uid is None or _identity.current_is_owner():
        described = keys.set_key(name, value)
        return {**described, "scope": "global"}
    described = keys.set_user_key(uid, name, value)
    return {**described, "scope": "private"}


@app.get("/api/settings/groq-key")
def get_groq_key_status():
    """Whether a Groq key is saved for the caller; never the value."""
    uid = _current_user_id()
    if uid is None and config.AUTH_MODE == "public":
        raise HTTPException(401, "سجل دخول الأول.")
    described = keys.describe_user(uid, "groq") if uid is not None else keys.describe("groq")
    return {"saved": bool(described["present"]), "source": described["source"]}


@app.post("/api/settings/groq-key")
def put_groq_key(body: GroqKeyInput):
    """Save the caller's own Groq key from inside the app, effective at once.

    Public mode: only an authenticated registered user, and the key is scoped
    to that account. Local single-owner mode: the owner on their own machine.
    The response confirms saving and never repeats the key; nothing logs it.
    """
    uid = _current_user_id()
    if uid is None and config.AUTH_MODE == "public":
        raise HTTPException(401, "سجل دخول الأول.")
    try:
        described = _save_card_key(uid, "groq", body.key)
    except keys.KeyError_ as exc:
        raise HTTPException(400, str(exc))
    providers.clear_health_cache()
    return {"saved": True, "provider": "groq",
            "source": described["source"], "scope": described["scope"]}


class KeyCardInput(BaseModel):
    provider: str = Field(min_length=1, max_length=40)
    key: str = Field(min_length=1, max_length=2000)


@app.get("/api/settings/keys-card")
def get_keys_card():
    """Password-style key card state: labels and saved flags, never values."""
    uid = _current_user_id()
    if uid is None and config.AUTH_MODE == "public":
        raise HTTPException(401, "سجل دخول الأول.")
    fields = []
    for name, label, hint in keys.CARD_FIELDS:
        described = keys.describe_user(uid, name) if uid is not None else keys.describe(name)
        fields.append({"provider": name, "label": label, "hint": hint,
                       "saved": bool(described["present"]),
                       "source": described["source"],
                       "scope": "private" if described["source"] == "user" else "global"})
    from . import identity as _identity
    return {"fields": fields,
            "you_are_owner": bool(uid is None or _identity.current_is_owner()),
            "note": "مفتاح المالك بيشتغل للسيرفر كله وكل المستخدمين. "
                    "مفتاح أي مستخدم عادي خاص بيه بس ومش بيبدل مفتاح السيرفر."}


@app.post("/api/settings/keys-card")
def put_keys_card(body: KeyCardInput):
    """Save one card field encrypted for the caller; never echo it back."""
    uid = _current_user_id()
    if uid is None and config.AUTH_MODE == "public":
        raise HTTPException(401, "سجل دخول الأول.")
    allowed = {name for name, _, _ in keys.CARD_FIELDS}
    name = (body.provider or "").strip().lower()
    if name not in allowed:
        raise HTTPException(400, "الخانة دي مش متاحة.")
    try:
        described = _save_card_key(uid, name, body.key)
    except keys.KeyError_ as exc:
        raise HTTPException(400, str(exc))
    providers.clear_health_cache()
    return {"saved": True, "provider": name,
            "source": described["source"], "scope": described["scope"]}


@app.post("/api/settings/keys/bulk")
def put_provider_keys(body: ProviderKeysInput):
    _owner_or_local()
    """Keep several keys at once. One bad paste does not discard the others."""
    result = keys.set_many(body.keys)
    providers.clear_health_cache()
    return result


def _delete_scoped_key(provider: str) -> dict:
    """Delete a key in the caller's scope only.

    Verified owner (or local single-owner mode) deletes the global
    server key; a regular public account deletes only its own private
    key and can never remove the global one everyone spends.
    """
    uid = _current_user_id()
    if uid is None and config.AUTH_MODE == "public":
        raise HTTPException(401, "سجل دخول الأول.")
    from . import identity as _identity

    try:
        if uid is None or _identity.current_is_owner():
            described = keys.clear_key(provider)
            scope = "global"
        else:
            described = keys.clear_user_key(uid, provider)
            scope = "private"
    except keys.KeyError_ as exc:
        raise HTTPException(400, str(exc))
    providers.clear_health_cache()
    return {"deleted": True, "scope": scope, **described}


@app.delete("/api/settings/keys/{provider}")
def delete_provider_key(provider: str):
    return _delete_scoped_key(provider)


@app.delete("/api/settings/keys-card/{provider}")
def delete_keys_card_key(provider: str):
    name = (provider or "").strip().lower()
    if name not in {field for field, _, _ in keys.CARD_FIELDS}:
        raise HTTPException(400, "الخانة دي مش متاحة.")
    return _delete_scoped_key(name)


@app.delete("/api/settings/groq-key")
def delete_groq_key():
    return _delete_scoped_key("groq")


_PROVIDER_TEST_LOCK = __import__("threading").Lock()


@app.post("/api/settings/providers/test")
def test_provider(body: ProviderTestInput):
    _owner_or_local()
    """Try a key without saving it, and say in Arabic what happened.

    This is what the "اختبر" button calls: the user pastes a key, the app asks
    the provider's own /models with it, and the answer says whether the key, the
    network or the model name is the problem. A key that is only being tested is
    not stored anywhere.
    """
    name = (body.provider or "").strip().lower()
    if name not in providers.KEYED:
        raise HTTPException(400, "المزوّد ده مش سحابي.")
    # A test must not save anything: the old code persisted the model
    # name, and swapped the global key in place where a concurrent chat
    # (or a second test) could spend/restore the wrong key. Serialise
    # tests and restore key AND model exactly as they were.
    with _PROVIDER_TEST_LOCK:
        temporary = False
        previous = keys.get_key(name)
        previous_model = (provider_settings.snapshot().get("models") or {}).get(name)
        if body.key:
            try:
                keys.set_key(name, body.key)
            except keys.KeyError_ as exc:
                raise HTTPException(400, str(exc))
            temporary = True
        if body.model:
            provider_settings.update(models={name: body.model})
        try:
            state = providers.health(name, use_cache=False, explicit_probe=True)
        finally:
            if body.model:
                provider_settings.update(
                    models={name: previous_model or ""})
            if temporary:
                if previous:
                    keys.set_key(name, previous)
                else:
                    keys.clear_key(name)
    return {
        "provider": name,
        "label": providers.label_for(name),
        "ok": bool(state.get("ok")),
        "reason": state.get("reason") or "",
        "message": state.get("reason_ar") or "",
        "models": state.get("models") or [],
        "latency_ms": state.get("latency_ms"),
    }


class ChatStreamInput(ChatInput):
    # The last sequence number the client saw, so a reconnecting client is given
    # the events it missed before this request produces anything new.
    last_event_id: int = Field(default=0, ge=0)


SSE_HEADERS = {
    "cache-control": "no-cache, no-transform",
    "connection": "keep-alive",
    # Stops a proxy from buffering the stream into one lump.
    "x-accel-buffering": "no",
}


@app.post("/api/chat/stream")
async def send_chat_stream(body: ChatStreamInput, request: Request):
    """The chat reply as server-sent events, saved before each one is sent."""
    limited = _public_rate_limit("chat", request)
    if limited is not None:
        return limited
    message = body.message.strip()
    if not message:
        raise HTTPException(400, "اكتب رسالة أولاً.")
    if body.conversation_id is not None and not streams.conversation_owned(
            body.conversation_id):
        # Checked here, before the 200 stream starts: inside the
        # generator this could only surface as a broken stream.
        raise HTTPException(404, "المحادثة غير موجودة")
    cursor = body.last_event_id
    header_cursor = request.headers.get("last-event-id", "").strip()
    if header_cursor.isdigit():
        cursor = max(cursor, int(header_cursor))
    return StreamingResponse(
        streams.stream_reply(
            body.conversation_id,
            message,
            continue_latest=body.continue_latest,
            is_disconnected=request.is_disconnected,
            last_event_id=cursor,
        ),
        media_type="text/event-stream",
        headers=SSE_HEADERS,
    )


@app.get("/api/chat/stream/{conversation_id}")
def replay_chat_stream(conversation_id: int, request: Request, after: int = 0):
    """Everything a reconnecting client missed, from the saved events.

    `after` is the last sequence number the client saw. The `Last-Event-ID`
    header is honoured too, so a client that resumes the way the SSE standard
    describes does not need a query parameter.
    """
    if not streams.conversation_owned(conversation_id):
        raise HTTPException(404, "المحادثة غير موجودة")
    cursor = max(0, int(after or 0))
    header_cursor = request.headers.get("last-event-id", "").strip()
    if header_cursor.isdigit():
        cursor = max(cursor, int(header_cursor))
    frames = streams.replay(conversation_id, cursor)
    return StreamingResponse(iter(frames), media_type="text/event-stream", headers=SSE_HEADERS)


@app.get("/api/chat/stream/{conversation_id}/replies")
def chat_stream_replies(conversation_id: int):
    """How each streamed reply of a conversation ended: complete, partial or error."""
    if not streams.conversation_owned(conversation_id):
        raise HTTPException(404, "المحادثة غير موجودة")
    rows = streams.replies_for(conversation_id)
    return {"count": len(rows), "last_seq": streams.last_seq(conversation_id), "replies": rows}


@app.post("/api/memories")
def save_memory(body: MemoryInput):
    """Save a memory once. A near-duplicate returns the memory that already holds it."""
    result = add_memory(body.content, kind=body.kind, tags=body.tags)
    if result["saved"]:
        # The success body stays exactly what Phase 1 returned, so nothing that
        # already reads it has to change.
        return {"saved": True}
    return {
        "saved": False,
        "duplicate_of": result.get("duplicate_of"),
        "similarity": result.get("similarity"),
        "reason": result.get("reason"),
    }


@app.get("/api/memories")
def list_memories():
    rows = recent_memories(limit=100)
    return [dict(r) for r in rows]


@app.get("/api/memories/search")
def find_memories(q: str = "", limit: int = 20, kind: str | None = None, tag: str | None = None):
    """Ranked search over every memory, not only the newest hundred."""
    found = search_memories(q, limit=limit, kind=kind, tag=tag)
    return {"query": q, "engine": found["engine"], "count": found["count"], "results": found["results"]}


@app.get("/api/memories/status")
def memories_status():
    return memory_status()


@app.patch("/api/memories/{memory_id}")
def update_memory(memory_id: int, body: MemoryEdit):
    if body.content is not None and not body.content.strip():
        raise HTTPException(400, "محتوى الذاكرة ما ينفعش يكون فاضي")
    try:
        result = edit_memory(memory_id, content=body.content, kind=body.kind, tags=body.tags)
    except ValueError as exc:
        raise HTTPException(400, str(exc))
    if result is None:
        raise HTTPException(404, "الذاكرة غير موجودة")
    if not result.get("updated"):
        if result.get("duplicate_of"):
            raise HTTPException(
                409,
                f"الذاكرة دي قريبة من ذاكرة موجودة (#{result['duplicate_of']})، عدّلها أو احذفها الأول",
            )
        raise HTTPException(400, result.get("reason") or "مفيش تغيير")
    return {"updated": True, "memory": result["memory"]}


@app.delete("/api/memories/{memory_id}")
def delete_memory_route(memory_id: int):
    return {"deleted": delete_memory(memory_id)}


# ---------------------------------------------------------------------------
# Phase 2: tools, agent and the human approval gate
# ---------------------------------------------------------------------------

TOOL_REGISTRY = build_default_registry()
TOOL_EXECUTOR = ToolExecutor(TOOL_REGISTRY)
ORCHESTRATOR = Orchestrator(TOOL_REGISTRY, executor=TOOL_EXECUTOR)
# The worker runs queued tasks outside the request that asked for them. It is
# started by the lifespan above, on the same event loop that serves requests.
WORKER = TaskWorker(ORCHESTRATOR)

# The six states a person sees, in the words the interface uses. The internal
# status names stay as they are; this is the honest translation of them.
TASK_STATES = {
    QUEUED: "queued",
    "planning": "queued",
    RUNNING: "running",
    AWAITING: "awaiting_approval",
    COMPLETED: "done",
    FAILED: "failed",
    "rejected": "failed",
    "canceled": "canceled",
    "interrupted": "failed",
}


def _with_state(task: dict | None):
    """Add the state a person sees to a task, keeping the raw status too."""
    if task is None:
        return None
    task["state"] = TASK_STATES.get(task.get("status") or "", task.get("status") or "")
    return task


class AgentRunInput(BaseModel):
    goal: str = Field(min_length=1, max_length=4000)
    max_steps: int | None = Field(default=None, ge=1, le=50)
    project_id: int | None = None


class ToolRunInput(BaseModel):
    args: dict = Field(default_factory=dict)

    @field_validator("args")
    @classmethod
    def _args_bounded(cls, value):
        import json as _json

        if len(_json.dumps(value, ensure_ascii=False).encode()) > 65536:
            raise ValueError("args أكبر من الحد المسموح (64KB)")
        return value


class ApprovalDecision(BaseModel):
    note: str = Field(default="", max_length=1000)
    decided_by: str = Field(default="user", max_length=100)


@app.get("/api/tools")
def list_tools():
    return {"count": len(TOOL_REGISTRY.names()), "tools": TOOL_REGISTRY.describe()}


@app.post("/api/tools/{tool_name}/dry-run")
def dry_run_tool(tool_name: str, body: ToolRunInput):
    """Say exactly what a call would do, without doing any of it.

    A dry run never runs the tool, never writes an approval and never changes
    anything: it is the same preview the approval gate shows, produced by the
    same code path.
    """
    from . import identity as _identity

    result = TOOL_EXECUTOR.preview(ExecutionRequest(
        tool=tool_name, args=body.args, actor="api:dry-run",
        user_id=_current_user_id(), is_owner=_identity.current_is_owner()))
    if not result.get("ok"):
        status = 404 if str(result.get("error") or "").startswith("unknown tool") else 400
        raise HTTPException(status, result.get("error") or "فشل معاينة الأداة")
    return result


@app.get("/api/tools/audit")
def tool_audit(
    day: str | None = None,
    tool: str | None = None,
    decision: str | None = None,
    limit: int = 100,
):
    """What the tools actually did, for one day or for all of them.

    `day` is a UTC date (YYYY-MM-DD). The chain verdict says whether any row was
    deleted or edited after it was written.
    """
    _owner_only_public()
    entries = tool_audit_log.entries(day=day, tool=tool, decision=decision, limit=limit)
    ok, message = tool_audit_log.verify_chain()
    return {
        "count": len(entries),
        "day": day,
        "summary": tool_audit_log.summary(day),
        "chain": {"ok": ok, "message": message},
        "entries": entries,
    }


@app.post("/api/tools/{tool_name}/run")
def run_tool(tool_name: str, body: ToolRunInput, request: Request):
    limited = _public_rate_limit("tool_run", request)
    if limited is not None:
        return limited
    from . import identity as _identity

    result = TOOL_EXECUTOR.execute(ExecutionRequest(
        tool=tool_name, args=body.args, actor="api",
        user_id=_current_user_id(), is_owner=_identity.current_is_owner()))
    if result.decision == REQUIRE_APPROVAL and result.approval is not None:
        return JSONResponse(
            status_code=409,
            content={
                "detail": "الأداة دي محتاجة موافقة بشرية قبل ما تنفذ.",
                "approval": result.approval,
            },
        )
    if not result.ok:
        status = 404 if (result.error or "").startswith("unknown tool") else 400
        raise HTTPException(status, result.error or "فشل تنفيذ الأداة")
    return {"tool": tool_name, "ok": True, "decision": result.decision, "output": result.output}


@app.get("/api/approvals")
def list_approvals(status: str | None = None, limit: int = 50):
    approvals_store.expire_stale()
    items = approvals_store.list_all(status=status, limit=limit)
    return {"count": len(items), "approvals": items}


@app.post("/api/approvals/{approval_id}/approve")
def approve(approval_id: int, body: ApprovalDecision | None = None):
    body = body or ApprovalDecision()
    approval = approvals_store.get(approval_id)
    if approval is None or approval.get("user_id") != _current_user_id():
        raise HTTPException(404, "الموافقة غير موجودة")
    if approval["status"] != "pending":
        raise HTTPException(409, f"حالة الموافقة {approval['status']} ومش pending")
    if approval["expired"]:
        raise HTTPException(409, "الموافقة انتهت صلاحيتها")
    if approval["task_id"] is not None:
        owner_task = ORCHESTRATOR.get_task(approval["task_id"])
        if owner_task is None:
            raise HTTPException(409, "المهمة صاحبة الموافقة دي مش موجودة")
        if owner_task["status"] == "canceled":
            raise HTTPException(409, "المهمة اتلغت، فالموافقة دي مالهاش أثر")
    # Exactly one caller consumes the decision. A second approval of the same
    # approval finds it decided and does nothing: it must not hand the task to
    # the worker a second time.
    updated, won = approvals_store.decide_once(approval_id, "approved", _decided_by(), body.note)
    if not won:
        raise HTTPException(409, f"حالة الموافقة {(updated or {}).get('status')} ومش pending")
    job = None
    task = None
    if updated["task_id"] is None:
        # A standalone tool approval: one tool call with no task behind it. It is
        # queued for the worker, exactly as a step is, so this request returns
        # without running anything. The approval is still `approved` here: the
        # executor is what spends it, under the same atomic guard as always.
        job = jobs_store.enqueue(updated, actor=f"api:{_decided_by()}")
        updated = approvals_store.get(approval_id) or updated
    else:
        # The rest of the plan runs in the worker, not in this request: a slow
        # post-approval step must not hold the connection open. The task is
        # handed to the queue and comes back queued.
        task = ORCHESTRATOR.hand_off_after_approval(updated["task_id"])
        updated = approvals_store.get(approval_id) or updated
    return {"approval": updated, "executed": None, "job": job, "task": _with_state(task)}


@app.get("/api/tools/jobs")
def list_tool_jobs(status: str | None = None, limit: int = 50):
    """Every approved tool call the worker has queued, running or finished."""
    items = jobs_store.list_all(status=status, limit=limit)
    return {"count": len(items), "jobs": items}


@app.get("/api/tools/jobs/{job_id}")
def get_tool_job(job_id: int):
    """One approved tool call: queued, running, or finished with its result."""
    job = jobs_store.get(job_id)
    if job is None or job.get("user_id") != _current_user_id():
        raise HTTPException(404, "المهمة مش موجودة")
    return job


@app.post("/api/approvals/{approval_id}/reject")
def reject(approval_id: int, body: ApprovalDecision | None = None):
    body = body or ApprovalDecision()
    approval = approvals_store.get(approval_id)
    if approval is None or approval.get("user_id") != _current_user_id():
        raise HTTPException(404, "الموافقة غير موجودة")
    if approval["status"] != "pending":
        raise HTTPException(409, f"حالة الموافقة {approval['status']} ومش pending")
    updated, won = approvals_store.decide_once(approval_id, "rejected", _decided_by(), body.note)
    if not won:
        raise HTTPException(409, f"حالة الموافقة {(updated or {}).get('status')} ومش pending")
    task = None
    if updated["task_id"] is not None:
        # The rejection is recorded here; the task is advanced by the worker,
        # which is what marks the step rejected and the task with it. Nothing
        # about the tool can run: a rejected step never reaches the executor.
        task = ORCHESTRATOR.hand_off_after_approval(
            updated["task_id"], reason="approval rejected"
        )
    return {"approval": updated, "executed": None, "job": None, "task": _with_state(task)}


@app.post("/api/agent/run")
def agent_run(body: AgentRunInput, request: Request):
    """Queue the task and answer at once. The worker is what runs it.

    The response is the task as it is now: queued, with an id to follow. Nothing
    about the plan or the tools is decided here, and no tool runs inside this
    request, so the request cannot time out on work it does not own.
    """
    limited = _public_rate_limit("agent_run", request)
    if limited is not None:
        return limited
    try:
        return _with_state(ORCHESTRATOR.enqueue(body.goal, body.max_steps, project_id=body.project_id))
    except ValueError as exc:
        raise HTTPException(400, str(exc))


@app.post("/api/agent/multi-run")
def agent_multi_run(body: AgentRunInput, request: Request):
    """Queue a multi-agent goal: sub-goals separated by newlines/semicolons.

    Each sub-goal becomes a child task run by its own agent through the same
    planner, tools and approval gate; the parent task reports every child.
    Nothing runs inside this request.
    """
    limited = _public_rate_limit("agent_run", request)
    if limited is not None:
        return limited
    from .agent.multi import enqueue_multi

    try:
        return _with_state(enqueue_multi(ORCHESTRATOR, body.goal, body.max_steps, project_id=body.project_id))
    except ValueError as exc:
        raise HTTPException(400, str(exc))


# ------------------------------------------------------------- projects
class ProjectInput(BaseModel):
    name: str = Field(min_length=1, max_length=200)
    description: str = Field(default="", max_length=2000)


class ProjectEdit(BaseModel):
    name: str | None = Field(default=None, max_length=200)
    description: str | None = Field(default=None, max_length=2000)
    status: str | None = None


class MilestoneInput(BaseModel):
    title: str = Field(min_length=1, max_length=300)
    due: str = Field(default="", max_length=40)


class MilestoneEdit(BaseModel):
    status: str


MAX_ATTACHMENT_BYTES = 25 * 1024 * 1024


@app.get("/api/files/download")
def download_workspace_file(path: str = Query(..., max_length=512)):
    """Download one file from the caller's isolated workspace.

    The file is opened through the sandbox descriptor walk (no symlink
    at any component, checked at open time — not just at resolve time)
    and streamed from that descriptor.
    """
    import os as _os

    from .tools.sandbox import open_file, resolve_path, workspace_root

    try:
        target = resolve_path(path)
        root = workspace_root()
        relative = target.relative_to(root).as_posix()
        fd = open_file(root, relative, _os.O_RDONLY)
    except Exception:
        raise HTTPException(404, "الملف مش موجود")
    import stat as _stat

    stat = _os.fstat(fd)
    if not _stat.S_ISREG(stat.st_mode):
        _os.close(fd)
        raise HTTPException(404, "الملف مش موجود")

    def _chunks():
        try:
            while True:
                chunk = _os.read(fd, 1024 * 1024)
                if not chunk:
                    break
                yield chunk
        finally:
            _os.close(fd)

    return StreamingResponse(
        _chunks(), media_type="application/octet-stream",
        headers={
            "content-length": str(stat.st_size),
            "content-disposition": "attachment; filename=\"" + "".join(
                ch if ch.isascii() and (ch.isalnum() or ch in "._-") else "_"
                for ch in target.name) + "\"",
        })


_UPLOAD_LOCKS: dict[str, object] = {}


@app.post("/api/files/upload")
async def upload_attachment(request: Request, file: UploadFile = File(...)):
    """Store one chat attachment in the caller's isolated workspace.

    Public mode already requires a logged-in account in middleware; local
    mode is loopback-only. The file is saved under a generated name (the
    client's filename is only reported back), size-capped while streaming,
    and basic media metadata is returned. Visual/video content analysis is
    not claimed: the response says so plainly.
    """
    limited = _public_rate_limit("file_upload", request)
    if limited is not None:
        return limited
    import asyncio
    import os as _os
    import re
    import uuid

    from .tools.dev_media import media_info
    from .tools.sandbox import (
        open_file, workspace_quota_bytes, workspace_root,
        workspace_usage_bytes)

    original = (file.filename or "file").strip() or "file"
    safe = re.sub(r"[^A-Za-z0-9._-]+", "_", original)[-80:].strip("._") or "file"
    relative = f"uploads/{uuid.uuid4().hex[:12]}-{safe}"
    root = workspace_root()
    uploads = root / "uploads"
    if uploads.is_symlink():
        raise HTTPException(400, "مسار الرفع مش مسموح")
    uploads.mkdir(parents=True, exist_ok=True)
    if uploads.is_symlink():
        raise HTTPException(400, "مسار الرفع مش مسموح")
    target = root / relative
    # Serialize uploads per workspace: quota is checked against usage
    # measured before writing, so parallel uploads must not each pass
    # against the same stale usage and overshoot the quota together.
    lock = _UPLOAD_LOCKS.setdefault(str(root), asyncio.Lock())
    async with lock:
        quota = workspace_quota_bytes()
        usage_before = workspace_usage_bytes(root)
        size = 0
        try:
            fd = open_file(root, relative,
                           _os.O_WRONLY | _os.O_CREAT | _os.O_EXCL, 0o600)
        except Exception:
            raise HTTPException(400, "مسار الرفع مش مسموح")
        try:
            with _os.fdopen(fd, "wb") as out:
                while True:
                    chunk = await file.read(1024 * 1024)
                    if not chunk:
                        break
                    size += len(chunk)
                    if size > MAX_ATTACHMENT_BYTES:
                        raise HTTPException(
                            413, "الملف أكبر من الحد المسموح (25MB)")
                    if usage_before + size > quota:
                        raise HTTPException(
                            413,
                            "مساحة العمل مليانة؛ احذف ملفات قبل ما ترفع تاني")
                    out.write(chunk)
        except BaseException:
            target.unlink(missing_ok=True)
            raise
        if size == 0:
            target.unlink(missing_ok=True)
            raise HTTPException(400, "الملف فاضي")
    info = {}
    try:
        info = media_info(relative)
    except Exception:
        info = {}
    content_type = file.content_type or "application/octet-stream"
    kind = ("image" if content_type.startswith("image/")
            else "video" if content_type.startswith("video/")
            else "audio" if content_type.startswith("audio/") else "file")
    return {
        "name": original,
        "path": relative,
        "size": size,
        "content_type": content_type,
        "kind": kind,
        "info": info,
        "analysis_supported": False,
        "message": "المرفق اترفع واتحفظ في مساحتك. تحليل محتوى الصورة أو الفيديو "
                   "بصريًا لسه مش مفعّل، فأنا شايف اسم الملف ونوعه وحجمه وبياناته الأساسية بس.",
    }

@app.get("/api/voice/status")
def voice_status():
    from . import voice

    return voice.status()


@app.post("/api/voice/transcribe")
async def voice_transcribe(request: Request, file: UploadFile = File(...),
                           language: str = Query("ar", max_length=10)):
    from . import voice
    limited = _public_rate_limit("voice_transcribe", request)
    if limited is not None:
        return limited

    audio = await _read_upload_limited(file, voice.MAX_AUDIO_BYTES)
    import asyncio as _asyncio

    try:
        return await _asyncio.to_thread(
            voice.transcribe, audio, file.filename or "voice.webm",
            file.content_type or "audio/webm", language)
    except voice.VoiceUnavailable as exc:
        raise HTTPException(503, str(exc))
    except ValueError as exc:
        raise HTTPException(400, str(exc))


class SpeakInput(BaseModel):
    text: str = Field(min_length=1, max_length=2000)
    voice: str = Field(default="", max_length=60)
    use_personal_voice: bool = True
    use_owner_voice: bool | None = None
    preset: str | None = Field(default=None, max_length=30)
    rate_percent: float | None = Field(default=None, ge=-50, le=50)
    pitch_hz: float | None = Field(default=None, ge=-50, le=50)
    energy: float | None = Field(default=None, ge=0, le=100)


def _voice_response(info: dict):
    from fastapi.responses import Response

    return Response(
        content=info["audio"], media_type=info["media_type"],
        headers={
            "X-Voice-Provider": info["provider"],
            "X-Voice-Name": info["voice"],
            "X-Voice-Personal-Applied": str(info["personal_applied"]).lower(),
            "X-Voice-Owner-Applied": str(info["owner_applied"]).lower(),
            "X-Voice-Source": info["source"],
            "X-Voice-Preset": info["preset"],
            "X-Voice-Rate": info["rate"],
            "X-Voice-Pitch": info["pitch"],
            "X-Voice-Energy": str(info["energy"]),
        },
    )


@app.get("/api/voice/options")
def voice_options():
    """Arabic voice catalog (Egyptian first, male/female), presets for
    speed/pitch/energy, the caller's saved choice, and owner-voice state.
    Anyone may browse and preview; saving a choice is per-account."""
    from . import voice

    return voice.voice_options()


class VoiceSettingsInput(BaseModel):
    voice: str | None = Field(default=None, max_length=60)
    preset: str | None = Field(default=None, max_length=30)
    rate_percent: float | None = Field(default=None, ge=-50, le=50)
    pitch_hz: float | None = Field(default=None, ge=-50, le=50)
    energy: float | None = Field(default=None, ge=0, le=100)


@app.get("/api/voice/settings")
def voice_settings_get():
    """The caller's saved voice choice (or the default, unsaved)."""
    from . import voice

    return voice.voice_settings()


@app.put("/api/voice/settings")
@app.post("/api/voice/settings")
def voice_settings_save(body: VoiceSettingsInput):
    """Save the caller's own voice/speed/pitch/energy choice.

    This changes playback for this account only; it never records,
    replaces or disables the owner's global voice.
    """
    from . import voice

    try:
        return voice.save_voice_settings(
            voice=body.voice, preset=body.preset,
            rate_percent=body.rate_percent, pitch_hz=body.pitch_hz,
            energy=body.energy)
    except PermissionError as exc:
        raise HTTPException(401, str(exc))
    except ValueError as exc:
        raise HTTPException(400, str(exc))


@app.delete("/api/voice/settings")
def voice_settings_reset():
    """Drop the caller's saved choice; back to default/owner voice."""
    from . import voice

    try:
        return {"reset": voice.reset_voice_settings(),
                "settings": voice.voice_settings()}
    except PermissionError as exc:
        raise HTTPException(401, str(exc))


class VoicePreviewInput(BaseModel):
    voice: str = Field(default="", max_length=60)
    text: str = Field(default="", max_length=300)
    preset: str | None = Field(default=None, max_length=30)
    rate_percent: float | None = Field(default=None, ge=-50, le=50)
    pitch_hz: float | None = Field(default=None, ge=-50, le=50)
    energy: float | None = Field(default=None, ge=0, le=100)


@app.post("/api/voice/preview")
def voice_preview(body: VoicePreviewInput, request: Request):
    """Hear a candidate voice/settings exactly as chosen, saving nothing."""
    from . import voice
    limited = _public_rate_limit("voice_preview", request)
    if limited is not None:
        return limited

    try:
        info = voice.preview_voice(
            voice=body.voice, text=body.text, preset=body.preset,
            rate_percent=body.rate_percent, pitch_hz=body.pitch_hz,
            energy=body.energy)
    except voice.VoiceUnavailable as exc:
        raise HTTPException(503, str(exc))
    except ValueError as exc:
        raise HTTPException(400, str(exc))
    return _voice_response(info)


@app.post("/api/voice/speak")
def voice_speak(body: SpeakInput, request: Request):
    """Arabic server TTS (edge-tts, no key, no Google) as MP3.

    Explicit voice/settings win, then the caller's saved choice, then
    the owner's enabled global voice, then Egyptian Salma. Response
    headers name the provider/voice/settings that actually answered.
    """
    from . import voice
    limited = _public_rate_limit("voice_speak", request)
    if limited is not None:
        return limited

    try:
        info = voice.speak_with_info(
            body.text, body.voice, body.use_personal_voice,
            rate_percent=body.rate_percent, pitch_hz=body.pitch_hz,
            energy=body.energy, preset=body.preset,
            use_owner_voice=body.use_owner_voice)
    except voice.VoiceUnavailable as exc:
        raise HTTPException(503, str(exc))
    except ValueError as exc:
        raise HTTPException(400, str(exc))
    return _voice_response(info)


def _voice_owner_or_403(request: Request):
    """Only the verified owner manages the global voice; everyone 403.

    Local single-owner mode (no account, not public) is the owner on
    their own machine, as with the global provider keys. On the public
    server a regular/guest/anonymous caller can never record, replace,
    disable or delete the global voice.
    """
    from . import identity as _identity
    from . import users as users_store

    user = users_store.user_from_request(request) or _supabase_shadow_user(request)
    if _identity.is_owner(user):
        return user
    if user is None and config.AUTH_MODE != "public":
        return None
    raise HTTPException(
        403,
        "صوت X AI العام للمالك بس: المستخدم العادي ما يقدرش يسجل أو "
        "يبدل أو يوقف أو يحذف الصوت العام. تقدر تختار صوت جاهز "
        "وإعداداتك من خيارات الصوت لنفسك بس.")


@app.post("/api/voice/sample")
async def voice_sample_upload(request: Request,
                              file: UploadFile = File(...),
                              consent: str = Form(default="")):
    """OWNER ONLY: save the owner's sample as the global X AI voice.

    Regular users get 403 before anything is read or analysed. The
    sample is stored server-side outside every account workspace, is
    never published or downloadable, and only its measured tone
    (pitch/rate on an Egyptian voice) is applied for everyone.
    """
    _voice_owner_or_403(request)
    from . import voice

    agreed = consent.strip().lower() in {"true", "1", "yes", "موافق", "اوافق"}
    audio = await _read_upload_limited(file, voice.MAX_SAMPLE_BYTES)
    try:
        profile = voice.save_owner_sample(
            audio, file.filename or "sample.wav", consent=agreed)
    except PermissionError as exc:
        raise HTTPException(403, str(exc))
    except voice.VoiceUnavailable as exc:
        raise HTTPException(503, str(exc))
    except ValueError as exc:
        raise HTTPException(400, str(exc))
    return {"saved": True, "scope": "global", "profile": profile}


@app.get("/api/voice/profile")
def voice_profile_get():
    """Global owner-voice state. Details only for the owner; the sample
    itself is never returned to anyone."""
    from . import voice

    profile = voice.owner_voice_profile()
    if not profile:
        return {"exists": False, "enabled": False, "scope": "global",
                "owner_only": True,
                "can_manage": voice.can_manage_owner_voice(),
                "cloning": "approximation_only", "note": voice.CLONING_NOTE}
    return profile


class PersonalVoiceUseInput(BaseModel):
    enabled: bool


@app.post("/api/voice/profile/use")
def voice_profile_use(request: Request, body: PersonalVoiceUseInput):
    """OWNER ONLY: enable/disable the global owner voice (else 403)."""
    _voice_owner_or_403(request)
    from . import voice

    try:
        profile = voice.set_owner_voice_enabled(body.enabled)
    except PermissionError as exc:
        raise HTTPException(403, str(exc))
    if profile is None:
        raise HTTPException(404, "مفيش عينة صوت مالك محفوظة على السيرفر")
    return profile


@app.delete("/api/voice/profile")
def voice_profile_delete(request: Request):
    """OWNER ONLY: delete the global sample + profile for real (else 403)."""
    _voice_owner_or_403(request)
    from . import voice

    try:
        return {"deleted": voice.delete_owner_voice(), "scope": "global"}
    except PermissionError as exc:
        raise HTTPException(403, str(exc))


@app.get("/api/devices/status")
def devices_status():
    _owner_only_public()
    from .devices import environment_status

    return environment_status()


@app.get("/api/devices/check")
def devices_check(need: str = ""):
    _owner_only_public()
    from .devices import check_need

    return check_need(need)


# ---------------------------------------------------------- phone control
# Server half of docs/phone-control.md. The companion Android app is not
# built/verified here; these endpoints are the protocol it will speak.
class PhoneCommandInput(BaseModel):
    device_id: str = Field(max_length=80)
    type: str = Field(max_length=40)
    payload: dict = Field(default_factory=dict)


def _phone_user() -> str:
    return str(_current_user_id() or "local")


@app.post("/api/phone/pairing")
def phone_pairing(request: Request):
    from . import phone_control, rate_limit

    retry = rate_limit.check_and_record(
        "phone_pairing_create", f"{_client_key(request)}\0{_phone_user()}")
    if retry:
        return _rate_limited(retry)
    return phone_control.create_pairing(_phone_user())


@app.post("/api/phone/pair")
def phone_pair(body: dict, request: Request):
    from . import phone_control, rate_limit

    client = _client_key(request)
    retry = rate_limit.retry_after("phone_pair_failure", client)
    if retry:
        return _rate_limited(retry)
    try:
        result = phone_control.pair_device(
            str(body.get("code") or ""), str(body.get("name") or ""))
    except phone_control.PhoneControlError as exc:
        rate_limit.record("phone_pair_failure", client)
        raise HTTPException(400, str(exc))
    rate_limit.clear("phone_pair_failure", client)
    return result


@app.get("/api/phone/devices")
def phone_devices():
    from . import phone_control
    return {"devices": phone_control.list_devices(_phone_user())}


@app.delete("/api/phone/devices/{device_id}")
def phone_revoke(device_id: str):
    from . import phone_control
    phone_control.revoke_device(_phone_user(), device_id)
    return {"revoked": True}


@app.post("/api/phone/stop")
def phone_stop(body: dict):
    from . import phone_control
    return phone_control.set_killswitch(_phone_user(), bool(body.get("stopped", True)))


@app.post("/api/phone/commands")
def phone_enqueue(body: PhoneCommandInput, request: Request):
    """Queue a command for a paired physical phone OR the virtual phone.

    Targeting the virtual phone id routes to its persisted state model
    (permission-gated, no UI emulation claimed); any other id must be
    a paired physical device of this account, as before.
    """
    from . import phone_control, virtual_devices as vd

    limited = _public_rate_limit("phone_command", request)
    if limited is not None:
        return limited
    if body.device_id == vd.get_device(_phone_user(), "phone")["id"]:
        return _vd_call(lambda v: v.enqueue_virtual_phone(
            _phone_user(), body.type, body.payload))
    try:
        return phone_control.enqueue(_phone_user(), body.device_id, body.type, body.payload)
    except phone_control.PhoneControlError as exc:
        raise HTTPException(400, str(exc))


@app.get("/api/phone/commands/{command_id}")
def phone_command_status(command_id: str):
    """Follow-up status for a physical or virtual phone command."""
    from . import phone_control, virtual_devices as vd

    status = phone_control.command_status(_phone_user(), command_id)
    if status is not None:
        return {"command_id": command_id, "target_kind": "physical_phone",
                **status}
    command = vd.get_command(_phone_user(), command_id)
    if command is not None:
        return {"command_id": command_id, "target_kind": "virtual_phone",
                "status": command["status"], "result": command["result"],
                "type": command["type"]}
    raise HTTPException(404, "command not found")


@app.post("/api/phone/commands/{command_id}/confirm")
def phone_confirm(command_id: str, body: dict):
    from . import phone_control, virtual_devices as vd

    if vd.get_command(_phone_user(), command_id) is not None:
        return _vd_call(lambda v: v.confirm_virtual_command(
            _phone_user(), command_id, bool(body.get("approve"))))
    try:
        return phone_control.confirm(_phone_user(), command_id, bool(body.get("approve")))
    except phone_control.PhoneControlError as exc:
        raise HTTPException(400, str(exc))


@app.get("/api/phone/poll")
def phone_poll(request: Request):
    from . import phone_control
    try:
        return phone_control.poll(request.headers.get("x-device-token", ""))
    except phone_control.PhoneControlError as exc:
        raise HTTPException(401, str(exc))


@app.post("/api/phone/ack")
def phone_ack(request: Request, body: dict):
    from . import phone_control
    try:
        return phone_control.ack(request.headers.get("x-device-token", ""),
                                 str(body.get("command_id") or ""),
                                 bool(body.get("ok")), str(body.get("detail") or ""))
    except phone_control.PhoneControlError as exc:
        raise HTTPException(401, str(exc))


@app.get("/api/phone/audit")
def phone_audit():
    from . import phone_control
    return {"events": phone_control.audit_list(_phone_user())}



# ------------------------------------------------- multi-device (virtual)
class VirtualSessionInput(BaseModel):
    kind: str = Field(max_length=20)
    title: str = Field(default="", max_length=120)
    state: dict = Field(default_factory=dict)


class VirtualSessionEdit(BaseModel):
    title: str | None = Field(default=None, max_length=120)
    state: dict | None = None


class VirtualPhoneEdit(BaseModel):
    control_enabled: bool | None = None
    screen_vision_enabled: bool | None = None
    installed_apps: list[str] | None = None


class NavigateInput(BaseModel):
    url: str = Field(min_length=1, max_length=2048)


class CodeRunInput(BaseModel):
    command: str = Field(min_length=1, max_length=2000)


class WorkflowInput(BaseModel):
    target_device_id: str | None = Field(default=None, max_length=80)
    target_label: str = Field(default="Division", max_length=80)


class ObservationInput(BaseModel):
    labels: list[str] = Field(default_factory=list)


def _vd_call(fn):
    from . import virtual_devices as vd

    try:
        return fn(vd)
    except vd.PermissionRequired as exc:
        raise HTTPException(403, {"detail": str(exc),
                                  "missing_permissions": exc.missing})
    except vd.VirtualDeviceError as exc:
        raise HTTPException(400, str(exc))


@app.get("/api/devices/registry")
def devices_registry():
    """Virtual computer + virtual phone + paired physical phones."""
    return _vd_call(lambda vd: vd.registry(_phone_user()))


@app.get("/api/devices/virtual/computer")
def virtual_computer():
    return _vd_call(lambda vd: vd.get_device(_phone_user(), "computer"))


@app.get("/api/devices/virtual/computer/files")
def virtual_computer_files(path: str = Query("", max_length=512)):
    return _vd_call(lambda vd: vd.computer_files(_phone_user(), path))


@app.get("/api/devices/virtual/computer/files/read")
def virtual_computer_read(path: str = Query(..., max_length=512)):
    return _vd_call(lambda vd: vd.computer_read_file(_phone_user(), path))


@app.post("/api/devices/virtual/computer/sessions")
def virtual_session_create(body: VirtualSessionInput):
    return _vd_call(lambda vd: vd.create_session(
        _phone_user(), body.kind, body.title, body.state))


@app.get("/api/devices/virtual/computer/sessions")
def virtual_session_list(kind: str | None = None):
    return _vd_call(lambda vd: {
        "sessions": vd.list_sessions(_phone_user(), kind)})


@app.get("/api/devices/virtual/computer/sessions/{session_id}")
def virtual_session_get(session_id: str):
    session = _vd_call(lambda vd: vd.get_session(_phone_user(), session_id))
    if session is None:
        raise HTTPException(404, "session not found")
    return session


@app.patch("/api/devices/virtual/computer/sessions/{session_id}")
def virtual_session_edit(session_id: str, body: VirtualSessionEdit):
    session = _vd_call(lambda vd: vd.update_session(
        _phone_user(), session_id, title=body.title, state=body.state))
    if session is None:
        raise HTTPException(404, "session not found")
    return session


@app.post("/api/devices/virtual/computer/sessions/{session_id}/heartbeat")
def virtual_session_heartbeat(session_id: str):
    session = _vd_call(lambda vd: vd.update_session(
        _phone_user(), session_id, heartbeat=True))
    if session is None:
        raise HTTPException(404, "session not found")
    return session


@app.delete("/api/devices/virtual/computer/sessions/{session_id}")
def virtual_session_close(session_id: str):
    closed = _vd_call(lambda vd: vd.close_session(_phone_user(), session_id))
    if not closed:
        raise HTTPException(404, "session not found")
    return {"closed": True, "id": session_id}


@app.post("/api/devices/virtual/computer/sessions/{session_id}/navigate")
def virtual_session_navigate(session_id: str, body: NavigateInput):
    return _vd_call(lambda vd: vd.navigate_browser(
        _phone_user(), session_id, body.url))


@app.post("/api/devices/virtual/computer/sessions/{session_id}/code/run")
def virtual_session_code_run(session_id: str, body: CodeRunInput,
                             request: Request):
    """Code execution stays approval-gated (shell_run) and owner-only
    on the public server; this only records the request in the session."""
    session = _vd_call(lambda vd: vd.get_session(_phone_user(), session_id))
    if session is None or session["kind"] != "code":
        raise HTTPException(404, "code session not found")
    limited = _public_rate_limit("tool_run", request)
    if limited is not None:
        return limited
    from . import identity as _identity

    result = TOOL_EXECUTOR.execute(ExecutionRequest(
        tool="shell_run", args={"command": body.command},
        actor="virtual-computer", user_id=_current_user_id(),
        is_owner=_identity.current_is_owner()))
    history = list(session["state"].get("history") or [])
    history.append({"command": body.command[:500],
                    "decision": result.decision,
                    "approval_id": (result.approval or {}).get("id")})
    _vd_call(lambda vd: vd.update_session(
        _phone_user(), session_id, state={"history": history[-50:]}))
    if result.decision == REQUIRE_APPROVAL and result.approval is not None:
        return JSONResponse(status_code=409, content={
            "detail": "code execution needs human approval of the "
                      "exact command",
            "approval": result.approval, "session_id": session_id})
    if not result.ok:
        raise HTTPException(400, result.error or "code run refused")
    return {"ok": True, "output": result.output, "session_id": session_id}


@app.get("/api/devices/virtual/phone")
def virtual_phone():
    return _vd_call(lambda vd: vd.get_device(_phone_user(), "phone"))


@app.patch("/api/devices/virtual/phone")
def virtual_phone_edit(body: VirtualPhoneEdit):
    return _vd_call(lambda vd: vd.update_phone(
        _phone_user(), control_enabled=body.control_enabled,
        screen_vision_enabled=body.screen_vision_enabled,
        installed_apps=body.installed_apps))


@app.post("/api/devices/virtual/phone/commands")
def virtual_phone_enqueue(body: PhoneCommandInput, request: Request):
    limited = _public_rate_limit("phone_command", request)
    if limited is not None:
        return limited
    return _vd_call(lambda vd: vd.enqueue_virtual_phone(
        _phone_user(), body.type, body.payload))


@app.get("/api/devices/virtual/phone/commands")
def virtual_phone_commands(limit: int = 50):
    return _vd_call(lambda vd: {
        "commands": vd.list_commands(_phone_user(), limit)})


@app.get("/api/devices/virtual/phone/commands/{command_id}")
def virtual_phone_command(command_id: str):
    command = _vd_call(lambda vd: vd.get_command(_phone_user(), command_id))
    if command is None:
        raise HTTPException(404, "command not found")
    return command


@app.post("/api/devices/virtual/phone/commands/{command_id}/confirm")
def virtual_phone_confirm(command_id: str, body: dict):
    return _vd_call(lambda vd: vd.confirm_virtual_command(
        _phone_user(), command_id, bool(body.get("approve"))))


@app.post("/api/devices/virtual/phone/efootball/division-workflow")
def efootball_division_workflow(body: WorkflowInput, request: Request):
    limited = _public_rate_limit("phone_command", request)
    if limited is not None:
        return limited
    return _vd_call(lambda vd: vd.efootball_division_workflow(
        _phone_user(), target_device_id=body.target_device_id,
        target_label=body.target_label))


@app.post("/api/devices/virtual/phone/workflows/{workflow_id}/observation")
def efootball_observation(workflow_id: str, body: ObservationInput):
    return _vd_call(lambda vd: vd.submit_screen_observation(
        _phone_user(), workflow_id, body.labels))


# ------------------------------------------- virtual runtime + unified agent
class RuntimeStartInput(BaseModel):
    width: int = Field(default=1280, ge=320, le=1920)
    height: int = Field(default=720, ge=240, le=1200)


class RuntimeInput(BaseModel):
    type: str = Field(max_length=20)
    x: int = 0
    y: int = 0
    text: str = Field(default="", max_length=8192)
    key: str = Field(default="", max_length=40)


class UnifiedAgentInput(BaseModel):
    action: str | None = Field(default=None, max_length=40)
    intent: str = Field(default="", max_length=500)
    target: str = Field(default="auto", max_length=30)
    args: dict = Field(default_factory=dict)


class EfootballAnalyzeInput(BaseModel):
    labels: list[str] = Field(default_factory=list)
    elements: list[dict] = Field(default_factory=list)
    screen: dict | None = None
    target_label: str = Field(default="Division", max_length=80)


def _owner_or_local_bool() -> bool:
    """True for the verified owner, or local single-owner mode."""
    from . import identity as _identity

    if _current_user_id() is None:
        return config.AUTH_MODE != "public"
    return bool(_identity.current_is_owner())


def _vr_call(fn):
    from . import virtual_runtime as vr

    try:
        return fn(vr)
    except vr.Blocked as exc:
        raise HTTPException(409, {"detail": str(exc),
                                  "blockers": exc.blockers})
    except vr.RuntimeError_ as exc:
        raise HTTPException(400, str(exc))


@app.get("/api/devices/virtual/android/session")
def virtual_android_session():
    return _vr_call(lambda vr: vr.android_saved_session())


@app.get("/api/devices/virtual/android/boot")
def virtual_android_boot():
    return _vr_call(lambda vr: vr.android_boot_completed())


class AndroidWaitInput(BaseModel):
    timeout_seconds: int = Field(default=180, ge=1, le=300)
    poll_interval: float = Field(default=2.0, ge=0.25, le=5.0)


@app.post("/api/devices/virtual/android/wait-for-boot")
def virtual_android_wait_for_boot(body: AndroidWaitInput):
    if not _owner_or_local_bool():
        raise HTTPException(403, "virtual Android is owner-or-local only")
    return _vr_call(lambda vr: vr.android_wait_for_boot(
        body.timeout_seconds, body.poll_interval))


@app.post("/api/devices/virtual/android/efootball/launch")
def virtual_android_launch_efootball():
    if not _owner_or_local_bool():
        raise HTTPException(403, "virtual Android is owner-or-local only")
    return _vr_call(lambda vr: vr.android_launch_efootball())


@app.post("/api/devices/virtual/android/install")
def virtual_android_install(body: dict):
    if not _owner_or_local_bool():
        raise HTTPException(403, "owner only")
    return _vr_call(lambda vr: vr.android_install_apk(
        str(body.get("apk_path", ""))))


@app.get("/api/devices/virtual/android/efootball-compatibility")
def virtual_android_efootball():
    return _vr_call(lambda vr: vr.efootball_compatibility())


@app.get("/api/devices/capabilities")
def devices_capabilities():
    """Honest probe: framebuffer/X11/terminal/browser/Android reality."""
    from . import virtual_runtime as vr

    return vr.probe()


@app.post("/api/devices/virtual/computer/runtime/start")
def virtual_runtime_start(body: RuntimeStartInput, request: Request):
    limited = _public_rate_limit("tool_run", request)
    if limited is not None:
        return limited
    owner = _owner_or_local_bool()
    return _vr_call(lambda vr: vr.start_session(
        _phone_user(), width=body.width, height=body.height,
        terminal_allowed=owner, x11_allowed=owner,
        browser_allowed=owner))


@app.get("/api/devices/virtual/computer/runtime/{session_id}")
def virtual_runtime_state(session_id: str):
    return _vr_call(lambda vr: vr.get_session(
        _phone_user(), session_id).state())


@app.delete("/api/devices/virtual/computer/runtime/{session_id}")
def virtual_runtime_close(session_id: str):
    closed = _vr_call(lambda vr: vr.close_session(
        _phone_user(), session_id))
    if not closed:
        raise HTTPException(404, "session not found")
    return {"closed": True, "id": session_id}


@app.get("/api/devices/virtual/computer/runtime/{session_id}/frame.png")
def virtual_runtime_frame(session_id: str, source: str = "software"):
    def _frame(vr):
        session = vr.get_session(_phone_user(), session_id)
        if source == "x11":
            return session.x11_frame_png()
        return session.render().png()

    return Response(content=_vr_call(_frame), media_type="image/png",
                    headers={"Cache-Control": "no-store"})


@app.post("/api/devices/virtual/computer/runtime/{session_id}/input")
def virtual_runtime_input(session_id: str, body: RuntimeInput):
    return _vr_call(lambda vr: vr.get_session(
        _phone_user(), session_id).handle_input(body.model_dump()))


@app.post("/api/devices/virtual/computer/runtime/{session_id}/terminal/input")
def virtual_runtime_terminal_input(session_id: str, body: RuntimeInput):
    def _write(vr):
        session = vr.get_session(_phone_user(), session_id)
        session.view = "terminal"
        session.terminal_write(body.text)
        return {"ok": True, "terminal_tail": session.terminal_text(30)}

    return _vr_call(_write)


@app.get("/api/devices/virtual/computer/runtime/{session_id}/terminal/output")
def virtual_runtime_terminal_output(session_id: str):
    return _vr_call(lambda vr: {
        "terminal_tail": vr.get_session(
            _phone_user(), session_id).terminal_text(200)})


@app.post("/api/devices/virtual/computer/runtime/{session_id}/browser/navigate")
def virtual_runtime_navigate(session_id: str, body: NavigateInput):
    def _nav(vr):
        session = vr.get_session(_phone_user(), session_id)
        try:
            browser = session.navigate(body.url)
        except Exception as exc:  # URL validation from virtual_devices
            raise vr.RuntimeError_(str(exc))
        return {k: v for k, v in browser.items() if k != "text"} | {
            "text_excerpt": browser["text"][:2000]}

    return _vr_call(_nav)



class BrowserStartInput(BaseModel):
    url: str = Field(default="about:blank", max_length=2048)


@app.post("/api/devices/virtual/computer/runtime/{session_id}/browser/start")
def virtual_runtime_browser_start(session_id: str, body: BrowserStartInput):
    """Start the real Chromium GUI (owner-or-local + opt-ins)."""
    if not _owner_or_local_bool():
        raise HTTPException(403, "Chromium GUI is owner-or-local only")
    return _vr_call(lambda vr: vr.get_session(
        _phone_user(), session_id).start_browser_gui(body.url))


@app.post("/api/devices/virtual/computer/runtime/{session_id}/browser/input")
def virtual_runtime_browser_input(session_id: str, body: RuntimeInput):
    """Inject mouse/keyboard into the Chromium GUI via xdotool."""
    if not _owner_or_local_bool():
        raise HTTPException(403, "Chromium GUI is owner-or-local only")
    return _vr_call(lambda vr: vr.get_session(
        _phone_user(), session_id).gui_input(body.model_dump()))

@app.get("/api/devices/virtual/phone/android/probe")
def virtual_android_probe():
    from . import virtual_runtime as vr

    return vr.android_status()


@app.post("/api/devices/virtual/phone/android/start")
def virtual_android_start(body: dict):
    if not _owner_or_local_bool():
        raise HTTPException(403, "virtual Android is owner-or-local only")
    return _vr_call(lambda vr: vr.android_start(body.get("avd")))


@app.post("/api/devices/virtual/phone/android/stop")
def virtual_android_stop():
    if not _owner_or_local_bool():
        raise HTTPException(403, "virtual Android is owner-or-local only")
    return _vr_call(lambda vr: vr.android_stop())


@app.get("/api/devices/virtual/phone/android/screenshot.png")
def virtual_android_screenshot():
    if not _owner_or_local_bool():
        raise HTTPException(403, "virtual Android is owner-or-local only")
    return Response(content=_vr_call(lambda vr: vr.android_screenshot_png()),
                    media_type="image/png",
                    headers={"Cache-Control": "no-store"})


@app.post("/api/devices/virtual/phone/android/input")
def virtual_android_input(body: dict):
    if not _owner_or_local_bool():
        raise HTTPException(403, "virtual Android is owner-or-local only")
    action = str(body.get("action") or "")
    return _vr_call(lambda vr: vr.android_input(action, **{
        k: v for k, v in body.items() if k != "action"}))


@app.post("/api/agent/unified")
def unified_agent_run(body: UnifiedAgentInput, request: Request):
    limited = _public_rate_limit("phone_command", request)
    if limited is not None:
        return limited
    from . import unified_agent

    try:
        return unified_agent.run(
            _phone_user(), action=body.action, intent=body.intent,
            target=body.target, args=body.args,
            owner_or_local=_owner_or_local_bool())
    except unified_agent.UnifiedError as exc:
        raise HTTPException(400, str(exc))


@app.get("/api/agent/unified/runs")
def unified_agent_runs(limit: int = 20):
    from . import unified_agent

    return {"runs": unified_agent.list_runs(_phone_user(), limit)}


@app.post("/api/efootball/analyze")
def efootball_analyze(body: EfootballAnalyzeInput):
    from . import efootball_vision

    analysis = efootball_vision.analyze_observation(
        labels=body.labels, elements=body.elements, screen=body.screen,
        target_label=body.target_label)
    return {"analysis": analysis,
            "study": efootball_vision.study(analysis)}


@app.post("/api/efootball/analyze-screenshot")
async def efootball_analyze_screenshot(file: UploadFile = File(...)):
    from . import efootball_vision

    data = await _read_upload_limited(file, 8 * 1024 * 1024)
    try:
        result = efootball_vision.analyze_screenshot(data)
    except ValueError as exc:
        raise HTTPException(400, str(exc))
    result["study"] = efootball_vision.study(result["label_analysis"])
    return result


# ------------------------------------------- gaming agent (7.8)
class GamingCommandInput(BaseModel):
    command: str = Field(max_length=500)


class GamingScheduleInput(BaseModel):
    command: str = Field(max_length=500)
    time_hhmm: str = Field(max_length=5)


def _gaming_call(fn):
    from . import gaming_agent
    try:
        return fn(gaming_agent)
    except gaming_agent.GamingError as exc:
        raise HTTPException(400, str(exc))


@app.get("/api/gaming/status")
def gaming_status():
    return _gaming_call(lambda g: g.status(_phone_user()))


@app.post("/api/gaming/command")
def gaming_command(body: GamingCommandInput, request: Request):
    limited = _public_rate_limit("phone_command", request)
    if limited is not None:
        return limited
    return _gaming_call(lambda g: g.create_task(_phone_user(), body.command))


@app.get("/api/gaming/tasks")
def gaming_tasks(limit: int = 30):
    return {"tasks": _gaming_call(lambda g: g.list_tasks(_phone_user(), limit))}


@app.get("/api/gaming/tasks/{task_id}")
def gaming_task(task_id: str):
    return _gaming_call(lambda g: g.get_task(_phone_user(), task_id))


@app.post("/api/gaming/stop")
def gaming_stop(body: dict):
    return _gaming_call(lambda g: g.set_stopped(
        _phone_user(), bool(body.get("stopped", True))))


@app.post("/api/gaming/login-help")
def gaming_login_help():
    return _gaming_call(lambda g: g.login_help(_phone_user()))


@app.get("/api/gaming/schedules")
def gaming_schedules():
    return {"schedules": _gaming_call(
        lambda g: g.list_schedules(_phone_user()))}


@app.post("/api/gaming/schedules")
def gaming_schedule_create(body: GamingScheduleInput):
    return _gaming_call(lambda g: g.create_schedule(
        _phone_user(), body.command, body.time_hhmm))


@app.delete("/api/gaming/schedules/{schedule_id}")
def gaming_schedule_delete(schedule_id: str):
    return _gaming_call(lambda g: g.delete_schedule(
        _phone_user(), schedule_id))


@app.post("/api/gaming/schedules/run-due")
def gaming_schedules_run_due():
    return _gaming_call(lambda g: g.run_due_schedules())


@app.get("/api/gaming/notifications")
def gaming_notifications(unread_only: bool = False):
    return {"notifications": _gaming_call(
        lambda g: g.notifications(_phone_user(), unread_only))}


@app.post("/api/gaming/notifications/read")
def gaming_notifications_read():
    return _gaming_call(lambda g: g.mark_notifications_read(_phone_user()))


@app.get("/api/projects")
def projects_list(status: str | None = None):
    from . import projects as projects_store

    items = projects_store.list_projects(status=status)
    return {"count": len(items), "projects": items}


@app.post("/api/projects")
def projects_create(body: ProjectInput):
    from . import projects as projects_store

    try:
        return projects_store.create_project(body.name, body.description)
    except ValueError as exc:
        raise HTTPException(400, str(exc))


@app.get("/api/projects/{project_id}")
def projects_get(project_id: int):
    from . import projects as projects_store

    project = projects_store.get_project(project_id)
    if project is None:
        raise HTTPException(404, "المشروع غير موجود")
    return project


@app.patch("/api/projects/{project_id}")
def projects_update(project_id: int, body: ProjectEdit):
    from . import projects as projects_store

    try:
        project = projects_store.update_project(
            project_id, name=body.name, description=body.description, status=body.status
        )
    except ValueError as exc:
        raise HTTPException(400, str(exc))
    if project is None:
        raise HTTPException(404, "المشروع غير موجود")
    return project


@app.delete("/api/projects/{project_id}")
def projects_delete(project_id: int):
    from . import projects as projects_store

    if not projects_store.delete_project(project_id):
        raise HTTPException(404, "المشروع غير موجود")
    return {"deleted": True, "project_id": project_id}


@app.post("/api/projects/{project_id}/milestones")
def milestones_create(project_id: int, body: MilestoneInput):
    from . import projects as projects_store

    try:
        milestone = projects_store.add_milestone(project_id, body.title, body.due)
    except ValueError as exc:
        raise HTTPException(400, str(exc))
    if milestone is None:
        raise HTTPException(404, "المشروع غير موجود")
    return milestone


@app.patch("/api/projects/{project_id}/milestones/{milestone_id}")
def milestones_update(project_id: int, milestone_id: int, body: MilestoneEdit):
    from . import projects as projects_store

    try:
        milestone = projects_store.set_milestone_status(project_id, milestone_id, body.status)
    except ValueError as exc:
        raise HTTPException(400, str(exc))
    if milestone is None:
        raise HTTPException(404, "المعلم غير موجود")
    return milestone


@app.get("/api/agent/tasks")
def agent_tasks(limit: int = 20):
    tasks = [_with_state(task) for task in ORCHESTRATOR.list_tasks(limit=limit)]
    return {"count": len(tasks), "tasks": tasks}


def _owned_task(task_id: int):
    task = ORCHESTRATOR.get_task(task_id)
    if task is None or task.get("user_id") != _current_user_id():
        raise HTTPException(404, "المهمة غير موجودة")
    return task


@app.get("/api/agent/tasks/{task_id}")
def agent_task(task_id: int):
    return _with_state(_owned_task(task_id))


@app.get("/api/worker/status")
def worker_status():
    """Is the background worker alive, and what is it carrying?"""
    _owner_only_public()
    return WORKER.status()


@app.post("/api/agent/tasks/{task_id}/resume")
def agent_resume(task_id: int):
    """Queue a paused task so the worker continues it.

    Nothing is advanced inside this request: the task goes back to the queue and
    the worker picks it up, which is the same path every other run takes.
    """
    task = _owned_task(task_id)
    if task["status"] not in ("running", "awaiting_approval"):
        raise HTTPException(409, f"حالة المهمة {task['status']} ومش ممكن تكمل")
    try:
        resumed = ORCHESTRATOR.requeue(task_id, actor="api", reason="resume requested")
    except TaskStateError as exc:
        raise HTTPException(409, str(exc))
    return _with_state(resumed)


class CancelInput(BaseModel):
    reason: str = Field(default="", max_length=1000)


@app.post("/api/agent/tasks/{task_id}/cancel")
def agent_cancel(task_id: int, body: CancelInput | None = None):
    """Stop a task. Its steps and its unspent approvals stop with it."""
    body = body or CancelInput()
    _owned_task(task_id)
    try:
        task = ORCHESTRATOR.cancel(task_id, actor="api", reason=body.reason)
    except TaskStateError as exc:
        raise HTTPException(409, str(exc))
    if task is None:
        raise HTTPException(404, "المهمة غير موجودة")
    return task


@app.post("/api/agent/tasks/{task_id}/retry")
def agent_retry(task_id: int, request: Request):
    """Queue a fresh attempt at a failed, rejected or cancelled task.

    The answer is the new task as it is now: queued. Nothing is planned and no
    tool runs inside this request, so a retry that takes a minute cannot time
    the request out.
    """
    _owned_task(task_id)
    limited = _public_rate_limit("agent_run", request)
    if limited is not None:
        return limited
    try:
        task = ORCHESTRATOR.enqueue_retry(task_id, actor="api")
    except LookupError:
        raise HTTPException(404, "المهمة غير موجودة")
    except TaskStateError as exc:
        raise HTTPException(409, str(exc))
    except ValueError as exc:
        raise HTTPException(400, str(exc))
    return _with_state(task)


@app.get("/api/audit")
def list_audit(limit: int = 50, tool: str | None = None, decision: str | None = None):
    _owner_only_public()
    entries = audit.list_entries(limit=limit, tool=tool, decision=decision)
    return {"count": len(entries), "entries": entries}


# ------------------------------------------------------------------- lessons
# The learned layer, as the user sees it: list, inspect, confirm, retire, delete.
# These endpoints write lessons only. They cannot write the base layer, and no
# lesson they store can change a permission decision.

class LessonInput(BaseModel):
    trigger: str = Field(min_length=1, max_length=400)
    correct: str = Field(min_length=1, max_length=400)
    wrong: str = Field(default="", max_length=400)
    source_kind: str = Field(default="manual", max_length=40)
    source_ref: str = Field(default="", max_length=200)
    confirmed: bool = False


class LessonRetire(BaseModel):
    reason: str = Field(default="", max_length=400)


class ContextInput(BaseModel):
    content: str = Field(min_length=1, max_length=4000)
    kind: str = Field(default="fact", max_length=40)
    tags: str = Field(default="", max_length=200)


class ContextEdit(BaseModel):
    content: str | None = Field(default=None, max_length=4000)
    kind: str | None = Field(default=None, max_length=40)
    tags: str | None = Field(default=None, max_length=200)


@app.get("/api/lessons/status")
def lessons_status():
    return lessons.status()


@app.get("/api/lessons")
def lessons_list(status: str | None = None, limit: int = 50):
    """Every lesson the agent has, newest first, with why each rule was promoted."""
    rows = lessons.list_lessons(status=status, limit=limit)
    return {"count": len(rows), "lessons": rows, "status": lessons.status()}


@app.post("/api/lessons")
def lessons_capture(body: LessonInput):
    """Write a lesson by hand. The same capture path the agent uses."""
    result = lessons.capture(
        body.trigger,
        body.correct,
        wrong=body.wrong,
        source_kind=body.source_kind,
        source_ref=body.source_ref,
        confirmed=body.confirmed,
    )
    return result


@app.get("/api/lessons/{lesson_id}")
def lessons_get(lesson_id: int):
    item = lessons.get(lesson_id)
    if item is None:
        raise HTTPException(404, "الدرس غير موجود")
    return item


@app.delete("/api/lessons/{lesson_id}")
def lessons_delete(lesson_id: int):
    """Delete a lesson. It stops appearing in the prompt immediately."""
    if not lessons.forget(lesson_id):
        raise HTTPException(404, "الدرس غير موجود")
    return {"deleted": True, "id": lesson_id}


@app.post("/api/lessons/{lesson_id}/confirm")
def lessons_confirm(lesson_id: int):
    """The user confirms a lesson: it becomes a rule, with the reason stored."""
    item = lessons.confirm(lesson_id)
    if item is None:
        raise HTTPException(404, "الدرس غير موجود")
    return item


@app.post("/api/lessons/{lesson_id}/retire")
def lessons_retire(lesson_id: int, body: LessonRetire | None = None):
    """Take a lesson out of use for good. A retired lesson cannot be recreated."""
    body = body or LessonRetire()
    item = lessons.retire(lesson_id, body.reason)
    if item is None:
        raise HTTPException(404, "الدرس غير موجود")
    return item


# --------------------------------------------------------------- prompt shape
@app.get("/api/prompt/base")
def prompt_base():
    """The versioned base layer: what it is, which version, and its digest."""
    _owner_only_public()
    value = base_layer.load()
    return {
        "version": value["version"],
        "sha256": value["sha256"],
        "chars": len(value["text"]),
        "text": value["text"],
        "editable_here": False,
    }


@app.get("/api/prompt/preview")
def prompt_preview(message: str = "", conversation_id: int | None = None):
    """The exact prompt for one message, with the size of every section and its cap."""
    _owner_only_public()
    history_messages: list[dict] = []
    if conversation_id is not None:
        if not streams.conversation_owned(conversation_id):
            raise HTTPException(404, "المحادثة غير موجودة")
        with connect() as c:
            rows = c.execute(
                "SELECT role, content FROM messages WHERE conversation_id=? ORDER BY id DESC LIMIT 12",
                (conversation_id,),
            ).fetchall()
        history_messages = [{"role": r["role"], "content": r["content"]} for r in reversed(rows)]
    return prompt_assembly.preview(message, history_messages)


# --------------------------------------------------------------- user context
@app.get("/api/context")
def context_list(kind: str | None = None, limit: int = 100):
    """What the agent knows about its user. The user's to read, edit and delete."""
    try:
        rows = user_context.items(kind=kind, limit=limit)
    except user_context.ContextKindError as exc:
        raise HTTPException(400, str(exc))
    return {"items": rows, "status": user_context.status()}


@app.post("/api/context")
def context_add(body: ContextInput):
    try:
        return user_context.remember(body.content, kind=body.kind, tags=body.tags)
    except user_context.ContextKindError as exc:
        raise HTTPException(400, str(exc))


@app.patch("/api/context/{item_id}")
def context_edit(item_id: int, body: ContextEdit):
    try:
        result = user_context.edit(item_id, content=body.content, kind=body.kind, tags=body.tags)
    except user_context.ContextKindError as exc:
        raise HTTPException(400, str(exc))
    if result is None:
        raise HTTPException(404, "العنصر غير موجود")
    return result


@app.delete("/api/context/{item_id}")
def context_delete(item_id: int):
    if not user_context.forget(item_id):
        raise HTTPException(404, "العنصر غير موجود")
    return {"deleted": True, "id": item_id}
