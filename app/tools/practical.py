"""Practical tools YOUSSEF AI uses from chat: web search, data, documents,
reminders, poster images, local text video, and phone commands.

Network access is fixed-host search or the existing SSRF-safe web_fetch.
Writes stay inside the caller's isolated workspace and never overwrite:
creating a project/game/local video/CSV/poster/reminder is TIER_WRITE and
runs directly. Only sending or writing on the phone (phone_command here;
shell and paid/key video generation elsewhere) and deletion/overwriting
stay behind the approval gate.
"""
import csv
import html
import io
import os
import re
import shutil
import subprocess
import zlib
from pathlib import Path
from urllib.parse import quote_plus, unquote, urlsplit

import httpx

from ..db import connect
from ..users import current_user_id
from .base import (
    Tool, ToolError, SANDBOX_NONE, SANDBOX_PROCESS, SANDBOX_WORKSPACE,
    TIER_DESTRUCTIVE, TIER_READ_ONLY, TIER_WRITE,
)
from .sandbox import resolve_path, scrub_environment, workspace_root


def _operator_proxy() -> str | None:
    """Egress proxy the operator configured, if any (never user input)."""
    for name in ("https_proxy", "HTTPS_PROXY", "all_proxy", "ALL_PROXY"):
        value = os.getenv(name, "").strip()
        if value and urlsplit(value).scheme in ("http", "https"):
            return value
    return None


def _search_http_get(url: str) -> tuple[int, dict, str]:
    """One GET to a fixed search host. A seam tests can replace.

    Redirects are not followed blindly: the caller re-checks the
    Location host against the fixed search hosts. An operator proxy
    (HTTPS_PROXY) and CA bundle (SSL_CERT_FILE) are honoured when the
    deployment sets them; on Railway neither is set and it goes direct.
    """
    cafile = os.getenv("SSL_CERT_FILE", "").strip()
    verify = cafile if cafile and os.path.isfile(cafile) else True
    with httpx.Client(timeout=15, follow_redirects=False, trust_env=False,
                      proxy=_operator_proxy(), verify=verify) as client:
        with client.stream(
                "GET", url,
                headers={"User-Agent": "Mozilla/5.0 (compatible; X-AI/1.0)",
                         "Accept-Language": "ar-EG,ar;q=0.9,en;q=0.5"}) as response:
            body = b""
            for chunk in response.iter_bytes():
                body += chunk
                if len(body) > 1024 * 1024:
                    break
            headers = {k.lower(): v for k, v in response.headers.items()}
            return response.status_code, headers, body.decode(
                response.encoding or "utf-8", errors="replace")


_SEARCH_HOSTS = ("html.duckduckgo.com", "lite.duckduckgo.com")


def _search_page(url: str) -> str:
    for _ in range(3):
        status, headers, text = _search_http_get(url)
        if status in (301, 302, 303, 307, 308):
            location = headers.get("location", "").strip()
            parts = urlsplit(location)
            if parts.scheme != "https" or parts.hostname not in _SEARCH_HOSTS:
                raise ToolError("البحث على النت فشل: تحويل لعنوان مش متوقع")
            url = location
            continue
        if status >= 400:
            raise ToolError(f"البحث على النت فشل: HTTP {status}")
        return text
    raise ToolError("البحث على النت فشل: تحويلات كتير")


def _clean_result_link(href: str) -> str | None:
    link = html.unescape(href or "").strip()
    if "uddg=" in link:
        link = unquote(link.split("uddg=", 1)[1].split("&", 1)[0])
    if link.startswith("//"):
        link = "https:" + link
    parts = urlsplit(link)
    if parts.scheme not in ("http", "https") or not parts.hostname \
            or parts.username or parts.password:
        return None
    return link


