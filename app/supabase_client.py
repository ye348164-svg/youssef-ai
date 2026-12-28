"""Supabase integration (optional, server-side, honest when unconfigured).

Supabase holds the shared data layer for the public server: accounts
(Auth), per-user rows (Postgres + Row Level Security through PostgREST)
and private files (Storage). The Agent brain stays on our own server
(Render Free); Supabase is never asked to run agent code.

Configuration comes from the server environment only, and the whole
integration is OFF unless explicitly activated:

- ``SUPABASE_ENABLED=1``         explicit opt-in (docs/external-activations.md)
- ``SUPABASE_URL``               e.g. https://<ref>.supabase.co
- ``SUPABASE_PUBLISHABLE_KEY``   publishable/anon key (RLS-bound)
- ``SUPABASE_SECRET_KEY``        secret/service-role key, SERVER ONLY.
  It bypasses RLS, so it is never sent to the client, never logged and
  never committed. ``SUPABASE_ANON_KEY`` / ``SUPABASE_SERVICE_ROLE_KEY``
  are accepted as aliases for the older key names.
- ``SUPABASE_STORAGE_BUCKET``    private bucket name (default user-files)

When the URL or publishable key is absent the integration is *not
enabled*: every call raises :class:`SupabaseNotConfigured` and the API
answers 503 saying so. Nothing here fakes a success.
"""

from __future__ import annotations

import os
import re
from dataclasses import dataclass
from urllib.parse import quote, urlparse

import httpx

# Tables the backend may touch through PostgREST. An allowlist, so a
# caller can never turn the CRUD helpers into an arbitrary-table proxy.
TABLES = {
    "profiles", "conversations", "messages", "memories",
    "projects", "agent_tasks", "files",
}


class SupabaseNotConfigured(RuntimeError):
    """Raised when Supabase env config is missing (API maps it to 503)."""


class SupabaseError(RuntimeError):
    """An upstream Supabase failure, mapped to a safe message.

    The upstream body is never forwarded verbatim: it can echo request
    details. Only the status and a short generic reason travel.
    """

    def __init__(self, status: int, message: str):
        super().__init__(message)
        self.status = status
        self.message = message


@dataclass(frozen=True)
class SupabaseConfig:
    url: str = ""
    publishable_key: str = ""
    secret_key: str = ""
    bucket: str = "user-files"
    # Explicit activation. load_config only sets this from
    # SUPABASE_ENABLED=1; code constructing a config directly (tests) is
    # itself the explicit act and passes enabled=True.
    enabled: bool = False

    @property
    def configured(self) -> bool:
        if not (self.enabled and self.url and self.publishable_key):
            return False
        parsed = urlparse(self.url)
        # Keys/tokens must never travel to a plaintext or credentialed URL.
        if parsed.username or parsed.password or not parsed.hostname:
            return False
        return parsed.scheme == "https" or (
            parsed.scheme == "http"
            and parsed.hostname in {"127.0.0.1", "localhost", "::1"})

    @property
    def server_key_configured(self) -> bool:
        return bool(self.secret_key)

    @property
    def project_ref(self) -> str:
        host = urlparse(self.url).hostname or ""
        return host.split(".")[0] if host.endswith(".supabase.co") else ""

    def status(self) -> dict:
        """Public status: booleans and the (non-secret) project ref only."""
        return {
            "configured": self.configured,
            "server_key_configured": self.server_key_configured,
            "project_ref": self.project_ref or None,
            "bucket": self.bucket,
            "enabled": self.enabled,
            "reason": None if self.configured else (
                "Supabase is not enabled on this server "
                "(explicit SUPABASE_ENABLED=1 plus SUPABASE_URL / "
                "SUPABASE_PUBLISHABLE_KEY are required)"
                if not self.enabled else
                "Supabase is not configured on this server "
                "(SUPABASE_URL / SUPABASE_PUBLISHABLE_KEY missing)"
            ),
        }


