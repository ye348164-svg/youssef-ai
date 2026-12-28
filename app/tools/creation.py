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

KINDS = ("python-app", "web-app", "game", "android-game", "android-app",
         "company-app")

# What each kind really ships, stated in the preview and the delivery so the
# chat answer can name concrete features instead of a vague "done".
FEATURES = {
    "python-app": ["حزمة طبقات models/storage/service/cli",
                   "تصنيفات وأولويات ومواعيد استحقاق وتنبيه متأخرات",
                   "بحث وفلترة وتعديل وحذف وتصدير JSON/CSV/Markdown واستيراد",
                   "تحليلات وإحصائيات", "اختبارات وحدة تشتغل قبل التسليم"],
    "web-app": ["عربي RTL من غير مكتبات خارجية", "حفظ localStorage",
                "بحث وفلترة وترتيب وتصنيفات ومواعيد", "ثيم فاتح/غامق",
                "تصدير واستيراد JSON وتراجع عن الحذف",
                "PWA: manifest + service worker للعمل دون اتصال"],
    "game": ["٥ مراحل بثيمات وسرعات مختلفة", "نقاط وكومبو وقلوب ومؤقّت",
             "قوى خاصة: درع وقلب إضافي وإبطاء أعداء",
             "مستويات صعوبة", "موسيقى ومؤثرات WebAudio",
             "أعلى ٥ نتائج محفوظة", "لمس وماوس وكيبورد وإيقاف مؤقت"],
    "android-game": ["لعبة أندرويد أصلية Java: لاعب ونجوم وأعداء مطاردين",
                     "مراحل ونقاط وقلوب وأعلى نتيجة محفوظة",
                     "صوت ToneGenerator وإيقاف تلقائي مع التطبيق",
                     "مشروع Gradle كامل (APK محتاج Android SDK)"],
    "android-app": ["تطبيق أندرويد أصلي Java: إضافة وإنجاز وحذف وبحث",
                    "أولويات وإحصائيات وحفظ دائم SharedPreferences",
                    "واجهة عربية برمجية من غير مكتبات خارجية",
                    "مشروع Gradle كامل (APK محتاج Android SDK)"],
    "company-app": ["كل مزايا python-app", "سطح API قابل للاختبار",
                    "تقارير Markdown", "وثائق معمارية ومراجعة ذاتية",
                    "CI على GitHub Actions وMakefile وCHANGELOG"],
}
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
                         "built_by": "X Ai", "version": "2.0.0",
                         "features": FEATURES["python-app"]},
                        ensure_ascii=False, indent=2)
    cli = '''"""Command line: add / list / done / reopen / delete / edit / search /
overdue / stats / export / import, with --json where it helps scripts."""
import argparse
import json
import sys
from pathlib import Path

from .analytics import summary_text
from .service import TaskService
from .storage import JsonStore


def _show(task) -> str:
    mark = "x" if task.done else " "
    due = f" · يستحق {task.due}" if task.due else ""
    return f"[{mark}] {task.id}. {task.title} ({task.priority} · {task.category}{due})"


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(prog="__SLUG__", description="__TITLE__")
    parser.add_argument("--db", default="tasks.json", help="ملف الحفظ")
    sub = parser.add_subparsers(dest="command", required=True)
    add = sub.add_parser("add"); add.add_argument("title")
    add.add_argument("--priority", default="normal")
    add.add_argument("--category", default="عام")
    add.add_argument("--due", default="", help="YYYY-MM-DD")
    listing = sub.add_parser("list")
    listing.add_argument("--open", action="store_true")
    listing.add_argument("--priority", default="")
    listing.add_argument("--category", default="")
    listing.add_argument("--json", action="store_true")
    for name in ("done", "reopen", "delete"):
        cmd = sub.add_parser(name); cmd.add_argument("id", type=int)
    edit = sub.add_parser("edit"); edit.add_argument("id", type=int)
    edit.add_argument("--title", default=None)
    edit.add_argument("--priority", default=None)
    edit.add_argument("--category", default=None)
    edit.add_argument("--due", default=None)
    search = sub.add_parser("search"); search.add_argument("query")
    sub.add_parser("overdue")
    stats = sub.add_parser("stats"); stats.add_argument("--json", action="store_true")
    export = sub.add_parser("export")
    export.add_argument("--format", default="json", choices=("json", "csv", "md"))
    export.add_argument("--out", default="", help="اكتب في ملف بدل الطباعة")
    imp = sub.add_parser("import"); imp.add_argument("path")
    args = parser.parse_args(argv)
    service = TaskService(JsonStore(args.db))
    try:
        if args.command == "add":
            print(_show(service.add(args.title, args.priority,
                                    args.category, args.due)))
        elif args.command == "list":
            rows = service.filter(only_open=args.open,
                                  priority=args.priority or None,
                                  category=args.category or None)
            if args.json:
                print(json.dumps([t.to_dict() for t in rows],
                                 ensure_ascii=False, indent=2))
            else:
                print("\\n".join(_show(t) for t in rows) or "مفيش مهام لسه")
        elif args.command == "done":
            print(_show(service.complete(args.id)))
        elif args.command == "reopen":
            print(_show(service.reopen(args.id)))
        elif args.command == "delete":
            print(_show(service.delete(args.id)) + " — اتحذفت")
        elif args.command == "edit":
            print(_show(service.update(args.id, title=args.title,
                                       priority=args.priority,
                                       category=args.category, due=args.due)))
        elif args.command == "search":
            rows = service.search(args.query)
            print("\\n".join(_show(t) for t in rows) or "مفيش نتائج")
        elif args.command == "overdue":
            rows = service.overdue()
            print("\\n".join(_show(t) for t in rows) or "مفيش متأخرات 🎉")
        elif args.command == "stats":
            if args.json:
                print(json.dumps(service.stats(), ensure_ascii=False, indent=2))
            else:
                print(summary_text(service))
        elif args.command == "export":
            text = {"json": service.export_json, "csv": service.export_csv,
                    "md": service.export_markdown}[args.format]()
            if args.out:
                Path(args.out).write_text(text, encoding="utf-8")
                print(f"اتصدّر لـ {args.out}")
            else:
                print(text)
        elif args.command == "import":
            count = service.import_json(
                Path(args.path).read_text(encoding="utf-8"))
            print(f"استوردنا {count} مهمة")
    except (ValueError, KeyError, OSError) as exc:
        print(f"غلط: {exc}", file=sys.stderr)
        return 2
    return 0
'''.replace("__SLUG__", slug).replace(
        "__TITLE__", title.replace('"', "'")[:80])
    return {
        "README.md": (
            f"# {title}\n\n{spec or 'تطبيق بايثون كامل: إدارة مهام من سطر الأوامر مع حفظ JSON.'}\n\n"
            "## المزايا\n\n" + "\n".join(f"- {f}" for f in FEATURES["python-app"]) +
            "\n\n## التشغيل\n\n```bash\n"
            "python3 main.py add \"أول مهمة\" --priority high --category شغل --due 2026-12-31\n"
            "python3 main.py list --open\npython3 main.py done 1\n"
            "python3 main.py search مهمة\npython3 main.py overdue\n"
            "python3 main.py stats\npython3 main.py export --format csv\n"
            "python3 main.py list --json\n```\n\n"
            "## الاختبار\n\n```bash\npython3 -m unittest discover -s tests -v\n"
            "# أو: make test\n```\n\n"
            f"البنية: `{pkg}/models.py` (البيانات) · `{pkg}/storage.py` (الحفظ) · "
            f"`{pkg}/service.py` (المنطق) · `{pkg}/analytics.py` (التحليلات) · "
            f"`{pkg}/exporters.py` (التصدير) · `{pkg}/cli.py` (الأوامر).\n"
            "اتعمل واتختبر بواسطة X Ai.\n"),
        "config.json": config + "\n",
        "pyproject.toml": (
            f'[project]\nname = "{slug}"\nversion = "2.0.0"\n'
            f'description = "{title.replace(chr(34), chr(39))[:80]}"\n'
            'requires-python = ">=3.10"\n'),
        ".gitignore": "__pycache__/\n*.pyc\ntasks.json\n.venv/\n",
        "Makefile": ("test:\n\tpython3 -m unittest discover -s tests -v\n\n"
                     "run:\n\tpython3 main.py list\n\n"
                     "check:\n\tpython3 -m compileall -q .\n"),
        "main.py": (f'"""Entry point for {slug}."""\nfrom {pkg}.cli import main\n\n'
                    'if __name__ == "__main__":\n    raise SystemExit(main())\n'),
        f"{pkg}/__init__.py": f'"""{title}."""\n\n__version__ = "2.0.0"\n',
        f"{pkg}/models.py": '''"""Data model: one task, plain and serialisable."""
from __future__ import annotations
from dataclasses import asdict, dataclass
from datetime import date


@dataclass
class Task:
    id: int
    title: str
    done: bool = False
    priority: str = "normal"
    category: str = "عام"
    due: str = ""          # ISO date YYYY-MM-DD, empty = no deadline
    created_at: str = ""   # ISO date the task was added

    def to_dict(self) -> dict:
        return asdict(self)

    @classmethod
    def from_dict(cls, data: dict) -> "Task":
        return cls(id=int(data["id"]), title=str(data["title"]),
                   done=bool(data.get("done", False)),
                   priority=str(data.get("priority", "normal")),
                   category=str(data.get("category", "عام") or "عام"),
                   due=str(data.get("due", "") or ""),
                   created_at=str(data.get("created_at", "") or ""))

    def is_overdue(self, today: date | None = None) -> bool:
        if self.done or not self.due:
            return False
        try:
            return date.fromisoformat(self.due) < (today or date.today())
        except ValueError:
            return False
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
        if not isinstance(data, list):
            return []
        return [Task.from_dict(item) for item in data
                if isinstance(item, dict) and item.get("title")]

    def save(self, tasks: list[Task]) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.path.with_suffix(".tmp")
        tmp.write_text(json.dumps([t.to_dict() for t in tasks],
                                  ensure_ascii=False, indent=2),
                       encoding="utf-8")
        os.replace(tmp, self.path)
''',
        f"{pkg}/exporters.py": '''"""Exporters: the same tasks as JSON, CSV or a Markdown checklist."""
from __future__ import annotations
import csv
import io
import json

from .models import Task

FIELDS = ("id", "title", "done", "priority", "category", "due", "created_at")


def to_json(tasks: list[Task]) -> str:
    return json.dumps([t.to_dict() for t in tasks],
                      ensure_ascii=False, indent=2)


def to_csv(tasks: list[Task]) -> str:
    buffer = io.StringIO()
    writer = csv.DictWriter(buffer, fieldnames=list(FIELDS))
    writer.writeheader()
    for task in tasks:
        writer.writerow(task.to_dict())
    return buffer.getvalue()


def to_markdown(tasks: list[Task]) -> str:
    lines = ["# المهام", ""]
    for task in tasks:
        mark = "x" if task.done else " "
        due = f" (يستحق {task.due})" if task.due else ""
        lines.append(f"- [{mark}] {task.title} — {task.category} · "
                     f"{task.priority}{due}")
    return "\\n".join(lines) + "\\n"
''',
        f"{pkg}/analytics.py": '''"""Analytics over the task service: rates, breakdowns, a summary."""
from __future__ import annotations
from collections import Counter


def completion_rate(service) -> float:
    stats = service.stats()
    return round(stats["done"] / stats["total"], 3) if stats["total"] else 0.0


def busiest_category(service) -> str:
    counts = Counter(t.category for t in service.list())
    return counts.most_common(1)[0][0] if counts else ""


def priority_breakdown(service) -> dict:
    return dict(Counter(t.priority for t in service.list()))


def summary_text(service) -> str:
    stats = service.stats()
    lines = [f"الكل {stats['total']} · خلص {stats['done']} · "
             f"مفتوح {stats['open']} · متأخر {stats['overdue']}",
             f"نسبة الإنجاز {int(completion_rate(service) * 100)}٪"]
    if stats["total"]:
        lines.append(f"أكتر تصنيف: {busiest_category(service)}")
        lines.append("الأولويات: " + " · ".join(
            f"{name} {count}" for name, count in
            sorted(priority_breakdown(service).items())))
    return "\\n".join(lines)
''',
        f"{pkg}/service.py": '''"""Business logic, independent of storage and of the CLI."""
from __future__ import annotations
import json
from collections import Counter
from datetime import date

from . import exporters
from .models import Task
from .storage import JsonStore

PRIORITIES = ("low", "normal", "high")


def _checked_due(due: str) -> str:
    due = (due or "").strip()
    if due:
        date.fromisoformat(due)  # raises ValueError on a bad date
    return due


class TaskService:
    def __init__(self, store: JsonStore):
        self.store = store
        self.tasks = store.load()

    def _save(self) -> None:
        self.store.save(self.tasks)

    def _get(self, task_id: int) -> Task:
        for task in self.tasks:
            if task.id == task_id:
                return task
        raise KeyError(f"no task with id {task_id}")

    def add(self, title: str, priority: str = "normal",
            category: str = "عام", due: str = "") -> Task:
        title = (title or "").strip()
        if not title:
            raise ValueError("title is empty")
        if priority not in PRIORITIES:
            raise ValueError(f"priority must be one of {PRIORITIES}")
        task = Task(id=max((t.id for t in self.tasks), default=0) + 1,
                    title=title, priority=priority,
                    category=(category or "عام").strip() or "عام",
                    due=_checked_due(due),
                    created_at=date.today().isoformat())
        self.tasks.append(task)
        self._save()
        return task

    def list(self, only_open: bool = False) -> list[Task]:
        return [t for t in self.tasks if not (only_open and t.done)]

    def filter(self, only_open: bool = False, priority: str | None = None,
               category: str | None = None,
               query: str = "") -> list[Task]:
        rows = self.list(only_open=only_open)
        if priority:
            rows = [t for t in rows if t.priority == priority]
        if category:
            rows = [t for t in rows if t.category == category]
        if query:
            needle = query.strip().lower()
            rows = [t for t in rows if needle in t.title.lower()]
        return rows

    def complete(self, task_id: int) -> Task:
        task = self._get(task_id)
        task.done = True
        self._save()
        return task

    def reopen(self, task_id: int) -> Task:
        task = self._get(task_id)
        task.done = False
        self._save()
        return task

    def delete(self, task_id: int) -> Task:
        task = self._get(task_id)
        self.tasks = [t for t in self.tasks if t.id != task_id]
        self._save()
        return task

    def update(self, task_id: int, title: str | None = None,
               priority: str | None = None, category: str | None = None,
               due: str | None = None) -> Task:
        task = self._get(task_id)
        if title is not None:
            if not title.strip():
                raise ValueError("title is empty")
            task.title = title.strip()
        if priority is not None:
            if priority not in PRIORITIES:
                raise ValueError(f"priority must be one of {PRIORITIES}")
            task.priority = priority
        if category is not None:
            task.category = category.strip() or "عام"
        if due is not None:
            task.due = _checked_due(due)
        self._save()
        return task

    def search(self, query: str) -> list[Task]:
        return self.filter(query=query)

    def overdue(self, today: date | None = None) -> list[Task]:
        return [t for t in self.tasks if t.is_overdue(today)]

    def categories(self) -> list[str]:
        return sorted({t.category for t in self.tasks})

    def export_json(self) -> str:
        return exporters.to_json(self.tasks)

    def export_csv(self) -> str:
        return exporters.to_csv(self.tasks)

    def export_markdown(self) -> str:
        return exporters.to_markdown(self.tasks)

    def import_json(self, text: str) -> int:
        data = json.loads(text)
        if not isinstance(data, list):
            raise ValueError("import data must be a JSON list")
        imported = [Task.from_dict(item) for item in data
                    if isinstance(item, dict) and item.get("title")]
        self.tasks = imported
        self._save()
        return len(imported)

    def stats(self) -> dict:
        done = sum(1 for t in self.tasks if t.done)
        total = len(self.tasks)
        return {"total": total, "done": done, "open": total - done,
                "overdue": len(self.overdue()),
                "completion_rate": round(done / total, 3) if total else 0.0,
                "by_priority": dict(Counter(t.priority for t in self.tasks)),
                "by_category": dict(Counter(t.category for t in self.tasks))}
''',
        f"{pkg}/cli.py": cli,
        "tests/__init__.py": "",
        "tests/test_service.py": f'''import tempfile
import unittest
from datetime import date
from pathlib import Path

from {pkg}.analytics import busiest_category, completion_rate, summary_text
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
        first = self.service.add("أول مهمة", "high", "شغل")
        self.service.add("تاني مهمة")
        self.assertEqual([t.id for t in self.service.list()], [1, 2])
        self.service.complete(first.id)
        stats = self.service.stats()
        self.assertEqual((stats["total"], stats["done"], stats["open"]),
                         (2, 1, 1))
        self.assertEqual(stats["by_category"]["شغل"], 1)
        self.assertEqual(len(self.service.list(only_open=True)), 1)
        self.assertEqual(completion_rate(self.service), 0.5)
        self.assertIn("نسبة الإنجاز", summary_text(self.service))

    def test_persistence_search_and_filter(self):
        self.service.add("اشتري لبن", "low", "بيت")
        self.service.add("اجتماع شغل", "high", "شغل")
        reloaded = TaskService(JsonStore(self.db))
        self.assertEqual([t.title for t in reloaded.search("لبن")],
                         ["اشتري لبن"])
        self.assertEqual(len(reloaded.filter(priority="high")), 1)
        self.assertEqual(reloaded.categories(), ["بيت", "شغل"])
        self.assertEqual(busiest_category(reloaded), "بيت")

    def test_update_delete_reopen_overdue(self):
        task = self.service.add("قديمة", due="2020-01-01")
        self.assertEqual([t.id for t in self.service.overdue(date(2020, 1, 2))],
                         [task.id])
        self.service.update(task.id, title="جديدة", priority="high", due="")
        self.assertEqual(self.service.overdue(date(2020, 1, 2)), [])
        self.service.complete(task.id)
        self.service.reopen(task.id)
        self.assertFalse(self.service.list()[0].done)
        self.service.delete(task.id)
        self.assertEqual(self.service.list(), [])
        with self.assertRaises(KeyError):
            self.service.delete(task.id)

    def test_export_import_roundtrip(self):
        self.service.add("مهمة للتصدير", "high", "شغل", "2026-12-31")
        clone = TaskService(JsonStore(self.db.with_name("clone.json")))
        self.assertEqual(clone.import_json(self.service.export_json()), 1)
        self.assertEqual(clone.list()[0].title, "مهمة للتصدير")
        self.assertIn("مهمة للتصدير", self.service.export_csv())
        self.assertIn("- [ ] مهمة للتصدير", self.service.export_markdown())

    def test_bad_input_refused(self):
        with self.assertRaises(ValueError):
            self.service.add("  ")
        with self.assertRaises(ValueError):
            self.service.add("x", due="مش تاريخ")
        with self.assertRaises(KeyError):
            self.service.complete(99)


if __name__ == "__main__":
    unittest.main()
''',
        "tests/test_cli.py": f'''import io
import json
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path

from {pkg}.cli import main


class CliTest(unittest.TestCase):
    def run_cli(self, db, *args):
        out = io.StringIO()
        with redirect_stdout(out):
            code = main(["--db", db, *args])
        return code, out.getvalue()

    def test_full_flow(self):
        with tempfile.TemporaryDirectory() as tmp:
            db = str(Path(tmp) / "tasks.json")
            code, out = self.run_cli(db, "add", "مهمة تجربة",
                                     "--category", "شغل", "--due", "2026-12-31")
            self.assertEqual(code, 0)
            self.assertIn("مهمة تجربة", out)
            code, out = self.run_cli(db, "list", "--json")
            self.assertEqual(json.loads(out)[0]["category"], "شغل")
            code, out = self.run_cli(db, "export", "--format", "csv")
            self.assertIn("مهمة تجربة", out)
            code, out = self.run_cli(db, "stats", "--json")
            self.assertEqual(json.loads(out)["total"], 1)
            code, _ = self.run_cli(db, "delete", "1")
            self.assertEqual(code, 0)
            code, out = self.run_cli(db, "list")
            self.assertIn("مفيش مهام", out)


if __name__ == "__main__":
    unittest.main()
''',
    }


