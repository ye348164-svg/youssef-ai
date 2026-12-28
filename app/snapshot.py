"""Durable snapshot for ephemeral free hosting (Render Free).

Render Free has an ephemeral filesystem: the local SQLite database and
workspace vanish when the service sleeps or redeploys. Important data
must therefore live outside the box. Accounts/conversations/memories
already have a Supabase home; this module additionally snapshots the
local database, audit anchor and per-user workspace to the private
Supabase Storage bucket (server secret key only) and restores them on
boot, so a sleep/wake cycle does not lose state.

Honest limits: snapshots are periodic (default every 60s) and on
graceful shutdown, so a hard kill can lose up to one interval of
local-only writes. Files larger than the cap are skipped and reported,
never silently dropped. Without Supabase configured, snapshot is off
and status says so plainly.
"""

from __future__ import annotations

import asyncio
import hashlib
import io
import os
import sqlite3
import tarfile
import tempfile
import time
from pathlib import Path

from . import config

SNAPSHOT_PATH = "_server/youssef-ai-snapshot.tar.gz"
MAX_SNAPSHOT_BYTES = 25 * 1024 * 1024

_state: dict = {
    "enabled": False,
    "restored": False,
    "last_upload_at": None,
    "last_error": None,
    "skipped_files": 0,
}
_last_hash: str | None = None


def enabled() -> bool:
    return os.getenv("SUPABASE_SNAPSHOT_ENABLED", "0").strip() in {"1", "true", "yes"}


def status() -> dict:
    return {
        "ephemeral_filesystem": os.getenv("EPHEMERAL_FS", "0").strip() in {"1", "true", "yes"},
        "snapshot_enabled": enabled(),
        # Snapshot also needs explicit SUPABASE_ENABLED=1; say so here
        # instead of failing silently in the upload loop.
        "supabase_enabled": os.getenv("SUPABASE_ENABLED", "").strip().lower()
        in {"1", "true", "yes", "on"},
        "snapshot_restored": _state["restored"],
        "snapshot_last_upload_at": _state["last_upload_at"],
        "snapshot_last_error": _state["last_error"],
        "snapshot_skipped_files": _state["skipped_files"],
    }


def _targets() -> list[tuple[str, Path]]:
    return [
        ("db/youssef_ai.db", Path(config.DATABASE_PATH)),
        ("db/audit_anchor.jsonl", Path(config.AUDIT_ANCHOR_PATH)),
        ("db/provider_settings.json", Path(config.PROVIDER_SETTINGS_PATH)),
    ]


def _db_backup_bytes() -> bytes | None:
    src = Path(config.DATABASE_PATH)
    if not src.exists():
        return None
    with tempfile.TemporaryDirectory() as tmp:
        dst = Path(tmp) / "backup.db"
        source = sqlite3.connect(f"file:{src}?mode=ro", uri=True)
        try:
            target = sqlite3.connect(dst)
            try:
                source.backup(target)
            finally:
                target.close()
        finally:
            source.close()
        return dst.read_bytes()


def build_snapshot() -> bytes:
    """Tar.gz of DB (consistent sqlite backup), anchor, settings, workspace."""
    buf = io.BytesIO()
    skipped = 0
    total = 0
    with tarfile.open(fileobj=buf, mode="w:gz") as tar:
        db_bytes = _db_backup_bytes()
        if db_bytes:
            info = tarfile.TarInfo("db/youssef_ai.db")
            info.size = len(db_bytes)
            tar.addfile(info, io.BytesIO(db_bytes))
            total += len(db_bytes)
        for arcname, path in _targets()[1:]:
            if path.exists() and path.is_file():
                tar.add(path, arcname=arcname)
                total += path.stat().st_size
        workspace = Path(config.WORKSPACE_DIR)
        if workspace.exists():
            for path in sorted(workspace.rglob("*")):
                if not path.is_file() or path.is_symlink():
                    continue
                size = path.stat().st_size
                if total + size > MAX_SNAPSHOT_BYTES:
                    skipped += 1
                    continue
                tar.add(path, arcname=f"workspace/{path.relative_to(workspace)}")
                total += size
    _state["skipped_files"] = skipped
    return buf.getvalue()


def restore_snapshot(data: bytes) -> bool:
    """Restore a snapshot tarball. Refuses path traversal outside targets."""
    roots = {
        "db": Path(config.DATABASE_PATH).parent,
        "workspace": Path(config.WORKSPACE_DIR),
    }
    name_map = {
        "db/youssef_ai.db": Path(config.DATABASE_PATH),
        "db/audit_anchor.jsonl": Path(config.AUDIT_ANCHOR_PATH),
        "db/provider_settings.json": Path(config.PROVIDER_SETTINGS_PATH),
    }
    restored = False
    with tarfile.open(fileobj=io.BytesIO(data), mode="r:gz") as tar:
        for member in tar.getmembers():
            if not member.isfile():
                continue
            if member.name in name_map:
                dest = name_map[member.name]
            elif member.name.startswith("workspace/"):
                rel = member.name[len("workspace/"):]
                dest = (roots["workspace"] / rel).resolve()
                if roots["workspace"].resolve() not in dest.parents:
                    continue
            else:
                continue
            extracted = tar.extractfile(member)
            if extracted is None:
                continue
            dest.parent.mkdir(parents=True, exist_ok=True)
            dest.write_bytes(extracted.read())
            restored = True
    return restored


def upload_now(client=None) -> bool:
    """Upload if changed. Returns True when an upload happened."""
    global _last_hash
    if not enabled():
        return False
    from . import supabase_client

    client = client or supabase_client.client()
    try:
        data = build_snapshot()
        digest = hashlib.sha256(data).hexdigest()
        if digest == _last_hash:
            return False
        client.server_upload(SNAPSHOT_PATH, data, "application/gzip")
    except Exception as exc:  # never crash the app over a snapshot
        _state["last_error"] = type(exc).__name__
        return False
    _last_hash = digest
    _state["last_upload_at"] = int(time.time())
    _state["last_error"] = None
    return True


def restore_on_boot(client=None) -> bool:
    """Download + restore before init_db. Missing snapshot = fresh start."""
    if not enabled():
        return False
    from . import supabase_client

    client = client or supabase_client.client()
    try:
        data = client.server_download(SNAPSHOT_PATH)
    except Exception as exc:
        _state["last_error"] = type(exc).__name__
        return False
    if not data:
        return False
    try:
        _state["restored"] = restore_snapshot(data)
    except Exception as exc:
        _state["last_error"] = type(exc).__name__
        return False
    return _state["restored"]


async def snapshot_loop() -> None:
    interval = max(15, int(os.getenv("SUPABASE_SNAPSHOT_INTERVAL_SECONDS", "60") or 60))
    while True:
        await asyncio.sleep(interval)
        await asyncio.to_thread(upload_now)
