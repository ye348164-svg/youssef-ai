"""Practical tools YOUSSEF AI uses from chat: web search, data, documents,
reminders, poster images, local text video, and phone commands.

Network access is fixed-host search or the existing SSRF-safe web_fetch.
Writes stay inside the caller's isolated workspace. Sensitive actions use
the destructive tier, so the approval gate decides before they run.
"""
import csv
import html
import io
import re
import shutil
import subprocess
import zlib
from pathlib import Path
from urllib.parse import quote_plus, unquote

import httpx

from ..db import connect
from ..users import current_user_id
from .base import (
    Tool, ToolError, SANDBOX_NONE, SANDBOX_PROCESS, SANDBOX_WORKSPACE,
    TIER_DESTRUCTIVE, TIER_READ_ONLY, TIER_WRITE,
)
from .sandbox import resolve_path, scrub_environment, workspace_root


def web_search(query: str, limit: int = 5) -> dict:
    """Search the open web through a fixed public search host."""
    q = (query or "").strip()
    if not q:
        raise ToolError("اكتب كلمة البحث")
    count = max(1, min(int(limit), 10))
    url = "https://html.duckduckgo.com/html/?q=" + quote_plus(q)
    try:
        response = httpx.get(
            url, timeout=20, follow_redirects=True, trust_env=False,
            headers={"User-Agent": "YOUSSEF-AI/1.0"},
        )
        response.raise_for_status()
    except Exception as exc:
        raise ToolError(f"البحث على النت فشل: {type(exc).__name__}") from None
    results = []
    pattern = re.compile(
        r'<a[^>]+class="result__a"[^>]+href="([^"]+)"[^>]*>(.*?)</a>'
        r'(?:.*?<a[^>]+class="result__snippet"[^>]*>(.*?)</a>)?',
        re.I | re.S,
    )
    for href, title, snippet in pattern.findall(response.text):
        clean = lambda value: html.unescape(re.sub(r"<[^>]+>", "", value)).strip()
        link = html.unescape(href)
        if "uddg=" in link:
            link = unquote(link.split("uddg=", 1)[1].split("&", 1)[0])
        if link.startswith("//"):
            link = "https:" + link
        results.append({"title": clean(title), "url": link,
                        "snippet": clean(snippet or "")})
        if len(results) >= count:
            break
    return {"query": q, "count": len(results), "results": results,
            "source": "DuckDuckGo HTML"}


def _safe_output(path: str, suffix: str) -> Path:
    if not (path or "").lower().endswith(suffix):
        raise ToolError(f"الملف لازم ينتهي بـ{suffix}")
    target = resolve_path(path)
    if target.is_symlink():
        raise ToolError("symbolic links are not allowed inside the workspace")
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
    with target.open("w", encoding="utf-8-sig", newline="") as handle:
        csv.writer(handle).writerows(rows)
    return {"path": path, "rows": len(rows),
            "columns": max(len(row) for row in rows),
            "bytes": target.stat().st_size}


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
    safe_title = html.escape((title or "YOUSSEF AI")[:90])
    safe_sub = html.escape((subtitle or "")[:140])
    svg = f'''<svg xmlns="http://www.w3.org/2000/svg" width="1080" height="1350" viewBox="0 0 1080 1350">
<rect width="100%" height="100%" fill="#0a0a0c"/>
<circle cx="900" cy="180" r="150" fill="#a3e635" opacity="0.9"/>
<text x="80" y="150" font-family="Arial" font-size="92" font-weight="800" fill="#ffffff">YE<tspan fill="#a3e635">.</tspan></text>
<text x="80" y="560" font-family="Arial" font-size="72" font-weight="700" fill="#ffffff">{safe_title}</text>
<text x="80" y="670" font-family="Arial" font-size="38" fill="#c9c9d1">{safe_sub}</text>
<rect x="80" y="760" width="220" height="14" rx="7" fill="#a3e635"/>
</svg>
'''
    target.write_text(svg, encoding="utf-8")
    return {"path": path, "format": "svg", "width": 1080, "height": 1350,
            "bytes": target.stat().st_size}


