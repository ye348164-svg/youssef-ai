"""Append-only audit log.

Every decision the executor and the approval gate make is written here. There is
no update or delete path on purpose: the log is the record of what happened.
"""

from ..db import connect

MAX_DETAIL = 500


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
    text = (detail or "")[:MAX_DETAIL] or None
    with connect() as c:
        cur = c.execute(
            "INSERT INTO audit_log(actor, action, tool, task_id, step_id, approval_id, args_hash, decision, outcome, detail) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (actor, action, tool, task_id, step_id, approval_id, args_hash, decision, outcome, text),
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


def count() -> int:
    with connect() as c:
        return c.execute("SELECT COUNT(*) AS n FROM audit_log").fetchone()["n"]
