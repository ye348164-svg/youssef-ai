"""Three follow-up findings on the conversation and write fixes.

1. /api/conversations must put the conversation with the newest message first,
   because the interface opens the first item.
2. Two writes to the same file at the same moment must not share one temporary
   name.
3. A write whose content comes from a failed previous step must not create a
   file at all.
"""

import os
import threading

import pytest

from app.tools.base import ToolError
from app.tools import workspace


def test_the_newest_message_puts_a_conversation_first(client):
    old = client.post("/api/chat", json={"message": "محادثة قديمة"}).json()["conversation_id"]
    new = client.post("/api/chat", json={"message": "محادثة جديدة"}).json()["conversation_id"]
    # The old conversation is continued after the new one was created.
    client.post("/api/chat", json={"message": "رجعت للمحادثة القديمة", "conversation_id": old})

    listing = client.get("/api/conversations").json()
    assert listing[0]["id"] == old, "the conversation used last must come first"
    assert listing[0]["last_at"] >= listing[1]["last_at"]


def test_each_write_uses_its_own_temporary_name(workspace_dir, monkeypatch):
    seen = []
    real_replace = os.replace

    def recording_replace(src, dst):
        seen.append(os.path.basename(str(src)))
        return real_replace(src, dst)

    monkeypatch.setattr(workspace.os, "replace", recording_replace)
    workspace.write_file("same-name.txt", "أول")
    workspace.write_file("same-name.txt", "تاني")

    assert len(seen) == 2
    assert seen[0] != seen[1], "a fixed temporary name would collide between writers"
    assert all(name.endswith(".part") for name in seen)
    assert (workspace_dir / "same-name.txt").read_text(encoding="utf-8") == "تاني"


def test_concurrent_writes_to_one_file_all_finish_cleanly(workspace_dir):
    errors = []
    barrier = threading.Barrier(12)

    def writer(index):
        try:
            barrier.wait(timeout=10)
            workspace.write_file("contended.txt", f"كاتب {index}")
        except Exception as exc:  # noqa: BLE001 - the test reports whatever it got
            errors.append(exc)

    threads = [threading.Thread(target=writer, args=(i,)) for i in range(12)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=20)

    assert errors == [], f"a concurrent write failed: {errors}"
    written = (workspace_dir / "contended.txt").read_text(encoding="utf-8")
    assert written.startswith("كاتب ")
    leftovers = [p.name for p in workspace_dir.iterdir() if p.name.endswith(".part")]
    assert leftovers == [], f"temporary files were left behind: {leftovers}"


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


def test_an_empty_write_is_still_refused_by_the_tool(workspace_dir):
    with pytest.raises(ToolError):
        workspace.write_file("still-empty.txt", "")
    assert not (workspace_dir / "still-empty.txt").exists()
