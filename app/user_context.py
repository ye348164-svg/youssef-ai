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

from . import config, memory
from .relevance import normalize

# A personal question («رشح لي حاجة على ذوقي», «إيه أقرب مكان ليا؟») needs
# the saved profile even when it shares no content word with the fact
# rows — the coverage gate alone dropped «ساكن في حدايق حلوان» from
# «أنا ساكن فين وبحب لون إيه؟» (1 of 3 words). An unrelated question
# still gets no profile: it is the user's data, sent only when relevant.
_PERSONAL_MARKERS = tuple(normalize(w) for w in (
    "أنا", "فاكر", "عني", "ذوقي", "ليا", "ليّا", "عندي", "اسمي", "ساكن",
    "عايش", "بحب", "مبحبش", "المفضل", "لوني", "عمري", "منطقتي", "قريب مني",
    "يناسبني", "هوايتي", "مدرستي", "جامعتي", "شغلي", "عنواني", "منين",
    "about me", "my favourite", "my favorite", "i like", "where i live"))

# The closed set. "note" stays because memory written before this module existed
# uses it; the rest name what the user told the agent.
KINDS = ("fact", "preference", "decision", "project", "note")
DEFAULT_KIND = "fact"
MAX_ITEM_CHARS = 240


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

    Only memories that actually bear on the message reach the prompt: retrieval
    is gated on content words and on a coverage floor (memory.find_relevant),
    so a question about the capital of Japan gets no memory section at all
    rather than the newest four rows. An empty section is correct; an unrelated
    one changes the answer.

    The block is cut to ``char_cap`` characters and to config.MEMORY_MAX_CHARS,
    whichever is smaller, and the report says how many memories were considered
    and how many were kept, so the gate is checkable from the API.
    """
    cap = min(max(0, int(char_cap)), config.MEMORY_MAX_CHARS)
    found = memory.find_relevant(query)
    rows = list(found["results"])
    folded = normalize(query)
    tokens = set(folded.split()) | {w[1:] for w in folded.split()
                                     if len(w) > 3 and w[0] in "وف"}
    if any(marker in tokens or (" " in marker and marker in folded)
           for marker in _PERSONAL_MARKERS):
        # Saved profile facts first (newest first), then relevant rows
        # that are not already there. Bounded: at most 8 profile rows.
        profile = memory.auto_facts(limit=8)
        known = {row["id"] for row in profile}
        rows = profile + [row for row in rows if row["id"] not in known]
    lines: list[str] = []
    used: list[int] = []
    chars = 0
    dropped = 0
    for row in rows:
        line = _line(row)
        if chars + len(line) + 1 > cap:
            dropped += 1
            continue
        lines.append(line)
        used.append(int(row["id"]))
        chars += len(line) + 1
    return {
        "text": "\n".join(lines),
        "chars": chars,
        "cap": cap,
        "used_ids": used,
        "dropped": dropped,
        "considered": found["considered"],
        "kept": len(used),
        "min_coverage": found["min_coverage"],
        "engine": found["engine"],
    }


def status() -> dict:
    rows = items(limit=500)
    counts: dict[str, int] = {kind: 0 for kind in KINDS}
    for row in rows:
        kind = row.get("kind") or DEFAULT_KIND
        counts[kind] = counts.get(kind, 0) + 1
    return {"count": len(rows), "kinds": counts}