def web_search(query: str, limit: int = 5) -> dict:
    """Search the open web through fixed public search hosts only.

    Keyless third-party egress: off unless the operator explicitly set
    WEB_ACCESS_ENABLED=1 (docs/external-activations.md).
    """
    from .. import config

    if not (config.WEB_ACCESS_ENABLED
            or config.external_service_enabled("web")):
        raise ToolError(
            "البحث على النت مش مفعّل على السيرفر ده "
            "(WEB_ACCESS_ENABLED=1 في إعدادات السيرفر)")
    q = (query or "").strip()
    if not q:
        raise ToolError("اكتب كلمة البحث")
    count = max(1, min(int(limit), 10))
    clean = lambda value: " ".join(
        html.unescape(re.sub(r"<[^>]+>", "", value or "")).split())
    patterns = (
        re.compile(
            r'<a[^>]+class="result__a"[^>]+href="([^"]+)"[^>]*>(.*?)</a>'
            r'(?:.*?<a[^>]+class="result__snippet"[^>]*>(.*?)</a>)?',
            re.I | re.S),
        re.compile(
            r'<a[^>]+class=[\'"]result-link[\'"][^>]+href="([^"]+)"[^>]*>(.*?)</a>'
            r'(?:.*?<td[^>]+class=[\'"]result-snippet[\'"][^>]*>(.*?)</td>)?',
            re.I | re.S),
    )
    last_error: Exception | None = None
    for host, path in (("html.duckduckgo.com", "/html/"),
                       ("lite.duckduckgo.com", "/lite/")):
        try:
            text = _search_page(f"https://{host}{path}?q=" + quote_plus(q))
        except ToolError:
            raise
        except Exception as exc:  # noqa: BLE001 - try the other host
            last_error = exc
            continue
        results, seen = [], set()
        for pattern in patterns:
            for href, title, snippet in pattern.findall(text):
                link = _clean_result_link(href)
                if not link or link in seen:
                    continue
                seen.add(link)
                results.append({"title": clean(title), "url": link,
                                "snippet": clean(snippet)})
                if len(results) >= count:
                    break
            if results:
                break
        if results:
            return {"query": q, "count": len(results), "results": results,
                    "source": "DuckDuckGo"}
    if last_error is not None:
        raise ToolError(
            f"البحث على النت فشل: {type(last_error).__name__}") from None
    return {"query": q, "count": 0, "results": [], "source": "DuckDuckGo"}


def _safe_output(path: str, suffix: str) -> Path:
    if not (path or "").lower().endswith(suffix):
        raise ToolError(f"الملف لازم ينتهي بـ{suffix}")
    target = resolve_path(path)
    if target.is_symlink():
        raise ToolError("symbolic links are not allowed inside the workspace")
    if target.exists():
        raise ToolError(f"{path} already exists (موجود قبل كده)؛ "
                        "مش هكتب فوقه، اختار اسم تاني")
    target.parent.mkdir(parents=True, exist_ok=True)
    return target


def csv_create(path: str, data: str) -> dict:
    """Create a CSV table from comma/semicolon/newline separated rows."""
    target = _safe_output(path, ".csv")
    rows = []
    for line in (data or "").replace(";", ",").splitlines():
        cells = [cell.strip() for cell in line.split(",")]
        if any(cells):
            rows.append(cells)
    if not rows:
        raise ToolError("بيانات الجدول فاضية")
    with target.open("x", encoding="utf-8-sig", newline="") as handle:
        csv.writer(handle).writerows(rows)
    # Self-check: what is on disk must read back as exactly these rows.
    back = list(csv.reader(io.StringIO(
        target.read_text(encoding="utf-8-sig"))))
    if back != rows:
        raise ToolError("الجدول اتكتب بس التحقق الذاتي وقع؛ الملف موجود للفحص")
    numeric = {}
    for index, name in enumerate(rows[0]):
        values = []
        for row in rows[1:]:
            if index < len(row):
                try:
                    values.append(float(row[index]))
                except ValueError:
                    pass
        if values:
            numeric[name or f"column_{index + 1}"] = {
                "count": len(values), "sum": sum(values),
                "average": round(sum(values) / len(values), 4)}
    return {"path": path, "rows": len(rows),
            "columns": max(len(row) for row in rows),
            "bytes": target.stat().st_size, "numeric": numeric,
            "verified": True}


def csv_summary(path: str) -> dict:
    """Summarize a workspace CSV: rows, columns, numeric totals/averages."""
    target = resolve_path(path)
    if not target.is_file():
        raise ToolError("الملف مش موجود")
    text = target.read_text(encoding="utf-8-sig", errors="replace")
    rows = list(csv.reader(io.StringIO(text)))
    if not rows:
        return {"path": path, "rows": 0, "columns": 0, "numeric": {}}
    header = rows[0]
    numeric = {}
    for index, name in enumerate(header):
        values = []
        for row in rows[1:]:
            if index < len(row):
                try:
                    values.append(float(row[index].replace(",", "")))
                except ValueError:
                    pass
        if values:
            numeric[name or f"column_{index + 1}"] = {
                "count": len(values), "sum": sum(values),
                "average": sum(values) / len(values),
                "min": min(values), "max": max(values),
            }
    return {"path": path, "rows": len(rows) - 1, "columns": len(header),
            "header": header, "numeric": numeric,
            "preview": rows[1:6]}


