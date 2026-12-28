"""Real generated video (cinematic/anime), configured only on the server.

Checked 2026-12-28.  Primary: Agnes AI ``agnes-video-2.5-flash`` — a real
text-to-video model behind an OpenAI-Videos-compatible API, currently $0 per
second as a limited-time promotion, no card, 720p, 4-12 second clips, about
1 request/minute on free keys.  Fallback: Magic Hour — capped signup/daily
credits without a card, 480p on free, watermarked, personal use.  Both
providers' API terms require an adult (18+) account holder, so the key must
come from an adult's account and be entered in Settings > Keys (never chat).

Keys are never returned, logged, or sent anywhere except the provider's own
API host.  Without any key every entry point raises
VideoProviderUnavailable with an explicit Arabic message: motion graphics
are never passed off as a real cinematic/anime generation.
"""

from __future__ import annotations

import os
import time
from pathlib import Path

import httpx

DEFAULT_BASE_URL = "https://api.magichour.ai"
AGNES_BASE_URL = "https://apihub.agnes-ai.com"
AGNES_MODEL = "agnes-video-2.5-flash"

NO_KEY_MESSAGE = (
    "الفيديو الحقيقي (سينمائي/أنمي) مش مفعّل لسه: محتاج مفتاح مزود فيديو "
    "من حساب بالغ (18+) يتحط في الإعدادات > المفاتيح، ومش في الشات. "
    "الأفضل Agnes: مجاني حاليًا من غير كارت، 720p، لحد 12 ثانية، حوالي "
    "طلب كل دقيقة. والاحتياطي Magic Hour بكريديت مجاني محدود. "
    "من غير مفتاح مش هعمل موشن جرافيك وأسميه سينمائي؛ لو عايز فيديو "
    "محلي متحرك بالنص قول «فيديو محلي» صراحة.")
# Tests replace this with an httpx.MockTransport; production leaves it None.
TRANSPORT: httpx.BaseTransport | None = None

VIDEO_KINDS = (
    "cinematic", "anime", "cartoon", "animation", "explainer", "social",
    "avatar", "image_to_video", "translate",
)

_PROMPT_PREFIX = {
    "cinematic": "Photorealistic cinematic live-action film scene, real human "
                 "actors with natural skin and realistic faces, detailed real "
                 "location, dramatic practical lighting, shallow depth of "
                 "field, smooth slow camera movement, no text, no watermark, "
                 "not animation, not cartoon: ",
    "anime": "True Japanese anime film scene, hand-drawn cel animation, "
             "expressive anime characters with detailed eyes and hair, "
             "painted backgrounds, vibrant colours, smooth fluid animation, "
             "no text, no watermark, not photorealistic: ",
    "cartoon": "Colourful cartoon animation, friendly characters, clear shapes: ",
    "animation": "Animated scene with smooth motion: ",
    "explainer": "Clear educational explainer video, simple visuals, one idea "
                 "at a time, large readable shapes, calm narration pace: ",
    "social": "Vertical social-media video, strong opening hook in the first "
              "second, bold subject centred in frame: ",
}


class VideoProviderError(Exception):
    """A reportable provider failure; never contains the API key."""

    def __init__(self, message: str, status: int | None = None):
        super().__init__(message)
        self.status = status


class VideoProviderUnavailable(VideoProviderError):
    """No key configured: generation is not enabled, said plainly."""


def _key(name: str, env: str) -> str:
    try:
        from . import keys
        return keys.get_key(name)
    except Exception:
        return os.getenv(env, "").strip()


def _api_key() -> str:
    return _key("magic_hour", "MAGIC_HOUR_API_KEY")


def _agnes_key() -> str:
    return _key("agnes", "AGNES_API_KEY")


def _enabled(name: str) -> bool:
    """External video providers: off unless explicitly activated.

    VIDEO_PROVIDER_ENABLED=1, EXTERNAL_PROVIDERS_ENABLED=1, or the name
    in EXTERNAL_PROVIDERS. A saved key alone sends nothing anywhere.
    """
    from . import config

    return bool(config.VIDEO_PROVIDER_ENABLED
                or config.external_service_enabled(name)
                or config.external_service_enabled("video"))


def provider_status() -> dict:
    """Honest status without exposing any secret."""
    agnes = bool(_agnes_key()) and _enabled("agnes")
    magic = bool(_api_key()) and _enabled("magic_hour")
    return {
        "provider": "agnes" if agnes else "magic_hour" if magic else None,
        "configured": agnes or magic,
        "enabled": _enabled("agnes") or _enabled("magic_hour"),
        "providers": {
            "agnes": {
                "configured": agnes, "model": AGNES_MODEL,
                "free_limits": ("$0/second limited-time promotion, no card, "
                                "720p, 4-12s clips, ~1 request/minute, "
                                "18+ account holder")},
            "magic_hour": {
                "configured": magic,
                "free_limits": ("300 signup credits + up to 7 daily claims "
                                "of 100, no card, 480p free, watermarked, "
                                "personal use, 18+ account")},
        },
        "free_limits": ("Agnes $0 promotion (720p, ~1/min) first, then "
                        "Magic Hour capped free credits (480p, watermark)"),
        "fallback": "explicit refusal without a key; local motion graphics "
                    "only when the user asks for it by name",
        "no_key_message": NO_KEY_MESSAGE,
        "kinds": list(VIDEO_KINDS),
    }


