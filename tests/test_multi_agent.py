"""Multi-agent: a parent goal, child agents, one approval gate.

Each sub-goal is a real child task with its own planner/executor/lease,
linked by parent_id. A child that needs approval parks the parent; the
remaining sub-goals wait. These tests drive the real API and worker.
"""

from app.agent.multi import split_subgoals


def test_splitting_is_explicit_never_guessed():
    assert split_subgoals("احسب 2+2") == ["احسب 2+2"]
    assert split_subgoals("1. احسب 2+2\n2. احسب 3+3") == ["احسب 2+2", "احسب 3+3"]
    assert split_subgoals("احسب 2+2؛ احسب 3+3; احسب 4+4") == [
        "احسب 2+2", "احسب 3+3", "احسب 4+4",
    ]


def test_a_single_goal_is_refused_by_multi_run(client):
    response = client.post("/api/agent/multi-run", json={"goal": "احسب 2+2"})
    assert response.status_code == 400
    assert "sub-goal" in response.json()["detail"]


def test_children_run_and_the_parent_aggregates(client, settle):
    response = client.post(
        "/api/agent/multi-run",
        json={"goal": "احسب 12*(3+4)\nاحسب 100/4"},
    )
    assert response.status_code == 200
    parent = settle(response)
    assert parent["status"] == "completed", parent
    assert parent["kind"] == "multi"
    assert len(parent["children"]) == 2
    assert all(child["status"] == "completed" for child in parent["children"])
    assert "84" in (parent["result"] or "")
    assert "25" in (parent["result"] or "")

    child = client.get(f"/api/agent/tasks/{parent['children'][0]['id']}").json()
    assert child["parent_id"] == parent["id"]


def test_a_child_approval_parks_the_parent_and_the_rest_waits(client, settle):
    goal = 'اكتب ملف multi-child.txt فيه "من وكيل فرعي"\nاحسب 6*7'
    response = client.post("/api/agent/multi-run", json={"goal": goal})
    parent = settle(response)
    assert parent["status"] == "awaiting_approval", parent
    # The second sub-goal has not run yet: only one child exists.
    assert len(parent["children"]) == 1
    approval = parent["approvals"][0]
    assert approval["tool"] == "workspace_write"

    approved = client.post(f"/api/approvals/{approval['id']}/approve", json={})
    assert approved.status_code == 200
    # The child finishes first and wakes the parent, so wait for the parent
    # itself to reach a final state, not merely a resting one.
    import time

    deadline = time.time() + 30
    finished = parent
    while time.time() < deadline:
        finished = client.get(f"/api/agent/tasks/{parent['id']}").json()
        if finished["status"] in ("completed", "failed", "rejected", "canceled"):
            break
        time.sleep(0.02)
    assert finished["status"] == "completed", finished
    assert len(finished["children"]) == 2
    assert "42" in (finished["result"] or "")

    read = client.post(
        "/api/tools/workspace_read/run", json={"args": {"path": "multi-child.txt"}}
    )
    assert read.json()["output"]["content"] == "من وكيل فرعي"