def text_extract(path: str, limit: int = 12000) -> dict:
    """Extract text from txt/md/csv/json and simple text-based PDFs."""
    target = resolve_path(path)
    if not target.is_file():
        raise ToolError("الملف مش موجود")
    cap = max(500, min(int(limit), 50000))
    suffix = target.suffix.lower()
    if suffix in {".txt", ".md", ".csv", ".json", ".log", ".py", ".html"}:
        text = target.read_text(encoding="utf-8", errors="replace")
    elif suffix == ".pdf":
        raw = target.read_bytes()
        chunks = []
        for stream in re.findall(rb"stream\r?\n(.*?)\r?\nendstream", raw, re.S):
            try:
                decoded = zlib.decompress(stream)
            except zlib.error:
                decoded = stream
            for value in re.findall(rb"\((?:\\.|[^\\)])*\)\s*Tj", decoded):
                inner = value[1:value.rfind(b")")]
                inner = inner.replace(rb"\(", b"(").replace(rb"\)", b")")
                chunks.append(inner.decode("utf-8", "replace"))
            for array in re.findall(rb"\[(.*?)\]\s*TJ", decoded, re.S):
                parts = re.findall(rb"\((?:\\.|[^\\)])*\)", array)
                chunks.append("".join(
                    part[1:-1].decode("utf-8", "replace") for part in parts))
        text = "\n".join(chunks).strip()
        if not text:
            raise ToolError("الـPDF ده مش نصي أو محتاج OCR، معرفناش نطلع منه نص")
    else:
        raise ToolError("النوع ده مش مدعوم لاستخراج النص")
    return {"path": path, "characters": len(text),
            "text": text[:cap], "truncated": len(text) > cap}


def _ensure_reminders() -> None:
    with connect() as c:
        c.execute(
            "CREATE TABLE IF NOT EXISTS reminders("
            "id INTEGER PRIMARY KEY, user_id INTEGER, title TEXT NOT NULL,"
            "due TEXT DEFAULT '', done INTEGER DEFAULT 0,"
            "created_at TEXT DEFAULT CURRENT_TIMESTAMP)"
        )


def reminder_create(title: str, due: str = "") -> dict:
    clean = (title or "").strip()
    if not clean:
        raise ToolError("اكتب التذكير")
    _ensure_reminders()
    with connect() as c:
        existing = c.execute(
            "SELECT id FROM reminders WHERE user_id IS ? AND title=? "
            "AND due=? AND done=0",
            (current_user_id(), clean[:300], (due or "")[:80]),
        ).fetchone()
        if existing is not None:
            return {"id": existing[0], "title": clean, "due": due,
                    "saved": True, "duplicate": True,
                    "note": "التذكير ده محفوظ عندك أصلًا، ما اتكررش"}
        cur = c.execute(
            "INSERT INTO reminders(user_id,title,due) VALUES(?,?,?)",
            (current_user_id(), clean[:300], (due or "")[:80]),
        )
        reminder_id = cur.lastrowid
    return {"id": reminder_id, "title": clean, "due": due,
            "saved": True, "note": "اتحفظ التذكير في حسابك"}


def reminder_list() -> dict:
    _ensure_reminders()
    with connect() as c:
        rows = c.execute(
            "SELECT id,title,due,done,created_at FROM reminders "
            "WHERE user_id IS ? ORDER BY done,id DESC LIMIT 50",
            (current_user_id(),),
        ).fetchall()
    return {"count": len(rows), "reminders": [dict(row) for row in rows]}


