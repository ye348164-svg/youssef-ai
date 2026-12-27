"""Optional Magic Hour video generation, configured only on the server.

Magic Hour is the best programmable free-start option found on 2026-12-27:
a free account starts with signup credits and can claim a capped number of
daily credits without a card, but it is not unlimited, free exports may be
watermarked and personal/non-commercial, and its terms require an adult
account holder.  See docs/video-services.md for the checked limits.

The API key is read from the server environment only.  It is never returned,
logged, or sent anywhere except Magic Hour's API host.  Without a key every
entry point raises VideoProviderUnavailable so callers can say so plainly and
fall back to the local slideshow instead of faking a generated video.
"""

from __future__ import annotations

import os
import time
from pathlib import Path

import httpx

DEFAULT_BASE_URL = "https://api.magichour.ai"
# Tests replace this with an httpx.MockTransport; production leaves it None.
TRANSPORT: httpx.BaseTransport | None = None

VIDEO_KINDS = (
    "cinematic", "anime", "cartoon", "animation", "explainer", "social",
    "avatar", "image_to_video", "translate",
)

_PROMPT_PREFIX = {
    "cinematic": "Photorealistic cinematic live-action scene, realistic actors, "
                 "dramatic lighting, smooth camera movement: ",
    "anime": "Japanese anime style, hand-drawn look, expressive characters, "
             "vibrant colours, smooth animation: ",
    "cartoon": "Colourful cartoon animation, friendly characters, clear shapes: ",
    "animation": "Animated scene with smooth motion: ",
    "explainer": "Clear educational explainer video, simple visuals, one idea "
                 "at a time, large readable shapes, calm narration pace: ",
    "social": "Vertical social-media video, strong opening hook in the first "
              "second, bold subject centred in frame: ",
}


class VideoProviderError(Exception):
    """A reportable provider failure; never contains the API key."""


class VideoProviderUnavailable(VideoProviderError):
    """No key configured: generation is not enabled, said plainly."""


def _api_key() -> str:
    try:
        from . import keys
        return keys.get_key("magic_hour")
    except Exception:
        return os.getenv("MAGIC_HOUR_API_KEY", "").strip()


def provider_status() -> dict:
    """Honest status without exposing any secret."""
    return {
        "provider": "magic_hour",
        "configured": bool(_api_key()),
        "free_limits": ("300 signup credits + up to 7 daily claims of 100, "
                        "no card; watermarked, personal use, 18+ account"),
        "fallback": "video_slideshow (local ffmpeg, always available)",
        "kinds": list(VIDEO_KINDS),
    }


