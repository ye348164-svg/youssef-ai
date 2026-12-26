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
from . import anchor, envelope, keyvault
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


# ------------------------------------------------ encryption-based redaction
def backup_before_migration() -> str:
    """Copy the database before a migration touches it.

    A migration that rewrites rows is not something to attempt without a copy
    that predates it.
    """
    import shutil
    from datetime import datetime, timezone
    from pathlib import Path

    from .. import config

    source = Path(config.DATABASE_PATH)
    if not source.is_absolute():
        source = Path(__file__).resolve().parents[2] / source
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    target = source.with_name(f"{source.name}.backup-{stamp}")
    shutil.copy2(source, target)
    return str(target)


def migrate_plaintext(batch: int = 200) -> dict:
    """Seal details that are still plaintext, in resumable stages.

    Each stage seals a batch, rebuilds the chain, and anchors the result, so an
    interrupted migration can be resumed and every step is recorded.
    """
    from . import audit as audit_module

    backup_before_migration()
    sealed = 0
    while True:
        with connect() as c:
            rows = c.execute(
                "SELECT * FROM audit_log WHERE detail IS NOT NULL AND detail != '' "
                "AND detail NOT LIKE 'enc:v1:%' ORDER BY id ASC LIMIT ?",
                (batch,),
            ).fetchall()
            for row in rows:
                aad = audit_module._aad(
                    row["action"], row["actor"], row["tool"], row["task_id"], row["step_id"], row["approval_id"]
                )
                c.execute(
                    "UPDATE audit_log SET detail=? WHERE id=?",
                    (envelope.seal(row["detail"], aad), row["id"]),
                )
                sealed += 1
        if not rows:
            break
        rebuild_chain()
        anchor.record_checkpoint()
    return {"sealed": sealed}


def erase(audit_id: int, reason: str = "redaction") -> dict:
    """Redact one record by destroying its key. The row and its hash stay put."""
    with connect() as c:
        row = c.execute("SELECT id, detail FROM audit_log WHERE id=?", (audit_id,)).fetchone()
    if row is None:
        raise keyvault.KeyError_(f"no audit row {audit_id}")
    key_id = envelope.key_id_of(row["detail"] or "")
    if key_id is None:
        raise keyvault.KeyError_("this record is not encrypted, so it has no key to destroy")
    keyvault.destroy_key(key_id, reason)
    anchor.record_checkpoint()
    return {"id": audit_id, "key_id": key_id, "erased": True}
