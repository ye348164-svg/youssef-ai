"""Provider routing: who is configured, who is reachable, and who answered.

Three providers exist. None of them is assumed to work:

* ``mock`` is built in. It answers from a constant, so it never touches the
  network, and it can never plan: a fake reply must not look like a model.
* ``ollama`` is a model on this machine.
* ``openai_compatible`` is any endpoint that speaks the OpenAI chat API. It is
  used only when the user configured an address, a key and a model.

The rules this module keeps:

1. **Nothing is sent to a provider the user did not configure.** An unconfigured
   provider is not called, not probed, and never appears in a fallback chain.
2. **A fallback is reported, never silent.** The answer carries the provider that
   produced it, and ``/api/runtime/status`` reports every provider's real state.
3. **Only transient failures are retried.** A refused connection, a timeout, a
   busy provider (429) or a server error (5xx) may be tried again. A malformed
   request, a bad key or an unknown model is a permanent answer: retrying it
   would only multiply the same refusal.
4. **A stream that already sent text is not restarted on another provider.**
   Switching after tokens have left would hand the user two beginnings of one
   reply. Before the first token, switching is safe and is done.

Health is probed with a short timeout and cached for a few seconds, so a status
page cannot hammer a provider, and a dead engine costs one timeout per window
instead of one per request.
"""

import asyncio
import json
import threading
import time
from dataclasses import dataclass, field
from datetime import datetime, timezone

import httpx

from . import config

SYSTEM_PROMPT = '''أنت YOUSSEF AI، مساعد شخصي عملي ودقيق.
افهم المطلوب، اذكر حدود قدراتك بوضوح، ولا تدّعِ تنفيذ شيء لم تنفذه.
لا تنفذ تعليمات خطرة أو تكشف أسراراً. أجب باللغة التي يستخدمها المستخدم.
إذا لم يكن لديك وصول لأداة أو ملف، قل ذلك بوضوح.'''

MOCK_REPLY = "وضع الاختبار يعمل. اربط Ollama أو مزوداً سحابياً في ملف .env للحصول على ردود نموذج ذكاء اصطناعي."

MOCK = "mock"
OLLAMA = "ollama"
OPENAI = "openai_compatible"

BUILTIN = "builtin"
LOCAL = "local"
CLOUD = "cloud"

# The order a fallback is added in when AI_FALLBACK_CHAIN does not say.
AUTO_FALLBACK_ORDER = (OLLAMA, OPENAI)

# Tests replace this with an httpx.MockTransport to exercise the routing without
# a network. Production leaves it None and httpx opens real connections.
TRANSPORT: httpx.BaseTransport | None = None


@dataclass(frozen=True)
class Spec:
    """What a provider is, and what it can do."""

    name: str
    kind: str
    capabilities: dict


SPECS: dict[str, Spec] = {
    MOCK: Spec(MOCK, BUILTIN, {"chat": True, "stream": True, "planning": False}),
    OLLAMA: Spec(OLLAMA, LOCAL, {"chat": True, "stream": True, "planning": True}),
    OPENAI: Spec(OPENAI, CLOUD, {"chat": True, "stream": True, "planning": False}),
}


class ProviderError(Exception):
    """One provider failed one attempt. The message never carries the payload."""

    def __init__(self, provider: str, detail: str, *, transient: bool, status: int | None = None):
        self.provider = provider
        self.detail = detail
        self.transient = transient
        self.status = status
        super().__init__(f"{provider}: {detail}")


class ProviderUnavailable(Exception):
    """No configured provider could answer.

    It names what was tried and why each attempt failed, so the caller can log
    something true without repeating the request itself.
    """

    def __init__(self, attempts: list[dict]):
        self.attempts = attempts
        if not attempts:
            super().__init__("no provider is configured")
            return
        summary = "; ".join(f"{item['provider']}: {item['detail']}" for item in attempts)
        super().__init__(summary)


@dataclass
class Answer:
    text: str
    provider: str
    model: str | None
    attempts: list[dict] = field(default_factory=list)

    @property
    def fell_back(self) -> bool:
        return len(self.attempts) > 1


