"""Video tools for every kind the owner asked for.

Local, always free: video_create (motion graphics + music + SRT + poster,
rendered and self-verified here) and video_slideshow (in dev_media).
Generated, optional provider: video_generate with kinds cinematic, anime,
cartoon, animation, explainer, social, avatar, image_to_video, translate.
Generation spends the server owner's capped free credits, so it is
approval-gated and refuses plainly when no key is configured; the preview
states the kind, duration and that free credits are capped and watermarked.
"""

import re
from pathlib import Path

from ..video_provider import (
    VIDEO_KINDS, MagicHourClient, VideoProviderError, provider_status,
)
from .base import (
    Tool, ToolError, SANDBOX_PROCESS, TIER_DESTRUCTIVE, TIER_READ_ONLY,
    TIER_WRITE,
)
from .sandbox import resolve_path, scrub_environment, workspace_root


def video_status() -> dict:
    """Which video kinds work now, and what the free provider really gives."""
    status = provider_status()
    status["local"] = ("video_create: فيديو محلي متحرك بنص عربي وموسيقى "
                       "وترجمة SRT وبوستر بـffmpeg، مجاني دايمًا ومن غير مفتاح")
    status["local_styles"] = sorted(_LOCAL_STYLES)
    status["local_music"] = list(_MUSIC)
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



# ------------------------------------------------------- local video creation
# video_create is the always-free path: motion graphics rendered locally by
# ffmpeg (animated gradient scenes, sliding Arabic text, moving orbs, a
# growing accent bar, progress + scene counter, generated music bed or the
# user's own voiceover mixed over it), delivered as MP4 + SRT + poster JPG
# from chat. It is honestly labelled local motion graphics, not generated
# footage; real generation stays video_generate with a provider key.
_LOCAL_STYLES = {
    # style: (gradient colours, accent colour for bars)
    "cinematic": (("0x05070d", "0x12314d", "0x7c2d12"), "0xf59e0b"),
    "anime": (("0x1e1b4b", "0x7c3aed", "0xec4899"), "0xa3e635"),
    "cartoon": (("0x0ea5e9", "0x22c55e", "0xfacc15"), "0xffffff"),
    "animation": (("0x111827", "0x0f766e", "0xa3e635"), "0xa3e635"),
    "explainer": (("0x0f172a", "0x1d4ed8", "0x38bdf8"), "0x38bdf8"),
    "social": (("0x0a0a0c", "0x365314", "0xa3e635"), "0xa3e635"),
    "neon": (("0x090014", "0x4c1d95", "0x06b6d4"), "0x22d3ee"),
}
_LOCAL_SIZES = {"9:16": (720, 1280), "16:9": (1280, 720), "1:1": (960, 960)}
_MUSIC = ("calm", "energetic", "none")
_OUTRO = "اتعمل بواسطة X Ai"


def _video_font() -> str:
    """An Arabic-capable font file for drawtext, if the host has one."""
    import glob
    import os

    candidates = [os.getenv("VIDEO_FONT", "")]
    for pattern in ("/usr/share/fonts/**/NotoSansArabic-Bold.ttf",
                    "/usr/share/fonts/**/NotoSansArabic-Regular.ttf",
                    "/usr/share/fonts/**/DejaVuSans-Bold.ttf",
                    "/usr/share/fonts/**/LiberationSans-Bold.ttf"):
        candidates.extend(sorted(glob.glob(pattern, recursive=True)))
    for candidate in candidates:
        if candidate and Path(candidate).is_file():
            return candidate
    return ""


def _scene_texts(title: str, scenes: str) -> list[str]:
    raw = [line.strip() for line in re.split(r"[\n؛;]+", scenes or "")
           if line.strip()]
    title = (title or "").strip()
    texts = [title] if title else []
    for line in raw:
        if line not in texts and len(texts) < 7:
            texts.append(line[:220])
    if not texts:
        texts = ["X Ai"]
    if len(texts) == 1 and len(texts[0]) > 70:
        texts.append(texts[0][:220])
    texts.append(_OUTRO)
    return texts


