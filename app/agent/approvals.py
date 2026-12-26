"""The human approval gate.

A tool marked "confirm" never runs on its own. The orchestrator (or a direct
tool call) writes a pending approval row, and nothing happens until a person
approves it. Approvals expire after APPROVAL_TTL_HOURS.
"""

import json
from datetime import datetime, timedelta, timezone

from .. import config
from ..db import connect

PENDING = "pending"
APPROVED = "approved"
REJECTED = "rejected"
EXPIRED = "expired"
_DECISIONS = (APPROVED, REJECTED)


def _parse_time(value: str):
    if not value:
        return None
    for fmt in ("%Y-%m-%d %H:%M:%S", "%Y-%m-%dT%H:%M:%S"):
        try:
            return datetime.strptime(value, fmt).replace(tzinfo=timezone.utc)
        except ValueError:
            continue
    return None


def _decorate(row):
    if row is None:
        return None
    data = dict(row)
    raw = data.get("args")
    try:
        data["args"] = json.loads(raw) if raw else {}
    except (TypeError, json.JSONDecodeError):
        data["args"] = {}
    created = _parse_time(data.get("created_at") or "")
    expired = False
    if data.get("status") == PENDING and created is not None:
        expired = datetime.now(timezone.utc) - created > timedelta(hours=config.APPROVAL_TTL_HOURS)
    data["expired"] = expired
    return data


def create(task_id, step_id, tool, args, reason: str = ""):
    with connect() as c:
        cur = c.execute(
            "INSERT INTO approvals(task_id, step_id, tool, args, reason, status) VALUES (?, ?, ?, ?, ?, ?)",
            (task_id, step_id, tool, json.dumps(args or {}, ensure_ascii=False), reason or "", PENDING),
        )
        approval_id = cur.lastrowid
    return get(approval_id)


def get(approval_id):
    with connect() as c:
        row = c.execute("SELECT * FROM approvals WHERE id=?", (approval_id,)).fetchone()
    return _decorate(row)


def for_step(step_id):
    if step_id is None:
        return None
    with connect() as c:
        row = c.execute(
            "SELECT * FROM approvals WHERE step_id=? ORDER BY id DESC LIMIT 1", (step_id,)
        ).fetchone()
    return _decorate(row)


def list_all(status: str | None = None, limit: int = 50):
    query = "SELECT * FROM approvals"
    params: list = []
    if status:
        query += " WHERE status=?"
        params.append(status)
    query += " ORDER BY id DESC LIMIT ?"
    params.append(max(1, min(int(limit), 500)))
    with connect() as c:
        rows = c.execute(query, params).fetchall()
    return [_decorate(row) for row in rows]


def pending_for_task(task_id):
    with connect() as c:
        row = c.execute(
            "SELECT * FROM approvals WHERE task_id=? AND status=? ORDER BY id DESC LIMIT 1",
            (task_id, PENDING),
        ).fetchone()
    return _decorate(row)


def decide(approval_id, status: str, decided_by: str = "user", note: str = ""):
    """Approve or reject a pending approval. Returns the approval afterwards."""
    if status not in _DECISIONS:
        raise ValueError(f"status must be one of {_DECISIONS}")
    current = get(approval_id)
    if current is None:
        return None
    if current["status"] != PENDING:
        return current
    with connect() as c:
        c.execute(
            "UPDATE approvals SET status=?, decided_by=?, note=?, decided_at=CURRENT_TIMESTAMP "
            "WHERE id=? AND status=?",
            (status, decided_by or "user", note or "", approval_id, PENDING),
        )
    return get(approval_id)


def expire_stale():
    """Mark pending approvals older than the TTL as expired. Returns the count."""
    count = 0
    for approval in list_all(status=PENDING, limit=500):
        if approval["expired"]:
            with connect() as c:
                c.execute(
                    "UPDATE approvals SET status=?, decided_at=CURRENT_TIMESTAMP WHERE id=? AND status=?",
                    (EXPIRED, approval["id"], PENDING),
                )
            count += 1
    return count