def image_poster(path: str, title: str, subtitle: str = "") -> dict:
    """Create a YE green/black SVG poster image."""
    target = _safe_output(path, ".svg")
    clean_title = (title or "YOUSSEF AI")[:90]
    safe_title = html.escape(clean_title)
    safe_sub = html.escape((subtitle or "")[:140])
    title_size = 72 if len(clean_title) <= 22 else 52 if len(clean_title) <= 40 else 40
    svg = f'''<svg xmlns="http://www.w3.org/2000/svg" width="1080" height="1350" viewBox="0 0 1080 1350">
<defs><linearGradient id="bg" x1="0" y1="0" x2="1" y2="1">
<stop offset="0" stop-color="#0a0a0c"/><stop offset="1" stop-color="#14240a"/>
</linearGradient></defs>
<rect width="100%" height="100%" fill="url(#bg)"/>
<circle cx="900" cy="180" r="150" fill="#a3e635" opacity="0.9"/>
<circle cx="120" cy="1180" r="90" fill="#a3e635" opacity="0.16"/>
<text x="80" y="150" font-family="Arial" font-size="92" font-weight="800" fill="#ffffff">YE<tspan fill="#a3e635">.</tspan></text>
<text x="80" y="560" font-family="Arial" font-size="{title_size}" font-weight="700" fill="#ffffff">{safe_title}</text>
<text x="80" y="670" font-family="Arial" font-size="38" fill="#c9c9d1">{safe_sub}</text>
<rect x="80" y="760" width="220" height="14" rx="7" fill="#a3e635"/>
<text x="80" y="1260" font-family="Arial" font-size="30" fill="#8b8b96">X Ai</text>
</svg>
'''
    import xml.etree.ElementTree as _ET
    _ET.fromstring(svg)  # self-check before anything is written
    with target.open("x", encoding="utf-8") as handle:
        handle.write(svg)
    return {"path": path, "format": "svg", "width": 1080, "height": 1350,
            "bytes": target.stat().st_size, "verified": True}


_VIDEO_STYLES = {
    # style: (gradient colours, accent) — local animated scenes, honestly
    # labelled: this is motion graphics with rendered text, not generated
    # footage.  Real generation is video_generate with a provider key.
    "cinematic": (("0x05070d", "0x12314d", "0x7c2d12"), "white"),
    "anime": (("0x1e1b4b", "0x7c3aed", "0xec4899"), "white"),
    "cartoon": (("0x0ea5e9", "0x22c55e", "0xfacc15"), "white"),
    "animation": (("0x111827", "0x0f766e", "0xa3e635"), "white"),
    "explainer": (("0x0f172a", "0x1d4ed8", "0x38bdf8"), "white"),
    "social": (("0x0a0a0c", "0x365314", "0xa3e635"), "white"),
}
_VIDEO_SIZES = {"9:16": (720, 1280), "16:9": (1280, 720), "1:1": (960, 960)}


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


def _wrap_scene(text: str, width_chars: int) -> str:
    import textwrap

    lines = []
    for chunk in text.splitlines() or [text]:
        lines.extend(textwrap.wrap(chunk, width=width_chars) or [""])
    return "\n".join(lines[:6])


def _srt_time(seconds: float) -> str:
    ms = int(round(seconds * 1000))
    return (f"{ms // 3600000:02d}:{ms // 60000 % 60:02d}:"
            f"{ms // 1000 % 60:02d},{ms % 1000:03d}")