def _checked_create(output, title, scenes, style, seconds, aspect_ratio,
                    music, audio):
    if not (output or "").lower().endswith(".mp4"):
        raise ToolError("video output must end with .mp4")
    if not (title or "").strip() and not (scenes or "").strip():
        raise ToolError("title or scenes is required")
    style = style if style in _LOCAL_STYLES else "social"
    aspect = aspect_ratio if aspect_ratio in _LOCAL_SIZES else "9:16"
    music = music if music in _MUSIC else "calm"
    texts = _scene_texts(title, scenes)
    total = int(seconds or 0)
    total = max(4, min(total, 60)) if total else max(6, round(len(texts) * 2.5))
    if total / len(texts) < 1.2:  # every scene stays readable
        total = round(len(texts) * 1.2)
    audio_path = None
    if (audio or "").strip():
        audio_path = resolve_path(audio)
        if not audio_path.is_file() or audio_path.is_symlink():
            raise ToolError(f"audio does not exist: {audio}")
    return {"target": resolve_path(output), "texts": texts, "style": style,
            "aspect": aspect, "music": music, "total": total,
            "audio_path": audio_path}


def preview_video_create(output: str = "video.mp4", title: str = "",
                         scenes: str = "", style: str = "social",
                         seconds: int = 0, aspect_ratio: str = "9:16",
                         music: str = "calm", audio: str = "") -> dict:
    plan = _checked_create(output, title, scenes, style, seconds,
                           aspect_ratio, music, audio)
    return {
        "action": "render a local animated MP4 with ffmpeg (free, no key)",
        "output": output, "style": plan["style"],
        "aspect_ratio": plan["aspect"], "seconds": plan["total"],
        "scenes": plan["texts"], "music": plan["music"],
        "voiceover": audio or None,
        "delivers": [output, str(Path(output).with_suffix(".srt")),
                     str(Path(output).with_suffix(".jpg"))],
        "features": ["حركة ونص عربي منزلق", "موسيقى مولّدة محليًا",
                     "ترجمة SRT", "بوستر JPG", "تحقق ffprobe قبل التسليم"],
        "note": "موشن جرافيك محلي، مش توليد سينمائي؛ التوليد الحقيقي "
                "video_generate بمفتاح مزود",
    }


def _music_expr(music: str, total: int) -> str:
    if music == "energetic":
        return ("aevalsrc=0.22*sin(2*PI*110*t)*lt(mod(t\\,0.5)\\,0.32)"
                "+0.11*sin(2*PI*330*t)*lt(mod(t\\,1)\\,0.5)"
                "+0.09*sin(2*PI*440*t)*gte(mod(t\\,1)\\,0.5)"
                f":duration={total}:sample_rate=48000")
    return ("aevalsrc=0.20*sin(2*PI*220*t)+0.11*sin(2*PI*261.63*t)"
            "+0.09*sin(2*PI*329.63*t)"
            "+0.07*sin(2*PI*440*t)*lt(mod(t\\,2)\\,1)"
            f":duration={total}:sample_rate=48000")


