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
    with pytest.raises(ToolError) as exc:
        video_tools.video_generate(kind="anime", prompt="بطل يجري",
                                   output="anime.mp4")
    assert "not enabled" in str(exc.value)
    assert "video_slideshow" in str(exc.value)


def test_preview_states_capped_free_credits():
    preview = video_tools.preview_video_generate(
        kind="anime", prompt="hero runs", output="a.mp4", seconds=30)
    assert preview["seconds"] == 10  # free-plan cap, said in the preview
    assert "محدود" in preview["cost_note"]


def test_planner_routes_anime_and_cinematic(monkeypatch):
    planner = BasicPlanner()
    # No key configured: honest local animated video in that style.
    monkeypatch.setattr("app.video_provider.provider_status",
                        lambda: {"configured": False})
    steps = planner.plan("اعمل فيديو أنمي: بطل يجري في مدينة مستقبلية")
    assert steps[0].tool == "video_create"
    assert steps[0].args["style"] == "anime"
    # Explicit provider request (or a configured key) uses the generator.
    steps = planner.plan("اعمل فيديو سينمائي بمفتاح المزود: رجل في مخبز قديم")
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
    assert "exhausted" in str(exc.value)
    assert "video_slideshow" in str(exc.value)
