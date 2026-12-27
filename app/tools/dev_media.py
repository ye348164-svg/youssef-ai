"""Local development and media tools: no provider, no network, no fake results.

- code_search: find text across workspace files (read-only).
- code_test: run the workspace's own pytest/unittest suite (approval-gated,
  fixed command shape, scrubbed environment, timeout, capped output).
- project_scaffold: create a real starter project (Python app, web app, or
  HTML5 canvas game) that runs as written; refuses to overwrite anything.
- media_info: identify a workspace file from its bytes — image dimensions,
  WAV duration/channels, MP4 duration, text statistics.
- chart_svg: turn "label:value" data into a real SVG bar chart file.

Generation of images/video/voice with a model is not claimed here: that
needs a provider decision. Everything above runs locally and is tested.
"""

import html
import os
import shutil
import re
import struct
import subprocess
import sys
import time
import wave
from pathlib import Path

from .base import (
    Tool,
    ToolError,
    SANDBOX_PROCESS,
    SANDBOX_WORKSPACE,
    TIER_DESTRUCTIVE,
    TIER_READ_ONLY,
)
from .sandbox import cap_bytes, resolve_path, scrub_environment, workspace_root

MAX_SEARCH_FILES = 2000
MAX_SEARCH_FILE_BYTES = 500_000
MAX_MATCHES = 100

_SKIP_DIRS = {".git", "__pycache__", "node_modules", ".venv", "venv"}


def code_search(query: str, path: str = "") -> dict:
    """Search workspace text files for a literal string."""
    needle = (query or "").strip()
    if not needle:
        raise ToolError("query is empty")
    root = workspace_root()
    start = resolve_path(path) if (path or "").strip() else root
    if not start.exists():
        raise ToolError("path does not exist")
    files = [start] if start.is_file() else sorted(
        p for p in start.rglob("*")
        if p.is_file() and not p.is_symlink()
        and not any(part in _SKIP_DIRS for part in p.relative_to(root).parts)
    )
    matches = []
    scanned = 0
    for file_path in files[:MAX_SEARCH_FILES]:
        try:
            if file_path.stat().st_size > MAX_SEARCH_FILE_BYTES:
                continue
            text = file_path.read_text(encoding="utf-8")
        except (OSError, UnicodeDecodeError):
            continue
        scanned += 1
        for number, line in enumerate(text.splitlines(), start=1):
            if needle in line:
                matches.append({
                    "path": str(file_path.relative_to(root)).replace("\\", "/"),
                    "line": number,
                    "text": line.strip()[:200],
                })
                if len(matches) >= MAX_MATCHES:
                    break
        if len(matches) >= MAX_MATCHES:
            break
    return {"query": needle, "count": len(matches), "files_scanned": scanned,
            "matches": matches, "truncated": len(matches) >= MAX_MATCHES}


def _checked_test_target(path: str, framework: str) -> tuple[Path, list[str]]:
    if framework not in ("pytest", "unittest"):
        raise ToolError("framework must be 'pytest' or 'unittest'")
    target = resolve_path(path) if (path or "").strip() else workspace_root()
    if not target.exists():
        raise ToolError("test path does not exist")
    relative = str(target.relative_to(workspace_root())).replace("\\", "/") or "."
    if framework == "pytest":
        argv = [sys.executable, "-m", "pytest", "-q", "-p", "no:cacheprovider", relative]
    else:
        start = relative if target.is_dir() else str(Path(relative).parent)
        argv = [sys.executable, "-m", "unittest", "discover", "-s", start, "-v"]
    return target, argv


def preview_code_test(path: str = "", framework: str = "pytest",
                      timeout_seconds: int = 60) -> dict:
    _, argv = _checked_test_target(path, framework)
    return {
        "action": "run the workspace test suite",
        "command": " ".join(argv),
        "cwd": str(workspace_root()),
        "timeout_seconds": max(1, min(int(timeout_seconds), 120)),
        "note": "fixed command shape; the environment is scrubbed of secrets",
    }


