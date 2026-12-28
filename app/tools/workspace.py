"""Workspace tools: list, read and write files inside one sandboxed folder.

The confinement itself lives in app.tools.sandbox: this module only uses it. A
path is resolved and checked before any filesystem operation, and a write opens
its final path with O_NOFOLLOW so a link cannot be swapped in between the check
and the write. Every write also ships a dry run, which produces the same facts
an approval is granted on - the real path, whether it creates or overwrites, the
size and the hash of what would land - without opening a file at all.
"""

import hashlib
import os
import stat
import uuid
from pathlib import Path

from .base import (
    Tool,
    ToolError,
    deadline_passed,
    RISK_CONFIRM,
    RISK_SAFE,
    SANDBOX_WORKSPACE,
    TIER_DESTRUCTIVE,
    TIER_READ_ONLY,
)
from .sandbox import (  # noqa: F401 - re-exported
    ensure_workspace_capacity,
    open_file,
    resolve_path,
    workspace_root,
)

MAX_READ_BYTES = 200_000
MAX_WRITE_BYTES = 200_000
MAX_LIST_ENTRIES = 1000


def _sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _open_file(root, relative, target=None, flags=os.O_RDONLY, mode: int = 0o644):
    """Compatibility shim for the descriptor walk.

    The walk itself lives in app.tools.sandbox now, so both the file tools and
    the shell tool share one confinement. The signature is kept because callers
    (and tests) name this function directly; ``target`` is what the old version
    used for its temporary file, and the walk no longer needs it.
    """
    return open_file(root, relative, flags, mode)


def list_files(path: str = ""):
    """List the entries in a workspace folder."""
    folder = resolve_path(path) if (path or "").strip() else workspace_root()
    if not folder.exists():
        raise ToolError("folder does not exist")
    if not folder.is_dir():
        raise ToolError("path is a file, not a folder")
    root = workspace_root()
    entries = []
    truncated = False
    for item in sorted(folder.iterdir(), key=lambda p: (p.is_file(), p.name.lower())):
        if len(entries) >= MAX_LIST_ENTRIES:
            truncated = True
            break
        info = {
            "name": item.name,
            "path": str(item.relative_to(root)).replace("\\", "/"),
            "type": "folder" if item.is_dir() else "file",
            "symlink": item.is_symlink(),
        }
        if item.is_file() and not item.is_symlink():
            try:
                info["bytes"] = item.stat().st_size
            except OSError:
                info["bytes"] = None
        entries.append(info)
    return {
        "path": str(folder.relative_to(root)).replace("\\", "/"),
        "count": len(entries),
        "truncated": truncated,
        "entries": entries,
    }


def read_file(path: str):
    """Read a text file from the workspace."""
    target = resolve_path(path)
    if not target.exists():
        raise ToolError("file does not exist")
    if target.is_symlink():
        raise ToolError("symbolic links are not allowed inside the workspace")
    if not target.is_file():
        raise ToolError("path is a folder, not a file")
    try:
        fd = open_file(workspace_root(), path.strip().replace("\\", "/"), os.O_RDONLY)
    except OSError as exc:
        raise ToolError(f"file could not be opened safely: {exc.strerror or exc}") from None
    try:
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode):
            raise ToolError("path is not a regular file")
    except OSError as exc:
        os.close(fd)
        raise ToolError(f"file could not be inspected safely: {exc.strerror or exc}") from None
    chunks = []
    total = 0
    try:
        with os.fdopen(fd, "rb") as handle:
            while True:
                if deadline_passed():
                    raise ToolError("reading the file took longer than its time budget")
                chunk = handle.read(65536)
                if not chunk:
                    break
                total += len(chunk)
                # The limit is enforced while reading, not after the whole file
                # has been pulled into memory.
                if total > MAX_READ_BYTES:
                    raise ToolError(f"file is too large to read (over {MAX_READ_BYTES} bytes)")
                chunks.append(chunk)
    except UnicodeDecodeError:
        raise ToolError("file is not valid UTF-8 text") from None
    try:
        content = b"".join(chunks).decode("utf-8")
    except UnicodeDecodeError:
        raise ToolError("file is not valid UTF-8 text") from None
    return {
        "path": str(target.relative_to(workspace_root())).replace("\\", "/"),
        "bytes": total,
        "content": content,
    }


def _checked_content(content: str) -> bytes:
    if not isinstance(content, str):
        raise ToolError("content must be text")
    # An empty write would create or truncate a file with nothing in it, and the
    # verifier would reject the step afterwards, leaving the change behind. It is
    # refused here, before any file is opened.
    if content.strip() == "":
        raise ToolError("content is empty, so nothing was written")
    encoded = content.encode("utf-8")
    if len(encoded) > MAX_WRITE_BYTES:
        raise ToolError("content is too large")
    return encoded


