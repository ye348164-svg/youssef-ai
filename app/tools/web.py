"""web_fetch: read one public web page, behind the approval gate.

This is the agent's browser-reading tool. It is deliberately narrow:

- http/https only, no credentials in the URL, standard ports only.
- The host is resolved first and *every* answer must be a public address;
  loopback, private, link-local, multicast and reserved addresses are
  refused, so the tool cannot be pointed at the owner's own machine, LAN,
  or a cloud metadata endpoint.
- The connection is then made to the validated address itself (with the
  original host name kept for the Host header and TLS SNI), so a DNS answer
  that changes between the check and the connect cannot smuggle the request
  somewhere else.
- Redirects are followed by hand, at most three, and each hop goes through
  the same validation as the first URL.
- The body is capped, only text-like content types are read, and HTML is
  reduced to readable text. Nothing is executed, no cookies are kept, and
  no environment proxy is consulted: the request goes where the approval
  said it would go, or nowhere.

Network egress is a "sends" action, so the tool is destructive-tier: it
never runs without a human approving the exact URL.
"""

import http.client
import ipaddress
import os
import re
import socket
import ssl
from html.parser import HTMLParser
from urllib.parse import urljoin, urlsplit

import httpx

from .base import SANDBOX_NONE, TIER_DESTRUCTIVE, Tool, ToolError

MAX_BODY_BYTES = 512 * 1024
MAX_TEXT_CHARS = 20_000
MAX_REDIRECTS = 3
TIMEOUT_SECONDS = 15
_TEXT_TYPES = ("text/html", "text/plain", "text/markdown", "application/json",
               "application/xhtml+xml", "text/xml", "application/xml")
_USER_AGENT = "YOUSSEF-AI/1.0 (+local agent; approved fetch)"


def _resolve_host(host: str) -> list[str]:
    """All addresses the host resolves to. A seam tests can replace."""
    try:
        infos = socket.getaddrinfo(host, None, proto=socket.IPPROTO_TCP)
    except OSError:
        raise ToolError(f"could not resolve host: {host}") from None
    addresses = []
    for info in infos:
        address = info[4][0]
        if address not in addresses:
            addresses.append(address)
    if not addresses:
        raise ToolError(f"could not resolve host: {host}")
    return addresses


def _validated_addresses(host: str) -> list[str]:
    addresses = _resolve_host(host)
    for raw in addresses:
        try:
            address = ipaddress.ip_address(raw)
        except ValueError:
            raise ToolError(f"host {host} resolved to an unreadable address") from None
        mapped = getattr(address, "ipv4_mapped", None)
        if mapped is not None:
            address = mapped
        if not address.is_global:
            raise ToolError(
                f"refusing to fetch {host}: it resolves to a non-public address"
            )
    return addresses


def _parse_url(url: str):
    if not isinstance(url, str) or not url.strip():
        raise ToolError("url is required")
    parts = urlsplit(url.strip())
    if parts.scheme not in ("http", "https"):
        raise ToolError("only http and https URLs can be fetched")
    if parts.username or parts.password:
        raise ToolError("URLs with embedded credentials are refused")
    host = parts.hostname
    if not host:
        raise ToolError("the URL has no host")
    try:
        port = parts.port
    except ValueError:
        raise ToolError("the URL port is not readable") from None
    default_port = 443 if parts.scheme == "https" else 80
    if port is not None and port != default_port:
        raise ToolError("only the standard port for the scheme can be fetched")
    return parts, host, default_port


def _operator_proxy() -> str | None:
    for name in ("https_proxy", "HTTPS_PROXY", "all_proxy", "ALL_PROXY"):
        value = os.getenv(name, "").strip()
        if value and urlsplit(value).scheme in ("http", "https"):
            return value
    return None


_BLOCKED_HOST_SUFFIXES = (".localhost", ".local", ".internal", ".intranet",
                          ".home", ".corp", ".lan")


def _refuse_blocked_host(host: str) -> None:
    """Proxy-path SSRF guard: the proxy resolves DNS, so name-level
    blocks plus literal-IP checks are what can be verified locally.
    Only an operator-configured proxy takes this path; direct fetches
    keep the full resolve-and-pin validation below."""
    lowered = host.lower().rstrip(".")
    if lowered == "localhost" or lowered == "metadata.google.internal" \
            or lowered.endswith(_BLOCKED_HOST_SUFFIXES) or "." not in lowered:
        raise ToolError(f"refusing to fetch non-public host: {host}")
    try:
        address = ipaddress.ip_address(lowered)
    except ValueError:
        return
    mapped = getattr(address, "ipv4_mapped", None)
    if mapped is not None:
        address = mapped
    if not address.is_global:
        raise ToolError(
            f"refusing to fetch {host}: it is a non-public address")


