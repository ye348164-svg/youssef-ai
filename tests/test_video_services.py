"""Video kinds incl. anime, optional Magic Hour provider, honest fallback."""

import httpx
import pytest

from app import video_provider
from app.agent.planner import BasicPlanner
from app.tools import video as video_tools
from app.tools.base import ToolError
from app.tools.registry import build_default_registry


def test_registry_has_video_tools_and_all_kinds():
    registry = build_default_registry()
    assert registry.has("video_generate") and registry.has("video_status")
    assert registry.needs_approval("video_generate")
    status = video_tools.video_status()
    for kind in ("cinematic", "anime", "cartoon", "animation", "explainer",
                 "social", "avatar", "image_to_video", "translate"):
        assert kind in status["kinds"]


def test_no_key_refuses_plainly_and_names_fallback(monkeypatch):
    monkeypatch.delenv("MAGIC_HOUR_API_KEY", raising=False)
    monkeypatch.delenv("AGNES_API_KEY", raising=False)
    with pytest.raises(ToolError) as exc:
        video_tools.video_generate(kind="anime", prompt="بطل يجري",
                                   output="anime.mp4")
    # Explicit Arabic refusal: adult key in Settings, never motion graphics.
    assert "Agnes" in str(exc.value) and "الإعدادات" in str(exc.value)
    assert "موشن جرافيك" in str(exc.value)


def test_preview_states_capped_free_credits():
    preview = video_tools.preview_video_generate(
        kind="anime", prompt="hero runs", output="a.mp4", seconds=30)
    assert preview["seconds"] == 10  # free-plan cap, said in the preview
    assert "محدود" in preview["cost_note"]


def test_planner_routes_anime_and_cinematic(monkeypatch):
    planner = BasicPlanner()
    # No key configured: explicit refusal, never motion graphics as anime.
    monkeypatch.setattr("app.video_provider.provider_status",
                        lambda: {"configured": False})
    steps = planner.plan("اعمل فيديو أنمي: بطل يجري في مدينة مستقبلية")
    assert steps[0].action == "answer" and steps[0].tool is None
    assert "Agnes" in steps[0].description
    # Local only when asked by name.
    steps = planner.plan("اعمل فيديو أنمي محلي: بطل يجري")
    assert steps[0].tool == "video_create"
    assert steps[0].args["style"] == "anime"
    # With a configured key the same request uses the real generator.
    monkeypatch.setattr("app.video_provider.provider_status",
                        lambda: {"configured": True})
    steps = planner.plan("اعمل فيديو سينمائي: رجل في مخبز قديم")
    assert steps[0].tool == "video_generate"
    assert steps[0].args["kind"] == "cinematic"


def _handler(calls):
    def handle(request: httpx.Request) -> httpx.Response:
        calls.append((request.method, request.url.path,
                      request.headers.get("authorization")))
        if request.url.path == "/v1/text-to-video":
            return httpx.Response(200, json={"id": "proj1",
                                             "credits_charged": 120})
        if request.url.path == "/v1/video-projects/proj1":
            return httpx.Response(200, json={
                "status": "complete",
                "downloads": [{"url": "https://cdn.example/v.mp4"}]})
        if request.url.host == "cdn.example":
            return httpx.Response(200, content=b"\x00\x00\x00\x18ftypmp42fake")
        return httpx.Response(404, json={})
    return handle


def test_generate_anime_end_to_end_with_test_provider(monkeypatch, workspace_dir):
    calls = []
    monkeypatch.setenv("MAGIC_HOUR_API_KEY", "test-key-not-real")
    monkeypatch.setattr(video_provider, "TRANSPORT",
                        httpx.MockTransport(_handler(calls)))
    result = video_tools.video_generate(
        kind="anime", prompt="hero runs through a neon city",
        output="anime.mp4", seconds=5)
    assert result["kind"] == "anime" and result["credits_charged"] == 120
    assert (workspace_dir / "anime.mp4").stat().st_size > 0
    # Key went only to the provider API, as a Bearer header.
    assert calls[0][2] == "Bearer test-key-not-real"
    assert "test-key-not-real" not in str(result)