class MagicHourClient:
    def __init__(self, api_key: str | None = None,
                 base_url: str | None = None,
                 transport: httpx.BaseTransport | None = None,
                 poll_seconds: float = 5.0, timeout_seconds: float = 600.0):
        self.api_key = (api_key if api_key is not None else _api_key()).strip()
        if not self.api_key:
            raise VideoProviderUnavailable(
                "video generation is not enabled: MAGIC_HOUR_API_KEY is not "
                "set in the server environment (free account, no card, "
                "adult account holder; see docs/video-services.md). "
                "Use video_slideshow for a local video instead.")
        self.base_url = (base_url or os.getenv(
            "MAGIC_HOUR_BASE_URL", DEFAULT_BASE_URL)).rstrip("/")
        self.transport = transport if transport is not None else TRANSPORT
        self.poll_seconds = poll_seconds
        self.timeout_seconds = timeout_seconds

    def _client(self) -> httpx.Client:
        return httpx.Client(
            base_url=self.base_url, transport=self.transport,
            headers={"Authorization": f"Bearer {self.api_key}"},
            timeout=httpx.Timeout(60.0), trust_env=False,
            follow_redirects=False)

    def _request(self, method: str, path: str, **kwargs) -> dict:
        try:
            with self._client() as client:
                response = client.request(method, path, **kwargs)
        except httpx.HTTPError as exc:
            raise VideoProviderError(
                f"Magic Hour request failed ({type(exc).__name__})") from None
        if response.status_code == 402:
            raise VideoProviderError(
                "Magic Hour credits are exhausted (402): the free credits "
                "are capped, not unlimited. Wait for a daily claim or use "
                "video_slideshow locally.")
        if response.status_code >= 400:
            raise VideoProviderError(
                f"Magic Hour returned HTTP {response.status_code}")
        try:
            data = response.json()
        except ValueError:
            raise VideoProviderError("Magic Hour returned a non-JSON reply") from None
        return data if isinstance(data, dict) else {"items": data}

    def upload(self, path: Path, media_type: str) -> str:
        """Upload a workspace file and return Magic Hour's file_path."""
        extension = path.suffix.lower().lstrip(".")
        if not extension:
            raise VideoProviderError("input file has no extension")
        data = self._request("POST", "/v1/files/upload-urls", json={
            "items": [{"type": media_type, "extension": extension}]})
        items = data.get("items") or []
        if not items or not items[0].get("upload_url") or not items[0].get("file_path"):
            raise VideoProviderError("Magic Hour did not return an upload URL")
        # The signed URL authorizes the upload itself: no API key on this PUT.
        try:
            with httpx.Client(transport=self.transport, trust_env=False,
                              timeout=httpx.Timeout(120.0),
                              follow_redirects=False) as client:
                put = client.put(items[0]["upload_url"],
                                 content=path.read_bytes(),
                                 headers={"Content-Type": "application/octet-stream"})
        except httpx.HTTPError as exc:
            raise VideoProviderError(
                f"upload to Magic Hour failed ({type(exc).__name__})") from None
        if put.status_code >= 300:
            raise VideoProviderError(
                f"upload to Magic Hour returned HTTP {put.status_code}")
        return items[0]["file_path"]

    def create(self, kind: str, prompt: str, seconds: int, aspect_ratio: str,
               image_path: Path | None = None, audio_path: Path | None = None,
               video_path: Path | None = None,
               target_language: str = "") -> dict:
        """Start one generation job; returns {id, credits_charged}."""
        seconds = max(1, min(int(seconds), 10))  # Free-plan cap per docs.
        if kind in _PROMPT_PREFIX:
            body = {
                "end_seconds": float(seconds),
                "style": {"prompt": _PROMPT_PREFIX[kind] + prompt},
                "aspect_ratio": "9:16" if kind == "social" else aspect_ratio,
                "audio": True,
                "model": "ltx-2.5",
                "resolution": "480p",  # Free-plan resolution.
                "name": f"YOUSSEF AI {kind}",
            }
            return self._request("POST", "/v1/text-to-video", json=body)
        if kind == "image_to_video":
            if image_path is None:
                raise VideoProviderError("image_to_video needs an image")
            body = {
                "end_seconds": float(seconds),
                "assets": {"image_file_path": self.upload(image_path, "image")},
                "style": {"prompt": prompt or "gentle natural motion"},
                "model": "ltx-2.5", "resolution": "480p",
                "name": "YOUSSEF AI image to video",
            }
            return self._request("POST", "/v1/image-to-video", json=body)
        if kind == "avatar":
            if image_path is None or audio_path is None:
                raise VideoProviderError(
                    "avatar needs a portrait image and a speech audio file")
            body = {
                "start_seconds": 0.0, "end_seconds": float(seconds),
                "assets": {
                    "image_file_path": self.upload(image_path, "image"),
                    "audio_file_path": self.upload(audio_path, "audio"),
                },
                "style": {"generation_mode": "realistic"},
                "name": "YOUSSEF AI talking avatar",
            }
            return self._request("POST", "/v1/ai-talking-photo", json=body)
        if kind == "translate":
            if video_path is None or not target_language.strip():
                raise VideoProviderError(
                    "translate needs a video and a target language name")
            body = {
                "start_seconds": 0.0, "end_seconds": float(seconds),
                "assets": {"video_file_path": self.upload(video_path, "video")},
                "target_language": target_language.strip(),
                "resolution": "480p",
                "name": "YOUSSEF AI video translation",
            }
            return self._request("POST", "/v1/ai-video-translator", json=body)
        raise VideoProviderError(f"unknown video kind: {kind}")

    def wait_and_download(self, project_id: str, output: Path) -> dict:
        """Poll until complete, then download the MP4 into the workspace."""
        deadline = time.monotonic() + self.timeout_seconds
        while True:
            data = self._request("GET", f"/v1/video-projects/{project_id}")
            status = str(data.get("status", "")).lower()
            if status == "complete":
                downloads = data.get("downloads") or []
                url = downloads[0].get("url") if downloads else None
                if not url:
                    raise VideoProviderError(
                        "Magic Hour finished but returned no download")
                break
            if status in ("error", "canceled", "cancelled"):
                raise VideoProviderError(
                    f"Magic Hour job {status}; credits are refunded on failure")
            if time.monotonic() > deadline:
                raise VideoProviderError(
                    "Magic Hour job did not finish in time; check the "
                    f"project {project_id} later instead of resubmitting")
            time.sleep(self.poll_seconds)
        try:
            with httpx.Client(transport=self.transport, trust_env=False,
                              timeout=httpx.Timeout(120.0),
                              follow_redirects=True) as client:
                got = client.get(url)
        except httpx.HTTPError as exc:
            raise VideoProviderError(
                f"downloading the video failed ({type(exc).__name__})") from None
        if got.status_code >= 300 or not got.content:
            raise VideoProviderError("downloading the video failed")
        output.parent.mkdir(parents=True, exist_ok=True)
        output.write_bytes(got.content)
        return {"project_id": project_id, "bytes": len(got.content)}