def code_test(path: str = "", framework: str = "pytest", timeout_seconds: int = 60) -> dict:
    """Run pytest/unittest inside the workspace. Needs human approval."""
    _, argv = _checked_test_target(path, framework)
    timeout = max(1, min(int(timeout_seconds), 120))
    started = time.monotonic()
    try:
        process = subprocess.Popen(
            argv, cwd=str(workspace_root()), env=scrub_environment(),
            stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT, start_new_session=True,
        )
    except OSError as exc:
        raise ToolError(f"the test run could not be started: {exc.strerror or exc}") from None
    try:
        output, _ = process.communicate(timeout=timeout)
    except subprocess.TimeoutExpired:
        try:
            os.killpg(os.getpgid(process.pid), 9)
        except OSError:
            process.kill()
        raise ToolError(f"the test run did not finish within {timeout}s and was killed") from None
    text, truncated, total = cap_bytes(output or b"", 64_000)
    passed = failed = None
    summary = re.search(r"(\d+) passed", text)
    if summary:
        passed = int(summary.group(1))
    summary = re.search(r"(\d+) failed", text)
    if summary:
        failed = int(summary.group(1))
    # The fix loop needs the failures, not 64KB of output: pull the FAILED
    # lines and the first error lines so the model can repair and re-run.
    failures = [line.strip() for line in text.splitlines()
                if line.startswith("FAILED") or "Error" in line or "assert" in line.lower()][:20]
    return {
        "framework": framework, "command": " ".join(argv),
        "failures": failures,
        "next_step": ("اقرأ failures، صلّح السبب، وشغّل code_test تاني لحد ما يعدي"
                      if process.returncode else "الاختبارات عدّت"),
        "exit_code": process.returncode, "passed": passed, "failed": failed,
        "output": text, "output_bytes": total, "truncated": truncated,
        "duration_ms": int((time.monotonic() - started) * 1000),
    }


_TEMPLATES = {
    "python-app": {
        "main.py": '"""Entry point."""\n\n\ndef main() -> None:\n    print("hello from {name}")\n\n\nif __name__ == "__main__":\n    main()\n',
        "test_main.py": 'import subprocess\nimport sys\n\n\ndef test_main_runs():\n    out = subprocess.run([sys.executable, "main.py"], capture_output=True, text=True)\n    assert out.returncode == 0\n    assert "hello" in out.stdout\n',
        "README.md": "# {name}\n\nRun: `python3 main.py`  ·  Test: `python3 -m pytest -q`\n",
    },
    "web-app": {
        "index.html": '<!doctype html>\n<html lang="ar" dir="rtl"><head><meta charset="utf-8">'
                      '<meta name="viewport" content="width=device-width, initial-scale=1">'
                      "<title>{name}</title></head><body><h1>{name}</h1>"
                      '<button id="b">اضغط</button><p id="out"></p>'
                      "<script>let n=0;document.getElementById('b').onclick=()=>"
                      "document.getElementById('out').textContent='الضغطات: '+(++n);</script>"
                      "</body></html>\n",
        "README.md": "# {name}\n\nOpen `index.html` in a browser.\n",
    },
    "canvas-game": {
        "index.html": '<!doctype html>\n<html lang="ar" dir="rtl"><head><meta charset="utf-8">'
                      '<meta name="viewport" content="width=device-width, initial-scale=1">'
                      "<title>{name}</title></head><body><h1>{name}</h1>"
                      '<canvas id="c" width="360" height="240" style="border:1px solid #888"></canvas>'
                      "<p>الأسهم أو اللمس لتحريك الكرة وجمع النجوم. النقاط: <b id=\"s\">0</b></p>"
                      "<script>const c=document.getElementById('c'),x=c.getContext('2d');"
                      "let px=180,py=120,score=0,star=[60,60];const keys={};"
                      "addEventListener('keydown',e=>keys[e.key]=1);"
                      "addEventListener('keyup',e=>keys[e.key]=0);"
                      "c.addEventListener('pointermove',e=>{const r=c.getBoundingClientRect();"
                      "px=e.clientX-r.left;py=e.clientY-r.top});"
                      "function tick(){if(keys.ArrowLeft)px-=3;if(keys.ArrowRight)px+=3;"
                      "if(keys.ArrowUp)py-=3;if(keys.ArrowDown)py+=3;"
                      "px=Math.max(10,Math.min(350,px));py=Math.max(10,Math.min(230,py));"
                      "if(Math.hypot(px-star[0],py-star[1])<18){score++;"
                      "document.getElementById('s').textContent=score;"
                      "star=[20+Math.random()*320,20+Math.random()*200]}"
                      "x.clearRect(0,0,360,240);x.fillStyle='#f5c542';x.beginPath();"
                      "x.arc(star[0],star[1],8,0,7);x.fill();x.fillStyle='#4f9dff';"
                      "x.beginPath();x.arc(px,py,10,0,7);x.fill();requestAnimationFrame(tick)}tick();"
                      "</script></body></html>\n",
        "README.md": "# {name}\n\nOpen `index.html` in a browser and play.\n",
    },
}


