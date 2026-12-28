"""The three paths that used to run work inside a request are queued now.

What is proven here:

* approving a standalone tool call queues it: the request returns at once, the
  approval is still unspent when it does, and the worker is what runs the tool;
* a second approval of the same approval is refused with 409 and queues nothing;
* a rejected standalone approval creates no job at all;
* a job whose approval was withdrawn before the worker reached it fails closed
  and the tool never runs;
* rejecting a task's step is recorded at once, and the worker is what marks the
  step and the task rejected, without the tool ever reaching the executor;
* resume only queues the task, and is refused while a live worker owns it;
* a resumed task comes back to the approval gate instead of staying "running".
"""

import threading
import time

import pytest

from app.agent import approvals as approvals_store
from app.agent import jobs as jobs_store
from app.agent import leases
from app.db import connect
from app.main import ORCHESTRATOR, TOOL_EXECUTOR

CONFIRM_TOOL = "workspace_write"


# --------------------------------------------------------------------- helpers
class _SlowExecutor:
    """An executor that takes its time, to prove the request does not wait for it."""

    def __init__(self, delay: float):
        self.delay = delay
        self.inner = TOOL_EXECUTOR.execute

    def __call__(self, request):
        time.sleep(self.delay)
        return self.inner(request)


def _request_approval(client, name: str, content: str = "x") -> dict:
    response = client.post(
        f"/api/tools/{CONFIRM_TOOL}/run",
        json={"args": {"path": name, "content": content}},
    )
    assert response.status_code == 409, response.text
    return response.json()["approval"]


def _awaiting_task(client, settle, name: str) -> dict:
    task = settle(client.post("/api/agent/run", json={"goal": f'اكتب ملف {name} فيه "مرحبا"'}))
    assert task["status"] == "awaiting_approval", task
    return task


def _runs_of(approval_id: int) -> int:
    with connect() as c:
        return c.execute(
            "SELECT count(*) AS n FROM audit_log WHERE approval_id=? AND action='tool.execute' "
            "AND outcome='ok'",
            (approval_id,),
        ).fetchone()["n"]


# ------------------------------------------------------- a standalone approval
def test_a_standalone_approval_does_not_run_inside_the_request(client, settle_job, monkeypatch, workspace_dir):
    target = workspace_dir / "queue-standalone.txt"
    if target.exists():
        target.unlink()
    approval = _request_approval(client, "queue-standalone.txt", "queued")

    slow = _SlowExecutor(1.0)
    monkeypatch.setattr(TOOL_EXECUTOR, "execute", slow)

    started = time.monotonic()
    response = client.post(f"/api/approvals/{approval['id']}/approve", json={})
    elapsed = time.monotonic() - started

    assert response.status_code == 200, response.text
    body = response.json()
    assert elapsed < 0.6, f"the request waited {elapsed:.2f}s for the tool it approved"
    assert body["job"] is not None and body["job"]["status"] == "queued"
    assert body["executed"] is None, "the request has no result to report, and does not pretend to"
    assert not target.exists(), "nothing ran inside the request"
    assert approvals_store.get(approval["id"])["used"] is False, "the request did not spend the approval"

    job = settle_job(body)
    assert job["status"] == "done" and job["ok"] is True
    assert job["result"]["ok"] is True
    assert target.read_text(encoding="utf-8") == "queued"
    assert approvals_store.get(approval["id"])["used"] is True, "the executor spent it, once"
    assert _runs_of(approval["id"]) == 1


def test_an_approval_approved_twice_queues_one_job(client, settle_job, workspace_dir):
    target = workspace_dir / "queue-once.txt"
    if target.exists():
        target.unlink()
    approval = _request_approval(client, "queue-once.txt", "once")

    first = client.post(f"/api/approvals/{approval['id']}/approve", json={})
    assert first.status_code == 200, first.text
    second = client.post(f"/api/approvals/{approval['id']}/approve", json={})
    assert second.status_code == 409, "an approval that is already decided cannot be approved again"

    with connect() as c:
        queued = c.execute(
            "SELECT count(*) AS n FROM tool_jobs WHERE approval_id=?", (approval["id"],)
        ).fetchone()["n"]
    assert queued == 1, f"{queued} jobs were queued for one approval"

    assert settle_job(first)["ok"] is True
    assert _runs_of(approval["id"]) == 1, "the approved call ran more than once"
    assert target.read_text(encoding="utf-8") == "once"


def test_a_rejected_standalone_approval_never_runs_its_tool(client, workspace_dir):
    target = workspace_dir / "queue-rejected.txt"
    if target.exists():
        target.unlink()
    approval = _request_approval(client, "queue-rejected.txt", "nope")

    rejected = client.post(f"/api/approvals/{approval['id']}/reject", json={"note": "no"})
    assert rejected.status_code == 200, rejected.text
    body = rejected.json()
    assert body["job"] is None, "a rejection queues nothing"
    assert approvals_store.get(approval["id"])["status"] == "rejected"
    assert jobs_store.for_approval(approval["id"]) is None
    assert not target.exists(), "a rejected tool call never writes"


