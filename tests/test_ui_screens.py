"""The four screens that exist because the API already had them.

These are checks on what the page is wired to, in the same spirit as
tests/test_ui_task_actions.py: a screen cannot point at an endpoint that does
not exist, and the approval card cannot stop showing what a person is
authorising.
"""

from pathlib import Path

PAGE = Path("static/index.html").read_text(encoding="utf-8")


def test_every_added_screen_has_a_view_and_a_way_to_reach_it():
    for view in ("approvals", "lessons", "context", "audit"):
        assert f'id="view-{view}"' in PAGE, f"the {view} view is missing"
        assert f'data-view="{view}"' in PAGE, f"nothing links to the {view} view"


def test_the_approval_card_shows_the_preview_and_not_only_a_title():
    """A person approving a destructive call has to see what it will do."""
    for marker in (
        "previewOf",          # the stored preview is read, not ignored
        "approvalBody",
        "content_sha256",     # the hash of what will land
        "replaces",           # the file being replaced
        "creates_folders",
        "interpreter",        # a shell call: how it is interpreted
        "timeout_seconds",
        "environment",
        "preview_hash",       # the approval is bound to this exact preview
    ):
        assert marker in PAGE, f"the approval card lost {marker}"


def test_approving_is_two_steps_and_asks_before_it_executes():
    assert "data-appr-approve" in PAGE and "data-appr-yes" in PAGE
    assert "armed" in PAGE, "the confirm step needs a state of its own"
    assert "تأكيد أخير" in PAGE
    assert "رجوع، مش متأكد" in PAGE


def test_the_added_screens_call_the_endpoints_that_serve_them():
    assert "/api/approvals" in PAGE and "/api/approvals/${id}/${action}" in PAGE
    assert "/api/lessons" in PAGE
    assert "/api/context" in PAGE
    assert "/api/tools/audit" in PAGE


def test_the_added_screens_are_arabic_and_keep_the_direction():
    assert '<html lang="ar" dir="rtl">' in PAGE
    for label in ("الموافقات", "الدروس", "السياق", "سجل التدقيق"):
        assert label in PAGE, f"the interface lost the Arabic label {label}"
