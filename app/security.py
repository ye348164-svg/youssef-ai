"""Transport-level guards.

By default the application must not be reachable from another machine. Two
independent checks enforce that:

* the launcher (``run.py``) refuses to bind to anything that is not a loopback
  address, so ``--host 0.0.0.0`` exits with an error instead of serving;
* the application itself rejects any request whose peer or Host header is not
  loopback, so a public bind cannot serve traffic even if the launcher is
  bypassed.

There is exactly one exception, and it is the one ``run.py`` promises: LAN mode
with a pairing token configured. Then the phone has to reach the server by the
machine's network address, so the loopback guard steps aside and the pairing
layer becomes the door — nothing is served without a session minted from that
token. Without LAN mode, or with LAN mode and no token, every check below is
unchanged: a request from another machine is refused before it is read.
"""

import ipaddress
import json
from urllib.parse import urlsplit

from starlette.middleware.base import BaseHTTPMiddleware

from .services.secrets import redact, redact_tree
from starlette.responses import JSONResponse, Response

# "testserver"/"testclient" are what the in-process test client sends.
def _warn(message: str) -> None:
    """Straight to stderr, which the phone app captures into its log file.

    A logger would depend on whatever logging configuration uvicorn set up; this
    line has to appear in the phone's log or the next round is another guess.
    """
    import sys

    print(f"security: {message}", file=sys.stderr, flush=True)

LOOPBACK_NAMES = {"localhost", "testserver", "testclient"}


class PublicBindRefused(RuntimeError):
    """Raised when the application is asked to listen on a non-loopback address."""


def _hostname(host: str) -> str:
    text = (host or "").strip()
    if text.startswith("["):  # [::1]:8000
        end = text.find("]")
        if end > 0:
            return text[1:end].lower()
    if text.count(":") > 1:  # a bare IPv6 address such as ::1, no port
        return text.lower()
    return text.split(":")[0].strip().lower()


def is_loopback_host(host: str) -> bool:
    name = _hostname(host)
    if not name:
        return False
    if name in LOOPBACK_NAMES:
        return True
    try:
        addr = ipaddress.ip_address(name)
    except ValueError:
        return False
    # On Android the peer of a connection to 127.0.0.1 arrives as the
    # IPv4-mapped address ::ffff:127.0.0.1, and ipaddress reports that as NOT
    # loopback. That single fact is what answered 403 to the app's own health
    # check on the phone while curl on a desktop got 200.
    mapped = getattr(addr, "ipv4_mapped", None)
    if mapped is not None:
        addr = mapped
    return addr.is_loopback


def assert_safe_bind(host: str) -> str:
    """Return the host when it is loopback, raise PublicBindRefused otherwise."""
    if not is_loopback_host(host):
        raise PublicBindRefused(
            f"رفض التشغيل على العنوان {host!r}: التطبيق لسه من غير تسجيل دخول، "
            "فمسموح يشتغل على 127.0.0.1 أو localhost بس."
        )
    return host


def client_is_loopback(request) -> bool:
    """True only when the TCP peer itself is a loopback address.

    The Host header is sent by the client and can say anything, so it is not a
    security boundary; the peer address comes from the socket.
    """
    peer = getattr(request, "client", None)
    host = getattr(peer, "host", "") if peer is not None else ""
    if not host:
        return False  # fail closed
    return is_loopback_host(host)


STATE_CHANGING = {"POST", "PUT", "PATCH", "DELETE"}


def lan_serving() -> bool:
    """The one case where a request from another machine may be read at all.

    LAN mode alone is not enough: the pairing token must exist, because the
    pairing layer is what stands in front of everything when the loopback guard
    steps aside. If the token is missing the answer is no, which is the same
    answer as before this function existed.
    """
    from . import auth, config

    if config.AUTH_MODE == "public":
        # Public multi-user mode: account sessions are the gate (below),
        # so the loopback guard steps aside exactly as in LAN mode.
        return True
    try:
        return auth.lan_mode() and auth.token_configured()
    except Exception:  # noqa: BLE001 - an unreadable setting is not permission
        return False