def load_config(env: dict | None = None) -> SupabaseConfig:
    get = (env or os.environ).get
    # The owner may save Supabase values on the in-app key card instead
    # of the environment; those global values were stored but never
    # read (the card appeared to work and did nothing). Only the
    # server-wide card counts here -- a regular user's private card
    # must never redirect server auth -- and SUPABASE_ENABLED=1 is
    # still the explicit activation either way.
    saved = {}
    if env is None:
        try:
            from . import keys as _keys

            saved = {
                "url": _keys.get_global_key("supabase_url"),
                "publishable": _keys.get_global_key("supabase_publishable"),
                "secret": _keys.get_global_key("supabase_secret"),
            }
        except Exception:  # noqa: BLE001 - env config still works alone
            saved = {}
    return SupabaseConfig(
        url=((get("SUPABASE_URL") or "").strip()
             or saved.get("url", "")).rstrip("/"),
        publishable_key=(
            get("SUPABASE_PUBLISHABLE_KEY") or get("SUPABASE_ANON_KEY")
            or saved.get("publishable", "") or ""
        ).strip(),
        secret_key=(
            get("SUPABASE_SECRET_KEY") or get("SUPABASE_SERVICE_ROLE_KEY")
            or saved.get("secret", "") or ""
        ).strip(),
        bucket=(get("SUPABASE_STORAGE_BUCKET") or "user-files").strip() or "user-files",
        enabled=(get("SUPABASE_ENABLED") or "").strip().lower()
        in {"1", "true", "yes", "on"},
    )


