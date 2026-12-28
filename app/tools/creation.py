"""Creation agent tools: build a real multi-file project, test it, fix it, zip it.

``project_build`` is the creation pipeline in one direct-execution tool:
it only creates new files inside the caller's isolated workspace and
refuses to overwrite anything, so it is TIER_WRITE and runs without an
approval stop (approval is reserved for sending/phone writes, shell,
paid/key video generation, deletion and overwriting):

1. plan    — the file list and stages are decided before anything is written
             (the dry run shows exactly this plan for approval);
2. write   — a complete multi-file project (Python package with CLI/storage/
             service/tests, a web app split into HTML/CSS/JS, a playable
             canvas game split the same way, or the Android game template);
3. test    — Python projects run their own unittest suite in a subprocess;
             JS is syntax-checked with ``node --check`` when node exists and
             structurally checked otherwise; HTML references must resolve;
4. fix     — a failed check triggers a repair pass (missing package markers
             are created, a generated file that fails its check is restored
             from the canonical content) and the checks run again, up to two
             repair rounds.  Still failing means the tool fails honestly and
             no ZIP is delivered;
5. package — a deterministic ZIP with a SHA-256, ready to download from chat.

``project_verify`` re-runs the same checks on an existing workspace folder,
and ``workspace_zip`` packages any existing folder/file the same way.  Nothing
here overwrites: an existing folder or ZIP is refused, never replaced.
"""

import hashlib
import html
import json
import os
import re
import shutil
import subprocess
import sys
import zipfile
from pathlib import Path

from .base import (
    Tool, ToolError, SANDBOX_PROCESS, SANDBOX_WORKSPACE, TIER_DESTRUCTIVE,
    TIER_WRITE,
)
from .sandbox import resolve_path, scrub_environment, workspace_root

KINDS = ("python-app", "web-app", "game", "android-game", "company-app")
MAX_ZIP_FILES = 2000
MAX_ZIP_BYTES = 50 * 1024 * 1024
_SKIP_DIRS = {".git", "__pycache__", "node_modules", ".venv", "venv", ".pytest_cache"}


# --------------------------------------------------------------------- plans
def _slug(name: str) -> str:
    slug = (name or "").strip()
    if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_-]{0,60}", slug):
        raise ToolError("project name must be letters, digits, '-' or '_'")
    return slug


def _title(slug: str, spec: str) -> str:
    text = " ".join((spec or "").split())[:80]
    return text or slug.replace("-", " ").replace("_", " ").title()


def _plan(kind: str) -> list[str]:
    return [
        "١) تخطيط: تحديد الملفات والبنية قبل الكتابة",
        f"٢) تنفيذ: كتابة مشروع {kind} متعدد الملفات",
        "٣) اختبار: تشغيل اختبارات/فحوص المشروع فعليًا",
        "٤) إصلاح: أي فحص يقع يتصلّح ويتعاد اختباره (حتى مرتين)",
        "٥) تسليم: ضغط ZIP مع بصمة SHA-256 للتنزيل من الشات",
    ]


