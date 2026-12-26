"""Dealing with secrets that were written before redaction existed.

History is never deleted and never rewritten silently. A row that holds a secret
is masked, the change is recorded in a separate log (row id, the hash it had, the
hash it has now), and the chain is recomputed from that row onward so the log
stays verifiable. The anchor is checkpointed afterwards, so the rewrite itself is
recorded rather than hidden.
"""

import hashlib
from datetime import datetime, timezone

from ..db import connect
from . import anchor
from .secrets import redact


def _hash(text) -> str:
    return hashlib.sha256((text or "").encode("utf-8")).hexdigest()


def plan() -> list[dict]:
    """Every row whose stored detail still carries something secret."""
    with connect() as c:
        rows = c.execute("SELECT id, detail, row_hash FROM audit_log ORDER BY id ASC").fetchall()
    return [
        {"id": row["id"], "before": row["detail"], "after": redact(row["detail"]), "row_hash": row["row_hash"]}
        for row in rows
        if row["detail"] and redact(row["detail"]) != row["detail"]
    ]


def apply() -> dict:
    """Mask historical details, log every change, and rebuild the chain."""
    changes = plan()
    if not changes:
        return {"changed": 0, "rows": 0}

    with connect() as c:
        for change in changes:
            c.execute(
                "INSERT INTO audit_redactions(audit_id, old_row_hash, old_detail_hash, new_detail_hash, reason, at) "
                "VALUES (?, ?, ?, ?, ?, ?)",
                (
                    change["id"],
                    change["row_hash"],
                    _hash(change["before"]),
                    _hash(change["after"]),
                    "historical secret redaction",
                    datetime.now(timezone.utc).isoformat(),
                ),
            )
            c.execute("UPDATE audit_log SET detail=? WHERE id=?", (change["after"], change["id"]))

    rebuilt = rebuild_chain()
    anchor.record_checkpoint()
    return {"changed": len(changes), "rows": rebuilt}


def rebuild_chain() -> int:
    """Recompute the chain in order, so a documented rewrite still verifies."""
    from .audit import _row_hash

    with connect() as c:
        rows = c.execute("SELECT * FROM audit_log ORDER BY id ASC").fetchall()
        prev = "genesis"
        for row in rows:
            row_hash = _row_hash(
                prev, row["actor"], row["action"], row["tool"], row["task_id"], row["step_id"],
                row["approval_id"], row["args_hash"], row["decision"], row["outcome"], row["detail"],
            )
            c.execute("UPDATE audit_log SET prev_hash=?, row_hash=? WHERE id=?", (prev, row_hash, row["id"]))
            prev = row_hash
    return len(rows)