def _scaffold_files(name: str, template: str) -> tuple[str, dict[str, str]]:
    slug = (name or "").strip()
    if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_-]{0,60}", slug):
        raise ToolError("project name must be letters, digits, '-' or '_'")
    if template == "android-game":
        root = Path(__file__).resolve().parents[2] / "templates" / "android-game"
        if not root.is_dir():
            raise ToolError("android-game template is missing from this deployment")
        files = {}
        for path in sorted(root.rglob("*")):
            if path.is_file():
                files[str(path.relative_to(root))] = path.read_text(encoding="utf-8")
        return slug, files
    if template not in _TEMPLATES:
        raise ToolError(f"template must be one of {sorted(_TEMPLATES) + ['android-game']}")
    return slug, {path: body.replace("{name}", slug)
                  for path, body in _TEMPLATES[template].items()}


def preview_scaffold(name: str, template: str = "python-app") -> dict:
    slug, files = _scaffold_files(name, template)
    return {"action": "create a starter project", "folder": slug, "template": template,
            "files": sorted(files), "note": "refuses to overwrite anything that exists"}


def project_scaffold(name: str, template: str = "python-app") -> dict:
    """Create a runnable starter project in the workspace. Needs approval."""
    slug, files = _scaffold_files(name, template)
    folder = resolve_path(slug)
    if folder.exists():
        raise ToolError(f"{slug} already exists; nothing was overwritten")
    folder.mkdir(parents=True)
    written = []
    for relative, body in files.items():
        target = folder / relative
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(body, encoding="utf-8")
        written.append(f"{slug}/{relative}")
    return {"folder": slug, "template": template, "files": sorted(written),
            "count": len(written)}


