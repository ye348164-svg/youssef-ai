"""The chat entry points, on top of the provider layer.

The routing itself lives in ``providers``: which providers exist, which of them
the user configured, which one is reachable, and which one answered. This module
keeps the two functions the rest of the app calls, so a caller that only wants
the text does not have to know about routing.

``complete_json`` is different on purpose. The planner talks to the local model
only: a plan that silently reached a paid endpoint would break both the budget
rule and the promise that nothing leaves this machine.
"""

import json
import threading

import httpx

from . import config, providers
from .providers import MOCK_REPLY, SYSTEM_PROMPT  # noqa: F401 - re-exported for callers


async def chat(messages, system: str | None = None):
    """The reply, from the first configured provider that answers.

    ``system`` is the assembled prompt from ``prompt_assembly``: base rules, then
    what is known about the user, then lessons. None means the built-in prompt.

    Raises ``providers.ProviderUnavailable`` when none can. Nothing is invented
    and nothing is sent to a provider the user did not configure.
    """
    answer = await providers.chat(messages, system=system)
    return answer.text


async def chat_with_provider(messages, system: str | None = None):
    """The reply together with the provider that produced it."""
    return await providers.chat(messages, system=system)


async def chat_stream(messages, on_answer=None, system: str | None = None, on_notice=None):
    """The same reply as chat(), produced in pieces.

    The provider is asked to stream; the mock provider answers in words so a
    stream can be exercised without a model. A provider that fails before it
    produced anything is replaced by the next configured one; one that fails
    after text has been sent stops the stream instead of starting over.
    """
    async for piece in providers.chat_stream(
        messages, on_answer=on_answer, system=system, on_notice=on_notice
    ):
        yield piece


# --------------------------------------------------------------- local planner
class LLMUnavailable(Exception):
    """Raised when the local model cannot be reached, times out, or answers badly.

    The message never carries the request, the goal or any credential: it says
    what failed, not what was in flight.
    """


def _ollama_base() -> str:
    return (config.OLLAMA_BASE_URL or "").rstrip("/")


def model_for(name: str) -> str | None:
    """The model a provider would run, as configured. None for the built-in one."""
    return providers.model_for(name)


def status(timeout: float = 5.0) -> dict:
    """Is the local engine reachable, and which models does it have?"""
    state = providers.health(providers.OLLAMA, timeout=timeout)
    return {"ok": bool(state.get("ok")), "reason": state.get("reason") or "", "models": state.get("models") or []}


def runtime_status(timeout: float = 5.0) -> dict:
    """What the agent is actually running on, for the UI and for a health check.

    Every provider is reported as it really is: configured or not, reachable or
    not, how long the probe took, and what it can do. An unconfigured provider is
    never contacted, so it is reported as "not configured" without a probe.
    """
    return providers.status_snapshot(timeout=timeout)


_constraint_lock = threading.Lock()
_last_constraint: dict | None = None


def _remember_constraint(state: dict) -> None:
    """Keep the constraint decision of the last plan request, for the status page."""
    global _last_constraint
    with _constraint_lock:
        _last_constraint = {
            key: state.get(key)
            for key in ("mechanism", "enforced", "reason", "checked_at", "cached")
        }


def last_constraint() -> dict | None:
    """Which decoding constraint the most recent plan request carried, and why."""
    with _constraint_lock:
        return dict(_last_constraint) if _last_constraint else None


def complete_json(
    prompt: str,
    system: str | None = None,
    timeout: float = 120.0,
    grammar: str | None = None,
    schema: dict | None = None,
) -> str:
    """One blocking call to the local model, asking for JSON back.

    ``grammar`` (GBNF, generated from the tool registry) and ``schema`` (the same
    plan as JSON schema) are the constraint the caller wants; which one is sent
    is decided by what this engine has been shown to honour. When it honours
    neither, the request keeps plain JSON mode and ``last_constraint()`` says so
    instead of letting the caller believe the constraint was applied.

    Only the local engine is used. There is no cloud fallback: a planner that
    silently reaches a paid service would break both the budget rule and the
    promise that nothing leaves the machine.
    """
    if (config.AI_PROVIDER or "").strip().lower() != "ollama":
        raise LLMUnavailable("the planner needs AI_PROVIDER=ollama; the mock provider cannot plan")
    constraint = providers.decoding_constraint(
        grammar=grammar,
        schema=schema,
        timeout=min(float(timeout), config.CONSTRAINT_PROBE_TIMEOUT_SECONDS),
    )
    _remember_constraint(constraint)
    payload = {
        "model": config.OLLAMA_MODEL,
        "messages": [
            {"role": "system", "content": system or SYSTEM_PROMPT},
            {"role": "user", "content": prompt},
        ],
        "stream": False,
        **constraint["fields"],
        "options": {"temperature": 0},
    }
    try:
        # trust_env=False: an ambient HTTP(S)_PROXY must never reroute a
        # model request (or break a loopback one, or see a key header).
        with httpx.Client(timeout=timeout, trust_env=False) as client:
            response = client.post(f"{_ollama_base()}/api/chat", json=payload)
            response.raise_for_status()
            return response.json()["message"]["content"]
    except httpx.TimeoutException:
        raise LLMUnavailable("the local model did not answer in time") from None
    except httpx.HTTPError as exc:
        raise LLMUnavailable(f"the local model could not be reached ({type(exc).__name__})") from None
    except (KeyError, ValueError):
        raise LLMUnavailable("the local model returned something that is not a chat answer") from None