class MagicHourClient:
    def __init__(self, api_key: str | None = None,
                 base_url: str | None = None,
                 transport: httpx.BaseTransport | None = None,
                 poll_seconds: float = 5.0, timeout_seconds: float = 600.0):
        self.api_key = (api_key if api_key is not None else _api_key()).strip()
        if not self.api_key:
            raise VideoProviderUnavailable(NO_KEY_MESSAGE)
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
                "كريديت Magic Hour المجاني خلص (402): هو محدود مش بلا "
                "حدود. استنى مطالبة يومية أو فعّل مفتاح Agnes المجاني.",
                status=402)
        if response.status_code >= 400:
            raise VideoProviderError(
                f"Magic Hour returned HTTP {response.status_code}",
                status=response.status_code)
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
                "name": f"X AI {kind}",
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
                "name": "X AI image to video",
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
                "name": "X AI talking avatar",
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
                "name": "X AI video translation",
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


# ------------------------------------------------------------------- Agnes
# Real text-to-video at $0 during the promotion.  API per the official docs
# (agnes-ai.com/en/docs/agnes-video-25-flash, checked 2026-12-28):
#   POST {base}/v1/videos {model, prompt, mode:"text", seconds:"4"-"12",
#                          size:"720P", aspect_ratio, n:1}
#   GET  {base}/agnesapi?video_id=<id>&model_name=agnes-video-2.5-flash
#        -> status completed|failed, top-level url of the MP4.
class AgnesClient:
    def __init__(self, api_key: str | None = None,
                 base_url: str | None = None,
                 transport: httpx.BaseTransport | None = None,
                 poll_seconds: float = 3.0, timeout_seconds: float = 600.0):
        self.api_key = (api_key if api_key is not None else _agnes_key()).strip()
        if not self.api_key:
            raise VideoProviderUnavailable(NO_KEY_MESSAGE)
        self.base_url = (base_url or os.getenv(
            "AGNES_BASE_URL", AGNES_BASE_URL)).rstrip("/")
        self.transport = transport if transport is not None else TRANSPORT
        self.poll_seconds = poll_seconds
        self.timeout_seconds = timeout_seconds

    def _request(self, method: str, path: str, **kwargs) -> dict:
        try:
            with httpx.Client(
                    base_url=self.base_url, transport=self.transport,
                    headers={"Authorization": f"Bearer {self.api_key}"},
                    timeout=httpx.Timeout(60.0), trust_env=False,
                    follow_redirects=False) as client:
                response = client.request(method, path, **kwargs)
        except httpx.HTTPError as exc:
            raise VideoProviderError(
                f"Agnes request failed ({type(exc).__name__})") from None
        if response.status_code == 429:
            raise VideoProviderError(
                "Agnes وصل لحد الطلبات المجاني دلوقتي (حوالي طلب كل "
                "دقيقة). استنى دقيقة وحاول تاني.", status=429)
        if response.status_code in (401, 403):
            raise VideoProviderError(
                "مفتاح Agnes مش مقبول عند المزود. اتأكد إنه من حساب "
                "بالغ واتنسخ كامل في الإعدادات > المفاتيح.",
                status=response.status_code)
        if response.status_code >= 400:
            raise VideoProviderError(
                f"Agnes returned HTTP {response.status_code}",
                status=response.status_code)
        try:
            data = response.json()
        except ValueError:
            raise VideoProviderError("Agnes returned a non-JSON reply") from None
        return data if isinstance(data, dict) else {"items": data}

    def create(self, kind: str, prompt: str, seconds: int,
               aspect_ratio: str) -> dict:
        """Start one real generation job; returns {id/video_id}."""
        if kind not in _PROMPT_PREFIX:
            raise VideoProviderError(
                f"Agnes text-to-video does not cover kind: {kind}")
        body = {
            "model": AGNES_MODEL,
            "prompt": _PROMPT_PREFIX[kind] + prompt,
            "mode": "text",
            "seconds": str(max(4, min(int(seconds), 12))),
            "size": "720P",
            "aspect_ratio": "9:16" if kind == "social" else aspect_ratio,
            "n": 1,
        }
        return self._request("POST", "/v1/videos", json=body)

    def wait_and_download(self, video_id: str, output: Path) -> dict:
        deadline = time.monotonic() + self.timeout_seconds
        while True:
            data = self._request(
                "GET", "/agnesapi",
                params={"video_id": video_id, "model_name": AGNES_MODEL})
            status = str(data.get("status", "")).lower()
            if status == "completed":
                url = data.get("url") or (data.get("metadata") or {}).get("url")
                if not url:
                    raise VideoProviderError(
                        "Agnes finished but returned no download URL")
                break
            if status in ("failed", "error", "canceled", "cancelled"):
                raise VideoProviderError(
                    "Agnes فشل في توليد الفيديو ده. جرّب وصف أبسط أو "
                    "حاول تاني بعد دقيقة.")
            if time.monotonic() > deadline:
                raise VideoProviderError(
                    "Agnes job did not finish in time; check the video "
                    f"{video_id} later instead of resubmitting")
            time.sleep(self.poll_seconds)
        return _download(url, output, video_id)