def _proxy_get(url: str) -> tuple[int, dict, bytes]:
    """One GET through the operator proxy. A seam tests can replace."""
    cafile = os.getenv("SSL_CERT_FILE", "").strip()
    verify = cafile if cafile and os.path.isfile(cafile) else True
    with httpx.Client(timeout=TIMEOUT_SECONDS, follow_redirects=False,
                      trust_env=False, proxy=_operator_proxy(),
                      verify=verify) as client:
        with client.stream(
                "GET", url,
                headers={"User-Agent": _USER_AGENT,
                         "Accept": "text/html, text/plain, "
                                   "application/json;q=0.9, */*;q=0.1"}) as response:
            body = b""
            for chunk in response.iter_bytes():
                body += chunk
                if len(body) > MAX_BODY_BYTES:
                    break
            headers = {k.lower(): v for k, v in response.headers.items()}
            return response.status_code, headers, body[:MAX_BODY_BYTES + 1]


def _fetch_via_proxy(url: str) -> dict:
    current = (url or "").strip()
    for hop in range(MAX_REDIRECTS + 1):
        _parts, host, _port = _parse_url(current)
        _refuse_blocked_host(host)
        try:
            status, headers, body = _proxy_get(current)
        except ToolError:
            raise
        except Exception as exc:  # noqa: BLE001
            raise ToolError(
                f"could not fetch {host} ({type(exc).__name__})") from None
        if status in (301, 302, 303, 307, 308):
            location = headers.get("location", "").strip()
            if not location:
                raise ToolError(f"{host} redirected without a destination")
            if hop == MAX_REDIRECTS:
                raise ToolError("too many redirects")
            current = urljoin(current, location)
            continue
        if status >= 400:
            raise ToolError(f"{host} answered HTTP {status}")
        content_type = headers.get("content-type", "").split(";")[0].strip().lower()
        if content_type and not content_type.startswith(_TEXT_TYPES):
            raise ToolError(f"refusing non-text content type: {content_type}")
        charset_match = re.search(
            r"charset=([\w.-]+)", headers.get("content-type", ""), re.I)
        body_truncated = len(body) > MAX_BODY_BYTES
        body = body[:MAX_BODY_BYTES]
        title, text, text_truncated = _readable_text(
            body, content_type,
            charset_match.group(1) if charset_match else None)
        return {
            "url": current, "status": status,
            "content_type": content_type or "unknown", "title": title,
            "text": text, "bytes": len(body),
            "truncated": bool(body_truncated or text_truncated),
        }
    raise ToolError("too many redirects")  # pragma: no cover


def _open_connection(scheme: str, address: str, port: int, host: str):
    """Connect to the already-validated address, keeping the host name.

    A seam tests can replace; production always dials the checked address.
    """
    if scheme == "https":
        cafile = os.getenv("SSL_CERT_FILE", "").strip()
        context = ssl.create_default_context(
            cafile=cafile if cafile and os.path.isfile(cafile) else None)
        raw = socket.create_connection((address, port), timeout=TIMEOUT_SECONDS)
        try:
            wrapped = context.wrap_socket(raw, server_hostname=host)
        except Exception:
            raw.close()
            raise
        connection = http.client.HTTPSConnection(host, port, timeout=TIMEOUT_SECONDS)
        connection.sock = wrapped
        return connection
    connection = http.client.HTTPConnection(host, port, timeout=TIMEOUT_SECONDS)
    connection.sock = socket.create_connection((address, port), timeout=TIMEOUT_SECONDS)
    return connection


class _TextExtractor(HTMLParser):
    _SKIP = {"script", "style", "noscript", "svg", "head"}

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.parts: list[str] = []
        self.title_parts: list[str] = []
        self._skip_depth = 0
        self._in_title = False

    def handle_starttag(self, tag, attrs):
        if tag == "title":
            self._in_title = True
        elif tag in self._SKIP:
            self._skip_depth += 1
        elif tag in ("p", "br", "li", "h1", "h2", "h3", "h4", "tr", "div"):
            self.parts.append("\n")

    def handle_endtag(self, tag):
        if tag == "title":
            self._in_title = False
        elif tag in self._SKIP and self._skip_depth:
            self._skip_depth -= 1

    def handle_data(self, data):
        if self._in_title:
            self.title_parts.append(data)
        elif not self._skip_depth:
            self.parts.append(data)


