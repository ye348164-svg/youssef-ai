"""Which provider should answer, and which model each one runs.

This is the part of the settings that is not a secret: a name and a model. It is
kept apart from ``keys`` on purpose, because the two have different lifetimes and
different rules. A choice is written next to the database so it survives a
restart; a key is not written at all on the phone.

The choice is one of:

* ``auto`` (default) - Cloudflare Workers AI, then local Ollama, then
  third-party providers only when explicitly activated on the server
  (docs/external-activations.md). A saved key alone activates nothing.
* ``local`` - the on-device model first, then Cloudflare, then activated
  third-party providers.
* one provider's name - that provider first; naming it is its explicit
  activation. Then Cloudflare, Ollama, and other activated providers.

Nothing here decides *whether* a provider may be called. That is ``providers``
and ``keys``: a provider with no key is never called, whatever the choice says.
"""

import json
import os
import threading

from . import config

AUTO = "auto"
LOCAL = "local"

# The order an automatic choice prefers. A local model is not in it: the phone
# model is the fallback, not the first pick, when a key exists. Cloudflare
# (our control Worker) is in this list, so in auto it is always tried before
# Ollama; choosing it explicitly puts it first of all.
# Cloudflare/Workers AI first, then Ollama (added by providers.chain),
# then keyed providers the operator explicitly configured with a key.
AUTO_ORDER = ("cloudflare", "groq", "openrouter", "gemini", "openai", "anthropic", "openai_compatible")

# Where each provider's address and default model live in ``config``. Read
# through these names rather than copied at import, so a test (or an operator)
# that changes one of them changes what the app actually uses.
ADDRESS_ATTR = {
    "openai": "OPENAI_BASE_URL",
    "anthropic": "ANTHROPIC_BASE_URL",
    "gemini": "GEMINI_BASE_URL",
    "openai_compatible": "CLOUD_BASE_URL",
    "groq": "GROQ_BASE_URL",
    "openrouter": "OPENROUTER_BASE_URL",
    "cloudflare": "CLOUDFLARE_BASE_URL",
}
MODEL_ATTR = {
    "openai": "OPENAI_MODEL",
    "anthropic": "ANTHROPIC_MODEL",
    "gemini": "GEMINI_MODEL",
    "openai_compatible": "CLOUD_MODEL",
    "groq": "GROQ_MODEL",
    "openrouter": "OPENROUTER_MODEL",
    "cloudflare": "CLOUDFLARE_MODEL",
}

# "mock" is not offered in the interface. It is here because the test suite runs
# the whole app on it, and because a machine with no model and no key still has
# to answer something that is not a fake model reply.
CHOICES = (AUTO, LOCAL, "mock", "groq", "openrouter", "openai", "anthropic", "gemini", "openai_compatible", "cloudflare")

# Reentrant: ``update`` holds the lock while it reads the state, and the read
# takes it again. A plain Lock deadlocks there, silently, on the first save.
_lock = threading.RLock()
# Only what the file says. Nothing is cached from the environment: a value that
# came from .env is read through ``config`` every time, so changing it changes
# the app, and a test can point it somewhere else.
_state: dict | None = None


def _path() -> str:
    return (config.PROVIDER_SETTINGS_PATH or "").strip()


def _from_env() -> str:
    """What the app ran with before there was a settings screen."""
    legacy = (config.AI_PROVIDER or "").strip().lower()
    return LOCAL if legacy == "ollama" else (legacy if legacy in CHOICES else AUTO)


def _read() -> dict:
    global _state
    with _lock:
        if _state is not None:
            return _state
        state: dict = {"models": {}}
        path = _path()
        if path:
            try:
                with open(path, "r", encoding="utf-8") as handle:
                    stored = json.load(handle)
            except (OSError, ValueError):
                stored = None
            if isinstance(stored, dict):
                choice = str(stored.get("choice") or "").strip().lower()
                if choice in CHOICES:
                    state["choice"] = choice
                models = stored.get("models")
                if isinstance(models, dict):
                    state["models"] = {
                        str(name): str(model)
                        for name, model in models.items()
                        if isinstance(model, str) and model.strip()
                    }
        _state = state
        return _state


def _write(state: dict) -> None:
    path = _path()
    if not path:
        return
    directory = os.path.dirname(path) or "."
    os.makedirs(directory, exist_ok=True)
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as handle:
        json.dump(state, handle, ensure_ascii=False, indent=2)
    os.replace(tmp, path)


def choice() -> str:
    stored = _read().get("choice")
    return stored if stored else _from_env()


def address(name: str) -> str:
    """Where this provider lives, as configured right now."""
    attribute = ADDRESS_ATTR.get((name or "").strip().lower())
    return (getattr(config, attribute, "") or "").rstrip("/") if attribute else ""


def model_for(name: str) -> str:
    """The model this provider should run: the chosen one, or its default."""
    name = (name or "").strip().lower()
    chosen = _read().get("models", {}).get(name)
    if chosen:
        return chosen
    attribute = MODEL_ATTR.get(name)
    return (getattr(config, attribute, "") or "").strip() if attribute else ""


def update(*, choice_name: str | None = None, models: dict | None = None) -> dict:
    """Change the choice, the models, or both, and remember them."""
    global _state
    with _lock:
        state = dict(_read())
    if choice_name is not None:
        value = (choice_name or "").strip().lower()
        if value not in CHOICES:
            raise ValueError(f"مفيش اختيار بالاسم ده: {choice_name}")
        state["choice"] = value
    if models:
        merged = dict(state.get("models") or {})
        for name, model in models.items():
            key = str(name).strip().lower()
            text = str(model or "").strip()
            if text:
                merged[key] = text
            else:
                merged.pop(key, None)
        state["models"] = merged
    with _lock:
        _state = state
        _write(state)
    return dict(state)


def snapshot() -> dict:
    state = dict(_read())
    state.setdefault("choice", _from_env())
    state.setdefault("models", {})
    return state
