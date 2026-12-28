"""The prompt, assembled in a fixed order, with a budget that is stated.

The model never receives a pile of everything the app knows. It receives these
sections, always in this order, each with its own character cap:

    1. base rules   - identity, hard rules, limits (versioned, pinned, fixed)
    2. Egyptian understanding - advisory interpretation hint (slang, Franco,
       spelling, technical terms, constraints, references); the original
       user turn still travels verbatim and wins over the hint
    3. user context - what the agent knows about its user, relevant to this message
    4. lessons      - advice from past mistakes, relevant to this message
    5. conversation - the trimmed history, then the current message

Why characters and why these numbers: the agent runs on a small model on a
phone. Arabic costs roughly one token per 2 characters on a small tokenizer, so
a 2,600-character system prompt is about 1,300 tokens: it prefills in about a
second on a phone CPU and leaves most of a 4k context for the conversation. A
larger prompt on a 0.5B model is slower and measurably dumber, so the caps are
enforced here, not left to the caller's good intentions. Every assembly returns
a report with each section's size, its cap and what was dropped, so the numbers
are checkable from the API instead of being folklore.

The order is fixed on purpose. Rules first, then who the user is, then what went
wrong before, then the conversation. Learned material is always in the middle,
below the rules, and marked as advisory: it can change how the agent talks, never
what it is allowed to do.
"""

from . import base_layer, egyptian, lessons, user_context

# Per-section caps, in characters.
CAPS = {
    "base": 2200,
    "egyptian_understanding": 700,
    "user_context": 700,
    "lessons": 600,
    "summary": 850,
    "history": 4000,
    "message": 2000,
}
# The system prompt (base + Egyptian hint + context + lessons) as a whole.
TOTAL_SYSTEM_CAP = 4500

ORDER = ("base", "egyptian_understanding", "user_context", "lessons",
         "summary", "conversation")

USER_HEADER = ("[[SECTION:user-context]]\n"
               "ذكريات عن المستخدم، الأحدث الأول؛ لو تعارضت فالأحدث هو الصح:")
LESSONS_HEADER = "[[SECTION:lessons|advisory-only]]"


def _cut(text: str, cap: int) -> tuple[str, bool]:
    if len(text) <= cap:
        return text, False
    return text[: max(0, cap - 1)].rstrip() + "…", True