def _render_local(plan: dict, rich: bool) -> tuple[bool, str]:
    """One ffmpeg render attempt. Returns (ok, error tail)."""
    import subprocess
    import tempfile
    import textwrap

    target, texts, total = plan["target"], plan["texts"], plan["total"]
    width, height = _LOCAL_SIZES[plan["aspect"]]
    colours, accent = _LOCAL_STYLES[plan["style"]]
    per_scene = total / len(texts)
    font = _video_font() if rich else ""
    font_arg = f"fontfile='{font}':" if font else "font='Sans':"
    wrap_chars = 20 if plan["aspect"] == "9:16" else 34
    argv = ["ffmpeg", "-y"]
    filters = []
    with tempfile.TemporaryDirectory(prefix="xai-video-") as tmp:
        for index, scene in enumerate(texts):
            text_file = Path(tmp) / f"scene-{index}.txt"
            lines = []
            for chunk in scene.splitlines() or [scene]:
                lines.extend(textwrap.wrap(chunk, width=wrap_chars) or [""])
            text_file.write_text("\n".join(lines[:5]), encoding="utf-8")
            rotated = colours[index % 3:] + colours[:index % 3]
            argv += ["-f", "lavfi", "-i",
                     f"gradients=s={width}x{height}:c0={rotated[0]}:"
                     f"c1={rotated[1]}:c2={rotated[2]}:nb_colors=3:"
                     f"speed={0.02 if rich else 0.008}:seed={7 + index * 13}:"
                     f"duration={per_scene:.3f}:r=30"]
            fade_out = max(per_scene - 0.4, 0.1)
            progress = int(width * (index + 1) / len(texts))
            font_size = (64 if index == 0 else 54) \
                if plan["aspect"] == "9:16" else 50
            motion = ""
            if rich:
                motion = (
                    f"drawbox=x='120+90*sin(t*1.7+{index})':"
                    f"y='200+70*cos(t*1.3+{index})':w=90:h=90:"
                    "color=white@0.10:t=fill,"
                    f"drawbox=x='{width - 200}+70*cos(t*1.1)':"
                    f"y='{height - 380}+80*sin(t*1.5)':w=60:h=60:"
                    "color=white@0.08:t=fill,"
                    f"drawbox=x=(iw-220)/2:y=ih/2+170:"
                    f"w='220*min(t/0.8\\,1)':h=8:color={accent}@0.95:t=fill,")
            slide = (f"y='(h-text_h)/2+60*max(0\\,1-t/0.5)'" if rich
                     else "y=(h-text_h)/2")
            filters.append(
                f"[{index}:v]{motion}"
                f"drawtext={font_arg}textfile='{text_file}':expansion=none:"
                f"fontsize={font_size}:fontcolor=white:borderw=2:"
                f"bordercolor=black@0.45:line_spacing=16:"
                f"x=(w-text_w)/2:{slide}:"
                f"alpha='if(lt(t\\,0.4)\\,t/0.4\\,"
                f"if(gt(t\\,{fade_out:.3f})\\,"
                f"max(0\\,({per_scene:.3f}-t)/0.4)\\,1))',"
                f"drawtext={font_arg}text='X Ai':expansion=none:fontsize=28:"
                f"fontcolor=white@0.85:x=36:y=36,"
                f"drawtext={font_arg}text='{index + 1} / {len(texts)}':"
                f"expansion=none:fontsize=30:fontcolor=white@0.85:"
                f"x=w-text_w-36:y=36,"
                "drawbox=x=0:y=ih-16:w=iw:h=12:color=white@0.18:t=fill,"
                f"drawbox=x=0:y=ih-16:w={progress}:h=12:"
                f"color={accent}@0.95:t=fill,format=yuv420p[v{index}]")
        audio_inputs = []
        if plan["music"] != "none":
            argv += ["-f", "lavfi", "-i", _music_expr(plan["music"], total)]
            audio_inputs.append(("music", len(texts) + len(audio_inputs)))
        if plan["audio_path"] is not None:
            argv += ["-i", str(plan["audio_path"])]
            audio_inputs.append(("voice", len(texts) + len(audio_inputs)))
        if not audio_inputs:
            argv += ["-f", "lavfi", "-i",
                     f"anullsrc=r=48000:cl=stereo:d={total}"]
            audio_inputs.append(("silent", len(texts)))
        joined = "".join(f"[v{i}]" for i in range(len(texts)))
        filters.append(f"{joined}concat=n={len(texts)}:v=1:a=0[vout]")
        labels = []
        for kind, idx in audio_inputs:
            volume = {"music": 0.32 if len(audio_inputs) > 1 else 0.55,
                      "voice": 1.0, "silent": 1.0}[kind]
            fade = (f",afade=t=in:d=0.5,afade=t=out:st={max(total - 1, 0)}:d=1"
                    if kind == "music" else "")
            filters.append(f"[{idx}:a]aresample=48000,volume={volume}{fade},"
                           f"apad,atrim=0:{total}[a{idx}]")
            labels.append(f"[a{idx}]")
        if len(labels) > 1:
            filters.append("".join(labels) +
                           f"amix=inputs={len(labels)}:normalize=0[aout]")
        else:
            filters.append(f"{labels[0]}anull[aout]")
        argv += ["-filter_complex", ";".join(filters),
                 "-map", "[vout]", "-map", "[aout]", "-r", "30",
                 "-c:v", "libx264", "-preset", "veryfast", "-crf", "22",
                 "-c:a", "aac", "-b:a", "96k", "-movflags", "+faststart",
                 "-t", str(total), str(target)]
        try:
            proc = subprocess.run(argv, capture_output=True, timeout=180,
                                  env=scrub_environment())
        except subprocess.TimeoutExpired:
            return False, "ffmpeg timed out after 180s"
    ok = proc.returncode == 0 and target.is_file() \
        and target.stat().st_size > 10_000
    tail = (proc.stderr or b"").decode("utf-8", "replace")[-400:].strip()
    return ok, tail