class SupabaseClient:
    """Thin, real client over Supabase Auth / PostgREST / Storage REST.

    ``transport`` is injectable so tests drive it with httpx.MockTransport
    and assert on the exact requests; production uses the real network.
    """

    def __init__(self, config: SupabaseConfig | None = None,
                 transport: httpx.BaseTransport | None = None,
                 timeout: float = 15.0):
        self.config = config or load_config()
        self._transport = transport
        self._timeout = timeout

    # -- plumbing ------------------------------------------------------
    def _require(self) -> SupabaseConfig:
        if not self.config.configured:
            raise SupabaseNotConfigured(self.config.status()["reason"])
        return self.config

    def _request(self, method: str, path: str, *, token: str | None = None,
                 server: bool = False, json=None, content=None,
                 headers: dict | None = None, params: dict | None = None,
                 max_bytes: int = 10 * 1024 * 1024):
        cfg = self._require()
        key = cfg.secret_key if server else cfg.publishable_key
        if server and not key:
            raise SupabaseNotConfigured(
                "Supabase server key is not configured on this server")
        hdrs = {"apikey": key, "Authorization": f"Bearer {token or key}"}
        if headers:
            hdrs.update(headers)
        try:
            with httpx.Client(base_url=cfg.url, transport=self._transport,
                              timeout=self._timeout,
                              trust_env=False,
                              follow_redirects=False) as client:
                with client.stream(method, path, json=json, content=content,
                                   headers=hdrs, params=params) as resp:
                    body = b""
                    for chunk in resp.iter_bytes():
                        body += chunk
                        if len(body) > max_bytes:
                            raise SupabaseError(
                                502, "Supabase response is too large")
                    status = resp.status_code
                    resp_headers = resp.headers
        except SupabaseError:
            raise
        except httpx.HTTPError:
            raise SupabaseError(502, "Supabase is unreachable right now")
        if status >= 400:
            raise SupabaseError(_map_status(status),
                                _safe_message(status, body))
        if status == 204 or not body:
            return None
        if "application/json" in (resp_headers.get("content-type") or ""):
            try:
                import json as _json

                return _json.loads(body.decode("utf-8"))
            except (ValueError, UnicodeDecodeError):
                return body
        # Storage downloads are bytes even when they happen to parse as
        # JSON; only JSON-typed responses are decoded.
        return body

    # -- Auth ----------------------------------------------------------
    def sign_up(self, email: str, password: str) -> dict:
        data = self._request("POST", "/auth/v1/signup",
                             json={"email": email, "password": password})
        return _session_payload(data)

    def sign_in(self, email: str, password: str) -> dict:
        data = self._request("POST", "/auth/v1/token",
                             params={"grant_type": "password"},
                             json={"email": email, "password": password})
        return _session_payload(data)

    def refresh(self, refresh_token: str) -> dict:
        data = self._request("POST", "/auth/v1/token",
                             params={"grant_type": "refresh_token"},
                             json={"refresh_token": refresh_token})
        return _session_payload(data)

    def logout(self, access_token: str) -> bool:
        self._request("POST", "/auth/v1/logout", token=access_token)
        return True

    def user(self, access_token: str) -> dict:
        """Verify a user JWT with Supabase and return the user record."""
        data = self._request("GET", "/auth/v1/user", token=access_token)
        if not isinstance(data, dict) or not data.get("id"):
            raise SupabaseError(401, "invalid Supabase session")
        return {"id": data["id"], "email": data.get("email", ""),
                "email_confirmed": bool(data.get("email_confirmed_at"))}

    # -- PostgREST CRUD, always scoped by the user's own JWT (RLS) -----
    def _table(self, table: str) -> str:
        if table not in TABLES:
            raise SupabaseError(400, f"table {table!r} is not exposed")
        return f"/rest/v1/{table}"

    def insert(self, table: str, row: dict, access_token: str) -> dict:
        data = self._request(
            "POST", self._table(table), token=access_token, json=row,
            headers={"Prefer": "return=representation"})
        return data[0] if isinstance(data, list) and data else (data or {})

    def select(self, table: str, access_token: str, *,
               filters: dict | None = None, order: str = "created_at.desc",
               limit: int = 50) -> list:
        params = {"select": "*", "order": order,
                  "limit": str(max(1, min(limit, 200)))}
        for key, value in (filters or {}).items():
            params[key] = value
        data = self._request("GET", self._table(table),
                             token=access_token, params=params)
        return data if isinstance(data, list) else []

    def update(self, table: str, row_id: str, patch: dict,
               access_token: str) -> dict:
        data = self._request(
            "PATCH", self._table(table), token=access_token, json=patch,
            params={"id": f"eq.{row_id}"},
            headers={"Prefer": "return=representation"})
        if isinstance(data, list):
            if not data:
                raise SupabaseError(404, "not found")
            return data[0]
        return data or {}

    def delete(self, table: str, row_id: str, access_token: str) -> bool:
        self._request("DELETE", self._table(table), token=access_token,
                      params={"id": f"eq.{row_id}"})
        return True

    # -- Owner/admin (server secret key only; never reaches client) -----
    def admin_list_users(self, page: int = 1, per_page: int = 50) -> dict:
        data = self._request(
            "GET", "/auth/v1/admin/users", server=True,
            params={"page": str(max(1, page)),
                    "per_page": str(max(1, min(per_page, 200)))})
        users = (data or {}).get("users") or []
        return {"users": [
            {"id": u.get("id"), "email": u.get("email", ""),
             "created_at": u.get("created_at"),
             "last_sign_in_at": u.get("last_sign_in_at"),
             "email_confirmed": bool(u.get("email_confirmed_at"))}
            for u in users], "page": page, "per_page": per_page}

    def admin_select(self, table: str, *, filters: dict | None = None,
                     order: str = "created_at.desc", limit: int = 50,
                     offset: int = 0) -> list:
        params = {"select": "*", "order": order,
                  "limit": str(max(1, min(limit, 200))),
                  "offset": str(max(0, offset))}
        params.update(filters or {})
        data = self._request("GET", self._table(table), server=True,
                             params=params)
        return data if isinstance(data, list) else []

    # -- Memories --------------------------------------------------------
    def save_memory(self, user_id: str, content: str, access_token: str,
                    kind: str = "note", tags: str = "") -> dict:
        return self.insert("memories",
                           {"user_id": user_id, "content": content,
                            "kind": kind, "tags": tags}, access_token)

    def search_memories(self, query: str, access_token: str,
                        limit: int = 20) -> list:
        # PostgREST ilike; strip pattern metacharacters from user input.
        term = re.sub(r"[%_*(),]", " ", query or "").strip()
        filters = {"content": f"ilike.*{term}*"} if term else {}
        return self.select("memories", access_token, filters=filters,
                           limit=limit)

    # -- Storage (private bucket, per-user folder) ----------------------
    def upload_file(self, user_id: str, filename: str, data: bytes,
                    access_token: str,
                    content_type: str = "application/octet-stream") -> dict:
        safe = re.sub(r"[^A-Za-z0-9._-]", "_", filename or "file")[:120]
        safe = safe.strip(".") or "file"  # ".." must never become a path part
        if not re.fullmatch(r"[A-Za-z0-9-]{1,64}", str(user_id or "")):
            raise SupabaseError(400, "invalid user id")
        path = f"{user_id}/{safe}"
        self._request(
            "POST",
            f"/storage/v1/object/{self.config.bucket}/{quote(path)}",
            token=access_token, content=data,
            headers={"Content-Type": content_type, "x-upsert": "true"})
        return {"bucket": self.config.bucket, "path": path,
                "size": len(data)}

    @staticmethod
    def _safe_storage_path(path: str) -> str:
        text = (path or "").strip().replace("\\", "/")
        parts = text.split("/")
        if (not text or text.startswith("/") or len(text) > 512
                or any(part in {"", ".", ".."} for part in parts)):
            raise SupabaseError(400, "invalid storage path")
        return text

    def signed_url(self, path: str, access_token: str,
                   expires_in: int = 3600) -> dict:
        path = self._safe_storage_path(path)
        data = self._request(
            "POST",
            f"/storage/v1/object/sign/{self.config.bucket}/{quote(path)}",
            token=access_token,
            json={"expiresIn": max(60, min(expires_in, 86400))})
        signed = (data or {}).get("signedURL") or ""
        return {"url": f"{self.config.url}/storage/v1{signed}" if signed else "",
                "expires_in": expires_in}

    # -- Server snapshot (secret key only; path is server-private) -----
    def server_upload(self, path: str, data: bytes,
                      content_type: str = "application/octet-stream") -> dict:
        path = self._safe_storage_path(path)
        self._request(
            "POST",
            f"/storage/v1/object/{self.config.bucket}/{quote(path)}",
            server=True, content=data,
            headers={"Content-Type": content_type, "x-upsert": "true"})
        return {"bucket": self.config.bucket, "path": path, "size": len(data)}

    def server_download(self, path: str) -> bytes:
        path = self._safe_storage_path(path)
        try:
            data = self._request(
                "GET",
                f"/storage/v1/object/{self.config.bucket}/{quote(path)}",
                server=True, max_bytes=32 * 1024 * 1024)
        except SupabaseError as exc:
            if exc.status == 404:
                return b""
            raise
        return data if isinstance(data, bytes) else b""

    def download_file(self, path: str, access_token: str) -> bytes:
        path = self._safe_storage_path(path)
        data = self._request(
            "GET",
            f"/storage/v1/object/{self.config.bucket}/{quote(path)}",
            token=access_token, max_bytes=64 * 1024 * 1024)
        return data if isinstance(data, bytes) else b""