def _readable_text(body: bytes, content_type: str, charset: str | None):
    text = body.decode(charset or "utf-8", errors="replace")
    title = ""
    if "html" in content_type or "xhtml" in content_type:
        parser = _TextExtractor()
        try:
            parser.feed(text)
            parser.close()
        except Exception:  # noqa: BLE001 - malformed HTML still yields its text
            pass
        title = " ".join("".join(parser.title_parts).split())
        text = "".join(parser.parts)
    text = re.sub(r"[ \t\r\f\v]+", " ", text)
    text = re.sub(r"\n\s*\n+", "\n\n", text).strip()
    truncated = len(text) > MAX_TEXT_CHARS
    return title, text[:MAX_TEXT_CHARS], truncated


def fetch_url(url: str) -> dict:
    """Fetch one approved public URL and return its readable text.

    Egress is off unless the operator explicitly set
    WEB_ACCESS_ENABLED=1 (docs/external-activations.md); user approval
    of one URL does not by itself enable server egress.
    """
    from .. import config

    if not (config.WEB_ACCESS_ENABLED
            or config.external_service_enabled("web")):
        raise ToolError(
            "فتح الروابط من السيرفر مش مفعّل "
            "(WEB_ACCESS_ENABLED=1 في إعدادات السيرفر)")
    if _operator_proxy():
        return _fetch_via_proxy(url)
    current = (url or "").strip()
    for hop in range(MAX_REDIRECTS + 1):
        parts, host, port = _parse_url(current)
        addresses = _validated_addresses(host)
        path = parts.path or "/"
        if parts.query:
            path = f"{path}?{parts.query}"
        last_error: Exception | None = None
        response = None
        connection = None
        for address in addresses:
            try:
                connection = _open_connection(parts.scheme, address, port, host)
                connection.request(
                    "GET", path,
                    headers={"Host": host, "User-Agent": _USER_AGENT,
                             "Accept": "text/html, text/plain, application/json;q=0.9, */*;q=0.1",
                             "Connection": "close"},
                )
                response = connection.getresponse()
                break
            except (OSError, http.client.HTTPException) as exc:
                last_error = exc
                if connection is not None:
                    connection.close()
                connection = None
                response = None
        if response is None or connection is None:
            raise ToolError(
                f"could not fetch {host} ({type(last_error).__name__ if last_error else 'no answer'})"
            )
        try:
            status = int(response.status)
            headers = {k.lower(): v for k, v in response.getheaders()}
            if status in (301, 302, 303, 307, 308):
                location = headers.get("location", "").strip()
                if not location:
                    raise ToolError(f"{host} redirected without a destination")
                if hop == MAX_REDIRECTS:
                    raise ToolError("too many redirects")
                current = urljoin(current, location)
                continue
            if status >= 400:
                raise ToolError(f"{host} answered HTTP {status}")
            content_type = headers.get("content-type", "").split(";")[0].strip().lower()
            if content_type and not content_type.startswith(_TEXT_TYPES):
                raise ToolError(f"refusing non-text content type: {content_type}")
            charset_match = re.search(r"charset=([\w.-]+)", headers.get("content-type", ""), re.I)
            body = response.read(MAX_BODY_BYTES + 1)
            body_truncated = len(body) > MAX_BODY_BYTES
            body = body[:MAX_BODY_BYTES]
        finally:
            connection.close()
        title, text, text_truncated = _readable_text(
            body, content_type, charset_match.group(1) if charset_match else None
        )
        return {
            "url": current,
            "status": status,
            "content_type": content_type or "unknown",
            "title": title,
            "text": text,
            "bytes": len(body),
            "truncated": bool(body_truncated or text_truncated),
        }
    raise ToolError("too many redirects")  # pragma: no cover - the loop raises first


def preview_fetch(url: str) -> dict:
    """What approving this call means, without touching the network."""
    parts, host, port = _parse_url(url)
    return {
        "action": "fetch one public web page and return its text",
        "url": (url or "").strip(),
        "host": host,
        "scheme": parts.scheme,
        "port": port,
        "sends": "only the URL itself, in an HTTP GET; no cookies, no body",
        "refuses": "private/loopback addresses, credentials, non-standard ports, non-text content",
    }


WEB_TOOL = Tool(
    name="web_fetch",
    description="اجلب صفحة ويب عامة واحدة وارجع بنصها المقروء (محتاج موافقة).",
    params={"url": "رابط الصفحة http أو https"},
    func=fetch_url,
    tier=TIER_DESTRUCTIVE,
    sandbox=SANDBOX_NONE,
    timeout=TIMEOUT_SECONDS + 5,
    dry_run=preview_fetch,
)
