"""The page can create, cancel and retry a task, and the endpoints are real.

These are checks on what the page is wired to, plus the API's own description of
itself, so a control in the interface cannot point at an endpoint that does not
exist. The behaviour itself is covered in tests/test_task_control.py.
"""

from pathlib import Path

PAGE = Path("static/index.html").read_text(encoding="utf-8")


def test_the_tasks_view_can_create_a_task():
    assert 'id="task-form"' in PAGE
    assert 'id="task-goal"' in PAGE
    assert 'id="task-create"' in PAGE
    assert "/api/agent/run" in PAGE


def test_the_task_detail_can_cancel_and_retry():
    assert "cancelTask" in PAGE and "retryTask" in PAGE
    assert "/cancel" in PAGE and "/retry" in PAGE
    assert 'id="task-cancel"' in PAGE, "the cancel control must be rendered for a live task"
    assert 'id="task-retry"' in PAGE, "the retry control must be rendered for a stopped task"


def test_cancel_and_retry_only_show_where_they_make_sense():
    """A cancel button on a finished task, or a retry on a running one, would lie."""
    assert "t.status === 'running' || t.status === 'awaiting_approval'" in PAGE
    assert "t.status === 'failed' || t.status === 'rejected' || t.status === 'canceled'" in PAGE


def test_the_page_and_the_api_agree_on_the_endpoints(client):
    paths = client.get("/openapi.json").json()["paths"]
    assert "/api/agent/run" in paths
    assert "/api/agent/tasks/{task_id}/cancel" in paths
    assert "/api/agent/tasks/{task_id}/retry" in paths
    assert "/api/memories/search" in paths
    assert "/api/memories/{memory_id}" in paths
    assert "/api/auth/sessions" in paths
    assert "/api/auth/logout-all" in paths


def test_the_memory_view_can_search_and_edit():
    assert 'id="mem-search"' in PAGE and 'id="mem-q"' in PAGE
    assert "/api/memories/search" in PAGE
    assert "method:'PATCH'" in PAGE
    assert "beginEdit" in PAGE and "saveEdit" in PAGE


def test_the_settings_view_can_end_every_session():
    assert 'id="logout-all"' in PAGE
    assert "/api/auth/logout-all" in PAGE
    assert 'id="set-sessions"' in PAGE


def test_the_page_is_still_arabic_and_right_to_left():
    assert '<html lang="ar" dir="rtl">' in PAGE
    assert "المهام" in PAGE and "الذاكرة" in PAGE and "إعدادات" in PAGE


def test_the_existing_look_was_kept():
    """The MVP adds controls; it does not replace the interface."""
    for marker in (
        "--violet:var(--lime)",
        "--radius:20px",
        ".tabbar",
        ".composer",
        'class="brand"',
        'id="view-chat"',
        'id="view-dash"',
        'id="view-tasks"',
        'id="view-memory"',
        'id="view-settings"',
    ):
        assert marker in PAGE, f"the interface lost {marker}"


def test_the_task_actions_keep_the_page_in_arabic():
    assert "إلغاء المهمة" in PAGE
    assert "إعادة المحاولة" in PAGE
    assert "إنشاء المهمة" in PAGE
