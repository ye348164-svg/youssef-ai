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

import base64
import hashlib
import json
import os
import secrets
import threading

from cryptography.hazmat.primitives.ciphers.aead import AESGCM

# The environment variable each provider already documents. Reading the
# environment first keeps every existing .env setup working unchanged.
KEY_ENV = {
    "openai": "OPENAI_API_KEY",
    "anthropic": "ANTHROPIC_API_KEY",
    "gemini": "GEMINI_API_KEY",
    "openai_compatible": "CLOUD_API_KEY",
    "groq": "GROQ_API_KEY",
    "openrouter": "OPENROUTER_API_KEY",
    "cloudflare": "CLOUDFLARE_API_TOKEN",
    "agnes": "AGNES_API_KEY",
    "magic_hour": "MAGIC_HOUR_API_KEY",
    "supabase_url": "SUPABASE_URL",
    "supabase_publishable": "SUPABASE_PUBLISHABLE_KEY",
    "supabase_secret": "SUPABASE_SECRET_KEY",
}

# Fields shown as a password-style card in the app and on the web. Values are
# stored encrypted per user and are never returned by any endpoint.
CARD_FIELDS = (
    ("groq", "مفتاح Groq", "ذكاء أسرع وتفريغ ريكورد"),
    ("openrouter", "مفتاح OpenRouter", "نماذج مجانية احتياطية"),
    ("gemini", "مفتاح Gemini", "ذكاء Google المجاني بحدود"),
    ("agnes", "مفتاح Agnes", "فيديو سينمائي وأنمي حقيقي 720p مجاني حاليًا بحدود"),
    ("magic_hour", "مفتاح Magic Hour", "فيديو سينمائي وأنمي احتياطي بحدود مجانية"),
    ("supabase_url", "رابط Supabase", "رابط المشروع https://...supabase.co"),
    ("supabase_publishable", "مفتاح Supabase العام", "Publishable key"),
    ("supabase_secret", "مفتاح Supabase السري", "Secret key — للسيرفر بس"),
)

MIN_KEY_LENGTH = 8
MAX_KEY_LENGTH = 2000

_lock = threading.Lock()
# The copy this process holds. Never written anywhere unless a path is set.
_keys: dict[str, str] = {}
_user_keys: dict[str, dict[str, str]] = {}
_loaded = False


class KeyError_(Exception):
    """A key was refused. The message names the problem, never the value."""


def _path() -> str:
    from . import config

    return (config.PROVIDER_KEYS_PATH or "").strip()


def _master_key() -> bytes:
    """Encryption key for keys at rest; never stored beside ciphertext if env set.

    Prefer an explicit server secret. On Railway the volume is persistent, so a
    generated 0600 master-key file next to provider_keys.json lets the in-app
    flow work with zero dashboard setup; it is still separate from the
    ciphertext file and never returned by any endpoint.
    """
    from . import config

    secret = (os.getenv("PROVIDER_KEYS_ENCRYPTION_KEY")
              or getattr(config, "AUTH_SESSION_SECRET", "") or "").strip()
    if secret:
        return hashlib.sha256(secret.encode("utf-8")).digest()
    path = _path()
    if not path:
        # Memory-only phone profile: process-lifetime key is enough.
        return hashlib.sha256(b"youssef-ai-memory-only").digest()
    key_path = path + ".key"
    try:
        with open(key_path, "rb") as handle:
            raw = base64.urlsafe_b64decode(handle.read().strip())
        if len(raw) == 32:
            return raw
    except (OSError, ValueError):
        pass
    raw = secrets.token_bytes(32)
    directory = os.path.dirname(key_path) or "."
    os.makedirs(directory, exist_ok=True)
    fd = os.open(key_path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "wb") as handle:
        handle.write(base64.urlsafe_b64encode(raw))
    try:
        os.chmod(key_path, 0o600)
    except OSError:
        pass
    return raw


def _encrypt(value: str) -> str:
    nonce = secrets.token_bytes(12)
    sealed = AESGCM(_master_key()).encrypt(nonce, value.encode("utf-8"), b"provider-key")
    return "enc:v1:" + base64.urlsafe_b64encode(nonce + sealed).decode("ascii")