def preview_write(path: str, content: str = "", overwrite: bool = True) -> dict:
    """What this write would do, with the real path and the real bytes. Changes nothing."""
    encoded = _checked_content(content)
    target = resolve_path(path)
    if target == workspace_root():
        raise ToolError("path must name a file")
    existed = target.exists()
    if target.is_symlink():
        raise ToolError("symbolic links are not allowed inside the workspace")
    if existed and not overwrite:
        raise ToolError("file already exists and overwrite is false")
    if existed and not target.is_file():
        raise ToolError("path is a folder, not a file")
    existing = None
    if existed:
        # Hashed in chunks: the preview must describe a large file without
        # pulling it into memory just to be looked at.
        digest = hashlib.sha256()
        size = 0
        try:
            with open(target, "rb") as handle:
                while True:
                    chunk = handle.read(65536)
                    if not chunk:
                        break
                    size += len(chunk)
                    digest.update(chunk)
        except OSError as exc:
            raise ToolError(f"the existing file could not be read: {exc.strerror or exc}") from None
        existing = {"bytes": size, "sha256": digest.hexdigest()}
    # Folders that would be created, so the approval says so before it happens.
    missing: list[str] = []
    parent = target.parent
    root = workspace_root()
    while parent != root and root in parent.parents:
        if parent.exists():
            break
        missing.append(str(parent.relative_to(root)).replace("\\", "/"))
        parent = parent.parent
    return {
        "action": "overwrite" if existed else "create",
        "path": str(target),
        "relative_path": str(target.relative_to(root)).replace("\\", "/"),
        "bytes": len(encoded),
        "content_sha256": _sha256_bytes(encoded),
        "replaces": existing,
        "creates_folders": sorted(missing),
    }


def write_file(path: str, content: str = "", overwrite: bool = True):
    """Write a UTF-8 text file inside the workspace. Needs human approval."""
    encoded = _checked_content(content)
    target = resolve_path(path)
    if target == workspace_root():
        raise ToolError("path must name a file")
    existed = target.exists()
    if target.is_symlink():
        raise ToolError("symbolic links are not allowed inside the workspace")
    if existed and not overwrite:
        raise ToolError("file already exists and overwrite is false")
    replacing = target.stat().st_size if existed and target.is_file() else 0
    ensure_workspace_capacity(len(encoded), replacing_bytes=replacing)
    target.parent.mkdir(parents=True, exist_ok=True)
    # Written beside the target and moved into place, so a failure half way
    # through cannot leave a truncated file or change an existing one.
    relative = path.strip().replace("\\", "/")
    # A unique suffix per write: two writes to the same file at the same moment
    # must not share one temporary name, or one of them moves the other's file.
    part_suffix = uuid.uuid4().hex[:12]
    part_relative = f"{relative}.{part_suffix}.part"
    part_target = target.with_name(f"{target.name}.{part_suffix}.part")
    flags = os.O_WRONLY | os.O_CREAT | os.O_TRUNC

    def _discard_part() -> None:
        """Remove the temporary file, whatever went wrong after it was created."""
        try:
            part_target.unlink()
        except OSError:
            pass

    try:
        fd = open_file(workspace_root(), part_relative, flags, 0o644)
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            handle.write(content)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(part_target, target)
    except OSError as exc:
        _discard_part()
        raise ToolError(f"file could not be written safely: {exc.strerror or exc}") from None
    except BaseException:
        # A write that fails for any other reason must not leave its temporary
        # file behind either, and must not touch the file it was replacing.
        _discard_part()
        raise
    return {
        "path": str(target.relative_to(workspace_root())).replace("\\", "/"),
        "bytes": len(encoded),
        "created": not existed,
        "overwritten": existed,
    }


WORKSPACE_TOOLS = [
    Tool(
        name="workspace_list",
        description="اعرض محتويات مجلد في مساحة العمل.",
        params={"path": "مسار المجلد داخل مساحة العمل (فاضي = الجذر)"},
        func=list_files,
        risk=RISK_SAFE,
        tier=TIER_READ_ONLY,
        sandbox=SANDBOX_WORKSPACE,
    ),
    Tool(
        name="workspace_read",
        description="اقرأ ملف نصي من مساحة العمل.",
        params={"path": "مسار الملف داخل مساحة العمل"},
        func=read_file,
        risk=RISK_SAFE,
        tier=TIER_READ_ONLY,
        sandbox=SANDBOX_WORKSPACE,
    ),
    Tool(
        name="workspace_write",
        description="اكتب ملف نصي داخل مساحة العمل، وبيستبدل الملف لو موجود.",
        params={
            "path": "مسار الملف داخل مساحة العمل",
            "content": "نص الملف",
            "overwrite": "استبدال الملف لو موجود (افتراضي true)",
        },
        func=write_file,
        risk=RISK_CONFIRM,
        tier=TIER_DESTRUCTIVE,
        sandbox=SANDBOX_WORKSPACE,
        dry_run=preview_write,
    ),
]
