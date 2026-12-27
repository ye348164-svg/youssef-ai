"""Where a cloud provider's key lives, and every way it must not leak.

A key is the one thing in this project that is worth stealing and is worth
nothing to the user once it is out. The repository is public, the APK is passed
around as a file, and both a log line and an exception message travel further
than anyone expects. So:

1. **A key is never written into the repository, the APK, a log line or an
   error message.** Nothing here prints one, and ``describe`` is the only thing
   the interface ever sees: whether a key exists, where it came from, and its
   last four characters so the user can tell two keys apart.
2. **On the phone the key lives in the Android keystore, not here.** The WebView
   stores it in encrypted preferences and hands it to this process at start-up,
   so the copy in this module is memory only: the phone profile leaves
   ``PROVIDER_KEYS_PATH`` empty, and nothing is ever written to the app's files.
3. **On a computer it lives in one file only this account can read** (0600),
   next to the database it belongs to. A key in ``.env`` still works and is read
   first from the environment, because that is how the project already ran.
4. **A key that arrives from the interface is checked before it is kept.** A
   pasted value with a newline in it, or with "Bearer " still attached, is a
   user mistake worth naming instead of a request that fails later for a reason
   nobody can see.
"""

import json
import os
import threading

# The environment variable each provider already documents. Reading the
# environment first keeps every existing .env setup working unchanged.
KEY_ENV = {
    "openai": "OPENAI_API_KEY",
    "anthropic": "ANTHROPIC_API_KEY",
    "gemini": "GEMINI_API_KEY",
    "openai_compatible": "CLOUD_API_KEY",
    "groq": "GROQ_API_KEY",
    "openrouter": "OPENROUTER_API_KEY",
}

MIN_KEY_LENGTH = 8
MAX_KEY_LENGTH = 400

_lock = threading.Lock()
# The copy this process holds. Never written anywhere unless a path is set.
_keys: dict[str, str] = {}
_loaded = False


class KeyError_(Exception):
    """A key was refused. The message names the problem, never the value."""


def _path() -> str:
    from . import config

    return (config.PROVIDER_KEYS_PATH or "").strip()


def _clean(value: str) -> str:
    """What the user meant to paste, or a refusal that says what is wrong."""
    if value is None:
        raise KeyError_("مفيش مفتاح.")
    text = str(value).strip()
    if not text:
        raise KeyError_("المفتاح فاضي.")
    # Copying from a page often brings the word "Bearer" or a line break with it.
    for prefix in ("Bearer ", "bearer "):
        if text.startswith(prefix):
            text = text[len(prefix):].strip()
    if any(ch.isspace() for ch in text):
        raise KeyError_("المفتاح فيه مسافة أو سطر جديد. انسخه لوحده من غير أي حاجة زيادة.")
    if len(text) < MIN_KEY_LENGTH:
        raise KeyError_("المفتاح قصير أوي. اتأكد إنك نسخته كامل.")
    if len(text) > MAX_KEY_LENGTH:
        raise KeyError_("المفتاح أطول من اللازم. اتأكد إنك نسخت المفتاح بس.")
    return text


def _load_file() -> None:
    """Read the file once, if there is one. A broken file is not a crash."""
    global _loaded
    path = _path()
    if _loaded or not path:
        return
    _loaded = True
    try:
        with open(path, "r", encoding="utf-8") as handle:
            data = json.load(handle)
    except (OSError, ValueError):
        return
    if isinstance(data, dict):
        for name, value in data.items():
            if isinstance(value, str) and value.strip():
                _keys[str(name)] = value.strip()


def _save_file() -> None:
    """Write the file the user's own account can read, and nobody else."""
    path = _path()
    if not path:
        # The phone: memory only, by design. Nothing is written to disk.
        return
    directory = os.path.dirname(path) or "."
    os.makedirs(directory, exist_ok=True)
    tmp = path + ".tmp"
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            json.dump(_keys, handle, ensure_ascii=False, indent=2)
        os.replace(tmp, path)
    finally:
        try:
            os.chmod(path, 0o600)
        except OSError:
            pass


def set_key(name: str, value: str) -> dict:
    """Keep a key for this provider, after checking it looks like one."""
    name = (name or "").strip().lower()
    if name not in KEY_ENV:
        raise KeyError_(f"مفيش مزوّد بالاسم ده: {name}")
    cleaned = _clean(value)
    with _lock:
        _load_file()
        _keys[name] = cleaned
        _save_file()
    return describe(name)


def set_many(values: dict) -> dict:
    """Keep several keys at once, which is how the phone hands them over.

    A value that is refused is reported by name and the rest are still kept: one
    bad paste must not throw away the other provider's working key.
    """
    kept, refused = [], {}
    for name, value in (values or {}).items():
        try:
            set_key(name, value)
            kept.append(name)
        except KeyError_ as exc:
            refused[name] = str(exc)
    return {"kept": kept, "refused": refused}


def clear_key(name: str) -> dict:
    name = (name or "").strip().lower()
    with _lock:
        _load_file()
        _keys.pop(name, None)
        _save_file()
    return describe(name)


def get_key(name: str) -> str:
    """The key for this provider, or an empty string. Never logged."""
    name = (name or "").strip().lower()
    with _lock:
        _load_file()
        remembered = _keys.get(name, "")
    if remembered:
        return remembered
    variable = KEY_ENV.get(name)
    if not variable:
        return ""
    # Through config first, so a value the process was started with and a value
    # an operator changed on config are the same thing.
    from . import config

    return (getattr(config, variable, "") or os.getenv(variable, "") or "").strip()


def source_of(name: str) -> str:
    """Where the key came from: "settings", "env", or nothing."""
    name = (name or "").strip().lower()
    with _lock:
        _load_file()
        if _keys.get(name):
            return "settings"
    if get_key(name):
        return "env"
    return ""


def hint(value: str) -> str:
    """The last four characters only: enough to tell two keys apart, useless alone."""
    if not value:
        return ""
    return "…" + value[-4:]


def describe(name: str) -> dict:
    """Everything the interface may know about a key, and nothing more."""
    value = get_key(name)
    return {
        "provider": (name or "").strip().lower(),
        "present": bool(value),
        "source": source_of(name),
        "hint": hint(value),
    }