# ------------------------------------------------------------------ templates
def _python_files(slug: str, title: str, spec: str) -> dict[str, str]:
    pkg = re.sub(r"[^a-z0-9_]", "_", slug.lower())
    if pkg[0].isdigit():
        pkg = "app_" + pkg
    config = json.dumps({"name": slug, "title": title, "spec": spec[:500],
                         "built_by": "X Ai"}, ensure_ascii=False, indent=2)
    return {
        "README.md": (
            f"# {title}\n\n{spec or 'تطبيق بايثون كامل: إدارة مهام من سطر الأوامر مع حفظ JSON.'}\n\n"
            "## التشغيل\n\n```bash\npython3 main.py add \"أول مهمة\"\n"
            "python3 main.py list\npython3 main.py done 1\n"
            "python3 main.py search مهمة\npython3 main.py stats\n```\n\n"
            "## الاختبار\n\n```bash\npython3 -m unittest discover -s tests -v\n```\n\n"
            f"البنية: `{pkg}/models.py` (البيانات) · `{pkg}/storage.py` (الحفظ) · "
            f"`{pkg}/service.py` (المنطق) · `{pkg}/cli.py` (الأوامر).\n"
            "اتعمل واتختبر بواسطة X Ai.\n"),
        "config.json": config + "\n",
        "pyproject.toml": (
            f'[project]\nname = "{slug}"\nversion = "1.0.0"\n'
            f'description = "{title}"\nrequires-python = ">=3.10"\n'),
        "main.py": (f'"""Entry point for {slug}."""\nfrom {pkg}.cli import main\n\n'
                    'if __name__ == "__main__":\n    raise SystemExit(main())\n'),
        f"{pkg}/__init__.py": f'"""{title}."""\n\n__version__ = "1.0.0"\n',
        f"{pkg}/models.py": '''"""Data model: one task, plain and serialisable."""
from __future__ import annotations
from dataclasses import asdict, dataclass


@dataclass
class Task:
    id: int
    title: str
    done: bool = False
    priority: str = "normal"

    def to_dict(self) -> dict:
        return asdict(self)

    @classmethod
    def from_dict(cls, data: dict) -> "Task":
        return cls(id=int(data["id"]), title=str(data["title"]),
                   done=bool(data.get("done", False)),
                   priority=str(data.get("priority", "normal")))
''',
        f"{pkg}/storage.py": '''"""JSON storage: load/save the task list atomically."""
from __future__ import annotations
import json
import os
from pathlib import Path

from .models import Task


class JsonStore:
    def __init__(self, path: str | Path = "tasks.json"):
        self.path = Path(path)

    def load(self) -> list[Task]:
        if not self.path.is_file():
            return []
        try:
            data = json.loads(self.path.read_text(encoding="utf-8"))
        except (ValueError, OSError):
            return []
        return [Task.from_dict(item) for item in data if isinstance(item, dict)]

    def save(self, tasks: list[Task]) -> None:
        tmp = self.path.with_suffix(".tmp")
        tmp.write_text(json.dumps([t.to_dict() for t in tasks],
                                  ensure_ascii=False, indent=2),
                       encoding="utf-8")
        os.replace(tmp, self.path)
''',
        f"{pkg}/service.py": '''"""Business logic, independent of storage and of the CLI."""
from __future__ import annotations
from .models import Task
from .storage import JsonStore

PRIORITIES = ("low", "normal", "high")


class TaskService:
    def __init__(self, store: JsonStore):
        self.store = store
        self.tasks = store.load()

    def add(self, title: str, priority: str = "normal") -> Task:
        title = (title or "").strip()
        if not title:
            raise ValueError("title is empty")
        if priority not in PRIORITIES:
            raise ValueError(f"priority must be one of {PRIORITIES}")
        task = Task(id=max((t.id for t in self.tasks), default=0) + 1,
                    title=title, priority=priority)
        self.tasks.append(task)
        self.store.save(self.tasks)
        return task

    def list(self, only_open: bool = False) -> list[Task]:
        return [t for t in self.tasks if not (only_open and t.done)]

    def complete(self, task_id: int) -> Task:
        for task in self.tasks:
            if task.id == task_id:
                task.done = True
                self.store.save(self.tasks)
                return task
        raise KeyError(f"no task with id {task_id}")

    def search(self, query: str) -> list[Task]:
        needle = (query or "").strip().lower()
        return [t for t in self.tasks if needle in t.title.lower()]

    def export_json(self) -> str:
        import json
        return json.dumps([t.to_dict() for t in self.tasks],
                          ensure_ascii=False, indent=2)

    def import_json(self, text: str) -> int:
        import json
        data = json.loads(text)
        if not isinstance(data, list):
            raise ValueError("import data must be a JSON list")
        imported = [Task.from_dict(item) for item in data
                    if isinstance(item, dict) and item.get("title")]
        self.tasks = imported
        self.store.save(self.tasks)
        return len(imported)

    def stats(self) -> dict:
        done = sum(1 for t in self.tasks if t.done)
        return {"total": len(self.tasks), "done": done,
                "open": len(self.tasks) - done}
''',
        f"{pkg}/cli.py": f'''"""Command line: add / list / done / search / stats."""
import argparse
import sys

from .service import TaskService
from .storage import JsonStore


def _show(task) -> str:
    mark = "x" if task.done else " "
    return f"[{{mark}}] {{task.id}}. {{task.title}} ({{task.priority}})"


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(prog="{slug}", description="{title}")
    parser.add_argument("--db", default="tasks.json", help="ملف الحفظ")
    sub = parser.add_subparsers(dest="command", required=True)
    add = sub.add_parser("add"); add.add_argument("title")
    add.add_argument("--priority", default="normal")
    sub.add_parser("list")
    done = sub.add_parser("done"); done.add_argument("id", type=int)
    search = sub.add_parser("search"); search.add_argument("query")
    sub.add_parser("stats")
    args = parser.parse_args(argv)
    service = TaskService(JsonStore(args.db))
    try:
        if args.command == "add":
            print(_show(service.add(args.title, args.priority)))
        elif args.command == "list":
            rows = service.list()
            print("\\n".join(_show(t) for t in rows) or "مفيش مهام لسه")
        elif args.command == "done":
            print(_show(service.complete(args.id)))
        elif args.command == "search":
            rows = service.search(args.query)
            print("\\n".join(_show(t) for t in rows) or "مفيش نتائج")
        elif args.command == "stats":
            s = service.stats()
            print(f"الكل {{s['total']}} · خلص {{s['done']}} · مفتوح {{s['open']}}")
    except (ValueError, KeyError) as exc:
        print(f"غلط: {{exc}}", file=sys.stderr)
        return 2
    return 0
''',
        "tests/__init__.py": "",
        "tests/test_service.py": f'''import tempfile
import unittest
from pathlib import Path

from {pkg}.service import TaskService
from {pkg}.storage import JsonStore


class ServiceTest(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.db = Path(self.dir.name) / "tasks.json"
        self.service = TaskService(JsonStore(self.db))

    def tearDown(self):
        self.dir.cleanup()

    def test_add_list_complete_stats(self):
        first = self.service.add("أول مهمة", "high")
        self.service.add("تاني مهمة")
        self.assertEqual([t.id for t in self.service.list()], [1, 2])
        self.service.complete(first.id)
        self.assertEqual(self.service.stats(),
                         {{"total": 2, "done": 1, "open": 1}})
        self.assertEqual(len(self.service.list(only_open=True)), 1)

    def test_persistence_and_search(self):
        self.service.add("اشتري لبن")
        reloaded = TaskService(JsonStore(self.db))
        self.assertEqual([t.title for t in reloaded.search("لبن")],
                         ["اشتري لبن"])

    def test_export_import_roundtrip(self):
        self.service.add("مهمة للتصدير", "high")
        clone = TaskService(JsonStore(self.db.with_name("clone.json")))
        self.assertEqual(clone.import_json(self.service.export_json()), 1)
        self.assertEqual(clone.list()[0].title, "مهمة للتصدير")

    def test_bad_input_refused(self):
        with self.assertRaises(ValueError):
            self.service.add("  ")
        with self.assertRaises(KeyError):
            self.service.complete(99)


if __name__ == "__main__":
    unittest.main()
''',
        "tests/test_cli.py": f'''import io
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path

from {pkg}.cli import main


class CliTest(unittest.TestCase):
    def test_add_then_list(self):
        with tempfile.TemporaryDirectory() as tmp:
            db = str(Path(tmp) / "tasks.json")
            out = io.StringIO()
            with redirect_stdout(out):
                self.assertEqual(main(["--db", db, "add", "مهمة تجربة"]), 0)
                self.assertEqual(main(["--db", db, "list"]), 0)
            self.assertIn("مهمة تجربة", out.getvalue())


if __name__ == "__main__":
    unittest.main()
''',
    }


