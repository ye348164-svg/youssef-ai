"""Project management, end to end: project -> milestone -> agent task -> summary."""


def test_project_lifecycle_and_agent_task_link(client, settle):
    created = client.post(
        "/api/projects", json={"name": "مشروع الاختبار", "description": "وصف"}
    )
    assert created.status_code == 200, created.text
    project = created.json()
    pid = project["id"]
    assert project["status"] == "active"
    assert project["task_total"] == 0

    milestone = client.post(
        f"/api/projects/{pid}/milestones", json={"title": "أول معلم", "due": "2026-12-31"}
    )
    assert milestone.status_code == 200, milestone.text
    mid = milestone.json()["id"]

    run = client.post(
        "/api/agent/run", json={"goal": "احسب 2 + 3", "project_id": pid}
    )
    assert run.status_code == 200, run.text
    task = settle(run)
    assert task["project_id"] == pid
    assert task["status"] == "completed"

    fetched = client.get(f"/api/projects/{pid}").json()
    assert fetched["task_total"] == 1
    assert fetched["task_counts"].get("completed") == 1
    assert fetched["tasks"][0]["id"] == task["id"]
    assert fetched["milestones"][0]["status"] == "open"

    done = client.patch(
        f"/api/projects/{pid}/milestones/{mid}", json={"status": "done"}
    )
    assert done.status_code == 200
    assert done.json()["status"] == "done"

    listed = client.get("/api/projects").json()
    mine = [p for p in listed["projects"] if p["id"] == pid][0]
    assert mine["milestones_done"] == 1
    assert mine["milestones_total"] == 1

    updated = client.patch(f"/api/projects/{pid}", json={"status": "done"})
    assert updated.json()["status"] == "done"


def test_multi_run_children_inherit_the_project(client, settle):
    pid = client.post("/api/projects", json={"name": "مشروع متعدد"}).json()["id"]
    run = client.post(
        "/api/agent/multi-run",
        json={"goal": "احسب 1 + 1\nاحسب 2 + 2", "project_id": pid},
    )
    assert run.status_code == 200, run.text
    parent = settle(run)
    assert parent["project_id"] == pid
    assert parent["status"] == "completed"
    fetched = client.get(f"/api/projects/{pid}").json()
    # parent + two children, all linked
    assert fetched["task_total"] == 3


def test_unknown_project_is_refused_and_delete_unlinks_tasks(client, settle):
    bad = client.post("/api/agent/run", json={"goal": "احسب 1 + 1", "project_id": 999999})
    assert bad.status_code == 400

    pid = client.post("/api/projects", json={"name": "هيتمسح"}).json()["id"]
    task = settle(client.post("/api/agent/run", json={"goal": "احسب 4 + 4", "project_id": pid}))
    assert client.delete(f"/api/projects/{pid}").status_code == 200
    assert client.get(f"/api/projects/{pid}").status_code == 404
    kept = client.get(f"/api/agent/tasks/{task['id']}").json()
    assert kept["project_id"] is None  # the work record survives, unlinked


def test_invalid_project_status_is_refused(client):
    pid = client.post("/api/projects", json={"name": "حالة غلط"}).json()["id"]
    assert client.patch(f"/api/projects/{pid}", json={"status": "nope"}).status_code == 400
    assert client.post("/api/projects/999999/milestones", json={"title": "x"}).status_code == 404
