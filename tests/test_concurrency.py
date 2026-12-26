"""Concurrency tests: one approval, two simultaneous attempts to spend it."""

import threading
from pathlib import Path

import pytest

from app.agent import approvals as approvals_store
from app.db import connect
from app.tools.executor import ExecutionRequest, ToolExecutor
from app.tools.registry import build_default_registry


@pytest.fixture(scope="module")
def executor():
    return ToolExecutor(build_default_registry())


@pytest.fixture(scope="module")
def workspace(workspace_dir):
    path = Path(workspace_dir)
    path.mkdir(parents=True, exist_ok=True)
    return path


def _request_approval(client, path, content="x"):
    response = client.post(
        "/api/tools/workspace_write/run", json={"args": {"path": path, "content": content}}
    )
    assert response.status_code == 409, response.text
    return response.json()["approval"]


def _race(workers):
    """Run every callable at the same moment and collect their outcomes."""
    results: list[str] = []
    barrier = threading.Barrier(len(workers))

    def run(index):
        barrier.wait()
        try:
            workers[index]()
            results.append("ok")
        except Exception as exc:  # noqa: BLE001 - the outcome is what we assert on
            results.append(f"{type(exc).__name__}: {exc}")

    threads = [threading.Thread(target=run, args=(i,)) for i in range(len(workers))]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    return results


def test_only_one_of_two_simultaneous_consume_calls_wins(client):
    approval = _request_approval(client, "race-consume.txt", "race")
    approvals_store.decide(approval["id"], "approved", "test", "")

    payload = {"path": "race-consume.txt", "content": "race"}
    results = _race(
        [
            lambda: approvals_store.consume(approval["id"], "workspace_write", payload),
            lambda: approvals_store.consume(approval["id"], "workspace_write", payload),
        ]
    )

    assert results.count("ok") == 1, results
    refusals = [item for item in results if item != "ok"]
    assert len(refusals) == 1
    assert "already used" in refusals[0] or "ApprovalError" in refusals[0]

    stored = approvals_store.get(approval["id"])
    assert stored["status"] == "consumed"
    assert stored["used"] is True


def test_two_simultaneous_executions_write_once(client, executor, workspace):
    approval = _request_approval(client, "race-exec.txt", "once only")
    approvals_store.decide(approval["id"], "approved", "test", "")

    outcomes = []

    def attempt():
        result = executor.execute(
            ExecutionRequest(
                tool="workspace_write",
                args={"path": "race-exec.txt", "content": "once only"},
                approval_id=approval["id"],
                actor="race",
            )
        )
        outcomes.append(result.ok)

    results = _race([attempt, attempt])
    assert results.count("ok") == 2, results  # neither call raised
    assert outcomes.count(True) == 1, outcomes  # exactly one write was authorised

    with connect() as c:
        rows = c.execute(
            "SELECT outcome, decision FROM audit_log WHERE approval_id=? AND action='tool.execute'",
            (approval["id"],),
        ).fetchall()
    executed = [row for row in rows if row["outcome"] == "ok"]
    refused = [row for row in rows if row["outcome"] == "approval_refused"]
    assert len(executed) == 1
    assert len(refused) == 1


def test_audit_log_never_records_two_successful_consumptions(client):
    approval = _request_approval(client, "race-audit.txt", "audit")
    approvals_store.decide(approval["id"], "approved", "test", "")
    payload = {"path": "race-audit.txt", "content": "audit"}
    _race(
        [
            lambda: approvals_store.consume(approval["id"], "workspace_write", payload),
            lambda: approvals_store.consume(approval["id"], "workspace_write", payload),
        ]
    )

    entries = client.get("/api/audit?limit=500").json()["entries"]
    mine = [entry for entry in entries if entry["approval_id"] == approval["id"]]
    consumed = [entry for entry in mine if entry["action"] == "approval.consume" and entry["outcome"] == "consumed"]
    refused = [entry for entry in mine if entry["action"] == "approval.consume" and entry["outcome"] == "refused"]
    assert len(consumed) == 1, consumed
    assert len(refused) == 1, refused
    # No entry may claim the approval was consumed more than once.
    assert len([e for e in mine if e["decision"] == "consumed"]) == 1
