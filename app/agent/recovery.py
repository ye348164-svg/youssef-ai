"""What to do with work that a crash left half-done.

A crash can leave two kinds of doubt: a step that was running when the process
died, and an execution whose tool may or may not have finished. Neither is
retried automatically. Retrying a side effect that already happened is worse
than stopping and asking a person, so the state is marked and the task is left
for a human decision.
"""

from ..db import connect
from ..services import audit
from . import leases


def reconcile() -> dict:
    """Mark unfinished steps and executions as unresolved, once, at startup."""
    held = leases.live_task_ids()
    with connect() as c:
        steps = [
            step
            for step in c.execute("SELECT id, task_id FROM task_steps WHERE status='running'").fetchall()
            if step["task_id"] not in held
        ]
        for step in steps:
            c.execute(
                "UPDATE task_steps SET status='interrupted', "
                "error='the process stopped while this step was running', "
                "updated_at=CURRENT_TIMESTAMP WHERE id=? AND status='running'",
                (step["id"],),
            )
            c.execute(
                "UPDATE tasks SET status='interrupted', error='a step was still running when the process stopped', "
                "updated_at=CURRENT_TIMESTAMP WHERE id=? AND status IN ('running','awaiting_approval')",
                (step["task_id"],),
            )
        # A tool job left 'running' by a crash: its approval may already
        # be spent and the effect unknown, so it fails closed instead of
        # staying 'running' forever (or being retried blindly).
        jobs = c.execute(
            "SELECT id FROM tool_jobs WHERE status='running'").fetchall()
        for job in jobs:
            c.execute(
                "UPDATE tool_jobs SET status='failed', ok=0, "
                "error='the process stopped while this job was running; "
                "whether it took effect is unknown', "
                "finished_at=CURRENT_TIMESTAMP, updated_at=CURRENT_TIMESTAMP "
                "WHERE id=? AND status='running'", (job["id"],))
        executions = c.execute("SELECT approval_id FROM executions WHERE status='started'").fetchall()
        for execution in executions:
            c.execute(
                "UPDATE executions SET status='unresolved', finished_at=CURRENT_TIMESTAMP "
                "WHERE approval_id=? AND status='started'",
                (execution["approval_id"],),
            )
    if steps:
        audit.record(
            "recovery.reconcile",
            actor="system",
            decision="interrupted",
            outcome="unresolved",
            detail=f"{len(steps)} step(s) were still running when the process stopped",
        )
    return {"steps": len(steps), "executions": len(executions),
            "jobs": len(jobs)}


def requeue_orphans() -> int:
    """Put tasks that stopped between steps back in the queue, at startup.

    This is the other half of what a crash leaves behind. `reconcile` above marks
    a task whose step was still running as interrupted, because nobody can know
    whether that step's effect landed: that one stays for a person to decide.
    A task that died with no step in flight, between two steps or before it was
    planned, is safe to continue, so it goes back to `queued` and the worker
    resumes it from the next pending step. Nothing is ever run twice: a step is
    claimed by a single atomic update before it executes, and a step that was in
    flight is not a candidate at all.

    A task another live worker still owns is left exactly as it is.
    """
    held = leases.live_task_ids()
    moved = 0
    with connect() as c:
        rows = c.execute("SELECT id FROM tasks WHERE status IN ('queued','running')").fetchall()
        for row in rows:
            task_id = row["id"]
            if task_id in held:
                continue
            stuck = c.execute(
                "SELECT COUNT(*) AS n FROM task_steps WHERE task_id=? AND status IN ('running','interrupted')",
                (task_id,),
            ).fetchone()
            if stuck["n"]:
                continue
            cur = c.execute(
                "UPDATE tasks SET status='queued', updated_at=CURRENT_TIMESTAMP "
                "WHERE id=? AND status IN ('queued','running')",
                (task_id,),
            )
            moved += cur.rowcount
    if moved:
        audit.record(
            "recovery.requeue",
            actor="system",
            decision="queued",
            outcome="queued",
            detail=f"{moved} task(s) went back in the queue after a restart",
        )
    return moved