def _web_files(slug: str, title: str, spec: str) -> dict[str, str]:
    safe_title, safe_spec = html.escape(title), html.escape(spec[:300])
    return {
        "README.md": (f"# {title}\n\n{spec or 'تطبيق ويب عربي كامل من غير أي مكتبات خارجية.'}\n\n"
                      "افتح `index.html` في المتصفح. البيانات بتتحفظ في localStorage.\n"
                      "اتعمل واتختبر بواسطة X Ai.\n"),
        "index.html": f'''<!doctype html>
<html lang="ar" dir="rtl"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>{safe_title}</title><link rel="stylesheet" href="styles.css">
<link rel="manifest" href="manifest.json"><link rel="icon" href="icon.svg"></head>
<body><main class="app">
<header><h1>{safe_title}</h1><p>{safe_spec}</p></header>
<section class="stats" id="stats"></section>
<form id="add-form"><input id="title" placeholder="اكتب مهمة جديدة…" required>
<select id="priority"><option value="normal">عادية</option>
<option value="high">مهمة</option><option value="low">بسيطة</option></select>
<button type="submit">ضيف</button></form>
<div class="tools"><input id="search" placeholder="دوّر…">
<select id="filter"><option value="all">الكل</option>
<option value="open">المفتوح</option><option value="done">اللي خلص</option></select>
<button id="clear-done" type="button">امسح اللي خلص</button>
<button id="export" type="button">صدّر JSON</button></div>
<ul id="list"></ul><p id="empty" hidden>مفيش حاجة هنا لسه.</p>
</main><script src="store.js"></script><script src="app.js"></script></body></html>
''',
        "manifest.json": json.dumps(
            {"name": title, "short_name": slug, "lang": "ar", "dir": "rtl",
             "display": "standalone", "background_color": "#0a0a0c",
             "theme_color": "#a3e635",
             "icons": [{"src": "icon.svg", "sizes": "any",
                        "type": "image/svg+xml"}]},
            ensure_ascii=False, indent=2) + "\n",
        "icon.svg": ('<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 100 100">'
                     '<rect width="100" height="100" rx="22" fill="#0a0a0c"/>'
                     '<text x="50" y="68" font-size="52" font-weight="800" '
                     'text-anchor="middle" fill="#a3e635" '
                     'font-family="Arial">X</text></svg>\n'),
        "store.js": """"use strict";
// Storage layer: the only place that touches localStorage.
window.TaskStore = (() => {
  const KEY = "xai-tasks-v1";
  return {
    load() {
      try { return JSON.parse(localStorage.getItem(KEY) || "[]"); }
      catch (e) { return []; }
    },
    save(tasks) { localStorage.setItem(KEY, JSON.stringify(tasks)); },
  };
})();
""",
        "styles.css": """:root{--bg:#0a0a0c;--card:#15151a;--line:#26262e;--text:#f4f4f5;
--muted:#a1a1aa;--accent:#a3e635}
*{box-sizing:border-box}body{margin:0;background:var(--bg);color:var(--text);
font-family:system-ui,"Segoe UI",Tahoma,sans-serif}
.app{max-width:680px;margin:0 auto;padding:28px 18px 60px}
h1{font-size:34px;margin:0 0 6px}header p{color:var(--muted)}
.stats{display:flex;gap:10px;margin:18px 0}.stats div{flex:1;background:var(--card);
border:1px solid var(--line);border-radius:14px;padding:14px;text-align:center}
.stats b{display:block;font-size:26px;color:var(--accent)}
form,.tools{display:flex;gap:8px;margin-bottom:12px;flex-wrap:wrap}
input,select,button{background:var(--card);color:var(--text);
border:1px solid var(--line);border-radius:12px;padding:12px;font-size:16px}
input{flex:1;min-width:160px}button{background:var(--accent);color:#0a0a0c;
font-weight:700;cursor:pointer;border:0}
ul{list-style:none;padding:0;margin:0}li{display:flex;gap:10px;align-items:center;
background:var(--card);border:1px solid var(--line);border-radius:14px;
padding:13px;margin-bottom:9px}li.done span{text-decoration:line-through;color:var(--muted)}
li span{flex:1}.tag{font-size:12px;color:var(--accent)}
li button{background:transparent;color:var(--muted);padding:6px}
""",
        "app.js": """"use strict";
let tasks = window.TaskStore.load();
const $ = (id) => document.getElementById(id);
function save() { window.TaskStore.save(tasks); }
function render() {
  const query = $("search").value.trim().toLowerCase();
  const filter = $("filter").value;
  const visible = tasks.filter((t) =>
    (filter === "all" || (filter === "done") === t.done) &&
    t.title.toLowerCase().includes(query));
  const done = tasks.filter((t) => t.done).length;
  $("stats").innerHTML =
    `<div><b>${tasks.length}</b>الكل</div><div><b>${done}</b>خلص</div>` +
    `<div><b>${tasks.length - done}</b>مفتوح</div>`;
  $("list").innerHTML = "";
  for (const task of visible) {
    const li = document.createElement("li");
    if (task.done) li.className = "done";
    const box = document.createElement("input");
    box.type = "checkbox"; box.checked = task.done;
    box.onchange = () => { task.done = box.checked; save(); render(); };
    const span = document.createElement("span"); span.textContent = task.title;
    const tag = document.createElement("em"); tag.className = "tag";
    tag.textContent = { high: "مهمة", normal: "عادية", low: "بسيطة" }[task.priority] || "";
    const edit = document.createElement("button"); edit.textContent = "✎";
    edit.title = "عدّل";
    edit.onclick = () => {
      const next = prompt("عدّل المهمة", task.title);
      if (next && next.trim()) { task.title = next.trim(); save(); render(); }
    };
    const del = document.createElement("button"); del.textContent = "✕";
    del.onclick = () => { tasks = tasks.filter((t) => t.id !== task.id); save(); render(); };
    li.append(box, span, tag, edit, del); $("list").append(li);
  }
  $("empty").hidden = visible.length > 0;
}
$("add-form").addEventListener("submit", (event) => {
  event.preventDefault();
  const title = $("title").value.trim();
  if (!title) return;
  tasks.unshift({ id: Date.now(), title, done: false, priority: $("priority").value });
  $("title").value = ""; save(); render();
});
$("search").addEventListener("input", render);
$("filter").addEventListener("change", render);
$("clear-done").addEventListener("click", () => {
  tasks = tasks.filter((t) => !t.done); save(); render();
});
$("export").addEventListener("click", () => {
  const blob = new Blob([JSON.stringify(tasks, null, 2)],
    { type: "application/json" });
  const link = document.createElement("a");
  link.href = URL.createObjectURL(blob);
  link.download = "tasks.json"; link.click();
  URL.revokeObjectURL(link.href);
});
render();
""",
    }


