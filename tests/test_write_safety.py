"""Regression tests for the two defects the end-to-end run found.

1. «اكتب في note.txt: مرحبا» produced a write step with no content.
2. The empty write created a 0-byte file that stayed after the step failed.
"""

import pytest

from app.agent.planner import BasicPlanner
from app.tools.base import ToolError
from app.tools.workspace import write_file


def _write_steps(goal):
    return [step for step in BasicPlanner().plan(goal) if step.tool == "workspace_write"]


def test_the_planner_reads_the_arabic_content_after_the_colon():
    steps = _write_steps("اكتب في note.txt: مرحبا")
    assert steps, "the goal should plan a write"
    assert steps[0].args == {"path": "note.txt", "content": "مرحبا"}


def test_the_planner_reads_the_content_after_the_file_name():
    steps = _write_steps("اكتب في note.txt مرحبا")
    assert steps and steps[0].args["content"] == "مرحبا"


def test_quoted_content_still_wins():
    steps = _write_steps('اكتب ملف a.txt فيه "نص محدد"')
    assert steps and steps[0].args["content"] == "نص محدد"


def test_a_write_goal_with_no_content_asks_instead_of_writing():
    steps = _write_steps("اكتب في note.txt")
    assert steps == [], "a goal with no content must not become a write step"
    plan = BasicPlanner().plan("اكتب في note.txt")
    assert plan[0].action == "answer"
    assert "المحتوى ناقص" in plan[0].description


def test_an_empty_write_is_refused_before_the_file_exists(workspace_dir):
    target = workspace_dir / "refused-empty.txt"
    with pytest.raises(ToolError):
        write_file("refused-empty.txt", "")
    assert not target.exists(), "a refused write must not create the file"


def test_whitespace_only_content_is_refused(workspace_dir):
    target = workspace_dir / "refused-spaces.txt"
    with pytest.raises(ToolError):
        write_file("refused-spaces.txt", "   \n\t  ")
    assert not target.exists()


def test_an_empty_write_leaves_an_existing_file_unchanged(workspace_dir):
    target = workspace_dir / "keep-me.txt"
    target.write_text("محتوى قديم", encoding="utf-8")
    with pytest.raises(ToolError):
        write_file("keep-me.txt", "")
    assert target.read_text(encoding="utf-8") == "محتوى قديم"


def test_a_real_write_still_lands_and_leaves_no_partial_file(workspace_dir):
    result = write_file("written.txt", "مرحبا")
    assert result["bytes"] == 10
    assert (workspace_dir / "written.txt").read_text(encoding="utf-8") == "مرحبا"
    assert not (workspace_dir / "written.txt.part").exists()