def text_video(output: str, title: str, scenes: str = "",
               style: str = "social", seconds: int = 0,
               aspect_ratio: str = "9:16") -> dict:
    """Make a real local MP4: animated gradient scenes, rendered Arabic text,
    progress bar, scene counter, soft generated music bed and an .srt file.

    This is motion graphics rendered by ffmpeg on the server — not AI
    generated footage; that path is video_generate with a provider key.
    """
    if shutil.which("ffmpeg") is None:
        raise ToolError("ffmpeg مش متاح على السيرفر ده")
    target = _safe_output(output, ".mp4")
    if target.with_suffix(".srt").exists():
        raise ToolError(f"{target.with_suffix('.srt').name} already exists "
                        "(موجود قبل كده)؛ مش هكتب فوقه، اختار اسم تاني")
    style = style if style in _VIDEO_STYLES else "social"
    aspect = aspect_ratio if aspect_ratio in _VIDEO_SIZES else "9:16"
    width, height = _VIDEO_SIZES[aspect]
    raw = [line.strip() for line in re.split(r"[\n؛;]+", scenes or title)
           if line.strip()]
    if not raw:
        raw = [title or "X AI"]
    # Title scene first, then up to five content scenes (deduplicated).
    scene_texts = [title.strip() or raw[0]]
    for line in raw:
        if line != scene_texts[0] and len(scene_texts) < 6:
            scene_texts.append(line)
    if len(scene_texts) == 1 and len(raw[0]) > 60:
        scene_texts.append(raw[0])
    total = max(3, min(int(seconds or 0), 30)) or max(5, len(scene_texts) * 3)
    per_scene = total / len(scene_texts)
    colours, accent = _VIDEO_STYLES[style]
    font = _video_font()
    font_arg = f"fontfile='{font}':" if font else "font='Sans':"
    wrap_chars = 20 if aspect == "9:16" else 34
    font_size = 54 if aspect == "9:16" else 48
    text_files = []
    argv = ["ffmpeg", "-y"]
    filters = []
    try:
        for index, scene in enumerate(scene_texts):
            text_file = target.with_name(f".scene-{index}.txt")
            text_file.write_text(_wrap_scene(scene, wrap_chars),
                                 encoding="utf-8")
            text_files.append(text_file)
            argv += ["-f", "lavfi", "-i",
                     f"gradients=s={width}x{height}:c0={colours[0]}:"
                     f"c1={colours[1]}:c2={colours[2]}:nb_colors=3:"
                     f"speed=0.012:duration={per_scene:.3f}:r=30"]
            fade_out = max(per_scene - 0.4, 0.1)
            progress = int(width * (index + 1) / len(scene_texts))
            filters.append(
                f"[{index}:v]drawbox=x=0:y=ih-16:w=iw:h=12:"
                f"color=white@0.18:t=fill,"
                f"drawbox=x=0:y=ih-16:w={progress}:h=12:"
                f"color=0xa3e635@0.95:t=fill,"
                f"drawtext={font_arg}textfile='{text_file}':expansion=none:"
                f"fontsize={font_size}:fontcolor={accent}:"
                f"borderw=2:bordercolor=black@0.45:line_spacing=14:"
                f"x=(w-text_w)/2:y=(h-text_h)/2:"
                f"alpha='if(lt(t,0.4),t/0.4,if(gt(t,{fade_out:.3f}),"
                f"max(0,({per_scene:.3f}-t)/0.4),1))',"
                f"drawtext={font_arg}text='{index + 1} - {len(scene_texts)}':"
                f"expansion=none:fontsize=30:fontcolor=white@0.85:"
                f"x=w-text_w-36:y=36,format=yuv420p[v{index}]")
        # Soft two-note music bed, generated locally (no external audio).
        argv += ["-f", "lavfi", "-i",
                 "aevalsrc=0.25*sin(2*PI*220*t)+0.18*sin(2*PI*330*t)"
                 f":duration={total}:sample_rate=48000"]
        joined = "".join(f"[v{i}]" for i in range(len(scene_texts)))
        filters.append(f"{joined}concat=n={len(scene_texts)}:v=1:a=0[vout]")
        audio_index = len(scene_texts)
        filters.append(
            f"[{audio_index}:a]volume=0.16,afade=t=in:d=0.5,"
            f"afade=t=out:st={max(total - 1, 0)}:d=1[aout]")
        argv += ["-filter_complex", ";".join(filters),
                 "-map", "[vout]", "-map", "[aout]", "-r", "30",
                 "-c:v", "libx264", "-preset", "veryfast", "-crf", "22",
                 "-c:a", "aac", "-b:a", "96k", "-movflags", "+faststart",
                 "-t", str(total), str(target)]
        proc = subprocess.run(argv, capture_output=True, timeout=120,
                              env=scrub_environment())
    except subprocess.TimeoutExpired:
        raise ToolError("عمل الفيديو المحلي خد أكتر من ١٢٠ ثانية ووقف") from None
    finally:
        for path in text_files:
            path.unlink(missing_ok=True)
    if proc.returncode != 0 or not target.is_file() or target.stat().st_size == 0:
        target.unlink(missing_ok=True)
        tail = (proc.stderr or b"").decode("utf-8", "replace")[-400:]
        raise ToolError(f"ffmpeg معرفش يعمل الفيديو: {tail.strip()}")
    captions = target.with_suffix(".srt")
    captions.write_text("".join(
        f"{i + 1}\n{_srt_time(i * per_scene)} --> "
        f"{_srt_time((i + 1) * per_scene)}\n{scene}\n\n"
        for i, scene in enumerate(scene_texts)), encoding="utf-8")
    from .dev_media import media_info
    info = media_info(output)
    return {"output": output, "title": title, "scenes": scene_texts,
            "style": style, "aspect_ratio": aspect,
            "width": width, "height": height,
            "duration_seconds": info.get("duration_seconds") or total,
            "bytes": target.stat().st_size, "provider": "local-ffmpeg",
            "verified": info.get("kind") == "video",
            "captions": str(captions.relative_to(workspace_root())),
            "kind": "local animated video with rendered text and music",
            "note": ("فيديو محلي متحرك بنص ظاهر وموسيقى مولّدة محليًا؛ "
                     "التوليد السينمائي/الأنمي الحقيقي محتاج مفتاح مزود")}