def assemble(
    message: str,
    history: list[dict] | None = None,
    *,
    caps: dict | None = None,
    with_context: bool = True,
    with_lessons: bool = True,
    summary: str | None = None,
) -> dict:
    """Build the system prompt and the message list for one turn.

    Returns ``{"system", "messages", "report"}``. The report is what makes the
    budget provable: section sizes, caps, what was dropped, and the base layer's
    version and digest.
    """
    limits = dict(CAPS)
    limits.update(caps or {})
    text = (message or "").strip()
    # Retrieval reads the canonical Egyptian form (Franco/spelling folded,
    # code/URLs/names protected); the model still receives the original
    # user turn verbatim below.
    routing = egyptian.routing_text(text)

    sections: list[dict] = []

    base_text, base_cut = _cut(base_layer.text(), limits["base"])
    sections.append(
        {
            "name": "base",
            "chars": len(base_text),
            "cap": limits["base"],
            "dropped": 1 if base_cut else 0,
            "version": base_layer.version(),
            "sha256": base_layer.digest(),
        }
    )

    context = {"text": "", "chars": 0, "cap": limits["user_context"], "dropped": 0, "used_ids": [],
               "considered": 0, "kept": 0, "min_coverage": None}
    if with_context:
        context = user_context.render(routing, limits["user_context"])
        sections.append(
            {
                "name": "user_context",
                "chars": len(context["text"]) + (len(USER_HEADER) + 1 if context["text"] else 0),
                # The cap reported is the one that was actually applied: the
                # section budget, or the memory character cap when that is lower.
                "cap": context["cap"],
                "dropped": context["dropped"],
                "items": len(context["used_ids"]),
                # How many memories the gate looked at and how many it kept. A
                # zero here is the point, not a failure: it means nothing stored
                # was about this message.
                "considered": context.get("considered", 0),
                "kept": context.get("kept", len(context["used_ids"])),
                "min_coverage": context.get("min_coverage"),
            }
        )
    else:
        sections.append({"name": "user_context", "chars": 0, "cap": limits["user_context"],
                         "dropped": 0, "items": 0, "considered": 0, "kept": 0,
                         "min_coverage": None})

    lesson_block = {"text": "", "chars": 0, "cap": limits["lessons"], "dropped": 0, "used_ids": [],
                    "considered": 0, "kept": 0, "min_coverage": None}
    if with_lessons:
        lesson_block = lessons.render(routing, limits["lessons"])
        sections.append(
            {
                "name": "lessons",
                "chars": lesson_block["chars"],
                "cap": limits["lessons"],
                "dropped": lesson_block["dropped"],
                "items": len(lesson_block["used_ids"]),
                "ids": lesson_block["used_ids"],
                # How many lessons the search offered and how many the relevance
                # gate let through. Zero kept is a result, not a failure: it
                # means no stored lesson was about this message.
                "considered": lesson_block.get("considered", 0),
                "kept": lesson_block.get("kept", len(lesson_block["used_ids"])),
                "min_coverage": lesson_block.get("min_coverage"),
            }
        )
    else:
        sections.append({"name": "lessons", "chars": 0, "cap": limits["lessons"],
                         "dropped": 0, "items": 0, "ids": [], "considered": 0, "kept": 0,
                         "min_coverage": None})

    summary_text = ""
    if summary:
        header = ("[[SECTION:conversation-summary|sourced-facts]]\n"
                  "حقائق قالها المستخدم بنصها ومصدرها، مش استنتاجات؛ "
                  "الجديد يلغي القديم لو تعارضوا:")
        summary_text, summary_cut = _cut(header + "\n" + str(summary), limits["summary"])
        sections.append({"name": "summary", "chars": len(summary_text),
                         "cap": limits["summary"], "dropped": 1 if summary_cut else 0})
    else:
        sections.append({"name": "summary", "chars": 0, "cap": limits["summary"], "dropped": 0})

    from . import identity as _identity

    owner_note = _identity.owner_prompt_note()
    # The Egyptian hint is advisory, so it yields first when the budget is
    # tight: facts, lessons and the summary keep their room, and the hint
    # shrinks (or is dropped, reported) instead of the summary tail being
    # cut by the total-cap backstop.
    fixed_chars = (
        len(base_text) + len(owner_note)
        + (len(USER_HEADER) + 1 + len(context["text"]) if context["text"] else 0)
        + len(lesson_block["text"]) + len(summary_text)
        + 2 * 5  # section separators, upper bound
    )
    egyptian_cap = min(
        max(0, int(limits["egyptian_understanding"])),
        max(0, TOTAL_SYSTEM_CAP - fixed_chars),
    )
    analysis = egyptian.analyze(text, history)
    egyptian_text = egyptian.prompt_note(text, history, cap=egyptian_cap)
    sections.insert(1, {
        "name": "egyptian_understanding",
        "chars": len(egyptian_text),
        "cap": limits["egyptian_understanding"],
        "dropped": 1 if analysis.relevant and not egyptian_text else 0,
        "signals": list(analysis.signals),
        "intent": analysis.intent,
        "confidence": analysis.confidence,
        "protected": len(analysis.protected),
        "needs_clarification": analysis.needs_clarification,
    })

    parts = [base_text]
    if owner_note:
        parts.append(owner_note)
    if egyptian_text:
        parts.append(egyptian_text)
    if context["text"]:
        parts.append(USER_HEADER + "\n" + context["text"])
    if lesson_block["text"]:
        parts.append(lesson_block["text"])
    if summary_text:
        parts.append(summary_text)
    system = "\n\n".join(parts)
    system_cut = False
    if len(system) > TOTAL_SYSTEM_CAP:
        # The section caps already add up below the total; this is the backstop
        # for a base layer that grew. Cutting here is reported, never silent.
        system, system_cut = _cut(system, TOTAL_SYSTEM_CAP)

    # --- conversation: newest messages first, then the current one.
    # Only user/assistant turns travel: a stored role the provider does
    # not know (or a forged "system") is dropped, never forwarded. A
    # single huge message is truncated head-and-tail instead of dropped
    # whole, so recency is never sacrificed to keep smaller older turns,
    # and an exact repeat of the previous turn is sent once.
    kept: list[dict] = []
    used = 0
    dropped_history = 0
    for item in reversed(history or []):
        role = item.get("role")
        content = str(item.get("content") or "").strip()
        if role not in ("user", "assistant") or not content:
            dropped_history += 1
            continue
        if kept and kept[-1]["role"] == role and kept[-1]["content"] == content:
            dropped_history += 1
            continue
        # One message may not eat the whole window: cap it so the turns
        # around it survive too.
        room = min(limits["history"] - used - 1, 1200)
        if room < 80:
            dropped_history += 1
            continue
        if len(content) > room:
            head = max(40, room * 2 // 3)
            tail = max(20, room - head - 5)
            content = content[:head].rstrip() + " … " + content[-tail:].lstrip()
            dropped_history += 1  # part of this turn did not travel
        kept.append({"role": role, "content": content})
        used += len(content) + 1
    kept.reverse()
    current, message_cut = _cut(text, limits["message"])
    kept.append({"role": "user", "content": current})
    sections.append(
        {
            "name": "conversation",
            "chars": used + len(current),
            "cap": limits["history"] + limits["message"],
            "dropped": dropped_history + (1 if message_cut else 0),
            "messages": len(kept),
        }
    )

    report = {
        "order": list(ORDER),
        "sections": sections,
        "system_chars": len(system),
        "system_cap": TOTAL_SYSTEM_CAP,
        "system_truncated": system_cut,
        "caps": {**limits, "total_system": TOTAL_SYSTEM_CAP},
    }
    return {"system": system, "messages": kept, "report": report}


def preview(message: str, history: list[dict] | None = None) -> dict:
    """The exact prompt plus the report, for a person who wants to check it."""
    built = assemble(message, history)
    return {
        "system": built["system"],
        "messages": built["messages"],
        "report": built["report"],
        "base_version": base_layer.version(),
        "base_sha256": base_layer.digest(),
    }