def _game_files(slug: str, title: str, spec: str) -> dict[str, str]:
    safe_title, safe_spec = html.escape(title), html.escape(spec[:300])
    return {
        "README.md": (f"# {title}\n\n{spec or 'لعبة جمع نجوم: اهرب من الأعداء واجمع النجوم وعدّي المستويات.'}\n\n"
                      "افتح `index.html` والعب: الأسهم أو WASD أو اللمس/الماوس للحركة، "
                      "مسافة للإيقاف المؤقت. ٣ قلوب، مستويات بتزيد سرعتها، "
                      "وأعلى نتيجة بتتحفظ.\nاتعملت واتختبرت بواسطة X Ai.\n"),
        "manifest.json": json.dumps(
            {"name": title, "short_name": slug, "lang": "ar", "dir": "rtl",
             "display": "standalone", "orientation": "portrait",
             "background_color": "#07070a", "theme_color": "#a3e635",
             "icons": [{"src": "icon.svg", "sizes": "any",
                        "type": "image/svg+xml"}]},
            ensure_ascii=False, indent=2) + "\n",
        "icon.svg": ('<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 100 100">'
                     '<rect width="100" height="100" rx="22" fill="#07070a"/>'
                     '<polygon points="50,12 60,40 90,40 66,58 75,88 50,70 '
                     '25,88 34,58 10,40 40,40" fill="#f5c542"/></svg>\n'),
        "index.html": f'''<!doctype html>
<html lang="ar" dir="rtl"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1, user-scalable=no">
<title>{safe_title}</title><link rel="stylesheet" href="styles.css">
<link rel="manifest" href="manifest.json"><link rel="icon" href="icon.svg"></head>
<body><main class="game">
<header><h1>{safe_title}</h1><p>{safe_spec}</p></header>
<div class="hud"><span>النقاط <b id="score">0</b></span>
<span>المستوى <b id="level">1</b></span><span>القلوب <b id="lives">♥♥♥</b></span>
<span>الأعلى <b id="best">0</b></span></div>
<div class="stage"><canvas id="board" width="720" height="720"></canvas>
<div id="overlay"><h2 id="overlay-title">جاهز؟</h2>
<p id="overlay-text">اجمع النجوم واهرب من الحمر. الأسهم أو اللمس للحركة.</p>
<button id="start">ابدأ اللعب</button></div></div>
<div class="controls"><button id="pause" type="button">إيقاف مؤقت</button>
<button id="restart" type="button">من الأول</button>
<button id="sound" type="button">الصوت: شغال</button></div>
</main><script src="game.js"></script></body></html>
''',
        "styles.css": """:root{--bg:#07070a;--card:#121218;--line:#26262e;--text:#f4f4f5;
--muted:#a1a1aa;--accent:#a3e635}
*{box-sizing:border-box}body{margin:0;background:var(--bg);color:var(--text);
font-family:system-ui,"Segoe UI",Tahoma,sans-serif}
.game{max-width:760px;margin:0 auto;padding:20px 14px 50px;text-align:center}
h1{margin:0 0 4px;font-size:32px}header p{color:var(--muted);margin:0 0 14px}
.hud{display:flex;gap:8px;justify-content:space-between;flex-wrap:wrap;margin-bottom:10px}
.hud span{background:var(--card);border:1px solid var(--line);border-radius:12px;
padding:9px 13px}.hud b{color:var(--accent)}
.stage{position:relative}canvas{width:100%;height:auto;display:block;
background:radial-gradient(circle at 50% 35%,#1b2430,#0a0d12 70%);
border:1px solid var(--line);border-radius:18px;touch-action:none}
#overlay{position:absolute;inset:0;display:flex;flex-direction:column;gap:10px;
align-items:center;justify-content:center;background:rgba(5,5,8,.72);
border-radius:18px;padding:20px}#overlay[hidden]{display:none}
#overlay h2{margin:0;font-size:34px}#overlay p{color:var(--muted);margin:0}
button{background:var(--accent);color:#0a0a0c;border:0;border-radius:12px;
padding:12px 20px;font-size:17px;font-weight:800;cursor:pointer}
.controls{display:flex;gap:8px;justify-content:center;margin-top:12px;flex-wrap:wrap}
.controls button{background:var(--card);color:var(--text);
border:1px solid var(--line);font-size:15px}
""",
        "game.js": """"use strict";
// Star Collector: move, collect stars, dodge chasers, clear levels.
const canvas = document.getElementById("board");
const ctx = canvas.getContext("2d");
const W = canvas.width, H = canvas.height;
const $ = (id) => document.getElementById(id);
const keys = {};
let state = "ready"; // ready | playing | paused | over | won
let player, stars, enemies, particles, combo, score, level, lives, invincibleUntil, lastTime;
let best = Number(localStorage.getItem("xai-game-best") || 0);
let soundOn = true, audioCtx = null;
$("best").textContent = best;

function beep(freq, ms) {
  if (!soundOn) return;
  try {
    audioCtx = audioCtx || new (window.AudioContext || window.webkitAudioContext)();
    const osc = audioCtx.createOscillator(), gain = audioCtx.createGain();
    osc.frequency.value = freq; gain.gain.value = 0.06;
    osc.connect(gain).connect(audioCtx.destination);
    osc.start(); osc.stop(audioCtx.currentTime + ms / 1000);
  } catch (e) { /* sound is optional */ }
}
function place(item, radius) {
  item.x = radius + Math.random() * (W - radius * 2);
  item.y = radius + Math.random() * (H - radius * 2);
  return item;
}
function setupLevel() {
  stars = Array.from({ length: 4 + level }, () => place({ r: 13 }, 30));
  enemies = Array.from({ length: Math.min(2 + level, 8) }, () => {
    const e = place({ r: 17, speed: 62 + level * 14 }, 60);
    if (Math.hypot(e.x - player.x, e.y - player.y) < 180) e.x = W - e.x;
    return e;
  });
}
function reset() {
  player = { x: W / 2, y: H / 2, r: 18, speed: 300 };
  score = 0; level = 1; lives = 3; invincibleUntil = 0;
  particles = []; combo = 0;
  setupLevel(); syncHud();
}
function syncHud() {
  $("score").textContent = score;
  $("level").textContent = level;
  $("lives").textContent = "♥".repeat(Math.max(lives, 0)) || "—";
  if (score > best) { best = score; localStorage.setItem("xai-game-best", best); }
  $("best").textContent = best;
}
function showOverlay(title, text, button) {
  $("overlay-title").textContent = title;
  $("overlay-text").textContent = text;
  $("start").textContent = button;
  $("overlay").hidden = false;
}
function startGame() {
  if (state === "paused") { state = "playing"; $("overlay").hidden = true; return; }
  reset(); state = "playing"; $("overlay").hidden = true; beep(660, 90);
}
function endGame(won) {
  state = won ? "won" : "over"; syncHud(); beep(won ? 880 : 180, 260);
  showOverlay(won ? "كسبت! 🏆" : "خلصت اللعبة",
    `نقاطك ${score} ووصلت للمستوى ${level}. الأعلى ${best}.`, "العب تاني");
}
function update(dt, now) {
  const dx = (keys.ArrowRight || keys.d ? 1 : 0) - (keys.ArrowLeft || keys.a ? 1 : 0);
  const dy = (keys.ArrowDown || keys.s ? 1 : 0) - (keys.ArrowUp || keys.w ? 1 : 0);
  if (dx || dy) {
    const norm = Math.hypot(dx, dy);
    player.x += (dx / norm) * player.speed * dt;
    player.y += (dy / norm) * player.speed * dt;
  }
  player.x = Math.max(player.r, Math.min(W - player.r, player.x));
  player.y = Math.max(player.r, Math.min(H - player.r, player.y));
  for (const star of stars) {
    if (Math.hypot(player.x - star.x, player.y - star.y) < player.r + star.r) {
      star.taken = true; combo += 1;
      score += 10 + Math.min(combo - 1, 5) * 2; beep(990, 60);
      for (let i = 0; i < 10; i++) particles.push({
        x: star.x, y: star.y,
        vx: (Math.random() - 0.5) * 220, vy: (Math.random() - 0.5) * 220,
        life: 0.45 });
    }
  }
  stars = stars.filter((s) => !s.taken);
  if (!stars.length) {
    if (level >= 5) return endGame(true);
    level += 1; score += 50; setupLevel(); beep(770, 140);
  }
  for (const enemy of enemies) {
    const vx = player.x - enemy.x, vy = player.y - enemy.y;
    const dist = Math.hypot(vx, vy) || 1;
    enemy.x += (vx / dist) * enemy.speed * dt;
    enemy.y += (vy / dist) * enemy.speed * dt;
    if (dist < player.r + enemy.r && now > invincibleUntil) {
      lives -= 1; combo = 0; invincibleUntil = now + 1400; beep(220, 180);
      if (lives <= 0) return endGame(false);
    }
  }
  particles = particles.filter((p) => (p.life -= dt) > 0);
  for (const p of particles) { p.x += p.vx * dt; p.y += p.vy * dt; }
  syncHud();
}
function draw(now) {
  ctx.clearRect(0, 0, W, H);
  ctx.fillStyle = "rgba(255,255,255,.14)";
  for (let i = 0; i < 40; i++) {
    ctx.fillRect((i * 173) % W, (i * 269) % H, 2, 2);
  }
  for (const star of stars) {
    ctx.save(); ctx.translate(star.x, star.y);
    ctx.rotate(now / 500); ctx.fillStyle = "#f5c542";
    ctx.beginPath();
    for (let i = 0; i < 10; i++) {
      const r = i % 2 ? 6 : 14, a = (i * Math.PI) / 5;
      ctx[i ? "lineTo" : "moveTo"](Math.cos(a) * r, Math.sin(a) * r);
    }
    ctx.closePath(); ctx.fill(); ctx.restore();
  }
  for (const enemy of enemies) {
    ctx.fillStyle = "#ef4444"; ctx.beginPath();
    ctx.arc(enemy.x, enemy.y, enemy.r, 0, 7); ctx.fill();
    ctx.fillStyle = "#fff";
    ctx.beginPath(); ctx.arc(enemy.x - 6, enemy.y - 4, 4, 0, 7);
    ctx.arc(enemy.x + 6, enemy.y - 4, 4, 0, 7); ctx.fill();
  }
  ctx.fillStyle = "#f5c542";
  for (const p of particles) {
    ctx.globalAlpha = Math.max(p.life, 0);
    ctx.fillRect(p.x - 3, p.y - 3, 6, 6);
  }
  ctx.globalAlpha = 1;
  const blink = now < invincibleUntil && Math.floor(now / 120) % 2 === 0;
  if (!blink) {
    ctx.fillStyle = "#a3e635"; ctx.beginPath();
    ctx.arc(player.x, player.y, player.r, 0, 7); ctx.fill();
    ctx.fillStyle = "#0a0a0c";
    ctx.beginPath(); ctx.arc(player.x - 6, player.y - 4, 3.4, 0, 7);
    ctx.arc(player.x + 6, player.y - 4, 3.4, 0, 7); ctx.fill();
  }
}
function frame(now) {
  const dt = Math.min((now - (lastTime || now)) / 1000, 0.05);
  lastTime = now;
  if (state === "playing") update(dt, now);
  if (player) draw(now);
  requestAnimationFrame(frame);
}
addEventListener("keydown", (event) => {
  keys[event.key.length === 1 ? event.key.toLowerCase() : event.key] = true;
  if (event.key.startsWith("Arrow")) event.preventDefault();
  if (event.key === " ") { event.preventDefault(); togglePause(); }
});
addEventListener("keyup", (event) => {
  keys[event.key.length === 1 ? event.key.toLowerCase() : event.key] = false;
});
function pointerMove(event) {
  if (state !== "playing") return;
  const rect = canvas.getBoundingClientRect();
  player.x = ((event.clientX - rect.left) / rect.width) * W;
  player.y = ((event.clientY - rect.top) / rect.height) * H;
}
canvas.addEventListener("pointermove", pointerMove);
canvas.addEventListener("pointerdown", pointerMove);
function togglePause() {
  if (state === "playing") {
    state = "paused"; showOverlay("إيقاف مؤقت", "خد نفسك، اللعبة مستنياك.", "كمّل");
  } else if (state === "paused") startGame();
}
$("start").addEventListener("click", startGame);
$("pause").addEventListener("click", togglePause);
$("restart").addEventListener("click", () => { state = "ready"; startGame(); });
$("sound").addEventListener("click", () => {
  soundOn = !soundOn;
  $("sound").textContent = soundOn ? "الصوت: شغال" : "الصوت: مقفول";
});
reset();
requestAnimationFrame(frame);
""",
    }