def media_info(path: str) -> dict:
    """Identify a workspace file from its bytes: image, WAV, MP4, or text."""
    target = resolve_path(path)
    if not target.is_file() or target.is_symlink():
        raise ToolError("file does not exist")
    data = target.read_bytes()[:2_000_000]
    size = target.stat().st_size
    info: dict = {"path": path, "bytes": size, "kind": "binary"}
    if data.startswith(b"\x89PNG\r\n\x1a\n") and len(data) >= 24:
        width, height = struct.unpack(">II", data[16:24])
        info.update(kind="image", format="png", width=width, height=height)
    elif data.startswith(b"\xff\xd8"):
        info.update(kind="image", format="jpeg")
        index = 2
        while index + 9 < len(data):
            if data[index] != 0xFF:
                break
            marker = data[index + 1]
            length = struct.unpack(">H", data[index + 2:index + 4])[0]
            if marker in (0xC0, 0xC1, 0xC2):
                height, width = struct.unpack(">HH", data[index + 5:index + 9])
                info.update(width=width, height=height)
                break
            index += 2 + length
    elif data.startswith((b"GIF87a", b"GIF89a")) and len(data) >= 10:
        width, height = struct.unpack("<HH", data[6:10])
        info.update(kind="image", format="gif", width=width, height=height)
    elif data.startswith(b"RIFF") and data[8:12] == b"WAVE":
        try:
            with wave.open(str(target), "rb") as wav:
                frames, rate = wav.getnframes(), wav.getframerate()
                info.update(kind="audio", format="wav", channels=wav.getnchannels(),
                            sample_rate=rate, frames=frames,
                            duration_seconds=round(frames / rate, 3) if rate else None)
        except (wave.Error, EOFError):
            info.update(kind="audio", format="wav", error="unreadable WAV header")
    elif len(data) >= 12 and data[4:8] == b"ftyp":
        info.update(kind="video", format="mp4")
        match = data.find(b"mvhd")
        if match != -1 and match + 24 < len(data):
            version = data[match + 4]
            if version == 0:
                timescale, duration = struct.unpack(">II", data[match + 16:match + 24])
                if timescale:
                    info["duration_seconds"] = round(duration / timescale, 3)
    else:
        try:
            text = target.read_text(encoding="utf-8")
            info.update(kind="text", characters=len(text), lines=text.count("\n") + 1,
                        words=len(text.split()))
        except (UnicodeDecodeError, OSError):
            pass
    return info


def _chart_points(data: str) -> list[tuple[str, float]]:
    points = []
    for chunk in (data or "").split(","):
        if ":" not in chunk:
            continue
        label, _, value = chunk.partition(":")
        try:
            points.append((label.strip()[:40], float(value.strip())))
        except ValueError:
            raise ToolError(f"chart value is not a number: {chunk.strip()!r}") from None
    if not points:
        raise ToolError("chart data must look like 'label:value,label:value'")
    if len(points) > 50:
        raise ToolError("chart data is limited to 50 points")
    return points


def preview_chart(path: str, title: str, data: str) -> dict:
    points = _chart_points(data)
    target = resolve_path(path)
    return {"action": "write an SVG bar chart", "path": path, "title": title,
            "points": len(points), "overwrites": target.exists()}


def chart_svg(path: str, title: str, data: str) -> dict:
    """Write a real SVG bar chart from label:value data. Needs approval."""
    if not (path or "").lower().endswith(".svg"):
        raise ToolError("chart path must end with .svg")
    points = _chart_points(data)
    target = resolve_path(path)
    if target.is_symlink():
        raise ToolError("symbolic links are not allowed inside the workspace")
    width, height, base = 720, 420, 350
    peak = max(abs(value) for _, value in points) or 1
    slot = (width - 80) / len(points)
    bars = []
    for index, (label, value) in enumerate(points):
        bar_height = abs(value) / peak * 280
        x = 50 + index * slot
        y = base - bar_height if value >= 0 else base
        bars.append(
            f'<rect x="{x:.1f}" y="{y:.1f}" width="{slot * 0.62:.1f}" '
            f'height="{bar_height:.1f}" rx="6" fill="#4f9dff"/>'
            f'<text x="{x + slot * 0.31:.1f}" y="{base + 22}" text-anchor="middle" '
            f'font-size="13" fill="#333">{html.escape(label)}</text>'
            f'<text x="{x + slot * 0.31:.1f}" y="{y - 8:.1f}" text-anchor="middle" '
            f'font-size="13" fill="#111">{value:g}</text>'
        )
    svg = (
        f'<svg xmlns="http://www.w3.org/2000/svg" width="{width}" height="{height}" '
        f'viewBox="0 0 {width} {height}"><rect width="100%" height="100%" fill="#ffffff"/>'
        f'<text x="{width / 2}" y="36" text-anchor="middle" font-size="20" '
        f'font-weight="bold" fill="#111">{html.escape(title[:120])}</text>'
        f'<line x1="40" y1="{base}" x2="{width - 30}" y2="{base}" stroke="#999"/>'
        + "".join(bars) + "</svg>\n"
    )
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(svg, encoding="utf-8")
    return {"path": path, "title": title, "points": len(points), "bytes": len(svg.encode())}


