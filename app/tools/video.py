"""Video tools for every kind the owner asked for.

Local, always free: video_slideshow (in dev_media, ffmpeg).
Generated, optional provider: video_generate with kinds cinematic, anime,
cartoon, animation, explainer, social, avatar, image_to_video, translate.
Generation spends the server owner's capped free credits, so it is
approval-gated and refuses plainly when no key is configured; the preview
states the kind, duration and that free credits are capped and watermarked.
"""

from ..video_provider import (
    VIDEO_KINDS, MagicHourClient, VideoProviderError, provider_status,
)
from .base import Tool, ToolError, SANDBOX_PROCESS, TIER_DESTRUCTIVE, TIER_READ_ONLY
from .sandbox import resolve_path


def video_status() -> dict:
    """Which video kinds work now, and what the free provider really gives."""
    status = provider_status()
    status["local"] = "slideshow: صور + صوت في MP4 عمودي بـffmpeg، مجاني دايمًا"
    return status


def _checked(kind, prompt, output, seconds, aspect_ratio,
             image, audio, video, target_language):
    if kind not in VIDEO_KINDS:
        raise ToolError(f"kind must be one of {list(VIDEO_KINDS)}")
    if not (output or "").lower().endswith(".mp4"):
        raise ToolError("video output must end with .mp4")
    if kind not in ("avatar", "translate") and not (prompt or "").strip():
        raise ToolError("prompt is required for this video kind")
    if aspect_ratio not in ("9:16", "16:9", "1:1"):
        raise ToolError("aspect_ratio must be 9:16, 16:9 or 1:1")
    paths = {}
    for label, value in (("image", image), ("audio", audio), ("video", video)):
        if (value or "").strip():
            target = resolve_path(value)
            if not target.is_file() or target.is_symlink():
                raise ToolError(f"{label} does not exist: {value}")
            paths[label] = target
    if kind == "image_to_video" and "image" not in paths:
        raise ToolError("image_to_video needs an image path")
    if kind == "avatar" and not ("image" in paths and "audio" in paths):
        raise ToolError("avatar needs a portrait image and a speech audio file")
    if kind == "translate" and ("video" not in paths
                                 or not (target_language or "").strip()):
        raise ToolError("translate needs a video path and target_language")
    return paths, resolve_path(output), max(1, min(int(seconds), 10))


def preview_video_generate(kind: str = "cinematic", prompt: str = "",
                           output: str = "video.mp4", seconds: int = 5,
                           aspect_ratio: str = "9:16", image: str = "",
                           audio: str = "", video: str = "",
                           target_language: str = "") -> dict:
    _, _, capped = _checked(kind, prompt, output, seconds, aspect_ratio,
                            image, audio, video, target_language)
    status = provider_status()
    return {
        "action": f"generate a {kind} video with Magic Hour",
        "kind": kind, "prompt": prompt, "output": output,
        "seconds": capped, "aspect_ratio": aspect_ratio,
        "provider_configured": status["configured"],
        "cost_note": ("بيصرف من كريديت مجاني محدود (مش بلا حدود)، "
                      "والناتج المجاني عليه علامة مائية وللاستخدام الشخصي"),
        "fallback": "video_slideshow محليًا لو المزود مش مفعّل أو الكريديت خلص",
    }


def video_generate(kind: str = "cinematic", prompt: str = "",
                   output: str = "video.mp4", seconds: int = 5,
                   aspect_ratio: str = "9:16", image: str = "",
                   audio: str = "", video: str = "",
                   target_language: str = "") -> dict:
    """Generate one video of the requested kind. Needs approval."""
    paths, target, capped = _checked(kind, prompt, output, seconds,
                                     aspect_ratio, image, audio, video,
                                     target_language)
    try:
        client = MagicHourClient()
        created = client.create(
            kind, prompt.strip(), capped, aspect_ratio,
            image_path=paths.get("image"), audio_path=paths.get("audio"),
            video_path=paths.get("video"), target_language=target_language)
        project_id = created.get("id")
        if not project_id:
            raise VideoProviderError("Magic Hour returned no project id")
        done = client.wait_and_download(str(project_id), target)
    except VideoProviderError as exc:
        raise ToolError(str(exc)) from None
    return {
        "output": output, "kind": kind, "seconds": capped,
        "provider": "magic_hour", "project_id": done["project_id"],
        "credits_charged": created.get("credits_charged"),
        "bytes": done["bytes"],
        "note": "ناتج الخطة المجانية: علامة مائية محتملة واستخدام شخصي",
    }


VIDEO_TOOLS = [
    Tool(name="video_status",
         description="اعرف أنواع الفيديو المتاحة وحالة مزود التوليد المجاني وحدوده.",
         params={}, func=video_status, tier=TIER_READ_ONLY,
         sandbox=SANDBOX_PROCESS),
    Tool(name="video_generate",
         description=("ولّد فيديو: سينمائي أو أنمي أو كرتون أو أنيميشن أو شرح "
                      "تعليمي أو سوشيال عمودي أو أفاتار ناطق أو تحريك صورة "
                      "أو ترجمة/دبلجة فيديو."),
         params={"kind": "cinematic|anime|cartoon|animation|explainer|social|avatar|image_to_video|translate",
                 "prompt": "وصف المشهد", "output": "مسار ملف .mp4",
                 "seconds": "المدة بالثواني (حتى ١٠ على المجاني)",
                 "aspect_ratio": "9:16 أو 16:9 أو 1:1",
                 "image": "صورة اختيارية/بورتريه", "audio": "صوت للأفاتار",
                 "video": "فيديو للترجمة", "target_language": "لغة الترجمة"},
         func=video_generate, tier=TIER_DESTRUCTIVE, sandbox=SANDBOX_PROCESS,
         timeout=300, dry_run=preview_video_generate),
]