def _android_files(slug: str, title: str, spec: str) -> dict[str, str]:
    root = Path(__file__).resolve().parents[2] / "templates" / "android-game"
    if not root.is_dir():
        raise ToolError("android-game template is missing from this deployment")
    files = {}
    for path in sorted(root.rglob("*")):
        if path.is_file():
            files[str(path.relative_to(root))] = path.read_text(encoding="utf-8")
    files["README.md"] = (
        f"# {title}\n\n{spec or 'لعبة أندرويد أصلية (Java) من قالب X Ai.'}\n\n"
        + files.get("README.md", "")
        + "\nملحوظة صريحة: ده كود مشروع أندرويد كامل، لكن بناء APK محتاج "
          "Android SDK/Gradle على جهاز بناء؛ السيرفر ده مش بيبني APK.\n")
    return files


def _company_files(slug: str, title: str, spec: str) -> dict[str, str]:
    """Company-scale layout: layered package, API surface, reports, CI, docs."""
    files = _python_files(slug, title, spec)
    pkg = re.sub(r"[^a-z0-9_]", "_", slug.lower())
    if pkg[0].isdigit(): pkg = "app_" + pkg
    files[f"{pkg}/api.py"] = (
        '"""HTTP-free API surface: plain dict in/out, testable anywhere."""\n'
        f"from {pkg}.service import TaskService\nfrom {pkg}.storage import JsonStore\n\n\n"
        "def handle(action: str, payload: dict | None = None, store_path: str = 'tasks.json') -> dict:\n"
        "    svc = TaskService(JsonStore(store_path)); payload = payload or {}\n"
        "    if action == 'add': return {'ok': True, 'task': svc.add(payload['title']).to_dict()}\n"
        "    if action == 'list': return {'ok': True, 'tasks': [t.to_dict() for t in svc.list()]}\n"
        "    if action == 'stats': return {'ok': True, 'stats': svc.stats()}\n"
        "    return {'ok': False, 'error': f'unknown action: {action}'}\n")
    files[f"{pkg}/reports.py"] = (
        '"""Reports over the task service."""\n'
        f"from {pkg}.service import TaskService\n\n\n"
        "def summary(svc: TaskService) -> str:\n"
        "    st = svc.stats()\n"
        "    return f\"total={st['total']} open={st['open']} done={st['done']}\"\n")
    files["tests/test_api.py"] = (
        "import tempfile, unittest\nfrom pathlib import Path\n"
        f"from {pkg}.api import handle\n\n\n"
        "class ApiTest(unittest.TestCase):\n"
        "    def test_add_list_stats(self):\n"
        "        with tempfile.TemporaryDirectory() as d:\n"
        "            store = str(Path(d) / 't.json')\n"
        "            self.assertTrue(handle('add', {'title': 'x'}, store)['ok'])\n"
        "            self.assertEqual(len(handle('list', {}, store)['tasks']), 1)\n"
        "            self.assertEqual(handle('stats', {}, store)['stats']['total'], 1)\n"
        "            self.assertFalse(handle('nope', {}, store)['ok'])\n")
    files["docs/ARCHITECTURE.md"] = f"# Architecture — {title}\n\nLayers: models → storage → service → api/cli → reports. Tests cover service, CLI and API.\n"
    files["docs/REVIEW.md"] = "# Self-review\n\n- Layered package, no global state.\n- Storage isolated behind JsonStore.\n- API returns plain dicts.\n- Tests run before delivery; failures block the ZIP.\n"
    files[".github/workflows/ci.yml"] = "name: ci\non: [push, pull_request]\njobs:\n  test:\n    runs-on: ubuntu-latest\n    steps:\n      - uses: actions/checkout@v4\n      - uses: actions/setup-python@v5\n        with: {python-version: '3.12'}\n      - run: python -m unittest discover -s tests -v\n"
    files["CHANGELOG.md"] = "# Changelog\n\n## 1.0.0\n- Initial company-scale build by X Ai.\n"
    return files