def origin_is_allowed(request, require_loopback: bool = True) -> bool:
    """Refuse a state-changing request a browser sent from another origin.

    A browser always states where a request came from: it sends Origin, and
    modern browsers send Sec-Fetch-*. So a request that looks like a browser
    request must carry a matching Origin; an Origin that is present must name
    the same host, must use the same scheme, and — unless LAN mode is serving —
    must be loopback. A plain local script that sends neither still works, so
    local tools are not locked out.
    """
    if request.method.upper() not in STATE_CHANGING:
        return True

    origin = request.headers.get("origin")
    looks_like_browser = any(
        request.headers.get(name)
        for name in ("sec-fetch-site", "sec-fetch-mode", "sec-fetch-dest", "referer")
    )

    if origin is None:
        return not looks_like_browser

    try:
        parsed = urlsplit(origin)
    except ValueError:
        return False
    if not parsed.scheme or not parsed.netloc:
        return False
    if require_loopback and not is_loopback_host(parsed.hostname or ""):
        return False
    host = (request.headers.get("host") or "").lower()
    if parsed.netloc.lower() != host:
        return False
    if parsed.scheme == request.url.scheme:
        return True
    # Behind a TLS-terminating proxy (the usual free-server shape) the
    # browser speaks https while uvicorn sees http; same host is enough.
    from . import config

    return config.AUTH_MODE == "public" and parsed.scheme == "https"


class RedactResponsesMiddleware(BaseHTTPMiddleware):
    """Scrub every JSON or text response on the way out.

    Tools, providers and error paths all reach the client through here, so a
    value that was missed upstream still cannot leave with a secret in it. Large
    responses pass through untouched rather than being buffered whole.
    """

    MAX_BYTES = 1_048_576

    async def dispatch(self, request, call_next):
        response = await call_next(request)
        content_type = response.headers.get("content-type", "")
        if content_type.startswith("text/event-stream"):
            # A stream cannot be inspected without being buffered, and buffering
            # it is exactly what would stop it being a stream. It is redacted as
            # it is produced instead, in app/streams.py: every token is masked
            # before it is saved and before it is sent.
            return response
        if not (content_type.startswith("application/json") or content_type.startswith("text/")):
            return response

        chunks = [chunk async for chunk in response.body_iterator]
        body = b"".join(chunks)
        headers = {key: value for key, value in response.headers.items() if key.lower() != "content-length"}

        if len(body) > self.MAX_BYTES:
            # Too big to inspect means too big to hand out unscrubbed.
            return JSONResponse(
                {"detail": "the response is too large to be checked for secrets, so it was not sent"},
                status_code=500,
            )

        if content_type.startswith("application/json"):
            try:
                data = json.loads(body.decode("utf-8"))
            except (UnicodeDecodeError, ValueError):
                text = body.decode("utf-8", errors="replace")
                return Response(
                    content=redact(text).encode("utf-8"),
                    status_code=response.status_code,
                    headers=headers,
                    media_type=content_type,
                )
            cleaned = json.dumps(redact_tree(data), ensure_ascii=False).encode("utf-8")
            return Response(content=cleaned, status_code=response.status_code, headers=headers, media_type=content_type)

        try:
            text = body.decode("utf-8")
        except UnicodeDecodeError:
            return JSONResponse({"detail": "the response could not be inspected"}, status_code=500)
        return Response(
            content=redact(text).encode("utf-8"),
            status_code=response.status_code,
            headers=headers,
            media_type=content_type,
        )


