"""X AI v4 agent/tools: direct local creation, approval only when sensitive.

The live failure this pins down: asking for a game stopped at an approval
gate showing raw JSON with package_zip=false and nothing was built. Now
creating a project/game/app/local video/CSV/poster/chart/reminder/ZIP in
the isolated workspace (never overwriting) executes directly, compound
plans continue past a failed non-sensitive step, and every report is a
clean Arabic step list with no JSON payload.
"""

import json
import subprocess
import sys
import uuid
import zipfile

import pytest

from app.agent.orchestrator import Orchestrator
from app.agent.planner import BasicPlanner, PlanStep
from app.agent.policy import ALLOW, REQUIRE_APPROVAL, PolicyEngine
from app.tools import dev_media, practical
from app.tools.base import ToolError
from app.tools.registry import build_default_registry
from app.tools.sandbox import workspace_root


def _uniq(prefix):
    return f"{prefix}-{uuid.uuid4().hex[:8]}"


DIRECT = {
    "project_build": {"name": "x", "kind": "game", "spec": "s", "package": True},
    "workspace_zip": {"path": "x", "output": ""},
    "project_scaffold": {"name": "x", "template": "canvas-game"},
    "csv_create": {"path": "x.csv", "data": "a,b"},
    "image_poster": {"path": "x.svg", "title": "t"},
    "chart_svg": {"path": "x.svg", "title": "t", "data": "a:1"},
    "text_video": {"output": "x.mp4", "title": "t"},
    "video_slideshow": {"images": "a.png", "output": "x.mp4"},
    "reminder_create": {"title": "t", "due": ""},
}
SENSITIVE = {
    "phone_command": {"action": "send", "app": "WhatsApp", "text": "hi"},
    "shell_run": {"command": "echo hi"},
    "video_generate": {"kind": "anime", "prompt": "p", "output": "x.mp4"},
    "code_test": {"path": "", "framework": "pytest"},
    "project_verify": {"path": "x"},
    "workspace_write": {"path": "x.txt", "content": "hi"},
    "memory_save": {"content": "hi"},
    "web_fetch": {"url": "https://example.com"},
}


def test_direct_creation_is_write_tier_and_sensitive_stays_gated():
    registry = build_default_registry()
    policy = PolicyEngine(registry)
    for name, args in DIRECT.items():
        tool = registry.get(name)
        assert tool.tier == "write", name
        assert not registry.needs_approval(name), name
        assert policy.decide(name, args)[0] == ALLOW, name
    for name, args in SENSITIVE.items():
        assert registry.needs_approval(name), name
        assert policy.decide(name, args)[0] == REQUIRE_APPROVAL, name


def test_game_request_is_one_direct_packaged_step():
    steps = BasicPlanner().plan("اعملي لعبة star-quest: اجمع النجوم واهرب من الأعداء")
    tools = [s for s in steps if s.action == "tool"]
    assert [s.tool for s in tools] == ["project_build"]
    assert tools[0].args["package"] is True
    assert tools[0].args["kind"] == "game"
    assert "محتاج موافقة" not in tools[0].description
    # Compound creation parts are direct too; only the phone part is gated.
    steps = BasicPlanner().plan(
        "اعمل جدول: الاسم,القيمة واعمل بوستر: أهلا وفكرني أشرب مية وافتح تيك توك")
    by_tool = {s.tool: s for s in steps if s.action == "tool"}
    for name in ("csv_create", "image_poster", "reminder_create"):
        assert "محتاج موافقة" not in by_tool[name].description, name
    assert "محتاج موافقة" in by_tool["phone_command"].description
    # Paid/key generation and code execution keep their approval wording.
    import app.video_provider as _vp
    _orig = _vp.provider_status
    _vp.provider_status = lambda: {"configured": True}
    try:
        steps = BasicPlanner().plan("اعمل فيديو أنمي: بطل بيطير")
    finally:
        _vp.provider_status = _orig
    assert steps[0].tool == "video_generate"
    assert "محتاج موافقة" in steps[0].description
    steps = BasicPlanner().plan("شغل الاختبارات")
    assert steps[0].tool == "code_test"
    assert "محتاج موافقة" in steps[0].description