def _files_for(slug: str, kind: str, spec: str) -> tuple[str, dict[str, str]]:
    if kind not in KINDS:
        raise ToolError(f"kind must be one of {list(KINDS)}")
    title = _title(slug, spec)
    builder = {"python-app": _python_files, "web-app": _web_files,
               "game": _game_files, "android-game": _android_files,
               "company-app": _company_files}[kind]
    return title, builder(slug, title, (spec or "").strip()[:500])


# -------------------------------------------------------------------- verify
def _check(name: str, ok: bool, detail: str = "") -> dict:
    return {"name": name, "ok": bool(ok), "detail": detail[:400]}


def _verify_folder(folder: Path) -> dict:
    checks: list[dict] = []
    if not folder.is_dir():
        return {"ok": False, "checks": [_check("folder", False, "missing")],
                "failures": ["folder missing"]}
    files = [p for p in sorted(folder.rglob("*"))
             if p.is_file() and not p.is_symlink()
             and not any(part in _SKIP_DIRS for part in p.relative_to(folder).parts)]
    checks.append(_check("files", len(files) >= 3, f"{len(files)} files"))
    # Python: every file compiles; the project's own tests actually run.
    py_files = [p for p in files if p.suffix == ".py"]
    for path in py_files:
        try:
            compile(path.read_text(encoding="utf-8"), str(path), "exec")
        except (SyntaxError, UnicodeDecodeError) as exc:
            checks.append(_check(f"python-syntax:{path.relative_to(folder)}",
                                 False, str(exc)))
    if py_files and not any(not c["ok"] for c in checks):
        checks.append(_check("python-syntax", True, f"{len(py_files)} files"))
    tests_dir = folder / "tests"
    if tests_dir.is_dir() and any(tests_dir.glob("test_*.py")):
        try:
            proc = subprocess.run(
                [sys.executable, "-m", "unittest", "discover", "-s", "tests"],
                cwd=str(folder), env=scrub_environment(), capture_output=True,
                text=True, timeout=60)
            tail = (proc.stderr or proc.stdout or "").strip().splitlines()
            checks.append(_check("python-tests", proc.returncode == 0,
                                 tail[-1] if tail else ""))
        except subprocess.TimeoutExpired:
            checks.append(_check("python-tests", False, "timed out after 60s"))
    # JS: real syntax check with node when present, structural otherwise.
    node = shutil.which("node")
    for path in [p for p in files if p.suffix == ".js"]:
        rel = str(path.relative_to(folder))
        if node:
            proc = subprocess.run([node, "--check", str(path)],
                                  capture_output=True, text=True, timeout=30,
                                  env=scrub_environment())
            checks.append(_check(f"js-syntax:{rel}", proc.returncode == 0,
                                 (proc.stderr or "").strip().splitlines()[-1]
                                 if proc.stderr else "node --check"))
        else:
            text = path.read_text(encoding="utf-8", errors="replace")
            checks.append(_check(f"js-structure:{rel}",
                                 text.count("{") == text.count("}")
                                 and "addEventListener" in text,
                                 "node unavailable; structural check"))
    # HTML: local references resolve, no external dependencies sneaked in.
    for path in [p for p in files if p.suffix in (".html", ".htm")]:
        text = path.read_text(encoding="utf-8", errors="replace")
        refs = re.findall(r'(?:src|href)="([^"#]+)"', text)
        missing = [r for r in refs if not r.startswith(("http://", "https://", "data:"))
                   and not (path.parent / r).is_file()]
        external = [r for r in refs if r.startswith(("http://", "https://"))]
        checks.append(_check(f"html-refs:{path.relative_to(folder)}",
                             not missing and not external,
                             f"missing={missing} external={external}"))
        if "<canvas" in text:
            js = " ".join(p.read_text(encoding="utf-8", errors="replace")
                          for p in files if p.suffix == ".js")
            hooks = ("requestAnimationFrame", "addEventListener", "score")
            checks.append(_check("game-playable",
                                 all(h in js for h in hooks)
                                 and 'id="start"' in text,
                                 "loop + input + score + start button"))
    if (folder / "app/src/main/AndroidManifest.xml").is_file():
        java = list(folder.rglob("*.java"))
        checks.append(_check("android-project", bool(java),
                             f"{len(java)} Java files; APK needs Android SDK"))
    # Self-checks that catch a pretty-but-broken delivery before the ZIP:
    # structured files must parse, styles must balance, and no template
    # placeholder may survive into what the user downloads.
    import xml.etree.ElementTree as _ET

    for path in files:
        rel = str(path.relative_to(folder))
        text = path.read_text(encoding="utf-8", errors="replace") \
            if path.suffix in (".json", ".css", ".svg", ".md", ".html",
                               ".js", ".py") else ""
        if path.suffix == ".json":
            try:
                json.loads(text)
                checks.append(_check(f"json-valid:{rel}", True))
            except ValueError as exc:
                checks.append(_check(f"json-valid:{rel}", False, str(exc)))
        elif path.suffix == ".css":
            checks.append(_check(f"css-balanced:{rel}",
                                 text.count("{") == text.count("}")
                                 and "{" in text))
        elif path.suffix == ".svg":
            try:
                _ET.fromstring(text)
                checks.append(_check(f"svg-valid:{rel}", True))
            except _ET.ParseError as exc:
                checks.append(_check(f"svg-valid:{rel}", False, str(exc)))
        if text and re.search(r"\b(TODO|FIXME|Lorem ipsum)\b", text):
            checks.append(_check(f"no-placeholder:{rel}", False,
                                 "template placeholder left in delivery"))
    checks.append(_check("readme", (folder / "README.md").is_file(),
                         "تشغيل واختبار المشروع موثّقين"))
    checks.append(_check(
        "entry-point",
        any((folder / entry).is_file() for entry in
            ("main.py", "index.html", "app/src/main/AndroidManifest.xml")),
        "نقطة بداية واضحة للتشغيل"))
    js_text = " ".join(p.read_text(encoding="utf-8", errors="replace")
                       for p in files if p.suffix == ".js")
    if (folder / "index.html").is_file() and "canvas" not in \
            (folder / "index.html").read_text(encoding="utf-8", errors="replace"):
        checks.append(_check(
            "web-app-features",
            all(hook in js_text for hook in
                ("localStorage", "addEventListener", "render")),
            "حفظ محلي + تفاعل + إعادة رسم"))
    if "game.js" in {p.name for p in files}:
        checks.append(_check(
            "game-features",
            all(hook in js_text for hook in
                ("requestAnimationFrame", "pointermove", "localStorage",
                 "lives", "level", "togglePause")),
            "حلقة لعب + لمس + حفظ الأعلى + قلوب ومستويات وإيقاف"))
    failures = [c["name"] for c in checks if not c["ok"]]
    return {"ok": not failures, "checks": checks, "failures": failures}


