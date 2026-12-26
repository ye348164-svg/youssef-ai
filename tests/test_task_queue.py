"""The queue: a task is written down first, then run by the worker.

What is proven here:
* `POST /api/agent/run` answers at once with a queued task and runs nothing
  inside the request;
* the worker picks the task up and runs it to completion, and the task list
  reports the state a person sees, not the internal name;
* a queued task that needs approval parks at the gate and nothing runs before the
  approval is consumed;
* a queued task can be cancelled before a worker ever touches it;
* a restart does not run a step twice: a step that was in flight is left
  interrupted, and a task that stopped between steps resumes from the next one;
* a cancel that arrives while the worker is mid-task stops it;
* a task another worker owns is left alone;
* an unexpected worker error fails the task closed instead of leaving it running.
"""

import threading
import time

import pytest

from app.agent import leases, recovery
from app.agent.orchestrator import CANCELED, COMPLETED, FAILED, QUEUED, RUNNING, Orchestrator
from app.agent.planner import PlanStep
from app.agent.worker import TaskWorker
from app.db import connect
from app.tools.base import RISK_SAFE, Tool
from app.tools.registry import build_default_registry


# --------------------------------------------------------------------- helpers
class _Scripted:
    """A planner that returns the steps it was given, whatever the goal is."""

    def __init__(self, steps):
        self.steps = steps

    def plan(self, goal, max_steps=None):
        return list(self.steps)


def _counter(calls: list, name: str = "count_call"):
    def run():
        calls.append(time.time())
        return "عدّيت"

    return Tool(name=name, description="يعدّ التنفيذ", params={}, func=run, risk=RISK_SAFE)


def _slow(calls: list, seconds: float = 0.6):
    def run():
        calls.append(time.time())
        time.sleep(seconds)
        return "خلصت ببطء"

    return Tool(name="slow_call", description="بطيء", params={}, func=run, risk=RISK_SAFE)


def _orchestrator(tools, steps):
    registry = build_default_registry()
    for tool in tools:
        registry.register(tool)
    return Orchestrator(registry=registry, planner=_Scripted(steps))


def _status(task_id: int) -> str:
    with connect() as c:
        row = c.execute("SELECT status FROM tasks WHERE id=?", (task_id,)).fetchone()
    return row["status"] if row else "missing"


def _steps(task_id: int):
    with connect() as c:
        rows = c.execute(
            "SELECT step_index, status, output FROM task_steps WHERE task_id=? ORDER BY step_index",
            (task_id,),
        ).fetchall()
    return [dict(row) for row in rows]


def _wait(predicate, timeout: float = 10.0, message: str = "the condition never held"):
    deadline = time.time() + timeout
    while time.time() < deadline:
        if predicate():
            return True
        time.sleep(0.02)
    raise AssertionError(message)


# --------------------------------------------------------------- the endpoint
def test_run_answers_at_once_with_a_queued_task(client):
    response = client.post("/api/agent/run", json={"goal": "احسب 8*9"})
    assert response.status_code == 200, response.text
    task = response.json()
    assert task["status"] == QUEUED, "the request queues the work, it does not do it"
    assert task["state"] == "queued"
    assert task["steps"] == [], "nothing is planned inside the request"
    assert task["id"]


def test_a_queued_task_runs_to_completion_in_the_worker(client, settle):
    task = settle(client.post("/api/agent/run", json={"goal": "احسب 21*2"}))
    assert task["status"] == COMPLETED
    assert task["state"] == "done"
    assert "42" in (task["result"] or "")
    assert [step["status"] for step in task["steps"]] == ["done", "done"]
    assert task["steps"][0]["tool"] == "calculator"


def test_a_queued_task_parks_at_the_approval_gate_and_writes_nothing(client, settle, workspace_dir):
    name = "queue-gate.txt"
    target = workspace_dir / name
    if target.exists():
        target.unlink()

    task = settle(client.post("/api/agent/run", json={"goal": f'اكتب ملف {name} فيه "مرحبا"'}))
    assert task["status"] == "awaiting_approval"
    assert task["state"] == "awaiting_approval"
    assert task["approvals"] and task["approvals"][0]["status"] == "pending"
    assert not target.exists(), "nothing runs before the approval is consumed"

    approval = task["approvals"][0]
    approved = client.post(f"/api/approvals/{approval['id']}/approve", json={})
    assert approved.status_code == 200, approved.text
    # The approval only hands the task to the worker; the wait is new, the
    # assertion is unchanged.
    finished = settle(approved.json()["task"])
    assert finished["status"] == COMPLETED
    assert target.read_text(encoding="utf-8") == "مرحبا"


def test_the_task_list_reports_the_state_a_person_sees(client, settle):
    done = settle(client.post("/api/agent/run", json={"goal": "احسب 3*3"}))
    parked = settle(client.post("/api/agent/run", json={"goal": 'اكتب ملف listed-state.txt فيه "x"'}))
    listing = client.get("/api/agent/tasks?limit=50").json()["tasks"]
    by_id = {row["id"]: row for row in listing}
    assert by_id[done["id"]]["state"] == "done"
    assert by_id[done["id"]]["status"] == COMPLETED
    assert by_id[parked["id"]]["state"] == "awaiting_approval"
    assert {row["state"] for row in listing} <= {
        "queued",
        "running",
        "awaiting_approval",
        "done",
        "failed",
        "canceled",
    }


def test_the_worker_reports_that_it_is_alive(client):
    status = client.get("/api/worker/status").json()
    assert status["running"] is True
    assert "queued" in status and "runs" in status and "failures" in status


