"""The background worker: queued tasks run outside the request that asked for them.

The queue is the database, not memory. `POST /api/agent/run` writes a row and
returns; this loop reads that row and runs it. That is what makes the work
survive a restart: nothing about a queued task lives only in the process.

Ownership is still the lease's job. A worker claims a task with one atomic
update (queued -> running) and then takes the task lease, so two workers cannot
run the same task and a task that is already owned is left alone. A step is
claimed the same way, which is what stops a resumed task from running a step
that already ran.

A task that ends its run in a resting state is finished with: done, failed,
cancelled, or parked at the approval gate. A task that is still `running` when
the worker lets go of it stopped because it lost its lease or its task stopped
being open, so it goes back in the queue and is picked up again later instead of
being forgotten.

The same loop drains a second queue: `tool_jobs`, which is how a standalone tool
approval is run once a person approves it. It is a separate table on purpose. A
standalone approval was granted for one tool call, not for a task, and its
binding is the exact tool and arguments with no task and no step; writing it
into the task tables would mean inventing a task the person never asked for and
re-binding the approval to it. Two queues, one worker, one claim rule.
"""

import asyncio
import threading

from .. import config
from ..db import connect
from ..services import audit
from . import jobs, leases
from .orchestrator import QUEUED, RUNNING, Orchestrator