class LoopbackOnlyMiddleware(BaseHTTPMiddleware):
    # No path is exempt here, /api/health included: its answer names the
    # configured provider and which cloud providers hold keys, which is not
    # public information. The phone's own health check reaches it because
    # is_loopback_host unwraps the IPv4-mapped peer address Android reports
    # (::ffff:127.0.0.1); that fix, not an exemption, is what keeps a working
    # server from looking dead. PairingAuthMiddleware still exempts health
    # from the pairing session, which is a different gate.

    async def dispatch(self, request, call_next):
        # LAN mode with a pairing token is the documented way in from a phone;
        # everything else stays closed to the network exactly as before.
        open_to_the_lan = lan_serving()
        if not open_to_the_lan:
            if not client_is_loopback(request):
                # The phone log could only say "403"; the reason has to be in it too.
                _warn(f"loopback refused: path={request.url.path} "
                      f"client={getattr(request.client, 'host', None)!r} "
                      f"host={request.headers.get('host')!r}")
                return JSONResponse(
                    {"detail": "الطلبات من عناوين غير محلية مرفوضة لحد ما يتضاف تسجيل دخول."},
                    status_code=403,
                )
            if not is_loopback_host(request.headers.get("host", "")):
                _warn(f"host refused: path={request.url.path} "
                      f"host={request.headers.get('host')!r} "
                      f"client={getattr(request.client, 'host', None)!r}")
                return JSONResponse(
                    {"detail": "اسم المضيف في الطلب مش محلي."},
                    status_code=403,
                )
        # The origin check is never skipped: it is what stops another site from
        # driving this server through the user's browser. In LAN mode the
        # allowed origin is the server's own address, which is what the phone
        # sends; the cross-origin refusal stays exactly as strict.
        if not origin_is_allowed(request, require_loopback=not open_to_the_lan):
            return JSONResponse(
                {"detail": "طلب من أصل (origin) تاني مرفوض."},
                status_code=403,
            )
        return await call_next(request)


class PairingAuthMiddleware(BaseHTTPMiddleware):
    """In LAN mode, nothing is served without a session from a paired device.

    Loopback mode is untouched: this middleware passes everything through and the
    loopback guards above stay in charge. A refused attempt is counted per client
    address in the database, so a guessing loop is cut off rather than answered
    forever, and a restart does not hand the attacker a fresh count.
    """

    OPEN_PATHS = ("/pair", "/api/health", "/api/runtime/status", "/static")

    def __init__(self, app, max_failures: int | None = None, window_seconds: int | None = None):
        super().__init__(app)
        # Kept as overrides so a test or an operator can tighten the limit without
        # editing the settings; None means "use the configured value".
        self.max_failures = max_failures
        self.window_seconds = window_seconds

    def _client(self, request) -> str:
        from . import auth

        return auth.client_identity(request)

    async def dispatch(self, request, call_next):
        from . import auth, config

        if config.AUTH_MODE == "public":
            path = request.url.path
            # Phone poll/ack authenticate with the device token inside the
            # endpoint; without this the paired phone could never receive
            # commands in public mode.
            # Refresh is authenticated by the refresh token in its body:
            # requiring a still-valid access token first would make an
            # expired session unrefreshable. Privacy is a public notice.
            open_public = ("/", "/api/health", "/static", "/api/privacy",
                           "/api/users/register", "/api/users/login", "/api/users/guest",
                           "/api/supabase/auth/refresh",
                           "/api/phone/pair", "/api/phone/poll", "/api/phone/ack")
            if any(path == p or path.startswith(p + "/") for p in open_public):
                return await call_next(request)
            from .users import supabase_shadow_user, user_from_request

            if user_from_request(request) is not None:
                return await call_next(request)
            # A verified Supabase session is a real login too (owner
            # included); verification is cached in app.users so this
            # does not add an outbound call per endpoint.
            if supabase_shadow_user(request) is not None:
                return await call_next(request)
            return JSONResponse({"detail": "login required"}, status_code=401)

        if not auth.lan_mode():
            return await call_next(request)

        path = request.url.path
        if any(path == open_path or path.startswith(open_path + "/") for open_path in self.OPEN_PATHS):
            return await call_next(request)

        client = self._client(request)

        # A paired device is served before the failure counter is consulted: one
        # client guessing must never lock out the device that already paired.
        cookie = request.cookies.get(auth.cookie_name())
        if auth.read_session(cookie) is not None:
            auth.clear_failures(client)
            return await call_next(request)

        header = request.headers.get("authorization", "")
        if header.lower().startswith("bearer ") and auth.check_token(header[7:].strip()):
            auth.clear_failures(client)
            return await call_next(request)

        remaining = auth.lockout_remaining(client, self.max_failures, self.window_seconds)
        if remaining:
            return JSONResponse(
                {"detail": "too many attempts, wait and try again", "retry_after_seconds": remaining},
                status_code=429,
                headers={"retry-after": str(remaining)},
            )

        auth.note_failure(client, self.window_seconds)
        return JSONResponse({"detail": "pair this device first"}, status_code=401)