def project_verify(path: str) -> dict:
    """Run the creation checks on an existing workspace project folder."""
    folder = resolve_path(path)
    result = _verify_folder(folder)
    result["path"] = path
    return result


def preview_verify(path: str) -> dict:
    return {"action": "run project checks (tests/syntax/refs)", "path": path,
            "note": "Python tests execute inside the folder, scrubbed env"}


# ----------------------------------------------------------------------- zip
def _zip_entries(source: Path) -> list[Path]:
    if source.is_file():
        return [source]
    return [p for p in sorted(source.rglob("*"))
            if p.is_file() and not p.is_symlink()
            and not any(part in _SKIP_DIRS for part in p.relative_to(source).parts)]


def _make_zip(source: Path, target: Path) -> dict:
    entries = _zip_entries(source)
    if not entries:
        raise ToolError("nothing to zip")
    if len(entries) > MAX_ZIP_FILES:
        raise ToolError(f"zip is limited to {MAX_ZIP_FILES} files")
    total = sum(p.stat().st_size for p in entries)
    if total > MAX_ZIP_BYTES:
        raise ToolError("zip source is larger than 50MB")
    if target.exists():
        raise ToolError(f"{target.name} already exists; nothing was overwritten")
    target.parent.mkdir(parents=True, exist_ok=True)
    names = []
    with zipfile.ZipFile(target, "w", zipfile.ZIP_DEFLATED) as archive:
        for path in entries:
            arc = (f"{source.name}/{path.relative_to(source)}" if source.is_dir()
                   else source.name)
            info = zipfile.ZipInfo(arc, date_time=(2026, 1, 1, 0, 0, 0))
            info.compress_type = zipfile.ZIP_DEFLATED
            info.external_attr = 0o644 << 16
            archive.writestr(info, path.read_bytes())
            names.append(arc)
    digest = hashlib.sha256(target.read_bytes()).hexdigest()
    return {"zip": str(target.relative_to(workspace_root())).replace(os.sep, "/"),
            "zip_files": names, "zip_count": len(names),
            "zip_bytes": target.stat().st_size, "zip_sha256": digest}