def test_game_builds_directly_with_zip_and_clean_report(client):
    name = _uniq("v4-game")
    task = Orchestrator().run(f"اعملي لعبة {name}: اجمع النجوم وعدي المستويات")
    assert task["status"] == "completed", task.get("error")
    assert not task["approvals"]
    root = workspace_root()
    assert (root / name / "index.html").is_file()
    assert (root / name / "game.js").is_file()
    with zipfile.ZipFile(root / f"{name}.zip") as archive:
        assert archive.testzip() is None
        assert f"{name}/game.js" in archive.namelist()
    game_js = (root / name / "game.js").read_text(encoding="utf-8")
    for hook in ("requestAnimationFrame", "pointermove", "localStorage",
                 "lives", "level", "togglePause", "particles", "combo"):
        assert hook in game_js, hook
    result = task["result"] or ""
    assert "✅" in result and "{" not in result and "package_zip" not in result
    from app.main import _format_tool_task
    answer = _format_tool_task(task)
    assert "بنيت المشروع" in answer and "تنزيل" in answer
    assert "{" not in answer and "package_zip" not in answer


def test_compound_creation_runs_all_steps_directly(client):
    title = _uniq("اشرب مية")
    task = Orchestrator().run(
        f"فكرني {title} واعمل جدول: الاسم,القيمة\nأ,3\nب,4 "
        "واعمل بوستر: أهلا بيك واحسب 12*8")
    assert task["status"] == "completed", task.get("error")
    tools = [s for s in task["steps"] if s["action"] == "tool"]
    assert [s["tool"] for s in tools] == [
        "reminder_create", "csv_create", "image_poster", "calculator"]
    assert all(s["status"] == "done" for s in tools)
    assert not task["approvals"]
    result = task["result"] or ""
    assert result.count("✅") >= 4 and "{" not in result
    from app.main import _format_tool_task
    answer = _format_tool_task(task)
    assert "حفظت التذكير" in answer and "عملت الجدول" in answer
    assert "عملت الصورة" in answer and "{" not in answer


class _StubPlanner:
    def __init__(self, steps):
        self._steps = steps

    def plan(self, goal, max_steps=8):
        return self._steps


def _step(index, tool, args, description):
    return PlanStep(index=index, action="tool", tool=tool, args=args,
                    description=description)


def test_compound_continues_after_non_sensitive_failure(client):
    existing = f"{_uniq('taken')}.csv"
    practical.csv_create(existing, "أ,ب\n1,2")
    title = _uniq("بعد الفشل")
    steps = [
        _step(1, "csv_create", {"path": existing, "data": "x,y"},
              "اعمل جدول بنفس الاسم"),
        # Depends on the failed step: must be skipped, never executed.
        _step(2, "memory_save", {"content": "{{prev}}"},
              "احفظ نتيجة الخطوة اللي فاتت"),
        _step(3, "reminder_create", {"title": title, "due": ""},
              "احفظ تذكير مستقل"),
        PlanStep(index=4, action="answer",
                 description="خلصت كل الخطوات. النتيجة النهائية: {{prev}}"),
    ]
    task = Orchestrator(planner=_StubPlanner(steps)).run("compound")
    assert task["status"] == "completed", task.get("error")
    statuses = {s["tool"]: s["status"] for s in task["steps"]
                if s["action"] == "tool"}
    assert statuses == {"csv_create": "failed", "memory_save": "failed",
                        "reminder_create": "done"}
    assert not task["approvals"]
    result = task["result"] or ""
    assert "خلصت 1 من 3" in result and "❌" in result and "✅" in result
    assert "{" not in result and "already exists" in result
    # The original file was not overwritten.
    assert "1,2" in (workspace_root() / existing).read_text(
        encoding="utf-8-sig")


def test_all_steps_failing_is_a_clean_failure(client):
    existing = f"{_uniq('only')}.csv"
    practical.csv_create(existing, "أ,ب")
    steps = [_step(1, "csv_create", {"path": existing, "data": "x,y"},
                   "اعمل جدول"),
             PlanStep(index=2, action="answer",
                      description="خلصت كل الخطوات. النتيجة النهائية: {{prev}}")]
    task = Orchestrator(planner=_StubPlanner(steps)).run("one failing step")
    assert task["status"] == "failed"
    assert "already exists" in (task["error"] or "")
    assert "{" not in (task["result"] or "")


def test_local_creation_never_overwrites():
    csv_name = f"{_uniq('keep')}.csv"
    out = practical.csv_create(csv_name, "الاسم,القيمة\nأ,3\nب,4")
    assert out["verified"] is True
    assert out["numeric"]["القيمة"]["sum"] == 7
    with pytest.raises(ToolError, match="already exists"):
        practical.csv_create(csv_name, "x,y")
    poster = f"{_uniq('poster')}.svg"
    made = practical.image_poster(poster, "عنوان البوستر", "فرعي")
    assert made["verified"] is True
    info = dev_media.media_info(poster)
    assert info["kind"] == "image" and info["format"] == "svg"
    assert info["width"] == 1080 and info["height"] == 1350
    with pytest.raises(ToolError, match="already exists"):
        practical.image_poster(poster, "تاني")
    chart = f"{_uniq('chart')}.svg"
    assert dev_media.chart_svg(chart, "رسم", "أ:3,ب:-2")["verified"] is True
    with pytest.raises(ToolError, match="already exists"):
        dev_media.chart_svg(chart, "رسم", "أ:1")
    # Reminder creation is idempotent instead of duplicating.
    title = _uniq("تذكير واحد")
    first = practical.reminder_create(title)
    second = practical.reminder_create(title)
    assert first["id"] == second["id"] and second.get("duplicate") is True