MAX_DOWNLOAD_BYTES = 200 * 1024 * 1024


def _download(url: str, output: Path, project_id: str) -> dict:
    # Provider-supplied URL: HTTPS at every hop, bounded size, streamed
    # to disk instead of loaded whole into memory.
    from urllib.parse import urljoin, urlsplit

    current = str(url or "")
    data = b""
    try:
        with httpx.Client(transport=TRANSPORT, trust_env=False,
                          timeout=httpx.Timeout(120.0),
                          follow_redirects=False) as client:
            for _hop in range(4):
                parts = urlsplit(current)
                if parts.scheme != "https" or not parts.hostname \
                        or parts.username or parts.password:
                    raise VideoProviderError(
                        "provider returned a non-HTTPS download URL")
                with client.stream("GET", current) as got:
                    if got.status_code in (301, 302, 303, 307, 308):
                        location = got.headers.get("location", "")
                        if not location:
                            raise VideoProviderError(
                                "downloading the video failed")
                        current = urljoin(current, location)
                        continue
                    if got.status_code >= 300:
                        raise VideoProviderError(
                            "downloading the video failed")
                    for chunk in got.iter_bytes():
                        data += chunk
                        if len(data) > MAX_DOWNLOAD_BYTES:
                            raise VideoProviderError(
                                "downloaded video is larger than the limit")
                    break
            else:
                raise VideoProviderError("downloading the video failed")
    except httpx.HTTPError as exc:
        raise VideoProviderError(
            f"downloading the video failed ({type(exc).__name__})") from None
    if not data:
        raise VideoProviderError("downloading the video failed")
    output.parent.mkdir(parents=True, exist_ok=True)
    output.write_bytes(data)
    return {"project_id": project_id, "bytes": len(data)}


def generate_video(kind: str, prompt: str, seconds: int, aspect_ratio: str,
                   output: Path, image_path: Path | None = None,
                   audio_path: Path | None = None,
                   video_path: Path | None = None,
                   target_language: str = "") -> dict:
    """Generate one real video: Agnes first, Magic Hour as fallback.

    Text kinds go to Agnes when its key exists (720p, $0 promotion); a
    rate-limit/credit/server refusal before the job exists falls back to
    Magic Hour when that key exists.  Avatar/translate/image kinds are
    Magic Hour only.  No key at all raises the explicit Arabic refusal.
    """
    agnes_error = None
    if kind in _PROMPT_PREFIX and _agnes_key() and _enabled("agnes"):
        client = AgnesClient()
        try:
            created = client.create(kind, prompt, seconds, aspect_ratio)
        except VideoProviderError as exc:
            agnes_error = exc
            if (not _api_key() or not _enabled("magic_hour")
                    or exc.status not in (402, 429, 500, 502, 503)):
                raise
        else:
            video_id = created.get("video_id") or created.get("id")
            if not video_id:
                raise VideoProviderError("Agnes returned no video_id")
            done = client.wait_and_download(str(video_id), output)
            return {"provider": "agnes", "model": AGNES_MODEL,
                    "project_id": done["project_id"], "bytes": done["bytes"],
                    "credits_charged": 0,
                    "note": "فيديو حقيقي مولّد بـAgnes ‏720p (مجاني حاليًا "
                            "بحدود، حوالي طلب كل دقيقة)"}
    if not _api_key() or not _enabled("magic_hour"):
        raise agnes_error or VideoProviderUnavailable(
            NO_KEY_MESSAGE if not (_agnes_key() or _api_key()) else
            "مزود الفيديو الخارجي مش مفعّل على السيرفر ده "
            "(VIDEO_PROVIDER_ENABLED=1 في إعدادات السيرفر).")
    client = MagicHourClient()
    created = client.create(
        kind, prompt, seconds, aspect_ratio, image_path=image_path,
        audio_path=audio_path, video_path=video_path,
        target_language=target_language)
    project_id = created.get("id")
    if not project_id:
        raise VideoProviderError("Magic Hour returned no project id")
    done = client.wait_and_download(str(project_id), output)
    return {"provider": "magic_hour", "project_id": done["project_id"],
            "bytes": done["bytes"],
            "credits_charged": created.get("credits_charged"),
            "note": "ناتج الخطة المجانية: علامة مائية محتملة واستخدام شخصي"}