def _srt_time(seconds: float) -> str:
    ms = int(round(seconds * 1000))
    return (f"{ms // 3600000:02d}:{ms // 60000 % 60:02d}:"
            f"{ms // 1000 % 60:02d},{ms % 1000:03d}")


def _probe_video(target: Path, plan: dict) -> list[dict]:
    """Verify the delivered MP4 from its own bytes / ffprobe, never assume."""
    import json as _json
    import shutil
    import subprocess

    checks = []
    data = target.read_bytes()[:64] if target.is_file() else b""
    checks.append({"name": "mp4-header", "ok": data[4:8] == b"ftyp"})
    checks.append({"name": "mp4-size",
                   "ok": target.is_file() and target.stat().st_size > 10_000})
    ffprobe = shutil.which("ffprobe")
    if ffprobe:
        proc = subprocess.run(
            [ffprobe, "-v", "error", "-show_entries",
             "format=duration:stream=codec_type,width,height",
             "-of", "json", str(target)],
            capture_output=True, text=True, timeout=30,
            env=scrub_environment())
        try:
            info = _json.loads(proc.stdout or "{}")
        except ValueError:
            info = {}
        streams = info.get("streams") or []
        video = next((s for s in streams if s.get("codec_type") == "video"), {})
        width, height = _LOCAL_SIZES[plan["aspect"]]
        duration = float((info.get("format") or {}).get("duration") or 0)
        checks.append({"name": "video-stream",
                       "ok": video.get("width") == width
                       and video.get("height") == height})
        checks.append({"name": "audio-stream",
                       "ok": any(s.get("codec_type") == "audio"
                                 for s in streams)})
        checks.append({"name": "duration",
                       "ok": abs(duration - plan["total"]) <= 0.75,
                       "detail": f"{duration:.2f}s vs {plan['total']}s"})
    return checks