def test_a_job_whose_approval_was_withdrawn_fails_closed(client, workspace_dir):
    target = workspace_dir / "queue-withdrawn.txt"
    if target.exists():
        target.unlink()
    approval = approvals_store.create(
        None, None, CONFIRM_TOOL, {"path": "queue-withdrawn.txt", "content": "no"}, reason="test"
    )
    approvals_store.decide(approval["id"], "approved")
    job = jobs_store.enqueue(approvals_store.get(approval["id"]))

    # The yes is withdrawn before the worker reaches the row, the way a cancel
    # would withdraw it for a task's step.
    with connect() as c:
        c.execute("UPDATE approvals SET status='canceled' WHERE id=?", (approval["id"],))

    finished = jobs_store.run(job["id"], TOOL_EXECUTOR)

    assert finished["status"] == "failed", finished
    assert finished["ok"] is False
    assert "canceled" in (finished["result"]["error"] or "")
    assert not target.exists(), "a withdrawn approval must not run its tool"


def test_the_job_endpoints_report_the_queue(client, settle_job):
    approval = _request_approval(client, "queue-listed.txt", "listed")
    approved = client.post(f"/api/approvals/{approval['id']}/approve", json={})
    job = settle_job(approved)

    single = client.get(f"/api/tools/jobs/{job['id']}")
    assert single.status_code == 200
    assert single.json()["approval_id"] == approval["id"]
    assert single.json()["ok"] is True

    listing = client.get("/api/tools/jobs?limit=50").json()
    assert any(item["id"] == job["id"] for item in listing["jobs"])
    assert client.get("/api/tools/jobs/999999").status_code == 404

    status = client.get("/api/worker/status").json()
    assert "queued_jobs" in status, "the worker reports both queues it drains"


# --------------------------------------------------------------- a task's step
def test_rejecting_a_step_is_applied_by_the_worker(client, settle, workspace_dir):
    target = workspace_dir / "queue-reject-step.txt"
    if target.exists():
        target.unlink()
    task = _awaiting_task(client, settle, "queue-reject-step.txt")
    approval = task["approvals"][0]

    rejected = client.post(f"/api/approvals/{approval['id']}/reject", json={"note": "no"})
    assert rejected.status_code == 200, rejected.text
    assert rejected.json()["task"]["status"] in ("queued", "rejected"), rejected.json()

    finished = settle(rejected.json()["task"])
    assert finished["status"] == "rejected"
    assert [step["status"] for step in finished["steps"]][0] == "rejected"
    assert approvals_store.get(approval["id"])["status"] == "rejected"
    assert not target.exists(), "a rejected step never runs its tool"
    assert _runs_of(approval["id"]) == 0


def test_resume_only_queues_the_task(client, settle, monkeypatch):
    task = _awaiting_task(client, settle, "queue-resume.txt")
    approval = task["approvals"][0]

    slow = _SlowExecutor(1.0)
    monkeypatch.setattr(ORCHESTRATOR.executor, "execute", slow)

    started = time.monotonic()
    response = client.post(f"/api/agent/tasks/{task['id']}/resume")
    elapsed = time.monotonic() - started

    assert response.status_code == 200, response.text
    assert response.json()["status"] == "queued", "the resume queues the task, it does not run it"
    assert elapsed < 0.6, f"the request waited {elapsed:.2f}s for work it does not own"

    parked = settle(response)
    assert parked["status"] == "awaiting_approval", "a resumed task comes back to the gate, not to 'running'"

    approved = client.post(f"/api/approvals/{approval['id']}/approve", json={})
    assert settle(approved.json()["task"])["status"] == "completed"


def test_resume_is_refused_while_a_worker_owns_the_task(client, settle):
    task = _awaiting_task(client, settle, "queue-resume-owned.txt")
    # The worker publishes awaiting_approval just before releasing its
    # lease in its finally block; wait for that handoff instead of
    # racing it (a resume in that instant correctly gets a 409).
    deadline = time.monotonic() + 2.0
    other = None
    while other is None and time.monotonic() < deadline:
        other = leases.acquire(task["id"], "worker-other")
        if other is None:
            time.sleep(0.01)
    assert other
    try:
        response = client.post(f"/api/agent/tasks/{task['id']}/resume")
        assert response.status_code == 409, response.text
        assert "العامل" in response.json()["detail"]
    finally:
        leases.release(task["id"], "worker-other", other["token"])


def test_a_queued_tool_job_is_claimed_once(monkeypatch):
    approval = approvals_store.create(
        None, None, CONFIRM_TOOL, {"path": "queue-claimed.txt", "content": "x"}, reason="test"
    )
    approvals_store.decide(approval["id"], "approved")
    job = jobs_store.enqueue(approvals_store.get(approval["id"]))
    assert job["status"] == "queued"

    assert jobs_store.claim(job["id"]) is True
    assert jobs_store.claim(job["id"]) is False, "a job is claimed by one worker only"

    # Leave nothing behind for the live worker to pick up in another test.
    with connect() as c:
        c.execute("UPDATE tool_jobs SET status='failed', error='test cleanup' WHERE id=?", (job["id"],))
        c.execute("UPDATE approvals SET status='canceled' WHERE id=?", (approval["id"],))
