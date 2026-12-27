"""The queue for a standalone tool approval: one approved call, run by the worker.

A person can approve a tool call that belongs to no task. Until now the endpoint
that recorded the yes also ran the tool, so a slow tool held the request open and
a client that timed out left an approval spent with an unknown result.

This module makes that call a row instead. Approving writes a ``tool_jobs`` row
and returns; the worker reads the row and runs it. What that changes:

* the request that approves returns at once, whatever the tool does;
* the result is stored, so it is readable after the fact instead of only inside
  the response of the request that triggered it;
* a crash between the yes and the run leaves a queued row, not a mystery.

What it does not change is the authority. The approval is still consumed inside
the executor, under the same atomic guard, by the same ``consume`` call the
synchronous path used: this module never spends an approval itself, never runs a
tool itself, and never widens what the approval was granted for. An approval
that was withdrawn, expired, already spent, or granted for a different tool or
different arguments is refused there, and the job ends failed with that reason
instead of executing anything.
"""

import json
import sqlite3
import time

from ..db import connect
from ..services import audit
from ..tools.executor import ExecutionRequest

QUEUED = "queued"
RUNNING = "running"
DONE = "done"
FAILED = "failed"

# A job is only ever read by the worker that claimed it, so a long tool does not
# need a lease: the claim below is one atomic update, exactly as a step claim is.


def _decorate(row):
    if row is None:
        return None
    job = dict(row)
    try:
        job["args"] = json.loads(job.get("args") or "{}")
    except (TypeError, ValueError):
        job["args"] = {}
    raw = job.get("result")
    try:
        job["result"] = json.loads(raw) if raw else None
    except (TypeError, ValueError):
        job["result"] = None
    job["ok"] = None if job.get("ok") is None else bool(job["ok"])
    return job


def enqueue(approval: dict, actor: str = "api") -> dict | None:
    """Write the approved call as a queued job. Returns the job, or None if it exists.

    The approval is not touched here. It stays ``approved`` until the worker's
    executor consumes it, which is the single point where a yes is spent.
    """
    if approval is None or approval.get("id") is None:
        raise ValueError("an approval is required to queue a job")
    try:
        with connect() as c:
            cur = c.execute(
                "INSERT INTO tool_jobs(approval_id, tool, args, actor, status, user_id) VALUES (?, ?, ?, ?, ?, ?)",
                (
                    approval["id"],
                    approval["tool"],
                    json.dumps(approval.get("args") or {}, ensure_ascii=False),
                    actor or "api",
                    QUEUED,
                    approval.get("user_id"),
                ),
            )
            job_id = cur.lastrowid
    except sqlite3.IntegrityError:
        # One job per approval: a second approval of the same approval finds the
        # first one and does not queue a second run.
        return None
    audit.record(
        "tool.job.enqueue",
        actor=actor,
        tool=approval["tool"],
        approval_id=approval["id"],
        args_hash=approval.get("args_hash"),
        decision=QUEUED,
        outcome="queued",
        detail=f"job {job_id} queued for the worker",
    )
    return get(job_id)


def get(job_id: int):
    with connect() as c:
        row = c.execute("SELECT * FROM tool_jobs WHERE id=?", (job_id,)).fetchone()
    return _decorate(row)


def for_approval(approval_id: int):
    with connect() as c:
        row = c.execute("SELECT * FROM tool_jobs WHERE approval_id=? ORDER BY id DESC LIMIT 1", (approval_id,)).fetchone()
    return _decorate(row)


def list_all(status: str | None = None, limit: int = 50) -> list[dict]:
    from ..users import current_user_id

    query = "SELECT * FROM tool_jobs WHERE user_id IS ?"
    params: list = [current_user_id()]
    if status:
        query += " AND status=?"
        params.append(status)
    query += " ORDER BY id DESC LIMIT ?"
    params.append(max(1, min(int(limit), 500)))
    with connect() as c:
        rows = c.execute(query, params).fetchall()
    return [_decorate(row) for row in rows]


def next_queued() -> int | None:
    """The oldest job waiting for a worker, or None."""
    with connect() as c:
        row = c.execute(
            "SELECT id FROM tool_jobs WHERE status=? ORDER BY id LIMIT 1", (QUEUED,)
        ).fetchone()
    return int(row["id"]) if row else None


def queued_count() -> int:
    with connect() as c:
        row = c.execute("SELECT COUNT(*) AS n FROM tool_jobs WHERE status=?", (QUEUED,)).fetchone()
    return int(row["n"])


def claim(job_id: int) -> bool:
    """Take a queued job into running, atomically. One worker wins."""
    with connect() as c:
        cur = c.execute(
            "UPDATE tool_jobs SET status=?, started_at=CURRENT_TIMESTAMP, updated_at=CURRENT_TIMESTAMP "
            "WHERE id=? AND status=?",
            (RUNNING, job_id, QUEUED),
        )
        return cur.rowcount == 1


def _finish(job_id: int, ok: bool, result=None, error: str | None = None) -> None:
    payload = json.dumps(result, ensure_ascii=False) if result is not None else None
    with connect() as c:
        c.execute(
            "UPDATE tool_jobs SET status=?, ok=?, result=?, error=?, finished_at=CURRENT_TIMESTAMP, "
            "updated_at=CURRENT_TIMESTAMP WHERE id=?",
            (DONE if ok else FAILED, 1 if ok else 0, payload, error, job_id),
        )


def run(job_id: int, executor) -> dict | None:
    """Run one claimed job through the executor. Returns the job afterwards.

    Every authority check happens inside the executor: this function passes the
    approval id along and does nothing else on the job's behalf.
    """
    job = get(job_id)
    if job is None or job["status"] != QUEUED:
        return job
    if not claim(job_id):
        # Another worker claimed it between the read and this update.
        return get(job_id)
    started = time.monotonic()
    try:
        outcome = executor.execute(
            ExecutionRequest(
                tool=job["tool"],
                args=job["args"] or {},
                approval_id=job["approval_id"],
                actor=job["actor"] or "api",
                user_id=job.get("user_id"),
            )
        )
    except Exception as exc:  # noqa: BLE001 - a broken run must fail the job, not the worker
        _finish(job_id, False, None, f"{type(exc).__name__}: {exc}"[:300])
        audit.record(
            "tool.job.run",
            actor=job["actor"],
            tool=job["tool"],
            approval_id=job["approval_id"],
            decision=FAILED,
            outcome="error",
            detail=f"job {job_id} stopped with an unexpected error ({type(exc).__name__})",
        )
        return get(job_id)
    payload = outcome.to_dict()
    _finish(job_id, bool(outcome.ok), payload, outcome.error)
    audit.record(
        "tool.job.run",
        actor=job["actor"],
        tool=job["tool"],
        approval_id=job["approval_id"],
        decision=outcome.decision,
        outcome="ok" if outcome.ok else "failed",
        detail=f"job {job_id} finished in {round((time.monotonic() - started) * 1000)} ms",
    )
    return get(job_id)