def video_create(output: str = "video.mp4", title: str = "",
                 scenes: str = "", style: str = "social",
                 seconds: int = 0, aspect_ratio: str = "9:16",
                 music: str = "calm", audio: str = "") -> dict:
    """Render a real local MP4: animated scenes, Arabic text, music, SRT.

    Self-verifying with one repair retry: if the rich render fails, it
    retries with simpler motion and says so in ``repairs``; if both fail,
    it refuses honestly and delivers nothing.
    """
    import hashlib
    import shutil
    import subprocess

    if shutil.which("ffmpeg") is None:
        raise ToolError("ffmpeg مش متاح على السيرفر ده، فالفيديو المحلي "
                        "مش متاح هنا؛ استخدم video_generate بمفتاح مزود")
    plan = _checked_create(output, title, scenes, style, seconds,
                           aspect_ratio, music, audio)
    target = plan["target"]
    captions = target.with_suffix(".srt")
    poster = target.with_suffix(".jpg")
    for path in (target, captions, poster):
        if path.exists():
            raise ToolError(f"{path.name} already exists (موجود قبل كده)؛ "
                            "مش هكتب فوقه، اختار اسم تاني")
    target.parent.mkdir(parents=True, exist_ok=True)
    repairs = []
    ok, tail = _render_local(plan, rich=True)
    if not ok:
        target.unlink(missing_ok=True)
        repairs.append("الرندر الغني وقع، اتعاد بحركة أبسط وخط افتراضي")
        ok, tail = _render_local(plan, rich=False)
    if not ok:
        target.unlink(missing_ok=True)
        raise ToolError(f"ffmpeg معرفش يعمل الفيديو حتى بعد الإصلاح: {tail}")
    texts, total = plan["texts"], plan["total"]
    per_scene = total / len(texts)
    captions.write_text("".join(
        f"{i + 1}\n{_srt_time(i * per_scene)} --> "
        f"{_srt_time((i + 1) * per_scene)}\n{scene}\n\n"
        for i, scene in enumerate(texts)), encoding="utf-8")
    # Poster frame for the chat preview; one retry at an earlier timestamp.
    for stamp in (min(1.0, total / 3), 0.2):
        proc = subprocess.run(
            ["ffmpeg", "-y", "-v", "error", "-ss", str(stamp), "-i",
             str(target), "-frames:v", "1", "-q:v", "3", str(poster)],
            capture_output=True, timeout=60, env=scrub_environment())
        if proc.returncode == 0 and poster.is_file() \
                and poster.stat().st_size > 2_000:
            break
        poster.unlink(missing_ok=True)
        repairs.append("استخراج البوستر اتعاد من لحظة أبدر")
    checks = _probe_video(target, plan)
    srt_text = captions.read_text(encoding="utf-8")
    checks.append({"name": "srt-cues",
                   "ok": srt_text.count(" --> ") == len(texts)})
    poster_ok = poster.is_file() \
        and poster.read_bytes()[:3] == b"\xff\xd8\xff"
    checks.append({"name": "poster-jpeg", "ok": poster_ok})
    width, height = _LOCAL_SIZES[plan["aspect"]]
    root = workspace_root()
    return {
        "output": output, "title": (title or texts[0])[:120],
        "scenes": texts, "style": plan["style"],
        "aspect_ratio": plan["aspect"], "width": width, "height": height,
        "duration_seconds": total, "music": plan["music"],
        "voiceover": audio or None,
        "bytes": target.stat().st_size,
        "sha256": hashlib.sha256(target.read_bytes()).hexdigest(),
        "captions": str(captions.relative_to(root)).replace("\\", "/"),
        "poster": (str(poster.relative_to(root)).replace("\\", "/")
                   if poster_ok else None),
        "checks": checks,
        "verified": all(c["ok"] for c in checks),
        "repairs": repairs,
        "provider": "local-ffmpeg",
        "kind": "local animated video with motion, text, music and SRT",
        "note": ("فيديو محلي متحرك بنص وموسيقى وترجمة SRT وبوستر؛ "
                 "التوليد السينمائي/الأنمي الحقيقي محتاج مفتاح مزود "
                 "(video_generate)"),
    }


VIDEO_TOOLS = [
    Tool(name="video_status",
         description="اعرف أنواع الفيديو المتاحة وحالة مزود التوليد المجاني وحدوده.",
         params={}, func=video_status, tier=TIER_READ_ONLY,
         sandbox=SANDBOX_PROCESS),
    Tool(name="video_create",
         description=("اعمل فيديو MP4 محلي متحرك: مشاهد متدرجة ونص عربي منزلق "
                      "وموسيقى وترجمة SRT وبوستر، مع تحقق ذاتي وإصلاح."),
         params={"output": "مسار ملف .mp4", "title": "العنوان (مشهد أول)",
                 "scenes": "مشهد في كل سطر أو مفصول بـ؛",
                 "style": "cinematic/anime/cartoon/animation/explainer/social/neon",
                 "seconds": "المدة الكلية (٤-٦٠، صفر = تلقائي)",
                 "aspect_ratio": "9:16 أو 16:9 أو 1:1",
                 "music": "calm أو energetic أو none",
                 "audio": "تعليق صوتي اختياري يتمزج فوق الموسيقى"},
         func=video_create, tier=TIER_WRITE, sandbox=SANDBOX_PROCESS,
         timeout=240, dry_run=preview_video_create),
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
