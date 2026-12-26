"""Append-only audit log.

Every decision the executor and the approval gate make is written here. There is
no update or delete path on purpose: the log is the record of what happened.
"""

import hashlib
import json
import re

from ..db import connect

MAX_DETAIL = 500
# Anything that looks like a credential is masked before it reaches the log.
_SECRET_PATTERNS = [
    re.compile(r"sk-[A-Za-z0-9_\-]{8,}"),
    re.compile(r"ghp_[A-Za-z0-9]{8,}"),
    re.compile(r"github_pat_[A-Za-z0-9_]{8,}"),
    re.compile(r"AKIA[0-9A-Z]{8,}"),
    re.compile(r"(?i)bearer\s+[A-Za-z0-9._\-]{8,}"),
    re.compile(r"(?i)(?:api[_-]?key|token|password|secret)\s*[=:]\s*\S+"),
]


def redact(text):
    """Mask anything that looks like a secret before it is stored."""
    if text is None:
        return None
    cleaned = str(text)
    for pattern in _SECRET_PATTERNS:
        cleaned = pattern.sub("***", cleaned)
    return cleaned


def _row_hash(prev_hash, actor, action, tool, task_id, step_id, approval_id, args_hash, decision, outcome, detail) -> str:
    payload = json.dumps(
        [prev_hash, actor, action, tool, task_id, step_id, approval_id, args_hash, decision, outcome, detail],
        ensure_ascii=False,
        sort_keys=True,
    )
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


def record(
    action: str,
    *,
    actor: str = "system",
    tool: str | None = None,
    task_id: int | None = None,
    step_id: int | None = None,
    approval_id: int | None = None,
    args_hash: str | None = None,
    decision: str | None = None,
    outcome: str | None = None,
    detail: str | None = None,
) -> int:
    text = redact((detail or "")[:MAX_DETAIL]) or None
    with connect() as c:
        last = c.execute("SELECT row_hash FROM audit_log ORDER BY id DESC LIMIT 1").fetchone()
        prev_hash = (last["row_hash"] if last and last["row_hash"] else "genesis")
        row_hash = _row_hash(prev_hash, actor, action, tool, task_id, step_id, approval_id, args_hash, decision, outcome, text)
        cur = c.execute(
            "INSERT INTO audit_log(actor, action, tool, task_id, step_id, approval_id, args_hash, decision, outcome, detail, prev_hash, row_hash) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (actor, action, tool, task_id, step_id, approval_id, args_hash, decision, outcome, text, prev_hash, row_hash),
        )
        return cur.lastrowid


def list_entries(limit: int = 50, tool: str | None = None, decision: str | None = None) -> list[dict]:
    query = "SELECT * FROM audit_log"
    clauses = []
    params: list = []
    if tool:
        clauses.append("tool=?")
        params.append(tool)
    if decision:
        clauses.append("decision=?")
        params.append(decision)
    if clauses:
        query += " WHERE " + " AND ".join(clauses)
    query += " ORDER BY id DESC LIMIT ?"
    params.append(max(1, min(int(limit), 500)))
    with connect() as c:
        rows = c.execute(query, params).fetchall()
    return [dict(row) for row in rows]


def verify_chain(limit: int = 500):
    """Recompute every row's hash against the link it stored.

    Each row records the hash of the row it was chained to. Verification checks
    that the row's content still hashes to its stored value, so an edit is
    detectable. Two writers can chain to the same predecessor, which forks the
    chain: that is a known limit of a hash-linked log with concurrent writers,
    and it is why the check follows each row's own link rather than one linear
    spine.
    """
    with connect() as c:
        rows = c.execute("SELECT * FROM audit_log ORDER BY id ASC LIMIT ?", (limit,)).fetchall()
    known = {"genesis"}
    for row in rows:
        if row["row_hash"] is None:
            return False, f"audit row {row['id']} has no hash"
        expected = _row_hash(
            row["prev_hash"], row["actor"], row["action"], row["tool"], row["task_id"], row["step_id"],
            row["approval_id"], row["args_hash"], row["decision"], row["outcome"], row["detail"],
        )
        if row["row_hash"] != expected:
            return False, f"audit row {row['id']} does not match its hash"
        if row["prev_hash"] not in known:
            return False, f"audit row {row['id']} links to a row that is not in the log"
        known.add(row["row_hash"])
    return True, f"{len(rows)} audit rows verified"


def count() -> int:
    with connect() as c:
        return c.execute("SELECT COUNT(*) AS n FROM audit_log").fetchone()["n"]