def test_scaffold_templates_are_real_and_self_checked():
    root = workspace_root()
    game = _uniq("scaf-game")
    out = dev_media.project_scaffold(game, "canvas-game")
    assert out["verified"] is True and out["count"] >= 4
    assert all(c["ok"] for c in out["checks"])
    js = (root / game / "game.js").read_text(encoding="utf-8")
    for hook in ("requestAnimationFrame", "pointermove", "localStorage",
                 "lives", "level", "togglePause"):
        assert hook in js, hook
    with pytest.raises(ToolError, match="already exists"):
        dev_media.project_scaffold(game, "canvas-game")

    app = _uniq("scaf-app")
    out = dev_media.project_scaffold(app, "python-app")
    assert out["verified"] is True and out["count"] >= 5
    proc = subprocess.run([sys.executable, "main.py"], cwd=root / app,
                          capture_output=True, text=True, timeout=30)
    assert proc.returncode == 0 and "hello from" in proc.stdout

    web = _uniq("scaf-web")
    out = dev_media.project_scaffold(web, "web-app")
    assert out["verified"] is True
    assert {"index.html", "styles.css", "app.js", "README.md"} <= {
        p.rsplit("/", 1)[-1] for p in out["files"]}


def test_project_build_kinds_pass_richer_self_checks(client):
    from app.tools import creation

    for kind in ("python-app", "web-app", "company-app"):
        name = _uniq(f"v4-{kind}")
        out = creation.project_build(name, kind, "تطبيق مهام عربي")
        checks = out["tests"]["checks"]
        assert all(c["ok"] for c in checks), (kind, checks)
        assert len(checks) >= 6, (kind, len(checks))
        assert out["zip"].endswith(".zip") and out["count"] >= 6
        with pytest.raises(ToolError, match="already exists"):
            creation.project_build(name, kind, "تاني")


def test_local_video_direct_with_captions(client):
    task = Orchestrator().run("اعمل فيديو: أهلا بيك في X Ai")
    assert task["status"] == "completed", task.get("error")
    assert not task["approvals"]
    step = next(s for s in task["steps"] if s["tool"] == "video_create")
    output = json.loads(step["output"])
    assert output["verified"] is True and output["bytes"] > 0
    root = workspace_root()
    assert (root / output["output"]).stat().st_size > 0
    assert (root / output["captions"]).is_file()
    with pytest.raises(ToolError, match="already exists"):
        practical.text_video(output["output"], "تاني")


def test_web_search_parses_and_cleans_results(monkeypatch):
    html_page = (
        '<a class="result__a" href="//duckduckgo.com/l/?uddg='
        'https%3A%2F%2Fexample.com%2Fpage">عنوان <b>نتيجة</b></a>'
        '<a class="result__snippet">ملخص النتيجة</a>'
        '<a class="result__a" href="https://example.org">تانية</a>')
    monkeypatch.setattr(practical, "_search_http_get",
                        lambda url: (200, {}, html_page))
    out = practical.web_search("مصر", 5)
    assert out["count"] == 2
    assert out["results"][0]["url"] == "https://example.com/page"
    assert out["results"][0]["title"] == "عنوان نتيجة"


def test_approval_preview_is_human_never_raw_json():
    from app.main import _clean_preview

    preview = json.dumps({
        "tool": "project_build", "tier": "destructive",
        "effect": {"action": "build", "folder": "star-game", "kind": "game",
                   "package_zip": False,
                   "files": ["star-game/index.html", "star-game/game.js"]}})
    text = _clean_preview(preview)
    assert "star-game" in text and "2 ملف" in text
    assert "{" not in text and "package_zip" not in text
    assert "false" not in text


def test_chat_game_request_completes_without_approval_roundtrip(client):
    name = _uniq("chat-game")
    response = client.post(
        "/api/chat", json={"message": f"اعملي لعبة {name}: اجمع النجوم"})
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["tool"] == "project_build"
    assert body["task_status"] == "completed"
    assert body.get("approval_id") is None
    answer = body["answer"]
    assert name in answer and f"{name}.zip" in answer
    assert "/api/files/download?path=" in answer
    assert "{" not in answer and "package_zip" not in answer
    assert "وافق" not in answer
