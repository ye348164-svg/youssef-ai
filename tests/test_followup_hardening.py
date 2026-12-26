"""Follow-up verification for the conversation and write fixes.

1. /api/conversations puts the conversation with the newest message first.
2. A conversation with no messages is still listed, and sorts last.
3. Concurrent writes to one file really overlap, and each writer owns its own
   temporary file while it does.
4. A write that fails leaves no temporary file and does not touch the target.
5. A write whose content comes from a failed previous step creates no file.
"""

import os
import threading

import pytest

from app.db import connect
from app.tools.base import ToolError
from app.tools import workspace


# 1 ---------------------------------------------------------------------------
def test_the_newest_message_puts_a_conversation_first(client):
    old = client.post("/api/chat", json={"message": "محادثة قديمة"}).json()["conversation_id"]
    new = client.post("/api/chat", json={"message": "محادثة جديدة"}).json()["conversation_id"]
    client.post("/api/chat", json={"message": "رجعت للمحادثة القديمة", "conversation_id": old})

    listing = client.get("/api/conversations").json()
    assert listing[0]["id"] == old, "the conversation used last must come first"
    assert listing[0]["last_message_id"] > listing[1]["last_message_id"]


# 2 ---------------------------------------------------------------------------
def test_a_conversation_with_no_messages_is_listed_and_sorts_last(client):
    with connect() as c:
        cursor = c.execute("INSERT INTO conversations(title) VALUES (?)", ("محادثة فاضية",))
        empty_id = cursor.lastrowid
        written = c.execute("INSERT INTO conversations(title) VALUES (?)", ("محادثة فيها رسالة",))
        written_id = written.lastrowid
        c.execute(
            "INSERT INTO messages(conversation_id, role, content) VALUES (?,?,?)",
            (written_id, "user", "رسالة"),
        )

    listing = client.get("/api/conversations").json()
    ids = [item["id"] for item in listing]
    assert empty_id in ids, "an empty conversation must not disappear from the list"
    assert ids.index(written_id) < ids.index(empty_id), "the empty one sorts last"
    empty = next(item for item in listing if item["id"] == empty_id)
    assert empty["last_message_id"] == 0
    assert empty["last_at"] == empty["created_at"]


# 3 ---------------------------------------------------------------------------
def test_writers_really_overlap_and_each_has_its_own_temporary_file(workspace_dir, monkeypatch):
    writers = 12
    barrier = threading.Barrier(writers, timeout=15)
    lock = threading.Lock()
    seen_temps = []
    real_fsync = os.fsync

    def overlapping_fsync(fd):
        """Hold every writer here until all of them are inside the write."""
        with lock:
            seen_temps.append(sorted(p.name for p in workspace_dir.iterdir() if p.name.endswith(".part")))
        barrier.wait()
        return real_fsync(fd)

    monkeypatch.setattr(workspace.os, "fsync", overlapping_fsync)

    errors = []

    def writer(index):
        try:
            workspace.write_file("contended.txt", f"كاتب {index}")
        except BaseException as exc:  # noqa: BLE001 - report whatever happened
            errors.append(exc)

    threads = [threading.Thread(target=writer, args=(i,)) for i in range(writers)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=30)

    assert errors == [], f"a concurrent write failed: {errors}"
    assert len(seen_temps) == writers, "every writer should have reached the write"
    simultaneous = max(len(names) for names in seen_temps)
    assert simultaneous == writers, (
        "the writers did not overlap: at most "
        f"{simultaneous} temporary files existed at once, so this proves nothing"
    )
    assert (workspace_dir / "contended.txt").read_text(encoding="utf-8").startswith("كاتب ")
    assert [p.name for p in workspace_dir.iterdir() if p.name.endswith(".part")] == []


# 4 ---------------------------------------------------------------------------
def test_a_failed_write_leaves_no_temporary_file_and_keeps_the_target(workspace_dir, monkeypatch):
    target = workspace_dir / "kept-on-failure.txt"
    target.write_text("المحتوى القديم", encoding="utf-8")

    def broken_fsync(fd):
        raise OSError(5, "input/output error")

    monkeypatch.setattr(workspace.os, "fsync", broken_fsync)
    with pytest.raises(ToolError):
        workspace.write_file("kept-on-failure.txt", "محتوى جديد")

    assert target.read_text(encoding="utf-8") == "المحتوى القديم"
    assert [p.name for p in workspace_dir.iterdir() if p.name.endswith(".part")] == []


def test_a_failed_replace_leaves_no_temporary_file(workspace_dir, monkeypatch):
    def broken_replace(src, dst):
        raise OSError(18, "invalid cross-device link")

    monkeypatch.setattr(workspace.os, "replace", broken_replace)
    with pytest.raises(ToolError):
        workspace.write_file("never-replaced.txt", "محتوى")

    assert not (workspace_dir / "never-replaced.txt").exists()
    assert [p.name for p in workspace_dir.iterdir() if p.name.endswith(".part")] == []


# 5 ---------------------------------------------------------------------------
def test_a_write_filled_from_a_failed_step_creates_no_file(client, workspace_dir):
    """«{{prev}}» is empty when the step before it produced nothing."""
    from app.agent.orchestrator import Orchestrator
    from app.agent.planner import PlanStep

    class FailedThenWrite:
        def plan(self, goal, max_steps=8):
            return [
                PlanStep(index=0, action="tool", tool="workspace_read",
                         args={"path": "does-not-exist.txt"}, description="اقرأ ملف مش موجود"),
                PlanStep(index=1, action="tool", tool="workspace_write",
                         args={"path": "from-prev.txt", "content": "{{prev}}"},
                         description="اكتب اللي اتقرا"),
            ]

    task = Orchestrator(planner=FailedThenWrite()).run("انسخ محتوى الملف")
    assert task["status"] == "failed"
    assert not (workspace_dir / "from-prev.txt").exists(), "no file may be created"