def _decrypt(value: str) -> str:
    if not value.startswith("enc:v1:"):
        return value  # legacy plaintext file; rewritten encrypted on next save
    try:
        raw = base64.urlsafe_b64decode(value[7:].encode("ascii"))
        return AESGCM(_master_key()).decrypt(raw[:12], raw[12:], b"provider-key").decode("utf-8")
    except Exception:
        return ""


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
    if isinstance(data, dict) and data.get("version") == 2:
        for name, value in (data.get("global") or {}).items():
            if isinstance(value, str):
                plain = _decrypt(value.strip())
                if plain:
                    _keys[str(name)] = plain
        for uid, values in (data.get("users") or {}).items():
            if isinstance(values, dict):
                kept = {}
                for name, value in values.items():
                    if isinstance(value, str):
                        plain = _decrypt(value.strip())
                        if plain:
                            kept[str(name)] = plain
                if kept:
                    _user_keys[str(uid)] = kept
    elif isinstance(data, dict):
        for name, value in data.items():
            if isinstance(value, str) and value.strip():
                _keys[str(name)] = _decrypt(value.strip())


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
            json.dump({
                "version": 2,
                "global": {k: _encrypt(v) for k, v in _keys.items()},
                "users": {uid: {k: _encrypt(v) for k, v in vals.items()}
                          for uid, vals in _user_keys.items()},
            }, handle, ensure_ascii=False, indent=2)
        os.replace(tmp, path)
    finally:
        try:
            os.chmod(path, 0o600)
        except OSError:
            pass


def _validate(name: str, cleaned: str) -> str:
    if name == "supabase_url":
        # Hostname must BE <ref>.supabase.co: a substring check accepted
        # https://x.supabase.co.attacker.example and paths containing
        # the string, which would send keys/tokens to a foreign host.
        from urllib.parse import urlparse

        parsed = urlparse(cleaned)
        host = (parsed.hostname or "").lower()
        if (parsed.scheme != "https" or parsed.username or parsed.password
                or parsed.port not in (None, 443)
                or not host.endswith(".supabase.co")
                or host.count(".") != 2
                or parsed.path not in ("", "/")
                or parsed.query or parsed.fragment):
            raise KeyError_("رابط Supabase لازم يكون https://<ref>.supabase.co")
        return f"https://{host}"
    return cleaned


def set_key(name: str, value: str) -> dict:
    """Keep a key for this provider, after checking it looks like one."""
    name = (name or "").strip().lower()
    if name not in KEY_ENV:
        raise KeyError_(f"مفيش مزوّد بالاسم ده: {name}")
    cleaned = _validate(name, _clean(value))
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
    if name not in KEY_ENV:
        raise KeyError_(f"مفيش مزوّد بالاسم ده: {name}")
    with _lock:
        _load_file()
        _keys.pop(name, None)
        _save_file()
    return describe(name)


def clear_user_key(user_id, name: str) -> dict:
    """Delete one user's own key. Never touches the global key."""
    name = (name or "").strip().lower()
    if name not in KEY_ENV:
        raise KeyError_(f"مفيش مزوّد بالاسم ده: {name}")
    if user_id is None:
        raise KeyError_("لازم تكون مسجل عشان تحذف مفتاحك.")
    with _lock:
        _load_file()
        own = _user_keys.get(str(user_id), {})
        own.pop(name, None)
        if own:
            _user_keys[str(user_id)] = own
        else:
            _user_keys.pop(str(user_id), None)
        _save_file()
    return describe_user(user_id, name)


def set_user_key(user_id, name: str, value: str) -> dict:
    """Keep a registered user's own key, encrypted at rest, usable at once."""
    name = (name or "").strip().lower()
    if name not in KEY_ENV:
        raise KeyError_(f"مفيش مزوّد بالاسم ده: {name}")
    if user_id is None:
        raise KeyError_("لازم تكون مسجل عشان تحفظ مفتاحك.")
    cleaned = _validate(name, _clean(value))
    with _lock:
        _load_file()
        _user_keys.setdefault(str(user_id), {})[name] = cleaned
        _save_file()
    return describe_user(user_id, name)


def describe_user(user_id, name: str) -> dict:
    name = (name or "").strip().lower()
    with _lock:
        _load_file()
        own = _user_keys.get(str(user_id), {}).get(name, "") if user_id is not None else ""
    if own:
        return {"provider": name, "present": True, "source": "user", "hint": hint(own)}
    described = describe(name)
    described["source"] = described["source"] or ""
    return described


def get_key(name: str) -> str:
    """The key for this provider, or an empty string. Never logged.

    A registered user's own key wins for that user's requests only; other
    users never see or spend it.
    """
    name = (name or "").strip().lower()
    try:
        from .users import current_user_id
        uid = current_user_id()
    except Exception:
        uid = None
    with _lock:
        _load_file()
        if uid is not None:
            own = _user_keys.get(str(uid), {}).get(name, "")
            if own:
                return own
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


def get_global_key(name: str) -> str:
    """The server-wide key only, never a caller's private one.

    For server configuration (e.g. Supabase) that a regular account's
    private card value must never be able to redirect.
    """
    name = (name or "").strip().lower()
    with _lock:
        _load_file()
        remembered = _keys.get(name, "")
    if remembered:
        return remembered
    variable = KEY_ENV.get(name)
    if not variable:
        return ""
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