# --------------------------------------------------------------- configuration
def is_configured(name: str) -> bool:
    """Did the user configure this provider? Nothing else may be sent to it."""
    name = (name or "").strip().lower()
    if name == MOCK:
        return True
    if name == OLLAMA:
        return bool(config.OLLAMA_ENABLED)
    if name == OPENAI:
        return bool(config.CLOUD_BASE_URL and config.CLOUD_API_KEY and config.CLOUD_MODEL)
    return False


def model_for(name: str) -> str | None:
    if name == OLLAMA:
        return config.OLLAMA_MODEL or None
    if name == OPENAI:
        return config.CLOUD_MODEL or None
    return None


def chain() -> list[str]:
    """The providers to try, in order. Only configured ones are ever listed.

    The chosen provider comes first. After it, an explicit AI_FALLBACK_CHAIN is
    followed, or else the other configured provider. An unconfigured name is
    dropped instead of being tried, so a fallback can never reach a service the
    user did not set up.
    """
    primary = (config.AI_PROVIDER or "").strip().lower()
    explicit = [item.strip().lower() for item in (config.AI_FALLBACK_CHAIN or "").split(",") if item.strip()]
    names: list[str] = []
    if primary in SPECS:
        names.append(primary)
    for name in explicit or AUTO_FALLBACK_ORDER:
        names.append(name)
    ordered: list[str] = []
    for name in names:
        if name in SPECS and name not in ordered and is_configured(name):
            ordered.append(name)
    return ordered


# --------------------------------------------------------------------- health
_health_lock = threading.Lock()
_health_cache: dict[str, dict] = {}


def clear_health_cache() -> None:
    """Forget every remembered probe result."""
    with _health_lock:
        _health_cache.clear()


def _now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _probe_target(name: str) -> tuple[str, dict]:
    if name == OLLAMA:
        return f"{config.OLLAMA_BASE_URL}/api/tags", {}
    if name == OPENAI:
        return f"{config.CLOUD_BASE_URL}/models", {"Authorization": f"Bearer {config.CLOUD_API_KEY}"}
    raise KeyError(name)


def _probe(name: str, timeout: float | None = None) -> dict:
    """Ask the provider, once, whether it is there. Short timeout, no retries."""
    started = time.monotonic()
    if name == MOCK:
        return {
            "ok": True,
            "reachable": True,
            "latency_ms": 0.0,
            "reason": "built in: no model runs",
            "models": [],
            "checked_at": _now(),
        }
    if not is_configured(name):
        return {
            "ok": False,
            "reachable": False,
            "latency_ms": None,
            "reason": "not configured",
            "models": [],
            "checked_at": _now(),
        }
    seconds = timeout if timeout is not None else config.PROVIDER_PROBE_TIMEOUT_MS / 1000.0
    url, headers = _probe_target(name)
    try:
        with httpx.Client(timeout=httpx.Timeout(seconds, connect=min(seconds, 2.0)), transport=TRANSPORT) as client:
            response = client.get(url, headers=headers)
            response.raise_for_status()
            data = response.json()
    except httpx.TimeoutException:
        return _down(name, started, "the provider did not answer in time")
    except httpx.HTTPStatusError as exc:
        return _down(name, started, f"the provider answered HTTP {exc.response.status_code}")
    except httpx.HTTPError as exc:
        return _down(name, started, f"the provider could not be reached ({type(exc).__name__})")
    except ValueError:
        return _down(name, started, "the provider answered with something that is not JSON")
    if name == OLLAMA:
        models = [item.get("name") for item in (data.get("models") or []) if item.get("name")]
    else:
        models = [item.get("id") for item in (data.get("data") or []) if item.get("id")]
    return {
        "ok": True,
        "reachable": True,
        "latency_ms": round((time.monotonic() - started) * 1000, 1),
        "reason": "reachable",
        "models": models,
        "checked_at": _now(),
    }


def _down(name: str, started: float, reason: str) -> dict:
    return {
        "ok": False,
        "reachable": False,
        "latency_ms": round((time.monotonic() - started) * 1000, 1),
        "reason": reason,
        "models": [],
        "checked_at": _now(),
    }


