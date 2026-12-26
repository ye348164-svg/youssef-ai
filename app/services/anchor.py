"""An anchor for the audit chain that lives outside the database.

A hash chain inside one database can be rewritten by anyone who can write to
that database: they edit a row and recompute every hash after it. An anchor is a
copy of the chain's head kept somewhere else, so a rewritten chain no longer
matches it. This is not tamper-proof against someone who can write both places;
it is a separate, small record that makes a silent rewrite visible.
"""

import json
import os
from datetime import datetime, timezone
from pathlib import Path

from .. import config
from ..db import connect


def anchor_path() -> Path:
    raw = config.AUDIT_ANCHOR_PATH
    path = Path(raw)
    if not path.is_absolute():
        path = Path(__file__).resolve().parents[2] / path
    path.parent.mkdir(parents=True, exist_ok=True)
    return path


def database_id() -> str:
    """Which database these checkpoints belong to.

    An anchor file can be shared by several databases (a test run and the real
    one, for example). A checkpoint only means something for the database that
    wrote it.
    """
    return str(Path(config.DATABASE_PATH).resolve())


def _tail() -> tuple[int, str | None, int]:
    with connect() as c:
        row = c.execute("SELECT id, row_hash FROM audit_log ORDER BY id DESC LIMIT 1").fetchone()
        count = c.execute("SELECT COUNT(*) AS n FROM audit_log").fetchone()["n"]
    if row is None:
        return 0, None, 0
    return row["id"], row["row_hash"], count


def record_checkpoint() -> dict:
    """Write the current head of the chain to the anchor file."""
    last_id, last_hash, count = _tail()
    entry = {
        "db": database_id(),
        "at": datetime.now(timezone.utc).isoformat(),
        "last_id": last_id,
        "last_hash": last_hash,
        "count": count,
    }
    with anchor_path().open("a", encoding="utf-8") as handle:
        handle.write(json.dumps(entry, ensure_ascii=False) + "\n")
        handle.flush()
        os.fsync(handle.fileno())
    return entry


def checkpoints() -> list[dict]:
    path = anchor_path()
    if not path.exists():
        return []
    entries = []
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line:
            continue
        try:
            entries.append(json.loads(line))
        except ValueError:
            continue
    return entries


def verify_against_anchor() -> tuple[bool, str]:
    """Check the chain against every anchor entry.

    A missing row, an edited row, a reordered row or a deleted tail all show up
    here as a mismatch with a head that was recorded when it was correct.
    """
    entries = [entry for entry in checkpoints() if entry.get("db") == database_id()]
    if not entries:
        return True, "no anchor checkpoints yet"

    with connect() as c:
        rows = {row["id"]: row["row_hash"] for row in c.execute("SELECT id, row_hash FROM audit_log")}
        count = len(rows)

    for entry in entries:
        last_id = entry.get("last_id") or 0
        last_hash = entry.get("last_hash")
        recorded_count = entry.get("count") or 0
        if count < recorded_count:
            return False, f"the log has {count} rows but the anchor recorded {recorded_count} (tail deleted)"
        if last_id and last_id not in rows:
            return False, f"the anchor names row {last_id} and it is missing"
        if last_id and rows.get(last_id) != last_hash:
            return False, f"row {last_id} no longer hashes to the value the anchor recorded"
    return True, f"{len(entries)} anchor checkpoints match"
