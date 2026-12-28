"""Long-conversation summary: sourced facts, not a model's retelling.

Only the last messages fit in the prompt. Without a summary, a fact from
message 3 is gone by message 40 and the model fills the gap by inventing.
This summary is extractive and deterministic: it keeps the user's own
fact-bearing sentences verbatim, each tagged with the message it came
from, so a fact in the prompt can always be traced to its source and an
inference is never dressed up as something the user said.

Three rules keep it honest as the conversation grows:

* **Questions and hypotheticals are not facts.** "فاكر اسمي إيه؟" and
  "لو كنت غني..." store nothing; only statements do.
* **The newest statement on a topic wins.** "لوني المفضل أخضر" followed
  later by "لأ، لوني المفضل أزرق" keeps the blue one only, so the model
  never has to reconcile two contradicting lines. The same goes for a
  name, an age, a home, a job, a liked/disliked thing.
* **The summary fits its prompt budget by construction.** Facts are
  chosen by importance (identity and explicit "remember" first, then
  preferences and decisions, then numbers/dates), newest first inside a
  tier, until the character budget is full — so the prompt assembler
  never has to cut the tail, which is where the newest facts live.
"""

import re

from .db import connect
from .relevance import normalize

KEEP_RECENT = 12
SUMMARY_EVERY = 12
MAX_FACTS = 24
MAX_FACT_CHARS = 140
# The prompt section cap is 900 including its header; the facts themselves
# stay under this so nothing is truncated downstream.
MAX_SUMMARY_CHARS = 700

# (priority, markers). Lower is kept first when the budget is tight.
_TIERS = (
    (0, ("افتكر", "خلي بالك", "اسمي", "أنا اسمي", "انا اسمي", "عمري",
         "ساكن", "عايش في", "أنا من", "انا من", "شغال", "شغلي", "بدرس",
         "مدرستي", "جامعتي", "my name", "remember", "i live", "i work",
         "i study")),
    (1, ("المفضل", "المفضلة", "بحب", "مبحبش", "بكره", "دايمًا", "دايما",
         "عمري ما", "لوني", "أكلتي", "i like", "i love", "i hate",
         "my favourite", "my favorite")),
    (2, ("قررت", "اتفقنا", "غيرت رأيي", "غيرت رايي", "ناوي", "مش هعمل",
         "عايز", "مش عايز", "هدفي", "حلمي", "i decided", "i want",
         "i don't want", "my goal")),
    (3, ("رقمي", "عنواني", "عندي امتحان", "عندي معاد", "عندي موعد",
         "هسافر", "مسافر", "أخويا", "اخويا", "أختي", "اختي",
         "ماما اسمها", "بابا اسمه", "معايا", "my number", "my address",
         "my brother", "my sister")),
)
_NUMBER_FACT = re.compile(
    r"\d+\s*(جنيه|دولار|سنة|سنين|يوم|أيام|ساعة|ساعات|دقيقة|%|٪|كيلو|متر|مرة)")
_SENTENCE_SPLIT = re.compile(r"[.!؟?؛\n]+")
# Facts ride together in one breath ("لوني المفضل أخضر وبحب الشاي، وساكن
# في حلوان"); splitting at commas and at و+fact-marker gives each fact its
# own line, so superseding one does not take its neighbours with it.
_CLAUSE_SPLIT = re.compile(
    r"\s*[،,]\s*|\s+و(?=(?:بحب|مبحبش|بكره|عايز|قررت|اسمي|ساكن|عندي|لوني|ناوي))")
_COLORS = frozenset(normalize(c) for c in (
    "أخضر", "الأخضر", "أزرق", "الأزرق", "أحمر", "الأحمر", "أصفر", "الأصفر",
    "أسود", "الأسود", "أبيض", "الأبيض", "بني", "البني", "برتقالي",
    "البرتقالي", "بنفسجي", "البنفسجي", "وردي", "الوردي", "رمادي", "الرمادي",
    "دهبي", "الدهبي", "فضي", "الفضي", "سماوي", "السماوي", "كحلي", "الكحلي"))
_QUESTION_START = (
    "إيه", "ايه", "ليه", "إزاي", "ازاي", "فين", "امتى", "إمتى", "مين",
    "هل", "كام", "فاكر", "عارف", "تعرف", "تقدر", "ممكن تقول",
)
_HYPOTHETICAL = ("لو كنت", "تخيل", "افترض", "لو كان", "يمكن أكون",
                 "يمكن اكون", "if i were", "imagine")
_COMMAND_START = ("اعمل", "اكتب", "افتح", "ابعت", "دور", "ابحث", "هات",
                  "شغل", "اقفل", "امسح", "غير", "بدل")


def _topic(sentence: str) -> str | None:
    """The slot a fact fills, so a newer fact can replace the older one."""
    text = normalize(sentence)
    if "اسمي" in text:
        return "name"
    if re.search(r"(عمري|عندي \d+ سن)", text):
        return "age"
    if any(w in text for w in ("ساكن", "عايش في", "انا من")):
        return "home"
    if any(w in text for w in ("شغال", "شغلي")):
        return "job"
    if any(w in text for w in ("بدرس", "مدرستي", "جامعتي")):
        return "school"
    if "رقمي" in text:
        return "phone"
    if "عنواني" in text:
        return "address"
    # «بحب الأخضر» and «لوني المفضل أخضر» are the same slot: a correction
    # to one must replace the other, not sit next to it contradicting it.
    if "لوني" in text or "لون" in text.split() or (
            any(w in text for w in ("بحب", "مبحبش", "المفضل"))
            and any(c in text.split() for c in _COLORS)):
        return "fav:color"
    fav = re.search(r"(\S+)\s+المفضل", text)
    if fav:
        word = fav.group(1)
        if len(word) > 3 and word[0] in "وف":
            word = word[1:]
        return f"fav:{word}"
    if "لوني" in text:
        return "fav:لوني"
    for marker, kind in (("مبحبش", "pref"), ("بحب", "pref"), ("بكره", "pref"),
                         ("مش عايز", "want"), ("عايز", "want"),
                         ("قررت", "decision"), ("ناوي", "decision")):
        at = text.find(marker)
        if at >= 0:
            rest = [w[2:] if w.startswith("ال") and len(w) > 4 else w
                    for w in text[at + len(marker):].split()[:2]]
            if rest:
                return f"{kind}:{' '.join(rest)}"
    return None