def phone_command(action: str, app: str = "", contact: str = "",
                  text: str = "") -> dict:
    """Queue a command for the user's paired phone; sending needs confirm."""
    from .. import phone_control
    user_id = str(current_user_id() or "local")
    devices = [d for d in phone_control.list_devices(user_id) if not d.get("revoked")]
    if not devices:
        raise ToolError("تليفونك مش مقترن لسه. افتح الإعدادات واعمل رمز إقران واقرن التليفون الأول")
    kind = (action or "").strip().lower()
    mapping = {"open": "open_app", "open_app": "open_app",
               "send": "send_message", "send_message": "send_message",
               "type": "type_text", "type_text": "type_text",
               "back": "back", "home": "home"}
    if kind not in mapping:
        raise ToolError("أمر التليفون لازم يكون open أو send أو type أو back أو home")
    payload = {"app": app, "contact": contact, "text": text}
    try:
        return phone_control.enqueue(user_id, devices[0]["id"],
                                     mapping[kind], payload)
    except phone_control.PhoneControlError as exc:
        raise ToolError(str(exc)) from None


PRACTICAL_TOOLS = [
    Tool(name="web_search", description="ابحث على النت المفتوح وارجع بنتائج وروابط.",
         params={"query": "كلمة البحث", "limit": "عدد النتائج"},
         func=web_search, tier=TIER_READ_ONLY, sandbox=SANDBOX_NONE, timeout=30),
    Tool(name="csv_create", description="اعمل جدول CSV من بيانات.",
         params={"path": "مسار .csv", "data": "صفوف مفصولة بفواصل وسطور"},
         func=csv_create, tier=TIER_WRITE, sandbox=SANDBOX_WORKSPACE),
    Tool(name="csv_summary", description="لخص جدول CSV وحسابات أعمدته الرقمية.",
         params={"path": "مسار .csv"}, func=csv_summary,
         tier=TIER_READ_ONLY, sandbox=SANDBOX_WORKSPACE),
    Tool(name="text_extract", description="استخرج نص من ملف نصي أو PDF نصي.",
         params={"path": "مسار الملف", "limit": "أقصى حروف"},
         func=text_extract, tier=TIER_READ_ONLY, sandbox=SANDBOX_WORKSPACE),
    Tool(name="reminder_create", description="احفظ مهمة أو تذكير في حساب المستخدم.",
         params={"title": "نص التذكير", "due": "الموعد كنص"},
         func=reminder_create, tier=TIER_WRITE, sandbox=SANDBOX_WORKSPACE),
    Tool(name="reminder_list", description="اعرض مهام وتذكيرات المستخدم.",
         params={}, func=reminder_list, tier=TIER_READ_ONLY, sandbox=SANDBOX_NONE),
    Tool(name="image_poster", description="اعمل صورة بوستر SVG بهوية YE.",
         params={"path": "مسار .svg", "title": "العنوان", "subtitle": "عنوان فرعي"},
         func=image_poster, tier=TIER_WRITE, sandbox=SANDBOX_WORKSPACE),
    Tool(name="text_video",
         description=("اعمل فيديو MP4 محلي متحرك بنص عربي ظاهر وموسيقى وترجمة "
                      "SRT، بأنماط سينمائي/أنمي/كرتون/شرح/سوشيال."),
         params={"output": "مسار .mp4", "title": "العنوان",
                 "scenes": "مشهد في كل سطر", "style": "cinematic/anime/cartoon/explainer/social",
                 "seconds": "المدة الكلية (٣-٣٠)", "aspect_ratio": "9:16 أو 16:9 أو 1:1"},
         func=text_video, tier=TIER_WRITE, sandbox=SANDBOX_PROCESS, timeout=130),
    Tool(name="phone_command", description="ابعت أمر لتليفون المستخدم المقترن بإذنه.",
         params={"action": "open/send/type/back/home", "app": "التطبيق",
                 "contact": "الشخص", "text": "النص"},
         func=phone_command, tier=TIER_DESTRUCTIVE, sandbox=SANDBOX_NONE),
]
