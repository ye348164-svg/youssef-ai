"""Development and media tools, end to end through the agent and the gate."""

import struct
import uuid
import wave


def _unique(prefix):
    return f"{prefix}-{uuid.uuid4().hex[:8]}"


def test_scaffold_then_search_then_test_through_agent(client, settle, workspace_dir):
    name = _unique("demoapp")
    run = client.post("/api/agent/run", json={"goal": f"اعمل مشروع {name}"})
    task = settle(run)
    # scaffold is destructive-tier: it parks for approval, nothing created yet
    assert task["status"] == "awaiting_approval"
    assert not (workspace_dir / name).exists()
    # Creation agent: approve the build, then approve the ZIP delivery.
    for _ in range(2):
        approval = [a for a in task["approvals"] if a["status"] == "pending"][0]
        client.post(f"/api/approvals/{approval['id']}/approve", json={})
        task = settle(task)
    assert task["status"] == "completed", task
    assert (workspace_dir / name / "main.py").is_file()
    assert (workspace_dir / name / "tests" / "test_service.py").is_file()
    assert (workspace_dir / f"{name}.zip").is_file()

    search = settle(client.post(
        "/api/agent/run", json={"goal": 'دور في الكود: "TaskService"'}))
    assert search["status"] == "completed", search
    assert name in (search["result"] or "")

    tests = client.post("/api/tools/code_test/run",
                        json={"args": {"path": name, "framework": "pytest"}})
    assert tests.status_code == 409  # approval first, always
    approval = tests.json()["approval"]
    approved = client.post(f"/api/approvals/{approval['id']}/approve", json={})
    job = approved.json().get("job") or {}
    # poll the job through the settle helper shape
    import time
    deadline = time.time() + 30
    while job.get("status") in ("queued", "running") and time.time() < deadline:
        time.sleep(0.05)
        job = client.get(f"/api/tools/jobs/{job['id']}").json()
    assert job["status"] in ("completed", "done"), job
    assert '"exit_code": 0' in (job.get("result") or "") or job.get("ok")


def test_scaffold_refuses_to_overwrite(client, workspace_dir):
    name = _unique("twice")
    first = client.post("/api/tools/project_scaffold/run",
                        json={"args": {"name": name, "template": "canvas-game"}})
    approval = first.json()["approval"]
    client.post(f"/api/approvals/{approval['id']}/approve", json={})
    import time
    for _ in range(100):
        if (workspace_dir / name / "index.html").exists():
            break
        time.sleep(0.05)
    assert (workspace_dir / name / "index.html").is_file()
    assert "canvas" in (workspace_dir / name / "index.html").read_text(encoding="utf-8")

    again = client.post("/api/tools/project_scaffold/dry-run",
                        json={"args": {"name": name, "template": "canvas-game"}})
    assert again.status_code == 200  # preview is honest; the run itself refuses
    run = client.post("/api/tools/project_scaffold/run",
                      json={"args": {"name": name, "template": "canvas-game"}})
    approval2 = run.json()["approval"]
    client.post(f"/api/approvals/{approval2['id']}/approve", json={})
    time.sleep(0.5)
    jobs = client.get("/api/tools/jobs?limit=5").json()["jobs"]
    mine = [j for j in jobs if j["approval_id"] == approval2["id"]]
    assert mine and mine[0]["status"] == "failed"
    assert "already exists" in (mine[0]["error"] or "")


def test_media_info_identifies_png_wav_and_text(client, workspace_dir):
    png = workspace_dir / "pic.png"
    png.write_bytes(b"\x89PNG\r\n\x1a\n" + b"\x00\x00\x00\x0dIHDR"
                    + struct.pack(">II", 640, 480) + b"\x08\x02\x00\x00\x00")
    out = client.post("/api/tools/media_info/run", json={"args": {"path": "pic.png"}})
    assert out.status_code == 200, out.text
    output = out.json()["output"]
    assert output["kind"] == "image" and output["width"] == 640 and output["height"] == 480

    wav_path = workspace_dir / "tone.wav"
    with wave.open(str(wav_path), "wb") as wav:
        wav.setnchannels(1)
        wav.setsampwidth(2)
        wav.setframerate(8000)
        wav.writeframes(b"\x00\x00" * 8000)
    out = client.post("/api/tools/media_info/run", json={"args": {"path": "tone.wav"}})
    output = out.json()["output"]
    assert output["kind"] == "audio" and output["duration_seconds"] == 1.0

    (workspace_dir / "media-note.txt").write_text("سطر أول\nسطر تاني\n", encoding="utf-8")
    task = client.post("/api/agent/run", json={"goal": "افحص الملف media-note.txt"})
    assert task.status_code == 200


def test_chart_svg_through_agent_with_approval(client, settle, workspace_dir):
    run = client.post("/api/agent/run",
                      json={"goal": "اعمل رسم بياني chart-test.svg: يناير:3,فبراير:7"})
    task = settle(run)
    assert task["status"] == "awaiting_approval"
    approval = [a for a in task["approvals"] if a["status"] == "pending"][0]
    client.post(f"/api/approvals/{approval['id']}/approve", json={})
    task = settle(task)
    assert task["status"] == "completed", task
    svg = (workspace_dir / "chart-test.svg").read_text(encoding="utf-8")
    assert svg.startswith("<svg") and "يناير" in svg and ">7<" in svg


def test_code_test_rejects_bad_framework_and_escape(client):
    bad = client.post("/api/tools/code_test/dry-run",
                      json={"args": {"path": "", "framework": "make"}})
    assert bad.status_code == 400
    escape = client.post("/api/tools/code_search/run",
                         json={"args": {"query": "x", "path": "../"}})
    assert escape.status_code == 400
