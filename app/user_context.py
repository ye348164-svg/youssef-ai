"""What the agent knows about its user: facts, preferences, decisions, projects.

This is the second layer of the prompt and it is deliberately separate from
lessons. A lesson is about how the agent should behave after a mistake; this is
about the person it works for. They have different writers, different trust and
different lifecycles:

* a user-context item comes from the user, or from something the user asked to
  be remembered, and it is the user's to read, edit and delete;
* a lesson comes from a failure and is the agent's to propose, promote and
  retire.

Both are stored in the ``memories`` table, which already has the edit, delete
and FTS5 search the rest of the app uses. This module only adds the closed set of
kinds, a size-bounded render for the prompt, and the guarantee that a context
item can never be read as a permission (see ``app/agent/policy.py``, which reads
neither of these tables).
"""

from . import memory

# The closed set. "note" stays because memory written before this module existed
# uses it; the rest name what the user told the agent.
KINDS = ("fact", "preference", "decision", "project", "note")
DEFAULT_KIND = "fact"
MAX_ITEM_CHARS = 240
# How many candidates a render looks at before the character cap trims them.
CANDIDATES = 8


class ContextKindError(ValueError):
    """A kind that is not in the closed set."""


def _clean_kind(kind: str | None) -> str:
    value = (kind or DEFAULT_KIND).strip().lower()
    if value not in KINDS:
        raise ContextKindError(f"unknown context kind: {value}")
    return value


def remember(content: str, kind: str = DEFAULT_KIND, tags: str = "") -> dict:
    """Store one thing about the user. A near-duplicate is refused, not doubled."""
    return memory.add_memory(content, kind=_clean_kind(kind), tags=tags)


def edit(item_id: int, content: str | None = None, kind: str | None = None, tags: str | None = None):
    """Change an item in place. The user owns these rows."""
    return memory.edit_memory(item_id, content=content, kind=_clean_kind(kind) if kind else None, tags=tags)


def forget(item_id: int) -> bool:
    """Delete an item for good. It stops appearing in the prompt immediately."""
    return memory.delete_memory(item_id)


def items(kind: str | None = None, limit: int = 100) -> list[dict]:
    """Everything the agent believes about the user, newest first."""
    if kind is not None:
        kind = _clean_kind(kind)
    rows = memory.recent_memories(limit=max(1, min(int(limit or 100), 500)), kind=kind)
    return [{k: row.get(k) for k in ("id", "content", "kind", "tags", "created_at", "updated_at")} for row in rows]


def _line(row: dict) -> str:
    content = (row.get("content") or "").strip().replace("\n", " ")
    if len(content) > MAX_ITEM_CHARS:
        content = content[: MAX_ITEM_CHARS - 1].rstrip() + "…"
    return f"- [{row.get('kind') or DEFAULT_KIND}] {content}"


def render(query: str, char_cap: int) -> dict:
    """The user context worth putting in front of the model for this message.

    Relevance first: FTS5 over the user's own words, then the newest items when
    the query matches nothing. The result is cut to ``char_cap`` characters, and
    the report says how many items were dropped, so a small model never gets a
    context it cannot afford.
    """
    found = memory.search_memories(query, limit=CANDIDATES)
    rows = found.get("results") or memory.recent_memories(limit=4)
    lines: list[str] = []
    used: list[int] = []
    chars = 0
    dropped = 0
    for row in rows:
        line = _line(row)
        if chars + len(line) + 1 > char_cap:
            dropped += 1
            continue
        lines.append(line)
        used.append(int(row["id"]))
        chars += len(line) + 1
    return {
        "text": "\n".join(lines),
        "chars": chars,
        "cap": char_cap,
        "used_ids": used,
        "dropped": dropped,
        "engine": found.get("engine", "recent"),
    }


def status() -> dict:
    rows = items(limit=500)
    counts: dict[str, int] = {kind: 0 for kind in KINDS}
    for row in rows:
        kind = row.get("kind") or DEFAULT_KIND
        counts[kind] = counts.get(kind, 0) + 1
    return {"count": len(rows), "kinds": counts}