def _video_inputs(images: str, output: str, seconds_per_image: int, audio: str):
    paths = [p.strip() for p in (images or "").split(",") if p.strip()]
    if not paths:
        raise ToolError("images must list at least one workspace image")
    if len(paths) > 60:
        raise ToolError("a slideshow is limited to 60 images")
    if not (output or "").lower().endswith(".mp4"):
        raise ToolError("video output must end with .mp4")
    seconds = max(1, min(int(seconds_per_image), 10))
    resolved = []
    for path in paths:
        target = resolve_path(path)
        if not target.is_file() or target.is_symlink():
            raise ToolError(f"image does not exist: {path}")
        resolved.append(target)
    audio_target = None
    if (audio or "").strip():
        audio_target = resolve_path(audio)
        if not audio_target.is_file():
            raise ToolError(f"audio does not exist: {audio}")
    return paths, resolved, resolve_path(output), seconds, audio_target


def preview_video(images: str, output: str, seconds_per_image: int = 2, audio: str = "", style: str = "cinematic") -> dict:
    paths, _, target, seconds, audio_target = _video_inputs(images, output, seconds_per_image, audio)
    return {"action": "assemble an MP4 slideshow locally with ffmpeg",
            "images": paths, "output": output,
            "duration_seconds": seconds * len(paths),
            "audio": audio or None, "overwrites": target.exists(),
            "style": style if style in ("cinematic", "anime", "social") else "cinematic",
            "motion": "zoompan Ken Burns + fade",
            "ffmpeg_available": shutil.which("ffmpeg") is not None}


def video_slideshow(images: str, output: str, seconds_per_image: int = 2, audio: str = "", style: str = "cinematic") -> dict:
    """Assemble workspace images (and optional audio) into a real MP4.

    Local assembly only: no generated footage is claimed. Without ffmpeg
    this refuses with the reason instead of pretending.
    """
    if shutil.which("ffmpeg") is None:
        raise ToolError("ffmpeg is not installed in this runtime, so local video "
                        "assembly is unavailable here; install ffmpeg or use a video provider")
    paths, resolved, target, seconds, audio_target = _video_inputs(
        images, output, seconds_per_image, audio)
    target.parent.mkdir(parents=True, exist_ok=True)
    list_file = target.with_suffix(".concat.txt")
    list_file.write_text(
        "".join(f"file '{p}'\nduration {seconds}\n" for p in resolved)
        + f"file '{resolved[-1]}'\n", encoding="utf-8")
    argv = ["ffmpeg", "-y", "-f", "concat", "-safe", "0", "-i", str(list_file)]
    if audio_target is not None:
        argv += ["-i", str(audio_target), "-shortest"]
    style = style if style in ("cinematic", "anime", "social") else "cinematic"
    grade = {"cinematic": "eq=contrast=1.08:saturation=1.05,vignette=PI/5",
             "anime": "eq=contrast=1.12:saturation=1.35:brightness=0.02,unsharp=5:5:0.6",
             "social": "eq=contrast=1.1:saturation=1.2"}[style]
    frames = seconds * 30
    vf = ("scale=1440:2560:force_original_aspect_ratio=increase,"
          "crop=1440:2560,"
          f"zoompan=z='min(zoom+0.0012,1.18)':d={frames}:"
          "x='iw/2-(iw/zoom/2)':y='ih/2-(ih/zoom/2)':s=720x1280:fps=30,"
          f"{grade},fade=t=in:st=0:d=0.35,format=yuv420p")
    argv += ["-vf", vf, "-r", "30", "-c:v", "libx264", "-preset", "veryfast",
             "-crf", "23", "-movflags", "+faststart",
             "-t", str(seconds * len(paths))]
    if audio_target is not None:
        argv += ["-c:a", "aac"]
    argv += [str(target)]
    started = time.monotonic()
    try:
        process = subprocess.run(argv, capture_output=True, timeout=120,
                                 env=scrub_environment())
    except subprocess.TimeoutExpired:
        raise ToolError("video assembly did not finish within 120s") from None
    finally:
        list_file.unlink(missing_ok=True)
    if process.returncode != 0 or not target.is_file():
        tail = (process.stderr or b"").decode("utf-8", "replace")[-500:]
        raise ToolError(f"ffmpeg failed to assemble the video: {tail.strip()}")
    info = media_info(output)
    return {"output": output, "images": len(paths), "style": style,
            "duration_seconds": info.get("duration_seconds"),
            "bytes": target.stat().st_size,
            "duration_ms": int((time.monotonic() - started) * 1000)}


