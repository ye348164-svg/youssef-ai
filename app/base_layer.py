"""The base layer: who the agent is, what it must never do, and where it stops.

This is the one part of the prompt that learning cannot touch. It lives in a
file in the repository, it carries a version, and its digest is pinned in a
second file:

* editing the text without editing the pin makes the loader refuse to start
  (``BaseLayerTampered``), so a prompt change cannot happen silently at runtime;
* changing the text and the pin together is a commit, which is exactly what a
  change to the agent's identity and hard rules should be;
* a change of meaning also needs a new version string, because the version is
  what the prompt and the audit trail quote.

Nothing in ``lessons`` or in the user's memory is read here, and no function in
this module writes anything. The only writer of these files is a person with a
git checkout.
"""

import hashlib
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent / "prompts"
BASE_FILE = BASE_DIR / "base_v1.txt"
PIN_FILE = BASE_DIR / "base_v1.sha256"

_CACHE: dict = {}


class BaseLayerTampered(RuntimeError):
    """The base layer on disk does not match its pinned digest."""


def _strip_comments(text: str) -> str:
    return "\n".join(line for line in text.splitlines() if not line.lstrip().startswith("#")).strip()


def load(base_file: Path | None = None, pin_file: Path | None = None) -> dict:
    """Read the base layer, check its pin, and return it with its version.

    The result is cached per (file, pin) pair. A mismatch is a hard failure, not
    a warning: running with an unchecked identity text would make every prompt
    unverifiable.
    """
    base_file = Path(base_file or BASE_FILE)
    pin_file = Path(pin_file or PIN_FILE)
    key = (str(base_file), str(pin_file))
    if key in _CACHE:
        return dict(_CACHE[key])
    raw = base_file.read_text(encoding="utf-8")
    version = ""
    for line in raw.splitlines():
        stripped = line.strip()
        if stripped.lower().startswith("# version:"):
            version = stripped.split(":", 1)[1].strip()
            break
    body = _strip_comments(raw)
    digest = hashlib.sha256(body.encode("utf-8")).hexdigest()
    pinned = pin_file.read_text(encoding="utf-8").strip()
    if not version:
        raise BaseLayerTampered("the base layer has no version line")
    if not pinned or digest != pinned:
        raise BaseLayerTampered(
            "the base layer text does not match its pinned digest; a prompt change must be a commit"
        )
    value = {"version": version, "text": body, "sha256": digest, "path": str(base_file)}
    _CACHE[key] = value
    return dict(value)


def snapshot() -> dict:
    """Version, digest and length, without the text: safe for a status endpoint."""
    value = load()
    return {"version": value["version"], "sha256": value["sha256"], "chars": len(value["text"])}


def text() -> str:
    return load()["text"]


def version() -> str:
    return load()["version"]


def digest() -> str:
    return load()["sha256"]


def clear_cache() -> None:
    """Forget the cached copy. Tests use it after editing a temporary file."""
    _CACHE.clear()