def _session_payload(data) -> dict:
    data = data if isinstance(data, dict) else {}
    user = data.get("user") or {}
    return {
        "provider": "supabase",
        "id": user.get("id"),
        "email": user.get("email", ""),
        "token": data.get("access_token"),
        "refresh_token": data.get("refresh_token"),
        "expires_in": data.get("expires_in"),
        # Sign-up with email confirmation returns a user but no session.
        "email_confirmed": bool(user.get("email_confirmed_at")),
        "needs_email_confirmation": not data.get("access_token")
        or not user.get("email_confirmed_at"),
    }


def _map_status(status: int) -> int:
    if status in (400, 401, 403, 404, 409, 422, 429):
        return status
    return 502


def _safe_message(status: int, raw: bytes) -> str:
    # Known, harmless upstream messages only; never echo the raw body.
    try:
        import json as _json

        body = _json.loads(raw.decode("utf-8"))
        if not isinstance(body, dict):
            body = {}
    except (ValueError, UnicodeDecodeError):
        body = {}
    text = str(body.get("msg") or body.get("message") or
               body.get("error_description") or "").strip()
    known = (
        "Invalid login credentials", "User already registered",
        "Email not confirmed", "Password should be",
        "Unable to validate email address",
    )
    for prefix in known:
        if text.startswith(prefix):
            return text[:200]
    if status == 401:
        return "invalid credentials or session"
    if status == 429:
        return "too many requests, try again later"
    return "Supabase request failed"


_default: SupabaseClient | None = None


def client() -> SupabaseClient:
    """Process-wide client; config is re-read so env changes apply."""
    global _default
    cfg = load_config()
    if _default is None or _default.config != cfg:
        _default = SupabaseClient(cfg)
    return _default


def status() -> dict:
    return load_config().status()