def text_video(output: str, title: str, scenes: str = "") -> dict:
    """Make a real vertical MP4 locally from animated YE title scenes."""
    if shutil.which("ffmpeg") is None:
        raise ToolError("ffmpeg مش متاح على السيرفر ده")
    target = _safe_output(output, ".mp4")
    lines = [line.strip() for line in (scenes or title).splitlines() if line.strip()]
    if not lines:
        lines = [title or "YOUSSEF AI"]
    lines = lines[:6]
    # Pure-Python PPM scenes: dark background, green circle/block. Text is
    # carried in the chat result; Arabic shaping in ffmpeg drawtext is not
    # reliable across free hosts, so no fake rendered Arabic is claimed.
    image_paths = []
    for index, _line in enumerate(lines):
        width, height = 720, 1280
        ppm = target.with_name(f".scene-{index}.ppm")
        pixels = bytearray()
        cx, cy, radius = 540, 260 + index * 45, 130
        for y in range(height):
            for x in range(width):
                if (x - cx) ** 2 + (y - cy) ** 2 < radius ** 2:
                    pixels += bytes((163, 230, 53))
                elif 760 < y < 790 and 80 < x < 80 + 90 * (index + 1):
                    pixels += bytes((163, 230, 53))
                else:
                    pixels += bytes((10, 10, 12))
        ppm.write_bytes(f"P6\n{width} {height}\n255\n".encode() + pixels)
        image_paths.append(ppm)
    try:
        from .dev_media import video_slideshow
        relative = [str(path.relative_to(workspace_root())) for path in image_paths]
        result = video_slideshow(",".join(relative), output,
                                 seconds_per_image=2, style="social")
    finally:
        for path in image_paths:
            path.unlink(missing_ok=True)
    result.update({"title": title, "scenes": lines,
                   "kind": "local animated title video"})
    return result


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
         func=csv_create, tier=TIER_DESTRUCTIVE, sandbox=SANDBOX_WORKSPACE),
    Tool(name="csv_summary", description="لخص جدول CSV وحسابات أعمدته الرقمية.",
         params={"path": "مسار .csv"}, func=csv_summary,
         tier=TIER_READ_ONLY, sandbox=SANDBOX_WORKSPACE),
    Tool(name="text_extract", description="استخرج نص من ملف نصي أو PDF نصي.",
         params={"path": "مسار الملف", "limit": "أقصى حروف"},
         func=text_extract, tier=TIER_READ_ONLY, sandbox=SANDBOX_WORKSPACE),
    Tool(name="reminder_create", description="احفظ مهمة أو تذكير في حساب المستخدم.",
         params={"title": "نص التذكير", "due": "الموعد كنص"},
         func=reminder_create, tier=TIER_DESTRUCTIVE, sandbox=SANDBOX_NONE),
    Tool(name="reminder_list", description="اعرض مهام وتذكيرات المستخدم.",
         params={}, func=reminder_list, tier=TIER_READ_ONLY, sandbox=SANDBOX_NONE),
    Tool(name="image_poster", description="اعمل صورة بوستر SVG بهوية YE.",
         params={"path": "مسار .svg", "title": "العنوان", "subtitle": "عنوان فرعي"},
         func=image_poster, tier=TIER_DESTRUCTIVE, sandbox=SANDBOX_WORKSPACE),
    Tool(name="text_video", description="اعمل فيديو عمودي MP4 محلي من مشاهد عنوان متحركة.",
         params={"output": "مسار .mp4", "title": "العنوان", "scenes": "مشهد في كل سطر"},
         func=text_video, tier=TIER_DESTRUCTIVE, sandbox=SANDBOX_PROCESS, timeout=130),
    Tool(name="phone_command", description="ابعت أمر لتليفون المستخدم المقترن بإذنه.",
         params={"action": "open/send/type/back/home", "app": "التطبيق",
                 "contact": "الشخص", "text": "النص"},
         func=phone_command, tier=TIER_DESTRUCTIVE, sandbox=SANDBOX_NONE),
]
