"""Memory as agent tools: recall is free, saving needs approval.

Chat already retrieves relevant memories, but the agent could not: a goal
could not ask what was remembered, and could not deliberately remember a
fact for later. These two tools close that loop through the same executor
and approval gate as every other tool.

- memory_search is read-only and runs at once.
- memory_save changes the owner's long-term memory, so it is
  destructive-tier: a human approves the exact text before it is stored.
  Near-duplicates are not stored twice; the existing memory is reported.
"""

from ..memory import add_memory, search_memories
from .base import SANDBOX_NONE, TIER_DESTRUCTIVE, TIER_READ_ONLY, Tool, ToolError

MAX_MEMORY_CHARS = 4000


def search_memory(query: str, limit: int = 5) -> dict:
    text = (query or "").strip()
    if not text:
        raise ToolError("query is required")
    cap = max(1, min(int(limit or 5), 20))
    found = search_memories(text, limit=cap)
    return {
        "query": text,
        "engine": found.get("engine"),
        "count": found.get("count", 0),
        "results": [
            {"id": item.get("id"), "content": item.get("content"),
             "kind": item.get("kind"), "created_at": item.get("created_at")}
            for item in found.get("results", [])
        ],
    }


def save_memory(content: str, tags: str = "") -> dict:
    text = (content or "").strip()
    if not text:
        raise ToolError("content is required")
    if len(text) > MAX_MEMORY_CHARS:
        raise ToolError(f"a memory is at most {MAX_MEMORY_CHARS} characters")
    result = add_memory(text, kind="note", tags=(tags or "").strip())
    return {
        "saved": bool(result.get("saved")),
        "id": result.get("id"),
        "duplicate_of": result.get("duplicate_of"),
        "reason": result.get("reason"),
        "content": text,
    }


def preview_save(content: str, tags: str = "") -> dict:
    text = (content or "").strip()
    return {
        "action": "store this text in long-term memory",
        "content": text,
        "characters": len(text),
        "tags": (tags or "").strip(),
    }


MEMORY_TOOLS = [
    Tool(
        name="memory_search",
        description="ابحث في ذاكرة يوسف طويلة المدى وارجع بالنتائج المرتبة.",
        params={"query": "كلمات البحث", "limit": "أقصى عدد نتائج (١ إلى ٢٠، افتراضي ٥)"},
        func=search_memory,
        tier=TIER_READ_ONLY,
        sandbox=SANDBOX_NONE,
        timeout=10,
    ),
    Tool(
        name="memory_save",
        description="احفظ نصًا في الذاكرة طويلة المدى بعد موافقة بشرية على النص نفسه.",
        params={"content": "النص المطلوب حفظه", "tags": "وسوم اختيارية مفصولة بمسافات"},
        func=save_memory,
        tier=TIER_DESTRUCTIVE,
        sandbox=SANDBOX_NONE,
        timeout=10,
        dry_run=preview_save,
    ),
]