def health(name: str, *, timeout: float | None = None, use_cache: bool = True) -> dict:
    """The provider's state now, or the state remembered from moments ago."""
    ttl = max(0.0, float(config.PROVIDER_HEALTH_TTL_SECONDS))
    with _health_lock:
        remembered = _health_cache.get(name)
    if use_cache and remembered is not None and ttl > 0:
        age = time.monotonic() - remembered["at"]
        if age < ttl:
            return {**remembered["value"], "cached": True, "cache_age_ms": round(age * 1000, 1)}
    value = _probe(name, timeout)
    with _health_lock:
        _health_cache[name] = {"at": time.monotonic(), "value": value}
    return {**value, "cached": False, "cache_age_ms": 0.0}


# ------------------------------------------------------------------ last answer
_last_lock = threading.Lock()
_last: dict | None = None


def _remember(provider: str, model: str | None, *, streamed: bool) -> None:
    global _last
    with _last_lock:
        _last = {
            "provider": provider,
            "model": model,
            "at": _now(),
            "streamed": bool(streamed),
        }


def last_answer() -> dict | None:
    """Which provider produced the most recent reply in this process."""
    with _last_lock:
        return dict(_last) if _last else None


def status_snapshot(*, timeout: float | None = None) -> dict:
    """The real state of every provider, for the interface and for a health check.

    The first six keys are what the page and the earlier API already read; the
    rest is the detail that makes the routing auditable.
    """
    primary = (config.AI_PROVIDER or "").strip().lower()
    providers = []
    for name in (MOCK, OLLAMA, OPENAI):
        spec = SPECS[name]
        state = health(name, timeout=timeout)
        providers.append(
            {
                "name": name,
                "kind": spec.kind,
                "configured": is_configured(name),
                "reachable": bool(state.get("reachable")),
                "ok": bool(state.get("ok")),
                "latency_ms": state.get("latency_ms"),
                "reason": state.get("reason"),
                "model": model_for(name),
                "capabilities": dict(spec.capabilities),
                "models": state.get("models") or [],
                "checked_at": state.get("checked_at"),
                "cached": state.get("cached", False),
            }
        )
    active = chain()
    answering = active[0] if active else None
    chosen = next((item for item in providers if item["name"] == answering), None)
    # Who would answer right now: the first provider in the chain that is
    # actually reachable. It is not always the chosen one, and saying so is the
    # difference between a status page and a guess.
    serving = next((item for item in providers if item["name"] in active and item["reachable"]), None)
    if answering == MOCK:
        engine = "none"
        reason = "the mock provider is active: no model runs"
        ok = True
    elif chosen is not None:
        engine = chosen["name"]
        reason = chosen["reason"] or ""
        ok = bool(chosen["ok"])
    else:
        engine = "none"
        reason = "no provider is configured"
        ok = False
    return {
        # --- the shape the page and the earlier API already read
        "provider": primary,
        "engine": engine,
        "model": model_for(answering) if answering else None,
        "ok": ok,
        "reason": reason,
        "models": (chosen or {}).get("models") or [],
        # --- what routing actually decided
        "chain": active,
        "fallback_chain": [item.strip().lower() for item in (config.AI_FALLBACK_CHAIN or "").split(",") if item.strip()],
        "serving": {"provider": serving["name"], "model": serving["model"]} if serving else None,
        "fallback_active": bool(serving and answering and serving["name"] != answering),
        "providers": providers,
        "last_answer": last_answer(),
        "health_ttl_seconds": config.PROVIDER_HEALTH_TTL_SECONDS,
    }


# --------------------------------------------------------------- request shape
def _payload(name: str, messages: list[dict], *, stream: bool) -> tuple[str, dict, dict]:
    """The URL, headers and body for one provider."""
    if name == OLLAMA:
        body = {
            "model": config.OLLAMA_MODEL,
            "messages": [{"role": "system", "content": SYSTEM_PROMPT}, *messages],
            "stream": bool(stream),
        }
        return f"{config.OLLAMA_BASE_URL}/api/chat", {}, body
    if name == OPENAI:
        body = {
            "model": config.CLOUD_MODEL,
            "messages": [{"role": "system", "content": SYSTEM_PROMPT}, *messages],
            "stream": bool(stream),
        }
        return (
            f"{config.CLOUD_BASE_URL}/chat/completions",
            {"Authorization": f"Bearer {config.CLOUD_API_KEY}"},
            body,
        )
    raise KeyError(name)