def _web_files(slug: str, title: str, spec: str) -> dict[str, str]:
    safe_title, safe_spec = html.escape(title), html.escape(spec[:300])
    return {
        "README.md": (f"# {title}\n\n{spec or 'تطبيق ويب عربي كامل من غير أي مكتبات خارجية.'}\n\n"
                      "## المزايا\n\n" + "\n".join(f"- {f}" for f in FEATURES["web-app"]) +
                      "\n\nافتح `index.html` في المتصفح (أو انشر المجلد على أي استضافة ثابتة "
                      "عشان الـPWA يشتغل دون اتصال). البيانات بتتحفظ في localStorage.\n"
                      "اختصار: دوس `/` للبحث.\nاتعمل واتختبر بواسطة X Ai.\n"),
        "index.html": f'''<!doctype html>
<html lang="ar" dir="rtl"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<meta name="theme-color" content="#0a0a0c">
<title>{safe_title}</title><link rel="stylesheet" href="styles.css">
<link rel="manifest" href="manifest.json"><link rel="icon" href="icon.svg"></head>
<body><main class="app">
<header><div><h1>{safe_title}</h1><p>{safe_spec}</p></div>
<button id="theme" type="button" title="الثيم">☀️</button></header>
<section class="stats" id="stats"></section>
<div class="progress" aria-label="نسبة الإنجاز"><i id="progress-bar"></i></div>
<form id="add-form"><input id="title" placeholder="اكتب مهمة جديدة…" required>
<input id="category" placeholder="تصنيف" value="عام" size="8">
<input id="due" type="date" title="موعد الاستحقاق">
<select id="priority"><option value="normal">عادية</option>
<option value="high">مهمة</option><option value="low">بسيطة</option></select>
<button type="submit">ضيف</button></form>
<div class="tools"><input id="search" placeholder="دوّر…  ( / )">
<select id="filter"><option value="all">الكل</option>
<option value="open">المفتوح</option><option value="done">اللي خلص</option>
<option value="overdue">المتأخر</option></select>
<select id="sort"><option value="new">الأحدث</option>
<option value="priority">الأهمية</option><option value="due">الاستحقاق</option>
<option value="title">الاسم</option></select>
<button id="clear-done" type="button">امسح اللي خلص</button>
<button id="export" type="button">صدّر JSON</button>
<label class="import">استورد<input id="import" type="file"
accept="application/json" hidden></label></div>
<ul id="list"></ul><p id="empty" hidden>مفيش حاجة هنا لسه.</p>
<div id="toast" hidden><span id="toast-text"></span>
<button id="undo" type="button">تراجع</button></div>
</main><script src="store.js"></script><script src="app.js"></script></body></html>
''',
        "manifest.json": json.dumps(
            {"name": title, "short_name": slug, "lang": "ar", "dir": "rtl",
             "display": "standalone", "start_url": ".",
             "background_color": "#0a0a0c", "theme_color": "#a3e635",
             "icons": [{"src": "icon.svg", "sizes": "any",
                        "type": "image/svg+xml"}]},
            ensure_ascii=False, indent=2) + "\n",
        "icon.svg": ('<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 100 100">'
                     '<rect width="100" height="100" rx="22" fill="#0a0a0c"/>'
                     '<text x="50" y="68" font-size="52" font-weight="800" '
                     'text-anchor="middle" fill="#a3e635" '
                     'font-family="Arial">X</text></svg>\n'),
        "sw.js": """"use strict";
// Offline shell: cache the app files, serve cache-first, refresh in background.
const CACHE = "xai-web-v2";
const FILES = ["./", "index.html", "styles.css", "store.js", "app.js",
  "manifest.json", "icon.svg"];
self.addEventListener("install", (event) => {
  event.waitUntil(caches.open(CACHE).then((c) => c.addAll(FILES)));
  self.skipWaiting();
});
self.addEventListener("activate", (event) => {
  event.waitUntil(caches.keys().then((keys) => Promise.all(
    keys.filter((k) => k !== CACHE).map((k) => caches.delete(k)))));
});
self.addEventListener("fetch", (event) => {
  event.respondWith(caches.match(event.request).then((hit) => {
    const fresh = fetch(event.request).then((res) => {
      const copy = res.clone();
      caches.open(CACHE).then((c) => c.put(event.request, copy));
      return res;
    }).catch(() => hit);
    return hit || fresh;
  }));
});
""",
        "store.js": """"use strict";
// Storage layer: the only place that touches localStorage.
window.TaskStore = (() => {
  const KEY = "xai-tasks-v2", SETTINGS = "xai-settings-v2";
  const read = (key, fallback) => {
    try { return JSON.parse(localStorage.getItem(key) || "null") ?? fallback; }
    catch (e) { return fallback; }
  };
  return {
    load() { const rows = read(KEY, []); return Array.isArray(rows) ? rows : []; },
    save(tasks) { localStorage.setItem(KEY, JSON.stringify(tasks)); },
    settings() { return read(SETTINGS, { theme: "dark" }); },
    saveSettings(value) { localStorage.setItem(SETTINGS, JSON.stringify(value)); },
  };
})();
""",
        "styles.css": """:root{--bg:#0a0a0c;--card:#15151a;--line:#26262e;--text:#f4f4f5;
--muted:#a1a1aa;--accent:#a3e635;--danger:#f87171}
[data-theme="light"]{--bg:#f4f4f0;--card:#ffffff;--line:#e2e2da;--text:#18181b;
--muted:#5b5b66;--accent:#4d7c0f;--danger:#dc2626}
*{box-sizing:border-box}body{margin:0;background:var(--bg);color:var(--text);
font-family:system-ui,"Segoe UI",Tahoma,sans-serif;transition:background .25s}
.app{max-width:720px;margin:0 auto;padding:28px 18px 60px}
header{display:flex;justify-content:space-between;align-items:start;gap:12px}
h1{font-size:34px;margin:0 0 6px}header p{color:var(--muted)}
#theme{background:var(--card);border:1px solid var(--line);border-radius:12px;
padding:10px 14px;cursor:pointer;font-size:18px}
.stats{display:flex;gap:10px;margin:18px 0 10px}.stats div{flex:1;background:var(--card);
border:1px solid var(--line);border-radius:14px;padding:14px;text-align:center}
.stats b{display:block;font-size:26px;color:var(--accent)}
.progress{height:10px;background:var(--card);border:1px solid var(--line);
border-radius:99px;overflow:hidden;margin-bottom:18px}
.progress i{display:block;height:100%;width:0;background:var(--accent);
transition:width .35s}
form,.tools{display:flex;gap:8px;margin-bottom:12px;flex-wrap:wrap}
input,select,button,.import{background:var(--card);color:var(--text);
border:1px solid var(--line);border-radius:12px;padding:12px;font-size:16px}
input{flex:1;min-width:140px}input[type="date"]{flex:0 1 160px}
button,.import{background:var(--accent);color:#0a0a0c;font-weight:700;
cursor:pointer;border:0}.import{display:inline-flex;align-items:center}
ul{list-style:none;padding:0;margin:0}li{display:flex;gap:10px;align-items:center;
background:var(--card);border:1px solid var(--line);border-radius:14px;
padding:13px;margin-bottom:9px}li.done span{text-decoration:line-through;color:var(--muted)}
li.overdue{border-color:var(--danger)}li span{flex:1}
.tag{font-size:12px;color:var(--accent);white-space:nowrap}
.tag.late{color:var(--danger)}li button{background:transparent;color:var(--muted);padding:6px}
#toast{position:fixed;bottom:22px;inset-inline:0;margin:auto;width:fit-content;
background:var(--card);border:1px solid var(--line);border-radius:14px;
padding:12px 16px;display:flex;gap:14px;align-items:center;
box-shadow:0 12px 40px rgba(0,0,0,.4)}#toast[hidden]{display:none}
@media(max-width:560px){h1{font-size:27px}.stats b{font-size:21px}}
""",
        "app.js": """"use strict";
let tasks = window.TaskStore.load();
let settings = window.TaskStore.settings();
let lastDeleted = null, toastTimer = null;
const $ = (id) => document.getElementById(id);
const PRIORITY = { high: 0, normal: 1, low: 2 };
const today = () => new Date().toISOString().slice(0, 10);
const isOverdue = (t) => !t.done && t.due && t.due < today();
function save() { window.TaskStore.save(tasks); }
function applyTheme() {
  document.documentElement.dataset.theme = settings.theme || "dark";
  $("theme").textContent = settings.theme === "light" ? "🌙" : "☀️";
}
function visibleTasks() {
  const query = $("search").value.trim().toLowerCase();
  const filter = $("filter").value;
  const rows = tasks.filter((t) =>
    (filter === "all" || (filter === "done") === t.done ||
     (filter === "overdue" && isOverdue(t))) &&
    (filter !== "overdue" || isOverdue(t)) &&
    (t.title + " " + (t.category || "")).toLowerCase().includes(query));
  const sort = $("sort").value;
  return rows.sort((a, b) =>
    sort === "priority" ? PRIORITY[a.priority] - PRIORITY[b.priority]
    : sort === "due" ? (a.due || "9999").localeCompare(b.due || "9999")
    : sort === "title" ? a.title.localeCompare(b.title, "ar")
    : b.id - a.id);
}
function render() {
  const done = tasks.filter((t) => t.done).length;
  const late = tasks.filter(isOverdue).length;
  $("stats").innerHTML =
    `<div><b>${tasks.length}</b>الكل</div><div><b>${done}</b>خلص</div>` +
    `<div><b>${tasks.length - done}</b>مفتوح</div><div><b>${late}</b>متأخر</div>`;
  $("progress-bar").style.width =
    (tasks.length ? Math.round(done / tasks.length * 100) : 0) + "%";
  const visible = visibleTasks();
  $("list").innerHTML = "";
  for (const task of visible) {
    const li = document.createElement("li");
    li.className = (task.done ? "done " : "") + (isOverdue(task) ? "overdue" : "");
    const box = document.createElement("input");
    box.type = "checkbox"; box.checked = task.done;
    box.onchange = () => { task.done = box.checked; save(); render(); };
    const span = document.createElement("span"); span.textContent = task.title;
    const tag = document.createElement("em");
    tag.className = "tag" + (isOverdue(task) ? " late" : "");
    tag.textContent = [task.category || "عام",
      { high: "مهمة", normal: "عادية", low: "بسيطة" }[task.priority] || "",
      task.due ? "📅 " + task.due : ""].filter(Boolean).join(" · ");
    const edit = document.createElement("button"); edit.textContent = "✎";
    edit.title = "عدّل";
    edit.onclick = () => {
      const next = prompt("عدّل المهمة", task.title);
      if (next && next.trim()) { task.title = next.trim(); save(); render(); }
    };
    const del = document.createElement("button"); del.textContent = "✕";
    del.title = "احذف";
    del.onclick = () => removeTasks([task], "اتحذفت المهمة");
    li.append(box, span, tag, edit, del); $("list").append(li);
  }
  $("empty").hidden = visible.length > 0;
}
function removeTasks(rows, message) {
  lastDeleted = rows;
  const ids = new Set(rows.map((t) => t.id));
  tasks = tasks.filter((t) => !ids.has(t.id));
  save(); render();
  $("toast-text").textContent = message;
  $("toast").hidden = false;
  clearTimeout(toastTimer);
  toastTimer = setTimeout(() => { $("toast").hidden = true; }, 6000);
}
$("undo").addEventListener("click", () => {
  if (lastDeleted) { tasks = [...lastDeleted, ...tasks]; lastDeleted = null; }
  $("toast").hidden = true; save(); render();
});
$("add-form").addEventListener("submit", (event) => {
  event.preventDefault();
  const title = $("title").value.trim();
  if (!title) return;
  tasks.unshift({ id: Date.now(), title, done: false,
    priority: $("priority").value,
    category: $("category").value.trim() || "عام", due: $("due").value });
  $("title").value = ""; save(); render();
});
for (const id of ["search", "filter", "sort"]) {
  $(id).addEventListener(id === "search" ? "input" : "change", render);
}
$("clear-done").addEventListener("click", () =>
  removeTasks(tasks.filter((t) => t.done), "اتمسح اللي خلص"));
$("theme").addEventListener("click", () => {
  settings.theme = settings.theme === "light" ? "dark" : "light";
  window.TaskStore.saveSettings(settings); applyTheme();
});
$("export").addEventListener("click", () => {
  const blob = new Blob([JSON.stringify(tasks, null, 2)],
    { type: "application/json" });
  const link = document.createElement("a");
  link.href = URL.createObjectURL(blob);
  link.download = "tasks.json"; link.click();
  URL.revokeObjectURL(link.href);
});
$("import").addEventListener("change", (event) => {
  const file = event.target.files[0];
  if (!file) return;
  const reader = new FileReader();
  reader.onload = () => {
    try {
      const rows = JSON.parse(reader.result);
      if (!Array.isArray(rows)) throw new Error("bad file");
      tasks = rows.filter((t) => t && t.title).map((t, i) => ({
        id: Number(t.id) || Date.now() + i, title: String(t.title),
        done: Boolean(t.done), priority: t.priority || "normal",
        category: t.category || "عام", due: t.due || "" }));
      save(); render();
    } catch (e) { alert("الملف ده مش JSON مهام صالح"); }
  };
  reader.readAsText(file);
});
document.addEventListener("keydown", (event) => {
  if (event.key === "/" && document.activeElement.tagName !== "INPUT") {
    event.preventDefault(); $("search").focus();
  }
});
if ("serviceWorker" in navigator && location.protocol.startsWith("http")) {
  navigator.serviceWorker.register("sw.js").catch(() => {});
}
applyTheme();
render();
""",
    }