def test_a_queued_task_can_be_cancelled_before_a_worker_takes_it(client):
    orchestrator = Orchestrator()
    task = orchestrator.enqueue("احسب 4*4")
    assert task["status"] == QUEUED

    cancelled = orchestrator.cancel(task["id"], actor="test", reason="مش محتاجها")
    assert cancelled["status"] == CANCELED
    assert TaskWorker(orchestrator).next_queued() != task["id"], "a cancelled task is not queued"
    assert _status(task["id"]) == CANCELED


# ------------------------------------------------------- restart, no double run
def test_a_restart_does_not_rerun_a_step_that_was_in_flight():
    calls: list = []
    orchestrator = _orchestrator(
        [_counter(calls)],
        [PlanStep(index=0, action="tool", description="عدّ", tool="count_call", args={})],
    )
    worker = TaskWorker(orchestrator)
    task = orchestrator.enqueue("اعمل حاجة")
    assert orchestrator.claim(task["id"])
    orchestrator._plan_into(task["id"], orchestrator.get_task(task["id"]))

    # The process died with this step claimed and running. Its effect may or may
    # not have landed, so it must not run again.
    with connect() as c:
        c.execute("UPDATE task_steps SET status='running' WHERE task_id=?", (task["id"],))
        c.execute("UPDATE tasks SET status='running' WHERE id=?", (task["id"],))

    recovery.reconcile()
    recovery.requeue_orphans()
    assert _status(task["id"]) == "interrupted", "an in-flight step is left for a person"
    assert worker.next_queued() != task["id"], "an interrupted task is not queued"
    assert calls == [], "the step must not execute a second time"
    assert _steps(task["id"])[0]["status"] == "interrupted"


def test_a_restart_between_steps_resumes_from_the_next_step():
    first_calls: list = []
    second_calls: list = []
    orchestrator = _orchestrator(
        [_counter(first_calls, "count_first"), _counter(second_calls, "count_second")],
        [
            PlanStep(index=0, action="tool", description="الخطوة الأولى", tool="count_first", args={}),
            PlanStep(index=1, action="tool", description="الخطوة التانية", tool="count_second", args={}),
        ],
    )
    task = orchestrator.enqueue("اعمل خطوتين")
    assert orchestrator.claim(task["id"])
    orchestrator._plan_into(task["id"], orchestrator.get_task(task["id"]))

    # The process died after the first step finished and before the second began.
    first_calls.append(time.time())
    with connect() as c:
        c.execute(
            "UPDATE task_steps SET status='done', output='عدّيت' WHERE task_id=? AND step_index=0",
            (task["id"],),
        )
        c.execute("UPDATE tasks SET status='running' WHERE id=?", (task["id"],))

    assert recovery.requeue_orphans() >= 1
    assert _status(task["id"]) == QUEUED
    assert orchestrator.advance_queued(task["id"])["status"] == COMPLETED

    assert _status(task["id"]) == COMPLETED
    assert len(first_calls) == 1, "the finished step is not executed again"
    assert len(second_calls) == 1, "the step that never started runs exactly once"
    assert [step["status"] for step in _steps(task["id"])] == ["done", "done"]


# ------------------------------------------------------- cancelling while running
def test_a_cancel_during_a_worker_run_stops_it():
    slow_calls: list = []
    after_calls: list = []
    orchestrator = _orchestrator(
        [_slow(slow_calls), _counter(after_calls, "count_after")],
        [
            PlanStep(index=0, action="tool", description="خطوة بطيئة", tool="slow_call", args={}),
            PlanStep(index=1, action="tool", description="الخطوة اللي بعدها", tool="count_after", args={}),
        ],
    )
    task = orchestrator.enqueue("مهمة هتتلغي وهي شغالة")

    runner = threading.Thread(target=orchestrator.advance_queued, args=(task["id"],), name="test-worker")
    runner.start()
    _wait(lambda: _steps(task["id"]) and _steps(task["id"])[0]["status"] == "running",
          message="the worker never claimed the first step")

    cancelled = orchestrator.cancel(task["id"], actor="test", reason="كفاية")
    assert cancelled["status"] == CANCELED
    runner.join(10)
    assert not runner.is_alive()

    assert _status(task["id"]) == CANCELED
    assert len(after_calls) == 0, "no step runs after a cancel"
    assert all(step["status"] == "canceled" for step in _steps(task["id"])), _steps(task["id"])


# ------------------------------------------------------------- other owners
def test_a_task_another_worker_owns_is_left_alone():
    calls: list = []
    orchestrator = _orchestrator(
        [_counter(calls)], [PlanStep(index=0, action="tool", description="عدّ", tool="count_call", args={})]
    )
    worker = TaskWorker(orchestrator)
    task = orchestrator.enqueue("مهمة عليها قفل")

    other = leases.acquire(task["id"], "worker-other")
    assert other
    try:
        worker.run_once()
        assert _status(task["id"]) in (QUEUED, RUNNING)
        assert calls == [], "a task another worker holds must not run"
    finally:
        leases.release(task["id"], "worker-other", other["token"])


def test_an_unexpected_worker_error_fails_the_task_closed(monkeypatch):
    orchestrator = Orchestrator()
    worker = TaskWorker(orchestrator)
    task = orchestrator.enqueue("احسب 5+5")

    def broken(task_id):
        raise RuntimeError("something the worker did not expect")

    monkeypatch.setattr(orchestrator, "advance_queued", broken)
    assert worker.run_once() == task["id"]
    assert _status(task["id"]) == FAILED, "a task the worker dropped is failed, never left running"
    assert "unexpected error" in (orchestrator.get_task(task["id"])["error"] or "")
    assert worker.failures == 1