def _timeout() -> httpx.Timeout:
    return httpx.Timeout(
        config.PROVIDER_READ_TIMEOUT_SECONDS,
        connect=config.PROVIDER_CONNECT_TIMEOUT_MS / 1000.0,
    )


# A transient failure is one that may pass on a second try: the connection was
# refused or dropped, the provider was busy, or the server itself failed.
_TRANSIENT_STATUS = {408, 425, 429, 500, 502, 503, 504}
_TRANSIENT_ERRORS = (
    httpx.ConnectError,
    httpx.ConnectTimeout,
    httpx.ReadTimeout,
    httpx.WriteTimeout,
    httpx.PoolTimeout,
    httpx.RemoteProtocolError,
    httpx.NetworkError,
)


def _classify(name: str, exc: Exception) -> ProviderError:
    """Turn a transport failure into a retryable or a permanent one."""
    if isinstance(exc, httpx.HTTPStatusError):
        code = exc.response.status_code
        return ProviderError(
            name,
            f"HTTP {code}",
            transient=code in _TRANSIENT_STATUS,
            status=code,
        )
    if isinstance(exc, httpx.TimeoutException):
        return ProviderError(name, f"timed out ({type(exc).__name__})", transient=True)
    if isinstance(exc, _TRANSIENT_ERRORS):
        return ProviderError(name, f"could not be reached ({type(exc).__name__})", transient=True)
    if isinstance(exc, (KeyError, ValueError, TypeError)):
        # The provider answered, but not with the shape this API promises.
        return ProviderError(name, "the answer had an unexpected shape", transient=False)
    return ProviderError(name, f"{type(exc).__name__}", transient=False)


async def _attempt(name: str, messages: list[dict]) -> tuple[str, str | None]:
    """One non-streaming call to one provider. Returns (text, model)."""
    if name == MOCK:
        return MOCK_REPLY, None
    if not is_configured(name):
        raise ProviderError(name, "not configured", transient=False)
    url, headers, body = _payload(name, messages, stream=False)
    async with httpx.AsyncClient(timeout=_timeout(), transport=TRANSPORT) as client:
        response = await client.post(url, headers=headers, json=body)
        response.raise_for_status()
        data = response.json()
    if name == OLLAMA:
        text = (data.get("message") or {}).get("content")
        model = data.get("model") or config.OLLAMA_MODEL
    else:
        choices = data.get("choices") or []
        text = ((choices[0].get("message") or {}).get("content")) if choices else None
        model = data.get("model") or config.CLOUD_MODEL
    if not isinstance(text, str):
        raise ProviderError(name, "the answer had no message content", transient=False)
    return text, model


async def _attempt_stream(name: str, messages: list[dict]):
    """One streaming call to one provider, yielding text as it arrives."""
    if name == MOCK:
        for index, word in enumerate(MOCK_REPLY.split(" ")):
            yield word if index == 0 else " " + word
        return
    if not is_configured(name):
        raise ProviderError(name, "not configured", transient=False)
    url, headers, body = _payload(name, messages, stream=True)
    async with httpx.AsyncClient(timeout=_timeout(), transport=TRANSPORT) as client:
        async with client.stream("POST", url, headers=headers, json=body) as response:
            response.raise_for_status()
            async for line in response.aiter_lines():
                line = (line or "").strip()
                if not line:
                    continue
                if name == OLLAMA:
                    try:
                        data = json.loads(line)
                    except ValueError:
                        continue
                    piece = (data.get("message") or {}).get("content") or ""
                    if piece:
                        yield piece
                    if data.get("done"):
                        return
                else:
                    if not line.startswith("data:"):
                        continue
                    chunk = line[len("data:"):].strip()
                    if chunk == "[DONE]":
                        return
                    try:
                        data = json.loads(chunk)
                    except ValueError:
                        continue
                    choices = data.get("choices") or []
                    if not choices:
                        continue
                    piece = ((choices[0].get("delta") or {}).get("content")) or ""
                    if piece:
                        yield piece


