"""Long-conversation summary: sourced facts, not a model's retelling.

Only the last messages fit in the prompt. Without a summary, a fact from
message 3 is gone by message 40 and the model fills the gap by inventing.
This summary is extractive and deterministic: it keeps the user's own
fact-bearing sentences verbatim (name, preferences, decisions, numbers,
"remember" statements), each tagged with the message it came from, so a
fact in the prompt can always be traced to its source and an inference
is never dressed up as something the user said.
"""

import re

from .db import connect

KEEP_RECENT = 12
SUMMARY_EVERY = 12
MAX_FACTS = 30
MAX_FACT_CHARS = 180

_FACT_MARKERS = (
    "اسمي", "أنا اسمي", "عندي", "بحب", "بكره", "مبحبش", "عايز", "مش عايز",
    "قررت", "اتفقنا", "افتكر", "خلي بالك", "رقمي", "عنواني", "شغلي",
    "my name", "i am", "i'm", "i like", "i love", "i hate", "i want",
    "i decided", "remember", "my number", "my address", "i work",
)
_NUMBER_FACT = re.compile(r"\d+\s*(جنيه|دولار|سنة|سنين|يوم|أيام|ساعة|%|٪|كيلو|متر)")


def _fact_lines(messages: list[dict]) -> list[str]:
    facts = []
    for message in messages:
        if message.get("role") != "user":
            continue
        text = " ".join(str(message.get("content") or "").split())
        if not text:
            continue
        lowered = text.lower()
        if any(marker in lowered for marker in _FACT_MARKERS) or _NUMBER_FACT.search(text):
            facts.append(f"- [msg {message['id']}] {text[:MAX_FACT_CHARS]}")
    return facts[-MAX_FACTS:]


def refresh_summary(conversation_id: int) -> str:
    """Rebuild the summary from messages older than the recent window.

    Runs only when enough new messages arrived since the last summary, so
    the fast path stays fast. Returns the stored summary either way.
    """
    with connect() as c:
        row = c.execute(
            "SELECT summary, summary_up_to FROM conversations WHERE id=?",
            (conversation_id,),
        ).fetchone()
        if row is None:
            return ""
        total = c.execute(
            "SELECT COUNT(*) AS n, COALESCE(MAX(id),0) AS last FROM messages "
            "WHERE conversation_id=?",
            (conversation_id,),
        ).fetchone()
        if total["n"] <= KEEP_RECENT + SUMMARY_EVERY:
            return row["summary"] or ""
        if total["last"] - int(row["summary_up_to"] or 0) < SUMMARY_EVERY and row["summary"]:
            return row["summary"]
        older = c.execute(
            "SELECT id, role, content FROM messages WHERE conversation_id=? "
            "ORDER BY id DESC LIMIT -1 OFFSET ?",
            (conversation_id, KEEP_RECENT),
        ).fetchall()
        older = [dict(r) for r in reversed(older)]
        facts = _fact_lines(older)
        summary = "\n".join(facts)
        c.execute(
            "UPDATE conversations SET summary=?, summary_up_to=? WHERE id=?",
            (summary, total["last"], conversation_id),
        )
    return summary


def summary_for(conversation_id: int | None) -> str:
    if conversation_id is None:
        return ""
    return refresh_summary(conversation_id)