class TaskWorker:
    def __init__(self, orchestrator: Orchestrator | None = None, poll_seconds: float | None = None):
        self.orchestrator = orchestrator if orchestrator is not None else Orchestrator()
        self.poll_seconds = max(
            0.05, float(config.WORKER_POLL_SECONDS if poll_seconds is None else poll_seconds)
        )
        self.runs = 0
        self.failures = 0
        self.last_error: str | None = None
        self._thread = None
        self._stop_event = None
        # How many live servers have asked for the worker. One process can serve
        # more than one app (a second server, a test that starts its own), and the
        # worker must not be shut down by whichever one finishes first.
        self._owners = 0
        # Two workers inside one process would only fight over the same rows.
        self._gate = threading.Lock()
        # Bookkeeping for start/stop, separate from the run gate: taking the run
        # gate here would freeze the server while a task is in flight.
        self._state_lock = threading.Lock()

    # ------------------------------------------------------------ the queue
    def next_queued(self):
        """The oldest task waiting in the queue, or None."""
        with connect() as c:
            row = c.execute(
                "SELECT id FROM tasks WHERE status=? ORDER BY id LIMIT 1", (QUEUED,)
            ).fetchone()
        return int(row["id"]) if row else None

    def queued_count(self) -> int:
        with connect() as c:
            row = c.execute("SELECT COUNT(*) AS n FROM tasks WHERE status=?", (QUEUED,)).fetchone()
        return int(row["n"])

    def next_queued_job(self):
        """The oldest approved tool call waiting for a worker, or None."""
        return jobs.next_queued()

    def queued_job_count(self) -> int:
        return jobs.queued_count()

    def run_job_once(self):
        """Run at most one queued tool job to a resting state. Returns its id.

        A job is one approved tool call that belongs to no task. It runs through
        the same executor as a step, so the approval is spent under the same
        atomic guard and a job whose approval was withdrawn or already spent
        ends failed without the tool ever running.
        """
        with self._gate:
            job_id = self.next_queued_job()
            if job_id is None:
                return None
            try:
                jobs.run(job_id, self.orchestrator.executor)
            except Exception as exc:  # noqa: BLE001 - a broken job must not kill the loop
                self.failures += 1
                self.last_error = f"{type(exc).__name__}: {exc}"
                self._fail_job_closed(job_id, self.last_error)
            self.runs += 1
            return job_id

    def _fail_job_closed(self, job_id: int, reason: str) -> None:
        """An unexpected failure fails the job closed: nothing is retried."""
        with connect() as c:
            c.execute(
                "UPDATE tool_jobs SET status='failed', ok=0, error=?, updated_at=CURRENT_TIMESTAMP, "
                "finished_at=CURRENT_TIMESTAMP WHERE id=? AND status IN ('queued','running')",
                (f"the worker stopped with an unexpected error ({reason[:300]})", job_id),
            )
        audit.record(
            "worker.crash",
            actor="worker",
            decision="failed",
            outcome="failed",
            detail=f"tool job {job_id}: {reason}",
        )

    def run_once(self):
        """Run at most one queued task to a resting state. Returns its id.

        This is the whole worker in one call, usable without an event loop, which
        is how the queue behaviour is tested: no sleeping, no timing luck.
        """
        with self._gate:
            task_id = self.next_queued()
            if task_id is None:
                return None
            try:
                task = self.orchestrator.advance_queued(task_id)
            except Exception as exc:  # noqa: BLE001 - a broken run must not kill the loop
                self.failures += 1
                self.last_error = f"{type(exc).__name__}: {exc}"
                self._fail_closed(task_id, self.last_error)
                return task_id
            if task is None:
                # Another worker claimed it between the select and the claim.
                return None
            self.runs += 1
            self._requeue_if_stopped(task_id)
            return task_id

    def _fail_closed(self, task_id: int, reason: str) -> None:
        """An unexpected failure stops the task instead of retrying its effects."""
        with connect() as c:
            c.execute(
                "UPDATE tasks SET status='failed', error=?, updated_at=CURRENT_TIMESTAMP "
                "WHERE id=? AND status IN ('queued','running','awaiting_approval')",
                (f"the worker stopped with an unexpected error ({reason[:300]})", task_id),
            )
            c.execute(
                "UPDATE task_steps SET status='failed', error=?, updated_at=CURRENT_TIMESTAMP "
                "WHERE task_id=? AND status='running'",
                (reason[:300], task_id),
            )
        audit.record(
            "worker.crash",
            actor="worker",
            task_id=task_id,
            decision="failed",
            outcome="failed",
            detail=reason,
        )

    def _requeue_if_stopped(self, task_id: int) -> None:
        """A task the worker let go of while still running goes back in the queue."""
        with connect() as c:
            row = c.execute("SELECT status FROM tasks WHERE id=?", (task_id,)).fetchone()
        if row is None or row["status"] != RUNNING:
            return
        if task_id in leases.live_task_ids():
            # Someone else owns it now; touching it would be interference.
            return
        with connect() as c:
            c.execute(
                "UPDATE tasks SET status=?, updated_at=CURRENT_TIMESTAMP WHERE id=? AND status=?",
                (QUEUED, task_id, RUNNING),
            )

    # ------------------------------------------------------------- the loop
    def start(self):
        """Start the loop in its own thread. Safe to call twice.

        The loop is a plain thread rather than an asyncio task on purpose: the
        work it does is blocking (SQLite, tools, subprocesses), and a thread
        belongs to no event loop, so a second server started in the same process
        (a test, a second app instance) cannot inherit a loop that has closed.
        """
        with self._state_lock:
            self._owners += 1
            if self._thread is not None and self._thread.is_alive():
                return self._thread
            self._stop_event = threading.Event()
            self._thread = threading.Thread(target=self._run_forever, name="task-worker", daemon=True)
            self._thread.start()
            return self._thread

    def _run_forever(self) -> None:
        while not self._stop_event.is_set():
            try:
                worked = self.run_once()
                if worked is None:
                    # Tasks first, then the approved tool calls waiting for a
                    # worker. Both queues are drained by this one loop.
                    worked = self.run_job_once()
            except Exception as exc:  # noqa: BLE001 - the loop outlives a bad tick
                self.failures += 1
                self.last_error = f"{type(exc).__name__}: {exc}"
                worked = None
            if self._stop_event.wait(0 if worked else self.poll_seconds):
                return

    async def stop(self) -> None:
        """Ask the loop to stop and wait for the task it is holding to finish."""
        with self._state_lock:
            self._owners = max(0, self._owners - 1)
            if self._owners:
                # Another live server in this process still needs it.
                return
            event, thread = self._stop_event, self._thread
            self._thread = None
        if event is not None:
            event.set()
        if thread is not None and thread.is_alive():
            # Off the event loop: the worker may be in the middle of a task and
            # joining it here would freeze the server while it finishes.
            await asyncio.to_thread(thread.join, 10)

    def status(self) -> dict:
        thread = self._thread
        return {
            "running": bool(thread is not None and thread.is_alive()),
            "queued": self.queued_count(),
            "queued_jobs": self.queued_job_count(),
            "runs": self.runs,
            "failures": self.failures,
            "last_error": self.last_error,
            "poll_seconds": self.poll_seconds,
        }
