"""Transport-level guards.

Until authentication exists, the application must not be reachable from another
machine. Two independent checks enforce that:

* the launcher (``run.py``) refuses to bind to anything that is not a loopback
  address, so ``--host 0.0.0.0`` exits with an error instead of serving;
* the application itself rejects any request whose Host header is not a loopback
  name, so a public bind cannot serve traffic even if the launcher is bypassed.
"""

import ipaddress

from starlette.middleware.base import BaseHTTPMiddleware
from starlette.responses import JSONResponse

# "testserver"/"testclient" are what the in-process test client sends.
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
        return ipaddress.ip_address(name).is_loopback
    except ValueError:
        return False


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


class LoopbackOnlyMiddleware(BaseHTTPMiddleware):
    async def dispatch(self, request, call_next):
        if not client_is_loopback(request):
            return JSONResponse(
                {"detail": "الطلبات من عناوين غير محلية مرفوضة لحد ما يتضاف تسجيل دخول."},
                status_code=403,
            )
        if not is_loopback_host(request.headers.get("host", "")):
            return JSONResponse(
                {"detail": "اسم المضيف في الطلب مش محلي."},
                status_code=403,
            )
        return await call_next(request)
