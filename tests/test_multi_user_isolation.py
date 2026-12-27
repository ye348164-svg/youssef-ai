"""Public multi-user mode: accounts, and one user cannot see another's data."""

import uuid


def _register(client, prefix):
    username = f"{prefix}-{uuid.uuid4().hex[:8]}"
    response = client.post(
        "/api/users/register", json={"username": username, "password": "password-123"}
    )
    assert response.status_code == 200, response.text
    data = response.json()
    return data, {"Authorization": f"Bearer {data['token']}"}


def test_register_login_and_bad_password(client):
    user, headers = _register(client, "alice")
    me = client.get("/api/users/me", headers=headers)
    assert me.status_code == 200 and me.json()["username"] == user["username"]
    bad = client.post("/api/users/login",
                      json={"username": user["username"], "password": "wrong-password"})
    assert bad.status_code == 401
    good = client.post("/api/users/login",
                       json={"username": user["username"], "password": "password-123"})
    assert good.status_code == 200 and good.json()["token"]
    duplicate = client.post("/api/users/register",
                            json={"username": user["username"], "password": "password-123"})
    assert duplicate.status_code == 400


def test_users_cannot_see_each_others_tasks_memory_projects_or_files(client, settle, workspace_dir):
    alice, ah = _register(client, "alice")
    bob, bh = _register(client, "bob")
    marker = uuid.uuid4().hex[:8]

    # Alice: project, memory, task that writes a file (approval-gated).
    project = client.post("/api/projects", json={"name": f"مشروع {marker}"}, headers=ah).json()
    client.post("/api/memories", json={"content": f"سر أليس {marker}"}, headers=ah)
    run = client.post(
        "/api/agent/run",
        json={"goal": f"اكتب في secret-{marker}.txt: محتوى أليس", "project_id": project["id"]},
        headers=ah,
    )
    assert run.status_code == 200, run.text
    task_id = run.json()["id"]

    # Bob sees none of it.
    assert client.get(f"/api/agent/tasks/{task_id}", headers=bh).status_code == 404
    assert all(t["id"] != task_id for t in client.get("/api/agent/tasks", headers=bh).json()["tasks"])
    assert client.get(f"/api/projects/{project['id']}", headers=bh).status_code == 404
    found = client.get("/api/memories/search", params={"q": marker}, headers=bh).json()
    assert found["count"] == 0
    assert client.get("/api/approvals", headers=bh).json()["count"] == 0

    # Alice approves her own write; the file lands in her workspace only.
    task = client.get(f"/api/agent/tasks/{task_id}", headers=ah).json()
    for _ in range(100):
        if task["status"] == "awaiting_approval":
            break
        import time; time.sleep(0.05)
        task = client.get(f"/api/agent/tasks/{task_id}", headers=ah).json()
    assert task["status"] == "awaiting_approval", task
    approval = [a for a in task["approvals"] if a["status"] == "pending"][0]
    assert client.post(f"/api/approvals/{approval['id']}/approve", json={}, headers=bh).status_code == 404
    client.post(f"/api/approvals/{approval['id']}/approve", json={}, headers=ah)
    for _ in range(200):
        task = client.get(f"/api/agent/tasks/{task_id}", headers=ah).json()
        if task["status"] not in ("queued", "running", "awaiting_approval"):
            break
        import time; time.sleep(0.05)
    assert task["status"] == "completed", task
    alice_file = workspace_dir / "users" / str(alice["id"]) / f"secret-{marker}.txt"
    assert alice_file.is_file()
    assert not (workspace_dir / "users" / str(bob["id"]) / f"secret-{marker}.txt").exists()
    assert not (workspace_dir / f"secret-{marker}.txt").exists()

    # Alice's own views still work.
    assert client.get(f"/api/projects/{project['id']}", headers=ah).status_code == 200
    assert client.get("/api/memories/search", params={"q": marker}, headers=ah).json()["count"] >= 1