def test_credits_exhausted_is_explicit(monkeypatch):
    monkeypatch.setenv("MAGIC_HOUR_API_KEY", "test-key-not-real")
    monkeypatch.setattr(
        video_provider, "TRANSPORT",
        httpx.MockTransport(lambda r: httpx.Response(402, json={})))
    with pytest.raises(ToolError) as exc:
        video_tools.video_generate(kind="cinematic", prompt="scene",
                                   output="c.mp4")
    assert "خلص" in str(exc.value) and "Agnes" in str(exc.value)


def _agnes_handler(calls, create_status=200):
    def handle(request: httpx.Request) -> httpx.Response:
        calls.append((request.method, request.url.host, request.url.path,
                      request.headers.get("authorization")))
        if request.url.path == "/v1/videos":
            if create_status != 200:
                return httpx.Response(create_status, json={})
            import json as _json
            body = _json.loads(request.content)
            assert body["model"] == "agnes-video-2.5-flash"
            assert body["mode"] == "text" and body["size"] == "720P"
            assert body["seconds"] == "10" and body["aspect_ratio"] == "9:16"
            assert "Photorealistic cinematic" in body["prompt"]
            assert "307" in body["prompt"]
            return httpx.Response(200, json={"video_id": "vid1", "id": "t1"})
        if request.url.path == "/agnesapi":
            assert "video_id=vid1" in str(request.url)
            assert "model_name=agnes-video-2.5-flash" in str(request.url)
            return httpx.Response(200, json={
                "status": "completed",
                "url": "https://cdn.example/real.mp4"})
        if request.url.host == "cdn.example":
            return httpx.Response(200, content=b"\x00\x00\x00\x18ftypmp42real")
        return httpx.Response(404, json={})
    return handle


def test_agnes_cinematic_end_to_end(monkeypatch, workspace_dir):
    calls = []
    monkeypatch.setenv("AGNES_API_KEY", "test-agnes-key")
    monkeypatch.delenv("MAGIC_HOUR_API_KEY", raising=False)
    monkeypatch.setattr(video_provider, "TRANSPORT",
                        httpx.MockTransport(_agnes_handler(calls)))
    result = video_tools.video_generate(
        kind="cinematic",
        prompt="رجل واقف عند باب شقة 307 في عمارة قديمة بالليل",
        output="door307.mp4", seconds=10)
    assert result["provider"] == "agnes" and result["credits_charged"] == 0
    assert (workspace_dir / "door307.mp4").stat().st_size > 0
    assert calls[0][3] == "Bearer test-agnes-key"
    assert "test-agnes-key" not in str(result)


def test_agnes_rate_limit_falls_back_to_magic_hour(monkeypatch, workspace_dir):
    calls = []
    monkeypatch.setenv("AGNES_API_KEY", "test-agnes-key")
    monkeypatch.setenv("MAGIC_HOUR_API_KEY", "test-key-not-real")
    agnes = _agnes_handler(calls, create_status=429)
    magic = _handler([])

    def handle(request):
        if request.url.host == "apihub.agnes-ai.com":
            return agnes(request)
        return magic(request)

    monkeypatch.setattr(video_provider, "TRANSPORT",
                        httpx.MockTransport(handle))
    result = video_tools.video_generate(
        kind="anime", prompt="hero runs", output="anime2.mp4", seconds=5)
    assert result["provider"] == "magic_hour"


def test_planner_cinematic_door307_real_or_refusal(monkeypatch):
    planner = BasicPlanner()
    monkeypatch.setattr("app.video_provider.provider_status",
                        lambda: {"configured": True})
    steps = planner.plan(
        "اعمل فيديو سينمائي حقيقي 10 ثواني: رجل عند باب شقة 307")
    assert steps[0].tool == "video_generate"
    assert steps[0].args["kind"] == "cinematic"
    assert steps[0].args["seconds"] == 10
    monkeypatch.setattr("app.video_provider.provider_status",
                        lambda: {"configured": False})
    steps = planner.plan("اعمل فيديو سينمائي حقيقي: رجل عند باب شقة 307")
    assert steps[0].action == "answer" and "مش هعمل موشن" in steps[0].description