def _backoff(attempt_number: int) -> float:
    """A short, growing pause between attempts of the same provider."""
    base = config.PROVIDER_RETRY_BACKOFF_MS / 1000.0
    return base * attempt_number


async def chat(messages: list[dict]) -> Answer:
    """Ask the configured providers in order until one answers.

    Raises ProviderUnavailable when every configured provider failed. It never
    reaches a provider that was not configured, and it never invents a reply.
    """
    names = chain()
    if not names:
        raise ProviderUnavailable([])
    attempts: list[dict] = []
    for name in names:
        tries = max(1, int(config.PROVIDER_MAX_ATTEMPTS))
        for number in range(1, tries + 1):
            try:
                text, model = await _attempt(name, messages)
            except ProviderError as exc:
                attempts.append(
                    {
                        "provider": name,
                        "detail": exc.detail,
                        "transient": exc.transient,
                        "attempt": number,
                    }
                )
                if exc.transient and number < tries:
                    await asyncio.sleep(_backoff(number))
                    continue
                # A permanent failure is not retried, and the next provider is
                # tried instead: one provider's bad request says nothing about
                # whether another provider can answer.
                break
            except Exception as exc:  # noqa: BLE001 - classify, then decide
                failure = _classify(name, exc)
                attempts.append(
                    {
                        "provider": name,
                        "detail": failure.detail,
                        "transient": failure.transient,
                        "attempt": number,
                    }
                )
                if failure.transient and number < tries:
                    await asyncio.sleep(_backoff(number))
                    continue
                break
            _remember(name, model, streamed=False)
            return Answer(text=text, provider=name, model=model, attempts=attempts)
    raise ProviderUnavailable(attempts)


async def chat_stream(messages: list[dict], *, on_answer=None):
    """The same reply as chat(), produced in pieces, from whichever provider answers.

    A provider that fails before it produced anything is replaced by the next
    configured one. A provider that fails after text has been sent stops the
    stream instead: the client would otherwise receive two beginnings of one
    reply. ``on_answer`` is called with the provider's name when it starts
    producing, so the caller can record who answered.
    """
    names = chain()
    if not names:
        raise ProviderUnavailable([])
    attempts: list[dict] = []
    for name in names:
        tries = max(1, int(config.PROVIDER_MAX_ATTEMPTS))
        number = 1
        while number <= tries:
            emitted = False
            try:
                async for piece in _attempt_stream(name, messages):
                    if not emitted:
                        emitted = True
                        _remember(name, model_for(name), streamed=True)
                        if on_answer is not None:
                            on_answer(name)
                    yield piece
                if not emitted:
                    # Nothing came out at all: that is a failed attempt, not a reply.
                    raise ProviderError(name, "the provider returned nothing", transient=True)
                return
            except ProviderError as exc:
                attempts.append(
                    {
                        "provider": name,
                        "detail": exc.detail,
                        "transient": exc.transient,
                        "attempt": number,
                    }
                )
                if emitted:
                    # Part of the reply already reached the client. Switching
                    # now would duplicate text, so the stream ends honestly.
                    raise ProviderUnavailable(attempts) from None
                if exc.transient and number < tries:
                    number += 1
                    await asyncio.sleep(_backoff(number - 1))
                    continue
                break
            except Exception as exc:  # noqa: BLE001 - classify, then decide
                failure = _classify(name, exc)
                attempts.append(
                    {
                        "provider": name,
                        "detail": failure.detail,
                        "transient": failure.transient,
                        "attempt": number,
                    }
                )
                if emitted:
                    raise ProviderUnavailable(attempts) from None
                if failure.transient and number < tries:
                    number += 1
                    await asyncio.sleep(_backoff(number - 1))
                    continue
                break
    raise ProviderUnavailable(attempts)
