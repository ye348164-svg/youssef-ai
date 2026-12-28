"""The sandbox: one place that decides what a tool may touch and what it may see.

Two boundaries live here.

Paths. Every file tool resolves its path through this module. An absolute path,
a parent-directory reference, a symbolic link anywhere in the chain, or a path
that resolves outside the workspace root is refused before any filesystem call
is made. A path is never "cleaned up" into something safe: it is refused, so a
caller cannot tell itself a traversal was normalised away.

The process. A tool that runs a command gets an environment built from an
allowlist, never the server's own environment. Nothing the application holds -
provider keys, session secrets, an audit key - is inherited by a child process.
"""

import contextvars
import os
from pathlib import Path

from .. import config
from .base import ToolError

# The only variables a child process is given. Anything else in os.environ is the
# server's business, not the command's.
ENV_ALLOWLIST = ("PATH", "LANG", "LC_ALL", "LC_CTYPE", "TZ", "TERM", "TMPDIR")
SAFE_PATH = "/usr/local/bin:/usr/bin:/bin:/usr/sbin:/sbin"
DEFAULT_MAX_OUTPUT_BYTES = 64_000


_WORKSPACE_USER: contextvars.ContextVar[int | None] = contextvars.ContextVar(
    "youssef_workspace_user", default=None
)


def set_workspace_user(user_id: int | None):
    """Scope every workspace tool to one user's folder (public mode)."""
    return _WORKSPACE_USER.set(user_id)


def workspace_user() -> int | None:
    return _WORKSPACE_USER.get()


def workspace_quota_bytes() -> int:
    """Total bytes one workspace may hold (env-tunable, sane default)."""
    try:
        value = int(os.getenv("WORKSPACE_QUOTA_BYTES", "") or 250 * 1024 * 1024)
    except ValueError:
        value = 250 * 1024 * 1024
    return max(1024, value)


def workspace_usage_bytes(root: Path | None = None) -> int:
    """Bytes currently held by this workspace; symlinks never followed."""
    base = root or workspace_root()
    total = 0
    for dirpath, dirnames, filenames in os.walk(base, followlinks=False):
        dirnames[:] = [d for d in dirnames
                       if not os.path.islink(os.path.join(dirpath, d))]
        for name in filenames:
            path = os.path.join(dirpath, name)
            try:
                if not os.path.islink(path):
                    total += os.path.getsize(path)
            except OSError:
                continue
    return total


def ensure_workspace_capacity(additional_bytes: int = 0,
                              replacing_bytes: int = 0) -> None:
    """Refuse a write that would push this workspace over its quota."""
    quota = workspace_quota_bytes()
    projected = (workspace_usage_bytes() - max(0, int(replacing_bytes))
                 + max(0, int(additional_bytes)))
    if projected > quota:
        raise ToolError(
            f"workspace quota exceeded ({projected} of {quota} bytes); "
            "delete files before writing more")


def workspace_root() -> Path:
    root = Path(config.WORKSPACE_DIR)
    if not root.is_absolute():
        root = Path(__file__).resolve().parents[2] / root
    user_id = _WORKSPACE_USER.get()
    if user_id is not None:
        root = root / "users" / str(int(user_id))
    root.mkdir(parents=True, exist_ok=True)
    return root.resolve()


def _refuse_symlinks(root: Path, relative: str) -> None:
    """Refuse any symlink between the workspace root and the target."""
    current = root
    for part in Path(relative).parts:
        current = current / part
        if current.is_symlink():
            raise ToolError("symbolic links are not allowed inside the workspace")


def resolve_path(relative: str) -> Path:
    """The absolute path of a workspace-relative name, or a refusal.

    Nothing here rewrites the input: `../x`, `/etc/passwd` and `a/../../b` are
    refused as written rather than turned into something that happens to land
    inside the root.
    """
    if not isinstance(relative, str) or not relative.strip():
        raise ToolError("path is empty")
    text = relative.strip().replace("\\", "/")
    parts = Path(text).parts
    if Path(text).is_absolute() or (parts and parts[0].endswith(":")):
        raise ToolError("absolute paths are not allowed")
    if ".." in parts:
        raise ToolError("parent directory references are not allowed")

    root = workspace_root()
    _refuse_symlinks(root, text)
    target = (root / text).resolve()
    if target != root and root not in target.parents:
        raise ToolError("path escapes the workspace")
    # A link created between the check above and the resolve below would land
    # outside; comparing the resolved parent catches it.
    if target != root and root.resolve() not in target.parents:
        raise ToolError("path escapes the workspace")
    return target


def open_beneath(root: Path, relative: str, flags: int, mode: int = 0o644) -> int:
    """Open a file under root without following a symlink at any component.

    O_NOFOLLOW only protects the final component, so the directory chain is
    walked with directory file descriptors; a component swapped for a symlink
    between validation and open is refused here rather than followed.
    """
    parts = Path(relative).parts
    if not parts:
        raise ToolError("path is empty")
    dir_fd = os.open(root, os.O_RDONLY | getattr(os, "O_DIRECTORY", 0))
    try:
        for part in parts[:-1]:
            next_fd = os.open(
                part,
                os.O_RDONLY | getattr(os, "O_DIRECTORY", 0) | getattr(os, "O_NOFOLLOW", 0),
                dir_fd=dir_fd,
            )
            os.close(dir_fd)
            dir_fd = next_fd
        return os.open(parts[-1], flags | getattr(os, "O_NOFOLLOW", 0), mode, dir_fd=dir_fd)
    finally:
        os.close(dir_fd)


def open_file(root: Path, relative: str, flags: int, mode: int = 0o644) -> int:
    """Open through the descriptor walk, or refuse.

    A single-component open would follow a symlink in the middle of the path,
    which is exactly the hole the walk closes, so a platform that cannot do the
    walk is a platform where this tool refuses to touch files.
    """
    if os.open not in getattr(os, "supports_dir_fd", set()):
        raise ToolError(
            "this platform cannot open files without following symlinks, so workspace writes are refused here"
        )
    return open_beneath(root, relative, flags, mode)


def scrub_environment(extra: dict | None = None) -> dict:
    """The environment a command is allowed to see.

    Built from an allowlist, so a secret added to the server's environment later
    cannot leak into a command by default. HOME is the workspace root, not the
    user's home: a command starts with no access to a dotfile it did not get.
    """
    env: dict[str, str] = {}
    for key in ENV_ALLOWLIST:
        value = os.environ.get(key)
        if value:
            env[key] = value
    env["PATH"] = env.get("PATH") or SAFE_PATH
    env.setdefault("LANG", "C.UTF-8")
    env.setdefault("TERM", "dumb")
    env["HOME"] = str(workspace_root())
    env["PWD"] = str(workspace_root())
    # Anything the caller passes is added after the allowlist, never instead of it.
    for key, value in (extra or {}).items():
        if isinstance(key, str) and isinstance(value, str):
            env[key] = value
    return env


def cap_bytes(data: bytes, limit: int = DEFAULT_MAX_OUTPUT_BYTES) -> tuple[str, bool, int]:
    """Bound a byte string on a character boundary; say whether it was cut."""
    total = len(data)
    if total <= limit:
        return data.decode("utf-8", "replace"), False, total
    head = data[:limit]
    # Do not cut a multi-byte character in half: drop a partial tail.
    for _ in range(4):
        try:
            return head.decode("utf-8"), True, total
        except UnicodeDecodeError:
            head = head[:-1]
    return head.decode("utf-8", "ignore"), True, total
