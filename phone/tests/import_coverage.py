"""Which stdlib modules the app actually imports, and whether any were trimmed.

Trimming the interpreter is only honest if it is measured. This imports the real
application exactly as the phone does, then reports every loaded module whose file
lives under a directory the build drops. An empty "trimmed" list is the proof that
nothing removed was ever needed.

    python3 phone/tests/import_coverage.py --deps /path/to/deps
"""

from __future__ import annotations

import argparse
import os
import sys

TRIMMED = ("test", "tests", "idlelib", "tkinter", "ensurepip", "lib2to3",
           "turtledemo", "pydoc_data", "venv")


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--deps", default="")
    parser.add_argument("--profile", default="")
    args = parser.parse_args()

    repo = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
    profile = args.profile or os.path.join(repo, "phone", "profile")
    for entry in (repo, profile, os.path.join(profile, "shims")):
        sys.path.insert(0, entry)
    if args.deps:
        sys.path.insert(0, args.deps)

    os.environ.setdefault("DATABASE_PATH", "/tmp/coverage/youssef_ai.db")
    os.environ.setdefault("WORKSPACE_DIR", "/tmp/coverage/workspace")
    os.environ.setdefault("AI_PROVIDER", "ollama")
    os.environ.setdefault("OLLAMA_BASE_URL", "http://on-device.invalid")
    os.environ.setdefault("OLLAMA_ENABLED", "1")
    os.environ.setdefault("ISOLATE_STATE_CHANGING_TOOLS", "0")
    os.makedirs("/tmp/coverage", exist_ok=True)

    import app.main  # noqa: F401 - the import is the test
    import uvicorn  # noqa: F401

    stdlib = os.path.dirname(os.__file__)
    trimmed = []
    for name, module in sorted(sys.modules.items()):
        path = getattr(module, "__file__", "") or ""
        if not path.startswith(stdlib):
            continue
        relative = os.path.relpath(path, stdlib).replace("\\", "/")
        head = relative.split("/", 1)[0]
        if head in TRIMMED or relative.startswith("lib-dynload/_test") or relative.startswith("lib-dynload/xxlimited"):
            trimmed.append(relative)
    print("modules loaded from the stdlib:", sum(
        1 for m in sys.modules.values() if (getattr(m, "__file__", "") or "").startswith(stdlib)))
    print("trimmed paths that were actually needed:", trimmed or "none")
    return 0 if not trimmed else 1


if __name__ == "__main__":
    raise SystemExit(main())