def _priority(sentence: str) -> int | None:
    lowered = sentence.lower()
    for tier, markers in _TIERS:
        if any(marker in lowered for marker in markers):
            return tier
    if _NUMBER_FACT.search(sentence):
        return 3
    return None


def _is_statement(sentence: str) -> bool:
    text = sentence.strip()
    if len(text) < 8:
        return False
    lowered = text.lower()
    if any(lowered.startswith(w) for w in _QUESTION_START):
        return False
    if any(w in lowered for w in _HYPOTHETICAL):
        return False
    # A bare command ("اعمل لي صورة") is a request, not a fact about the
    # user — unless it carries an explicit remember/identity marker.
    if any(lowered.startswith(w) for w in _COMMAND_START) and not any(
            w in lowered for w in ("افتكر", "اسمي", "بحب", "مبحبش")):
        return False
    return True


def extract_facts(text: str) -> list[dict]:
    """Fact clauses in one user message: [{text, tier, topic}], in order.

    The same extraction the conversation summary uses, exposed so a fact
    can also be saved to long-term memory the moment it is said — that is
    what makes it survive into a brand-new conversation.
    """
    facts: list[dict] = []
    clean = " ".join(str(text or "").split())
    if not clean:
        return facts
    clauses = [clause for sentence in _SENTENCE_SPLIT.split(clean)
               for clause in _CLAUSE_SPLIT.split(sentence)]
    for sentence in clauses:
        sentence = sentence.strip(" ،,")
        if not _is_statement(sentence):
            continue
        tier = _priority(sentence)
        if tier is None:
            continue
        if len(sentence) > MAX_FACT_CHARS:
            sentence = sentence[:MAX_FACT_CHARS].rsplit(" ", 1)[0] + "…"
        facts.append({
            "text": sentence,
            "tier": tier,
            "topic": _topic(sentence),
            "key": normalize(sentence),
        })
    return facts


def _fact_lines(messages: list[dict]) -> list[str]:
    """The summary lines for these messages, budgeted and deduplicated."""
    facts: list[dict] = []
    for message in messages:
        if message.get("role") != "user":
            continue
        for fact in extract_facts(str(message.get("content") or "")):
            facts.append({**fact, "id": int(message["id"])})
    # Newest wins: drop an older fact when a newer one fills the same
    # topic slot, repeats it, or says nearly the same thing.
    kept: list[dict] = []
    for fact in reversed(facts):
        duplicate = False
        for other in kept:
            if fact["topic"] and fact["topic"] == other["topic"]:
                duplicate = True
                break
            if fact["key"] == other["key"]:
                duplicate = True
                break
            a, b = set(fact["key"].split()), set(other["key"].split())
            if a and b and len(a & b) / len(a | b) >= 0.85:
                duplicate = True
                break
        if not duplicate:
            kept.append(fact)
    kept.reverse()
    # Budget: importance first, newest first inside a tier; the lines that
    # survive are then shown in conversation order.
    chosen: list[dict] = []
    used = 0
    for fact in sorted(kept, key=lambda f: (f["tier"], -f["id"])):
        line = f"- [msg {fact['id']}] {fact['text']}"
        if len(chosen) >= MAX_FACTS or used + len(line) + 1 > MAX_SUMMARY_CHARS:
            continue
        chosen.append(fact)
        used += len(line) + 1
    chosen.sort(key=lambda f: f["id"])
    return [f"- [msg {f['id']}] {f['text']}" for f in chosen]


def refresh_summary(conversation_id: int) -> str:
    """Rebuild the summary from messages older than the recent window.

    Runs only when enough new messages arrived in *this* conversation
    since the last summary, so the fast path stays fast and other
    conversations' traffic cannot trigger (or starve) a refresh.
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
        if row["summary"]:
            fresh = c.execute(
                "SELECT COUNT(*) AS n FROM messages "
                "WHERE conversation_id=? AND id>?",
                (conversation_id, int(row["summary_up_to"] or 0)),
            ).fetchone()["n"]
            if fresh < SUMMARY_EVERY:
                return row["summary"]
        older = c.execute(
            "SELECT id, role, content FROM messages WHERE conversation_id=? "
            "ORDER BY id DESC LIMIT -1 OFFSET ?",
            (conversation_id, KEEP_RECENT),
        ).fetchall()
        older = [dict(r) for r in reversed(older)]
        summary = "\n".join(_fact_lines(older))
        c.execute(
            "UPDATE conversations SET summary=?, summary_up_to=? WHERE id=?",
            (summary, total["last"], conversation_id),
        )
    return summary


def summary_for(conversation_id: int | None) -> str:
    if conversation_id is None:
        return ""
    return refresh_summary(conversation_id)
