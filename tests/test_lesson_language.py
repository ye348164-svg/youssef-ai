"""A lesson is written in the language the screen is written in.

The interface is Arabic, and the lessons screen is where a person reads what the
agent learned. So the sentence the capture path writes has to be Arabic. The
facts inside it - the tool name, the tool's own error, the source reference -
stay exactly as they were.
"""

from app import lessons


def _newest(client, predicate):
    rows = client.get("/api/lessons?limit=200").json()["lessons"]
    return next((row for row in rows if predicate(row)), None)


def test_a_failed_tool_call_is_written_in_arabic(client):
    client.post("/api/tools/workspace_read/run", json={"args": {"path": "no-such-file-ZLANG.txt"}})
    row = _newest(client, lambda r: "no-such-file-ZLANG.txt" in (r.get("wrong") or ""))
    assert row is not None, "the failure was not written down as a lesson"
    assert row["source_kind"] == "tool_failure"
    # the identifier is untouched, the sentence around it is Arabic
    assert "workspace_read" in row["trigger"]
    assert row["trigger"].startswith("فشل نداء أداة workspace_read")
    assert "failed" not in row["trigger"]
    assert row["correct"].startswith("قبل ما تنادي workspace_read تاني")
    # the tool's own error is kept: it is what the model needs to fix the call
    assert "does not exist" in row["trigger"]


def test_a_rejected_approval_is_written_in_arabic(client):
    created = client.post(
        "/api/tools/shell_run/run",
        json={"args": {"command": "echo ZLANG-rejected", "timeout_seconds": 5}},
    ).json()["approval"]
    client.post(f"/api/approvals/{created['id']}/reject", json={"note": "مش عايز الأمر ده"})
    row = _newest(client, lambda r: r.get("source_ref") == f"approval:{created['id']}")
    assert row is not None
    assert row["trigger"] == "شخص رفض تنفيذ shell_run"
    assert row["correct"].startswith("اسأل قبل ما تقترح")
    # the note is the user's own words: never rewritten
    assert row["wrong"] == "مش عايز الأمر ده"


def test_a_lesson_stored_in_english_is_rewritten_and_still_searchable(client):
    """A database written before this change must not show English forever."""
    from app.db import connect

    old_trigger = "workspace_write failed: the destination folder is read-only ZMIG"
    old_correct = (
        "before calling workspace_write again, fix what the error names "
        "(اكتب ملف نصي داخل مساحة العمل، وبيستبدل الملف لو موجود.)"
    )
    wrong = "path=zmig-ZMIG.txt"
    with connect() as c:
        c.execute(
            "INSERT INTO lessons(fingerprint, trigger, wrong, correct, source_kind, source_ref, search_text) "
            "VALUES (?, ?, ?, ?, ?, ?, ?)",
            (lessons.fingerprint(old_trigger, wrong), old_trigger, wrong, old_correct,
             "tool_failure", "tool:workspace_write:test", lessons._search_text(old_trigger, wrong, old_correct)),
        )

    stats = lessons.migrate_english_text()
    assert stats["rewritten"] >= 1, stats

    row = _newest(client, lambda r: r.get("wrong") == wrong)
    assert row["trigger"] == "فشل نداء أداة workspace_write: the destination folder is read-only ZMIG"
    assert row["correct"].startswith("قبل ما تنادي workspace_write تاني")
    # the tool description the old code appended is still there
    assert "اكتب ملف نصي داخل مساحة العمل" in row["correct"]

    # a second run has nothing left to do
    assert lessons.migrate_english_text()["rewritten"] == 0

    # the rebuilt full-text index carries the Arabic sentence, so a search for
    # its words still reaches the row after the rewrite
    with connect() as c:
        indexed = {hit["rowid"] for hit in c.execute(
            "SELECT rowid FROM lessons_fts WHERE lessons_fts MATCH ?", ("نداء",))}
    assert row["id"] in indexed


def test_a_lesson_written_by_hand_is_never_rewritten(client):
    """Only the templates this codebase generated are migrated."""
    lessons.capture(
        "the deploy script failed: disk full ZKEEP",
        "free space first ZKEEP",
        wrong="marker-ZKEEP",
        source_kind="manual",
    )
    lessons.migrate_english_text()
    row = _newest(client, lambda r: r.get("wrong") == "marker-ZKEEP")
    assert row["trigger"] == "the deploy script failed: disk full ZKEEP"


def test_an_arabic_lesson_is_found_by_an_arabic_question(client):
    lessons.capture(
        "لما أعدّل محضر الاجتماع في مساحة العمل",
        "عدّل الأخطاء بس واسيب باقي الملف زي ما هو",
        wrong="marker-ZARAB",
        source_kind="manual",
    )
    found = lessons.retrieve("محضر الاجتماع")
    assert any(item.get("wrong") == "marker-ZARAB" for item in found["items"]), found