def workspace_zip(path: str, output: str = "") -> dict:
    """Package a workspace folder/file into a new ZIP (never overwrites)."""
    source = resolve_path(path)
    if not source.exists() or source.is_symlink():
        raise ToolError("path does not exist")
    out = (output or "").strip() or f"{source.name}.zip"
    if not out.lower().endswith(".zip"):
        raise ToolError("zip output must end with .zip")
    result = _make_zip(source, resolve_path(out))
    result.update({"path": path, "output": out})
    return result


def preview_zip(path: str, output: str = "") -> dict:
    source = resolve_path(path)
    entries = _zip_entries(source) if source.exists() else []
    return {"action": "create a ZIP for download", "path": path,
            "output": output or f"{source.name}.zip", "files": len(entries),
            "note": "refuses to overwrite an existing ZIP"}


# --------------------------------------------------------------------- build
def preview_build(name: str, kind: str = "python-app", spec: str = "",
                  package: bool = True) -> dict:
    slug = _slug(name)
    title, files = _files_for(slug, kind, spec)
    return {"action": "plan, write, test, fix and package a multi-file project",
            "folder": slug, "kind": kind, "title": title, "plan": _plan(kind),
            "files": sorted(f"{slug}/{rel}" for rel in files),
            "package_zip": bool(package),
            "note": "refuses to overwrite; tests run before delivery"}


def project_build(name: str, kind: str = "python-app", spec: str = "",
                  package: bool = True) -> dict:
    """Build, test, repair and (optionally) ZIP a multi-file project."""
    slug = _slug(name)
    title, files = _files_for(slug, kind, spec)
    folder = resolve_path(slug)
    if folder.exists():
        raise ToolError(f"{slug} already exists (موجود قبل كده)؛ "
                        "مفيش حاجة اتكتبت فوقها، اختار اسم تاني")
    if package and resolve_path(f"{slug}.zip").exists():
        raise ToolError(f"{slug}.zip already exists (موجود قبل كده)؛ "
                        "مفيش حاجة اتكتبت فوقها، اختار اسم تاني")
    stages = [{"stage": "plan", "ok": True,
               "detail": f"{len(files)} files planned"}]
    folder.mkdir(parents=True)
    for relative, body in files.items():
        target = folder / relative
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(body, encoding="utf-8")
    stages.append({"stage": "write", "ok": True,
                   "detail": f"{len(files)} files written"})
    repairs: list[str] = []
    result = _verify_folder(folder)
    stages.append({"stage": "test", "ok": result["ok"],
                   "detail": ", ".join(c["name"] for c in result["checks"])})
    for _round in range(2):
        if result["ok"]:
            break
        fixed = []
        for relative, body in files.items():
            target = folder / relative
            if not target.is_file() or target.read_text(
                    encoding="utf-8", errors="replace") != body:
                target.parent.mkdir(parents=True, exist_ok=True)
                target.write_text(body, encoding="utf-8")
                fixed.append(relative)
        for path in folder.rglob("*.py"):
            init = path.parent / "__init__.py"
            if path.parent != folder and not init.exists():
                init.write_text("", encoding="utf-8")
                fixed.append(str(init.relative_to(folder)))
        if not fixed:
            break
        repairs.extend(fixed)
        result = _verify_folder(folder)
        stages.append({"stage": "fix", "ok": result["ok"],
                       "detail": "repaired " + ", ".join(fixed)})
    if not result["ok"]:
        raise ToolError(
            "project checks failed after repair: "
            + "; ".join(f"{c['name']}: {c['detail']}"
                        for c in result["checks"] if not c["ok"])
            + f" (folder {slug} kept for inspection, no ZIP delivered)")
    entry = {"python-app": "main.py", "company-app": "main.py", "web-app": "index.html",
             "game": "index.html",
             "android-game": "app/src/main/AndroidManifest.xml"}[kind]
    run = {"python-app": f"python3 {slug}/main.py list",
           "company-app": f"python3 {slug}/main.py list",
           "web-app": f"افتح {slug}/index.html في المتصفح",
           "game": f"افتح {slug}/index.html والعب",
           "android-game": "ابنِ بـAndroid Studio/Gradle (APK محتاج SDK)"}[kind]
    output = {
        "folder": slug, "kind": kind, "title": title, "spec": (spec or "")[:500],
        "plan": _plan(kind), "stages": stages,
        "files": sorted(f"{slug}/{rel}" for rel in files),
        "count": len(files),
        "total_bytes": sum(len(body.encode()) for body in files.values()),
        "tests": {"ok": True, "checks": result["checks"]},
        "repairs": repairs, "entry": f"{slug}/{entry}", "run": run,
    }
    if package:
        output.update(_make_zip(folder, resolve_path(f"{slug}.zip")))
        stages.append({"stage": "package", "ok": True,
                       "detail": output["zip"]})
    return output


CREATION_TOOLS = [
    Tool(name="project_build",
         description=("ابنِ مشروعًا كاملًا متعدد الملفات: تخطيط وكتابة واختبار "
                      "وإصلاح وتسليم ZIP (بايثون أو ويب أو لعبة قابلة للعب)."),
         params={"name": "اسم المشروع", "kind": "python-app أو web-app أو game أو android-game أو company-app",
                 "spec": "وصف المشروع المطلوب", "package": "اعمل ZIP للتسليم"},
         func=project_build, tier=TIER_WRITE, sandbox=SANDBOX_PROCESS,
         timeout=180, dry_run=preview_build),
    Tool(name="project_verify",
         description="اختبر مشروعًا موجودًا: اختبارات بايثون وفحص JS وروابط HTML.",
         params={"path": "مجلد المشروع داخل مساحة العمل"},
         func=project_verify, tier=TIER_DESTRUCTIVE, sandbox=SANDBOX_PROCESS,
         timeout=120, dry_run=preview_verify),
    Tool(name="workspace_zip",
         description="اضغط مجلدًا أو ملفًا من مساحة العمل في ZIP جاهز للتنزيل.",
         params={"path": "المجلد أو الملف", "output": "اسم ملف .zip (اختياري)"},
         func=workspace_zip, tier=TIER_WRITE, sandbox=SANDBOX_WORKSPACE,
         dry_run=preview_zip),
]