def device_status(need: str = "") -> dict:
    """What environments/devices this agent can actually reach right now."""
    from ..devices import check_need, environment_status

    if (need or "").strip():
        return check_need(need.strip())
    return environment_status()

DEV_MEDIA_TOOLS = [
    Tool(name="device_status", description="اعرف البيئة والأجهزة المتاحة فعليًا: كمبيوتر، تليفون، محاكي، بناء أندرويد، فيديو.",
         params={"need": "computer أو phone أو emulator أو android_build أو video (فاضي = الكل)"},
         func=device_status, tier=TIER_READ_ONLY, sandbox=SANDBOX_PROCESS),
    Tool(name="code_search", description="ابحث عن نص داخل ملفات مساحة العمل.",
         params={"query": "النص المطلوب", "path": "مجلد أو ملف (فاضي = الكل)"},
         func=code_search, tier=TIER_READ_ONLY, sandbox=SANDBOX_WORKSPACE),
    Tool(name="code_test", description="شغّل اختبارات المشروع في مساحة العمل (pytest أو unittest).",
         params={"path": "مسار الاختبارات", "framework": "pytest أو unittest",
                 "timeout_seconds": "أقصى مدة (حتى ١٢٠)"},
         func=code_test, tier=TIER_DESTRUCTIVE, sandbox=SANDBOX_PROCESS,
         timeout=130, dry_run=preview_code_test),
    Tool(name="project_scaffold",
         description="أنشئ مشروعًا جديدًا جاهزًا للتشغيل: python-app أو web-app أو canvas-game.",
         params={"name": "اسم المشروع", "template": "نوع المشروع"},
         func=project_scaffold, tier=TIER_DESTRUCTIVE, sandbox=SANDBOX_WORKSPACE,
         dry_run=preview_scaffold),
    Tool(name="media_info", description="افحص ملف وسائط: نوعه وأبعاده أو مدته من بايتاته.",
         params={"path": "مسار الملف داخل مساحة العمل"},
         func=media_info, tier=TIER_READ_ONLY, sandbox=SANDBOX_WORKSPACE),
    Tool(name="video_slideshow",
         description="جمّع صور من مساحة العمل في فيديو MP4 حقيقي محليًا (ffmpeg)، مع صوت اختياري.",
         params={"images": "مسارات الصور مفصولة بفواصل", "output": "مسار ملف .mp4",
                 "seconds_per_image": "ثواني كل صورة (١-١٠)", "audio": "مسار صوت اختياري",
                 "style": "cinematic أو anime أو social"},
         func=video_slideshow, tier=TIER_DESTRUCTIVE, sandbox=SANDBOX_PROCESS,
         timeout=130, dry_run=preview_video),
    Tool(name="chart_svg", description="اعمل رسمًا بيانيًا SVG من بيانات label:value.",
         params={"path": "مسار ملف .svg", "title": "عنوان الرسم",
                 "data": "بيانات بصيغة label:value,label:value"},
         func=chart_svg, tier=TIER_DESTRUCTIVE, sandbox=SANDBOX_WORKSPACE,
         dry_run=preview_chart),
]