def _game_files(slug: str, title: str, spec: str) -> dict[str, str]:
    safe_title, safe_spec = html.escape(title), html.escape(spec[:300])
    return {
        "README.md": (f"# {title}\n\n{spec or 'لعبة جمع نجوم: اهرب من الأعداء واجمع النجوم وعدّي المستويات.'}\n\n"
                      "## المزايا\n\n" + "\n".join(f"- {f}" for f in FEATURES["game"]) +
                      "\n\nافتح `index.html` والعب: الأسهم أو WASD أو اللمس/الماوس للحركة، "
                      "مسافة للإيقاف المؤقت. القوى الخاصة: 🛡️ درع يحميك مرة، "
                      "❤️ قلب إضافي، 🐌 إبطاء للأعداء ٥ ثواني.\n"
                      "اتعملت واتختبرت بواسطة X Ai.\n"),
        "manifest.json": json.dumps(
            {"name": title, "short_name": slug, "lang": "ar", "dir": "rtl",
             "display": "standalone", "orientation": "portrait",
             "start_url": ".", "background_color": "#07070a",
             "theme_color": "#a3e635",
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
<meta name="theme-color" content="#07070a">
<title>{safe_title}</title><link rel="stylesheet" href="styles.css">
<link rel="manifest" href="manifest.json"><link rel="icon" href="icon.svg"></head>
<body><main class="game">
<header><h1>{safe_title}</h1><p>{safe_spec}</p></header>
<div class="hud"><span>النقاط <b id="score">0</b></span>
<span>المستوى <b id="level">1</b></span><span>القلوب <b id="lives">♥♥♥</b></span>
<span>الكومبو <b id="combo">×1</b></span><span>الوقت <b id="time">0:00</b></span>
<span>الأعلى <b id="best">0</b></span></div>
<div class="stage"><canvas id="board" width="720" height="720"></canvas>
<div id="overlay"><h2 id="overlay-title">جاهز؟</h2>
<p id="overlay-text">اجمع النجوم ⭐ واهرب من الحمر، وخد القوى الخاصة لما تظهر.</p>
<label>الصعوبة <select id="difficulty">
<option value="easy">سهلة</option><option value="normal" selected>عادية</option>
<option value="hard">صعبة</option></select></label>
<button id="start">ابدأ اللعب</button>
<ol id="top-scores"></ol></div></div>
<div class="controls"><button id="pause" type="button">إيقاف مؤقت</button>
<button id="restart" type="button">من الأول</button>
<button id="sound" type="button">المؤثرات: شغالة</button>
<button id="music" type="button">الموسيقى: شغالة</button></div>
</main><script src="levels.js"></script><script src="game.js"></script></body></html>
''',
        "levels.js": """"use strict";
// Level table: each stage changes stars, chasers, speed and the sky theme.
window.GAME_LEVELS = [
  { name: "البداية", stars: 5, enemies: 3, speed: 74, wanderers: 0,
    sky: ["#1b2430", "#0a0d12"], bonus: 50 },
  { name: "السرعة", stars: 6, enemies: 4, speed: 92, wanderers: 0,
    sky: ["#2b1b3d", "#0d0a18"], bonus: 60 },
  { name: "المتاهة", stars: 7, enemies: 5, speed: 108, wanderers: 1,
    sky: ["#0f2e2a", "#07120f"], bonus: 70 },
  { name: "العاصفة", stars: 8, enemies: 6, speed: 126, wanderers: 2,
    sky: ["#3d2410", "#170d05"], bonus: 85 },
  { name: "النهاية", stars: 10, enemies: 8, speed: 148, wanderers: 3,
    sky: ["#3d0f1e", "#16050c"], bonus: 120 },
];
""",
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
background:#0a0d12;border:1px solid var(--line);border-radius:18px;touch-action:none}
#overlay{position:absolute;inset:0;display:flex;flex-direction:column;gap:10px;
align-items:center;justify-content:center;background:rgba(5,5,8,.74);
border-radius:18px;padding:20px}#overlay[hidden]{display:none}
#overlay h2{margin:0;font-size:34px}#overlay p{color:var(--muted);margin:0}
#overlay select{background:var(--card);color:var(--text);
border:1px solid var(--line);border-radius:10px;padding:8px;font-size:16px}
#top-scores{margin:0;padding-inline-start:22px;color:var(--muted);text-align:start}
#top-scores:empty{display:none}
button{background:var(--accent);color:#0a0a0c;border:0;border-radius:12px;
padding:12px 20px;font-size:17px;font-weight:800;cursor:pointer}
.controls{display:flex;gap:8px;justify-content:center;margin-top:12px;flex-wrap:wrap}
.controls button{background:var(--card);color:var(--text);
border:1px solid var(--line);font-size:15px}
""",
        "game.js": """"use strict";
// Star Collector v2: 5 themed levels, combo scoring, power-ups, difficulty,
// WebAudio music + effects, top-5 scores. Keyboard, mouse and touch.
const canvas = document.getElementById("board");
const ctx = canvas.getContext("2d");
const W = canvas.width, H = canvas.height;
const $ = (id) => document.getElementById(id);
const keys = {};
const DIFFICULTY = { easy: { speed: 0.8, score: 1, lives: 4 },
                     normal: { speed: 1, score: 1, lives: 3 },
                     hard: { speed: 1.22, score: 1.5, lives: 2 } };
let state = "ready"; // ready | playing | paused | levelup | over | won
let player, stars, enemies, particles, powerup, combo, score, level, lives;
let invincibleUntil, shieldUntil, slowUntil, elapsed, lastTime, powerupTimer;
let best = Number(localStorage.getItem("xai-game-best") || 0);
let topScores = [];
try { topScores = JSON.parse(localStorage.getItem("xai-game-top") || "[]"); }
catch (e) { topScores = []; }
let soundOn = true, musicOn = true, audioCtx = null, musicTimer = null, beat = 0;
$("best").textContent = best;

// ------------------------------------------------------------------- audio
function ensureAudio() {
  if (!audioCtx) {
    try { audioCtx = new (window.AudioContext || window.webkitAudioContext)(); }
    catch (e) { audioCtx = null; }
  }
  if (audioCtx && audioCtx.state === "suspended") audioCtx.resume();
  return audioCtx;
}
function tone(freq, ms, type, volume) {
  const ac = ensureAudio();
  if (!ac) return;
  const osc = ac.createOscillator(), gain = ac.createGain();
  osc.type = type || "sine"; osc.frequency.value = freq;
  gain.gain.setValueAtTime(volume || 0.06, ac.currentTime);
  gain.gain.exponentialRampToValueAtTime(0.001, ac.currentTime + ms / 1000);
  osc.connect(gain).connect(ac.destination);
  osc.start(); osc.stop(ac.currentTime + ms / 1000);
}
function beep(freq, ms) { if (soundOn) tone(freq, ms, "sine", 0.06); }
const sfx = {
  star() { beep(990, 60); setTimeout(() => beep(1320, 70), 45); },
  hurt() { if (soundOn) tone(190, 220, "sawtooth", 0.07); },
  power() { [660, 880, 1100].forEach((f, i) =>
    setTimeout(() => beep(f, 90), i * 70)); },
  level() { [523, 659, 784, 1046].forEach((f, i) =>
    setTimeout(() => beep(f, 130), i * 95)); },
  over() { if (soundOn) tone(160, 420, "triangle", 0.08); },
};
function startMusic() {
  stopMusic();
  if (!musicOn) return;
  const scale = [261.6, 293.7, 329.6, 392, 440, 523.3, 587.3, 659.3];
  const bass = [130.8, 98, 110, 87.3];
  musicTimer = setInterval(() => {
    if (state !== "playing") return;
    tone(scale[(beat * 3 + Math.floor(beat / 8)) % scale.length], 180,
         "triangle", 0.028);
    if (beat % 4 === 0) tone(bass[Math.floor(beat / 4) % bass.length], 420,
                             "sine", 0.045);
    beat += 1;
  }, 240);
}
function stopMusic() {
  if (musicTimer) { clearInterval(musicTimer); musicTimer = null; }
}

// ------------------------------------------------------------------- setup
function levelConfig() { return window.GAME_LEVELS[level - 1]; }
function difficulty() {
  return DIFFICULTY[$("difficulty").value] || DIFFICULTY.normal;
}
function place(item, radius) {
  item.x = radius + Math.random() * (W - radius * 2);
  item.y = radius + Math.random() * (H - radius * 2);
  return item;
}
function setupLevel() {
  const cfg = levelConfig(), diff = difficulty();
  stars = Array.from({ length: cfg.stars }, () => place({ r: 13 }, 30));
  enemies = Array.from({ length: cfg.enemies }, (_, i) => {
    const e = place({ r: 17, speed: cfg.speed * diff.speed,
                      wanderer: i < cfg.wanderers, phase: Math.random() * 7 }, 60);
    if (Math.hypot(e.x - player.x, e.y - player.y) < 190) e.x = W - e.x;
    return e;
  });
  powerup = null; powerupTimer = 6;
}
function reset() {
  player = { x: W / 2, y: H / 2, r: 18, speed: 310 };
  score = 0; level = 1; lives = difficulty().lives;
  invincibleUntil = 0; shieldUntil = 0; slowUntil = 0;
  particles = []; combo = 0; elapsed = 0;
  setupLevel(); syncHud();
}
function syncHud() {
  $("score").textContent = score;
  $("level").textContent = level;
  $("lives").textContent = "♥".repeat(Math.max(lives, 0)) || "—";
  $("combo").textContent = "×" + (1 + Math.min(combo, 10) * 0.1).toFixed(1);
  const mins = Math.floor(elapsed / 60), secs = Math.floor(elapsed % 60);
  $("time").textContent = mins + ":" + String(secs).padStart(2, "0");
  if (score > best) { best = score; localStorage.setItem("xai-game-best", best); }
  $("best").textContent = best;
}
function renderTopScores() {
  $("top-scores").innerHTML = topScores.slice(0, 5)
    .map((row) => `<li>${row.score} نقطة · مستوى ${row.level}</li>`).join("");
}
function showOverlay(title, text, button) {
  $("overlay-title").textContent = title;
  $("overlay-text").textContent = text;
  $("start").textContent = button;
  renderTopScores();
  $("overlay").hidden = false;
}
function startGame() {
  ensureAudio();
  if (state === "paused" || state === "levelup") {
    state = "playing"; $("overlay").hidden = true; startMusic(); return;
  }
  reset(); state = "playing"; $("overlay").hidden = true;
  beep(660, 90); startMusic();
}
function endGame(won) {
  state = won ? "won" : "over"; stopMusic();
  if (won) score += Math.max(0, 300 - Math.floor(elapsed)) ; // time bonus
  topScores = [...topScores, { score, level }]
    .sort((a, b) => b.score - a.score).slice(0, 5);
  localStorage.setItem("xai-game-top", JSON.stringify(topScores));
  syncHud(); if (won) sfx.level(); else sfx.over();
  showOverlay(won ? "كسبت! 🏆" : "خلصت اللعبة",
    `نقاطك ${score} · المستوى ${level} · الوقت ${$("time").textContent}. الأعلى ${best}.`,
    "العب تاني");
}
function burst(x, y, colour) {
  for (let i = 0; i < 12; i++) particles.push({
    x, y, colour, vx: (Math.random() - 0.5) * 240,
    vy: (Math.random() - 0.5) * 240, life: 0.45 });
}
function spawnPowerup() {
  const kinds = ["shield", "heart", "slow"];
  powerup = place({ r: 16, kind: kinds[Math.floor(Math.random() * kinds.length)],
                    ttl: 7 }, 40);
}
function applyPowerup(kind, now) {
  if (kind === "shield") shieldUntil = now + 8000;
  else if (kind === "heart") lives = Math.min(lives + 1, 5);
  else if (kind === "slow") slowUntil = now + 5000;
  score += 15; sfx.power();
}

// ------------------------------------------------------------------ update
function update(dt, now) {
  elapsed += dt;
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
      score += Math.round((10 + Math.min(combo - 1, 10)) * difficulty().score);
      burst(star.x, star.y, "#f5c542"); sfx.star();
    }
  }
  stars = stars.filter((s) => !s.taken);
  if (!stars.length) {
    score += levelConfig().bonus;
    if (level >= window.GAME_LEVELS.length) return endGame(true);
    level += 1; setupLevel(); state = "levelup"; sfx.level(); syncHud();
    showOverlay(`المستوى ${level}: ${levelConfig().name}`,
      `برافو! مكافأة مرحلة اتضافت. الأعداء أسرع دلوقتي (${levelConfig().enemies}).`,
      "كمّل");
    return;
  }
  powerupTimer -= dt;
  if (!powerup && powerupTimer <= 0) { spawnPowerup(); powerupTimer = 9; }
  if (powerup) {
    powerup.ttl -= dt;
    if (powerup.ttl <= 0) powerup = null;
    else if (Math.hypot(player.x - powerup.x, player.y - powerup.y)
             < player.r + powerup.r) {
      burst(powerup.x, powerup.y, "#38bdf8");
      applyPowerup(powerup.kind, now); powerup = null;
    }
  }
  const slowFactor = now < slowUntil ? 0.45 : 1;
  for (const enemy of enemies) {
    let vx = player.x - enemy.x, vy = player.y - enemy.y;
    if (enemy.wanderer) { // drifts sideways while chasing: harder to predict
      const sway = Math.sin(now / 420 + enemy.phase) * 130;
      vx += -vy / (Math.hypot(vx, vy) || 1) * sway;
      vy += vx / (Math.hypot(vx, vy) || 1) * sway * 0.4;
    }
    const dist = Math.hypot(vx, vy) || 1;
    enemy.x += (vx / dist) * enemy.speed * slowFactor * dt;
    enemy.y += (vy / dist) * enemy.speed * slowFactor * dt;
    enemy.x = Math.max(enemy.r, Math.min(W - enemy.r, enemy.x));
    enemy.y = Math.max(enemy.r, Math.min(H - enemy.r, enemy.y));
    if (Math.hypot(player.x - enemy.x, player.y - enemy.y)
        < player.r + enemy.r && now > invincibleUntil) {
      if (now < shieldUntil) {
        shieldUntil = 0; invincibleUntil = now + 1200;
        burst(player.x, player.y, "#38bdf8"); sfx.power();
      } else {
        lives -= 1; combo = 0; invincibleUntil = now + 1400; sfx.hurt();
        burst(player.x, player.y, "#ef4444");
        if (lives <= 0) return endGame(false);
      }
    }
  }
  particles = particles.filter((p) => (p.life -= dt) > 0);
  for (const p of particles) { p.x += p.vx * dt; p.y += p.vy * dt; }
  syncHud();
}

// -------------------------------------------------------------------- draw
function drawStar(x, y, now) {
  ctx.save(); ctx.translate(x, y); ctx.rotate(now / 500);
  ctx.fillStyle = "#f5c542"; ctx.beginPath();
  for (let i = 0; i < 10; i++) {
    const r = i % 2 ? 6 : 14, a = (i * Math.PI) / 5;
    ctx[i ? "lineTo" : "moveTo"](Math.cos(a) * r, Math.sin(a) * r);
  }
  ctx.closePath(); ctx.fill(); ctx.restore();
}
function draw(now) {
  const cfg = levelConfig();
  const gradient = ctx.createRadialGradient(W / 2, H * 0.35, 60, W / 2, H / 2, W);
  gradient.addColorStop(0, cfg.sky[0]); gradient.addColorStop(1, cfg.sky[1]);
  ctx.fillStyle = gradient; ctx.fillRect(0, 0, W, H);
  ctx.fillStyle = "rgba(255,255,255,.16)";
  for (let i = 0; i < 46; i++) {
    ctx.fillRect((i * 173) % W, ((i * 269) + now / 60) % H, 2, 2);
  }
  for (const star of stars) drawStar(star.x, star.y, now);
  if (powerup) {
    const icon = { shield: "🛡️", heart: "❤️", slow: "🐌" }[powerup.kind];
    ctx.font = "30px serif"; ctx.textAlign = "center";
    ctx.fillText(icon, powerup.x, powerup.y + 10);
    ctx.strokeStyle = "rgba(56,189,248,.8)"; ctx.beginPath();
    ctx.arc(powerup.x, powerup.y, powerup.r + 6 + Math.sin(now / 180) * 3, 0, 7);
    ctx.stroke();
  }
  for (const enemy of enemies) {
    ctx.fillStyle = enemy.wanderer ? "#c026d3" : "#ef4444";
    ctx.beginPath(); ctx.arc(enemy.x, enemy.y, enemy.r, 0, 7); ctx.fill();
    ctx.fillStyle = "#fff";
    ctx.beginPath(); ctx.arc(enemy.x - 6, enemy.y - 4, 4, 0, 7);
    ctx.arc(enemy.x + 6, enemy.y - 4, 4, 0, 7); ctx.fill();
    ctx.fillStyle = "#111";
    ctx.beginPath(); ctx.arc(enemy.x - 6, enemy.y - 4, 1.8, 0, 7);
    ctx.arc(enemy.x + 6, enemy.y - 4, 1.8, 0, 7); ctx.fill();
  }
  for (const p of particles) {
    ctx.globalAlpha = Math.max(p.life, 0); ctx.fillStyle = p.colour;
    ctx.fillRect(p.x - 3, p.y - 3, 6, 6);
  }
  ctx.globalAlpha = 1;
  const blink = now < invincibleUntil && Math.floor(now / 120) % 2 === 0;
  if (!blink) {
    if (now < shieldUntil) {
      ctx.strokeStyle = "rgba(56,189,248,.9)"; ctx.lineWidth = 3;
      ctx.beginPath(); ctx.arc(player.x, player.y, player.r + 9, 0, 7);
      ctx.stroke(); ctx.lineWidth = 1;
    }
    ctx.fillStyle = "#a3e635"; ctx.beginPath();
    ctx.arc(player.x, player.y, player.r, 0, 7); ctx.fill();
    ctx.fillStyle = "#0a0a0c";
    ctx.beginPath(); ctx.arc(player.x - 6, player.y - 4, 3.4, 0, 7);
    ctx.arc(player.x + 6, player.y - 4, 3.4, 0, 7); ctx.fill();
  }
  if (now < slowUntil) {
    ctx.fillStyle = "rgba(56,189,248,.10)"; ctx.fillRect(0, 0, W, H);
  }
}
function frame(now) {
  const dt = Math.min((now - (lastTime || now)) / 1000, 0.05);
  lastTime = now;
  if (state === "playing") update(dt, now);
  if (player) draw(now);
  requestAnimationFrame(frame);
}

// ------------------------------------------------------------------- input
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
    state = "paused"; stopMusic();
    showOverlay("إيقاف مؤقت", "خد نفسك، اللعبة مستنياك.", "كمّل");
  } else if (state === "paused") startGame();
}
document.addEventListener("visibilitychange", () => {
  if (document.hidden && state === "playing") togglePause();
});
$("start").addEventListener("click", startGame);
$("pause").addEventListener("click", togglePause);
$("restart").addEventListener("click", () => { state = "ready"; startGame(); });
$("sound").addEventListener("click", () => {
  soundOn = !soundOn;
  $("sound").textContent = soundOn ? "المؤثرات: شغالة" : "المؤثرات: مقفولة";
});
$("music").addEventListener("click", () => {
  musicOn = !musicOn;
  $("music").textContent = musicOn ? "الموسيقى: شغالة" : "الموسيقى: مقفولة";
  if (musicOn && state === "playing") startMusic(); else stopMusic();
});
reset();
renderTopScores();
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
    # Personalise the launcher label with the requested title (XML-escaped).
    manifest = "app/src/main/AndroidManifest.xml"
    if manifest in files:
        files[manifest] = re.sub(
            r'android:label="[^"]*"',
            f'android:label="{html.escape(title[:40], quote=True)}"',
            files[manifest], count=1)
    files["README.md"] = (
        f"# {title}\n\n{spec or 'لعبة أندرويد أصلية (Java) من قالب X Ai.'}\n\n"
        "## المزايا\n\n" + "\n".join(f"- {f}" for f in FEATURES["android-game"])
        + "\n\n" + files.get("README.md", "")
        + "\nملحوظة صريحة: ده كود مشروع أندرويد كامل، لكن بناء APK محتاج "
          "Android SDK/Gradle على جهاز بناء؛ السيرفر ده مش بيبني APK.\n")
    return files


def _android_app_files(slug: str, title: str, spec: str) -> dict[str, str]:
    """A native Android task app (Java, programmatic UI, no libraries).

    Generated per project: the package and launcher label carry the slug and
    title, so two delivered apps install side by side instead of colliding.
    """
    pkg_tail = re.sub(r"[^a-z0-9]", "", slug.lower()) or "app"
    if pkg_tail[0].isdigit():
        pkg_tail = "a" + pkg_tail
    package = f"com.xai.{pkg_tail}"
    java_path = f"app/src/main/java/com/xai/{pkg_tail}/MainActivity.java"
    label = html.escape(title[:40], quote=True)
    java = '''package __PACKAGE__;

import android.app.Activity;
import android.content.SharedPreferences;
import android.graphics.Color;
import android.os.Bundle;
import android.text.Editable;
import android.text.TextWatcher;
import android.view.View;
import android.widget.ArrayAdapter;
import android.widget.Button;
import android.widget.EditText;
import android.widget.LinearLayout;
import android.widget.ListView;
import android.widget.TextView;
import android.widget.Toast;

import java.util.ArrayList;
import java.util.List;

/**
 * __TITLE__ — native Android task app generated by X Ai.
 * Add / complete / delete / search tasks with priorities and stats;
 * everything persists in SharedPreferences. No libraries, no network.
 * An installable APK needs the Android SDK / Gradle to build.
 */
public class MainActivity extends Activity {
    private static final String[] PRIORITIES = {"عادية", "مهمة", "بسيطة"};

    static class Task {
        String title;
        boolean done;
        int priority; // index into PRIORITIES

        Task(String title, boolean done, int priority) {
            this.title = title;
            this.done = done;
            this.priority = priority;
        }

        String label() {
            return (done ? "☑ " : "☐ ") + title + "  ·  " + PRIORITIES[priority];
        }
    }

    private final List<Task> tasks = new ArrayList<>();
    private final List<String> rows = new ArrayList<>();
    private ArrayAdapter<String> adapter;
    private TextView stats;
    private EditText input;
    private EditText search;
    private Button priorityButton;
    private int nextPriority = 0;
    private SharedPreferences prefs;

    @Override protected void onCreate(Bundle state) {
        super.onCreate(state);
        prefs = getSharedPreferences("xai-tasks", MODE_PRIVATE);
        load();

        LinearLayout root = new LinearLayout(this);
        root.setOrientation(LinearLayout.VERTICAL);
        root.setPadding(36, 36, 36, 36);
        root.setBackgroundColor(Color.rgb(10, 10, 12));

        TextView heading = new TextView(this);
        heading.setText("__TITLE__");
        heading.setTextColor(Color.rgb(163, 230, 53));
        heading.setTextSize(28f);
        root.addView(heading);

        stats = new TextView(this);
        stats.setTextColor(Color.rgb(220, 220, 230));
        stats.setTextSize(16f);
        root.addView(stats);

        LinearLayout addRow = new LinearLayout(this);
        addRow.setOrientation(LinearLayout.HORIZONTAL);
        input = new EditText(this);
        input.setHint("مهمة جديدة…");
        input.setTextColor(Color.WHITE);
        input.setHintTextColor(Color.GRAY);
        input.setLayoutParams(new LinearLayout.LayoutParams(
                0, LinearLayout.LayoutParams.WRAP_CONTENT, 1f));
        addRow.addView(input);
        priorityButton = new Button(this);
        priorityButton.setText(PRIORITIES[nextPriority]);
        priorityButton.setOnClickListener(v -> {
            nextPriority = (nextPriority + 1) % PRIORITIES.length;
            priorityButton.setText(PRIORITIES[nextPriority]);
        });
        addRow.addView(priorityButton);
        Button add = new Button(this);
        add.setText("ضيف");
        add.setOnClickListener(v -> addTask());
        addRow.addView(add);
        root.addView(addRow);

        search = new EditText(this);
        search.setHint("دوّر في المهام…");
        search.setTextColor(Color.WHITE);
        search.setHintTextColor(Color.GRAY);
        search.addTextChangedListener(new TextWatcher() {
            @Override public void beforeTextChanged(CharSequence s, int a,
                    int b, int c) { }
            @Override public void onTextChanged(CharSequence s, int a,
                    int b, int c) { refresh(); }
            @Override public void afterTextChanged(Editable s) { }
        });
        root.addView(search);

        ListView list = new ListView(this);
        adapter = new ArrayAdapter<>(this,
                android.R.layout.simple_list_item_1, rows);
        list.setAdapter(adapter);
        list.setOnItemClickListener((parent, view, position, id) -> {
            Task task = visibleTasks().get(position);
            task.done = !task.done;
            save();
            refresh();
        });
        list.setOnItemLongClickListener((parent, view, position, id) -> {
            Task task = visibleTasks().get(position);
            tasks.remove(task);
            save();
            refresh();
            Toast.makeText(this, "اتحذفت: " + task.title,
                    Toast.LENGTH_SHORT).show();
            return true;
        });
        root.addView(list, new LinearLayout.LayoutParams(
                LinearLayout.LayoutParams.MATCH_PARENT, 0, 1f));

        TextView hint = new TextView(this);
        hint.setText("دوس على المهمة لإنجازها · دوس مطوّلًا لحذفها");
        hint.setTextColor(Color.GRAY);
        root.addView(hint);

        setContentView(root);
        refresh();
    }

    private List<Task> visibleTasks() {
        String query = search == null ? ""
                : search.getText().toString().trim();
        List<Task> visible = new ArrayList<>();
        for (Task task : tasks) {
            if (query.isEmpty() || task.title.contains(query)) {
                visible.add(task);
            }
        }
        return visible;
    }

    private void addTask() {
        String title = input.getText().toString().trim();
        if (title.isEmpty()) {
            Toast.makeText(this, "اكتب المهمة الأول", Toast.LENGTH_SHORT).show();
            return;
        }
        tasks.add(0, new Task(title, false, nextPriority));
        input.setText("");
        save();
        refresh();
    }

    private void refresh() {
        rows.clear();
        for (Task task : visibleTasks()) rows.add(task.label());
        if (adapter != null) adapter.notifyDataSetChanged();
        int done = 0;
        for (Task task : tasks) if (task.done) done++;
        stats.setText("الكل " + tasks.size() + " · خلص " + done
                + " · مفتوح " + (tasks.size() - done));
    }

    // Persistence: one line per task, "done|priority|title" with the title
    // escaped, so no JSON library is needed and data survives restarts.
    private void save() {
        StringBuilder out = new StringBuilder();
        for (Task task : tasks) {
            out.append(task.done ? '1' : '0').append('|')
                    .append(task.priority).append('|')
                    .append(task.title.replace("\\\\", "\\\\\\\\")
                            .replace("\\n", "\\\\n"))
                    .append('\\n');
        }
        prefs.edit().putString("tasks", out.toString()).apply();
    }

    private void load() {
        String raw = prefs.getString("tasks", "");
        if (raw == null || raw.isEmpty()) return;
        for (String line : raw.split("\\n")) {
            String[] parts = line.split("\\\\|", 3);
            if (parts.length == 3) {
                int priority = 0;
                try {
                    priority = Math.max(0, Math.min(
                            Integer.parseInt(parts[1]), PRIORITIES.length - 1));
                } catch (NumberFormatException ignored) { }
                tasks.add(new Task(
                        parts[2].replace("\\\\n", "\\n")
                                .replace("\\\\\\\\", "\\\\"),
                        "1".equals(parts[0]), priority));
            }
        }
    }
}
'''.replace("__PACKAGE__", package).replace(
        "__TITLE__", title.replace('"', "'").replace("\\", " ")[:60])
    return {
        "README.md": (
            f"# {title}\n\n{spec or 'تطبيق مهام أندرويد أصلي (Java) من X Ai.'}\n\n"
            "## المزايا\n\n" + "\n".join(f"- {f}" for f in FEATURES["android-app"]) +
            "\n\n## البناء\n\nافتح المجلد في Android Studio وابنِ `assembleDebug`، "
            "أو ارفعه على GitHub وشغّل workflow بناء APK. "
            f"اسم الحزمة `{package}` فبيتثبّت جنب أي تطبيق تاني من غير تعارض.\n\n"
            "ملحوظة صريحة: ده كود مشروع أندرويد كامل، لكن بناء APK محتاج "
            "Android SDK/Gradle على جهاز بناء؛ السيرفر ده مش بيبني APK.\n"
            "اتعمل واتختبر (فحص بنية ومانيفست) بواسطة X Ai.\n"),
        "settings.gradle": (
            "pluginManagement { repositories { google(); mavenCentral(); "
            "gradlePluginPortal() } }\n"
            "dependencyResolutionManagement { repositories { google(); "
            "mavenCentral() } }\n"
            f'rootProject.name = "{slug}"\ninclude ":app"\n'),
        "build.gradle": ('plugins { id "com.android.application" '
                         'version "8.5.2" apply false }\n'),
        "app/build.gradle": (
            'plugins { id "com.android.application" }\n'
            "android {\n"
            f'    namespace "{package}"\n'
            "    compileSdk 34\n"
            "    defaultConfig {\n"
            f'        applicationId "{package}"\n'
            "        minSdk 24\n        targetSdk 34\n"
            '        versionCode 1\n        versionName "1.0"\n'
            "    }\n}\n"),
        "app/src/main/AndroidManifest.xml": (
            '<?xml version="1.0" encoding="utf-8"?>\n'
            '<manifest xmlns:android="http://schemas.android.com/apk/res/android">\n'
            f'    <application android:label="{label}" '
            'android:theme="@android:style/Theme.Material.NoActionBar">\n'
            '        <activity android:name=".MainActivity" android:exported="true">\n'
            "            <intent-filter>\n"
            '                <action android:name="android.intent.action.MAIN" />\n'
            '                <category android:name="android.intent.category.LAUNCHER" />\n'
            "            </intent-filter>\n"
            "        </activity>\n    </application>\n</manifest>\n"),
        java_path: java,
    }


def _company_files(slug: str, title: str, spec: str) -> dict[str, str]:
    """Company-scale layout: layered package, API surface, reports, CI, docs."""
    files = _python_files(slug, title, spec)
    pkg = re.sub(r"[^a-z0-9_]", "_", slug.lower())
    if pkg[0].isdigit():
        pkg = "app_" + pkg
    files[f"{pkg}/api.py"] = f'''"""HTTP-free API surface: plain dict in/out, testable anywhere.

Actions: add, list, search, complete, delete, overdue, stats, export.
Every failure is a plain {{"ok": False, "error": ...}} dict, never a raise
across the boundary, so an HTTP/CLI/chat adapter can wrap this directly.
"""
from {pkg}.service import TaskService
from {pkg}.storage import JsonStore


def handle(action: str, payload: dict | None = None,
           store_path: str = "tasks.json") -> dict:
    svc = TaskService(JsonStore(store_path))
    payload = payload or {{}}
    try:
        if action == "add":
            task = svc.add(payload["title"],
                           payload.get("priority", "normal"),
                           payload.get("category", "عام"),
                           payload.get("due", ""))
            return {{"ok": True, "task": task.to_dict()}}
        if action == "list":
            rows = svc.filter(only_open=bool(payload.get("only_open")),
                              priority=payload.get("priority"),
                              category=payload.get("category"))
            return {{"ok": True, "tasks": [t.to_dict() for t in rows]}}
        if action == "search":
            return {{"ok": True,
                     "tasks": [t.to_dict() for t in svc.search(payload.get("query", ""))]}}
        if action == "complete":
            return {{"ok": True, "task": svc.complete(int(payload["id"])).to_dict()}}
        if action == "delete":
            return {{"ok": True, "task": svc.delete(int(payload["id"])).to_dict()}}
        if action == "overdue":
            return {{"ok": True, "tasks": [t.to_dict() for t in svc.overdue()]}}
        if action == "stats":
            return {{"ok": True, "stats": svc.stats()}}
        if action == "export":
            fmt = payload.get("format", "json")
            text = {{"json": svc.export_json, "csv": svc.export_csv,
                     "md": svc.export_markdown}}.get(fmt)
            if text is None:
                return {{"ok": False, "error": f"unknown format: {{fmt}}"}}
            return {{"ok": True, "format": fmt, "content": text()}}
    except (KeyError, ValueError, TypeError) as exc:
        return {{"ok": False, "error": str(exc)}}
    return {{"ok": False, "error": f"unknown action: {{action}}"}}
'''
    files[f"{pkg}/reports.py"] = f'''"""Reports over the task service: text summary and a Markdown report."""
from {pkg}.analytics import summary_text


def summary(svc) -> str:
    return summary_text(svc)


def markdown_report(svc) -> str:
    stats = svc.stats()
    lines = ["# تقرير المهام", "", summary_text(svc), "",
             f"- متأخر: {{stats['overdue']}}",
             f"- نسبة الإنجاز: {{int(stats['completion_rate'] * 100)}}٪",
             "", "## المهام", ""]
    lines.append(svc.export_markdown().split("\\n", 2)[-1])
    return "\\n".join(lines)
'''
    files["tests/test_api.py"] = f'''import tempfile
import unittest
from pathlib import Path

from {pkg}.api import handle
from {pkg}.reports import markdown_report, summary
from {pkg}.service import TaskService as _Service
from {pkg}.storage import JsonStore


class ApiTest(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.store = str(Path(self.dir.name) / "t.json")

    def tearDown(self):
        self.dir.cleanup()

    def test_full_api_flow(self):
        added = handle("add", {{"title": "مهمة", "category": "شغل",
                                "priority": "high", "due": "2020-01-01"}},
                       self.store)
        self.assertTrue(added["ok"], added)
        task_id = added["task"]["id"]
        self.assertEqual(len(handle("list", {{}}, self.store)["tasks"]), 1)
        self.assertEqual(len(handle("search", {{"query": "مهم"}}, self.store)["tasks"]), 1)
        self.assertEqual(len(handle("overdue", {{}}, self.store)["tasks"]), 1)
        self.assertIn("مهمة", handle("export", {{"format": "csv"}}, self.store)["content"])
        self.assertTrue(handle("complete", {{"id": task_id}}, self.store)["ok"])
        self.assertEqual(handle("stats", {{}}, self.store)["stats"]["done"], 1)
        self.assertTrue(handle("delete", {{"id": task_id}}, self.store)["ok"])
        self.assertFalse(handle("nope", {{}}, self.store)["ok"])
        self.assertFalse(handle("add", {{"title": "  "}}, self.store)["ok"])

    def test_reports(self):
        svc = _Service(JsonStore(self.store))
        svc.add("تقرير")
        self.assertIn("الكل 1", summary(svc))
        self.assertIn("# تقرير المهام", markdown_report(svc))


if __name__ == "__main__":
    unittest.main()
'''
    files["docs/ARCHITECTURE.md"] = (
        f"# Architecture — {title}\n\n"
        "Layers: models → storage → service → analytics/exporters → api/cli → reports.\n\n"
        "- `models.py` plain dataclass, serialisable, overdue logic.\n"
        "- `storage.py` atomic JSON persistence behind one class.\n"
        "- `service.py` all business rules and validation.\n"
        "- `api.py` dict-in/dict-out surface; errors are values, not raises.\n"
        "- `cli.py` argparse front-end over the same service.\n"
        "Tests cover service, CLI, API and reports and run before delivery.\n")
    files["docs/REVIEW.md"] = (
        "# Self-review\n\n- Layered package, no global state.\n"
        "- Storage isolated behind JsonStore; writes are atomic.\n"
        "- API returns plain dicts and never raises across the boundary.\n"
        "- Input validated in the service (titles, priorities, ISO dates).\n"
        "- Tests run before delivery; failures block the ZIP.\n"
        "- Known limit: single-user local JSON store, not a shared database.\n")
    files[".github/workflows/ci.yml"] = (
        "name: ci\non: [push, pull_request]\njobs:\n  test:\n"
        "    runs-on: ubuntu-latest\n    steps:\n"
        "      - uses: actions/checkout@v4\n"
        "      - uses: actions/setup-python@v5\n"
        "        with: {python-version: '3.12'}\n"
        "      - run: python -m unittest discover -s tests -v\n")
    files["CHANGELOG.md"] = (
        "# Changelog\n\n## 2.0.0\n- Categories, due dates, overdue, analytics,\n"
        "  JSON/CSV/Markdown export, full API surface, reports.\n\n"
        "## 1.0.0\n- Initial company-scale build by X Ai.\n")
    files["README.md"] = files["README.md"].replace(
        "اتعمل واتختبر بواسطة X Ai.",
        "نسخة شركة: سطح API وتقارير ووثائق معمارية وCI في `.github/workflows/ci.yml`.\n"
        "اتعمل واتختبر بواسطة X Ai.")
    return files


def _files_for(slug: str, kind: str, spec: str) -> tuple[str, dict[str, str]]:
    if kind not in KINDS:
        raise ToolError(f"kind must be one of {list(KINDS)}")
    title = _title(slug, spec)
    builder = {"python-app": _python_files, "web-app": _web_files,
               "game": _game_files, "android-game": _android_files,
               "android-app": _android_app_files,
               "company-app": _company_files}[kind]
    return title, builder(slug, title, (spec or "").strip()[:500])


# -------------------------------------------------------------------- verify
def _check(name: str, ok: bool, detail: str = "") -> dict:
    return {"name": name, "ok": bool(ok), "detail": detail[:400]}


def _verify_folder(folder: Path) -> dict:
    checks: list[dict] = []
    if not folder.is_dir():
        return {"ok": False, "checks": [_check("folder", False, "missing")],
                "failures": ["folder missing"], "checks_passed": 0,
                "checks_total": 1}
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
            ran = re.search(r"Ran (\d+) tests?", proc.stderr or "")
            checks.append(_check(
                "python-tests", proc.returncode == 0,
                f"{ran.group(1)} tests ran; " + (tail[-1] if tail else "")
                if ran else (tail[-1] if tail else "")))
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
        checks.append(_check(
            f"html-shell:{path.relative_to(folder)}",
            "<title>" in text and 'name="viewport"' in text
            and 'lang="ar"' in text and 'dir="rtl"' in text,
            "عنوان + viewport + عربي RTL"))
        if "<canvas" in text:
            js = " ".join(p.read_text(encoding="utf-8", errors="replace")
                          for p in files if p.suffix == ".js")
            hooks = ("requestAnimationFrame", "addEventListener", "score")
            checks.append(_check("game-playable",
                                 all(h in js for h in hooks)
                                 and 'id="start"' in text,
                                 "loop + input + score + start button"))
    js_all = " ".join(p.read_text(encoding="utf-8", errors="replace")
                      for p in files if p.suffix == ".js")
    if js_all:
        checks.append(_check(
            "js-safety",
            "eval(" not in js_all and "document.write" not in js_all,
            "من غير eval/document.write"))
    manifest_path = folder / "app/src/main/AndroidManifest.xml"
    if manifest_path.is_file():
        import xml.etree.ElementTree as _ET2
        java = [p for p in files if p.suffix == ".java"]
        java_text = " ".join(p.read_text(encoding="utf-8", errors="replace")
                             for p in java)
        try:
            _ET2.fromstring(manifest_path.read_text(encoding="utf-8"))
            manifest_ok = True
        except _ET2.ParseError:
            manifest_ok = False
        package_ok = True
        for path in java:
            match = re.search(r"^package\s+([\w.]+);",
                              path.read_text(encoding="utf-8",
                                             errors="replace"), re.M)
            if match and not str(path.parent).replace(os.sep, "/").endswith(
                    match.group(1).replace(".", "/")):
                package_ok = False
        checks.append(_check(
            "android-project",
            bool(java) and manifest_ok and package_ok
            and (folder / "app/build.gradle").is_file()
            and (folder / "settings.gradle").is_file()
            and all(text.count("{") == text.count("}")
                    for text in (p.read_text(encoding="utf-8",
                                             errors="replace")
                                 for p in java)),
            f"{len(java)} Java files; manifest+package+gradle checked; "
            "APK needs Android SDK"))
        if "GameView" in java_text:
            checks.append(_check(
                "android-game-features",
                all(hook in java_text for hook in
                    ("score", "level", "lives", "SharedPreferences",
                     "ToneGenerator", "onTouchEvent", "onDraw")),
                "مراحل ونقاط وقلوب وحفظ وصوت ولمس ورسم"))
        if "ListView" in java_text:
            checks.append(_check(
                "android-app-features",
                all(hook in java_text for hook in
                    ("ListView", "SharedPreferences", "setOnItemClickListener",
                     "setOnItemLongClickListener", "TextWatcher")),
                "قائمة وإنجاز وحذف مطوّل وبحث وحفظ دائم"))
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
    names = {p.name for p in files}
    if (folder / "index.html").is_file() and "canvas" not in \
            (folder / "index.html").read_text(encoding="utf-8", errors="replace"):
        hooks = ["localStorage", "addEventListener", "render"]
        detail = "حفظ محلي + تفاعل + إعادة رسم"
        if "sw.js" in names:  # our richer web template: hold it to its spec
            hooks += ["serviceWorker", "FileReader", "undo", "applyTheme",
                      "visibleTasks"]
            detail += " + PWA دون اتصال + استيراد + تراجع + ثيم + ترتيب/فلترة"
        checks.append(_check("web-app-features",
                             all(hook in js_text for hook in hooks), detail))
    if "game.js" in names:
        hooks = ["requestAnimationFrame", "pointermove", "localStorage",
                 "lives", "level", "togglePause"]
        detail = "حلقة لعب + لمس + حفظ الأعلى + قلوب ومستويات وإيقاف"
        if "levels.js" in names:  # our richer game template
            hooks += ["GAME_LEVELS", "powerup", "difficulty", "startMusic",
                      "topScores", "combo", "visibilitychange"]
            detail += " + مراحل بثيمات + قوى + صعوبة + موسيقى + أعلى نتائج"
        checks.append(_check("game-features",
                             all(hook in js_text for hook in hooks), detail))
    failures = [c["name"] for c in checks if not c["ok"]]
    return {"ok": not failures, "checks": checks, "failures": failures,
            "checks_passed": sum(1 for c in checks if c["ok"]),
            "checks_total": len(checks)}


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
    # Self-verify the archive we are about to hand over: reopen it and check
    # every entry's CRC before claiming the ZIP is ready to download.
    with zipfile.ZipFile(target) as archive:
        bad = archive.testzip()
        listed = archive.namelist()
    if bad is not None or listed != names:
        target.unlink(missing_ok=True)
        raise ToolError(f"zip self-check failed on {bad or 'entry list'}; "
                        "no broken ZIP was delivered")
    digest = hashlib.sha256(target.read_bytes()).hexdigest()
    return {"zip": str(target.relative_to(workspace_root())).replace(os.sep, "/"),
            "zip_files": names, "zip_count": len(names),
            "zip_bytes": target.stat().st_size, "zip_sha256": digest,
            "zip_verified": True}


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
            "features": FEATURES[kind],
            "files": sorted(f"{slug}/{rel}" for rel in files),
            "file_count": len(files),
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
             "android-game": "app/src/main/AndroidManifest.xml",
             "android-app": "app/src/main/AndroidManifest.xml"}[kind]
    run = {"python-app": f"python3 {slug}/main.py list",
           "company-app": f"python3 {slug}/main.py list",
           "web-app": f"افتح {slug}/index.html في المتصفح",
           "game": f"افتح {slug}/index.html والعب",
           "android-game": "ابنِ بـAndroid Studio/Gradle (APK محتاج SDK)",
           "android-app": "ابنِ بـAndroid Studio/Gradle (APK محتاج SDK)"}[kind]
    output = {
        "folder": slug, "kind": kind, "title": title, "spec": (spec or "")[:500],
        "plan": _plan(kind), "stages": stages, "features": FEATURES[kind],
        "files": sorted(f"{slug}/{rel}" for rel in files),
        "count": len(files),
        "total_bytes": sum(len(body.encode()) for body in files.values()),
        "tests": {"ok": True, "checks": result["checks"],
                  "checks_passed": result["checks_passed"],
                  "checks_total": result["checks_total"]},
        "quality": {"checks_passed": result["checks_passed"],
                    "checks_total": result["checks_total"],
                    "repairs": len(repairs), "verified_before_zip": True},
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
                      "وإصلاح وتسليم ZIP (بايثون/ويب PWA/لعبة بمراحل وقوى/"
                      "تطبيق أو لعبة أندرويد/نسخة شركة)."),
         params={"name": "اسم المشروع", "kind": "python-app أو web-app أو game أو android-game أو android-app أو company-app",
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
