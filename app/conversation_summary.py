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
         "ساكن", "عايش في", "أنا من", "انا من", "مش من", "شغال", "شغلي", "بدرس",
         "مدرستي", "جامعتي", "my name", "remember", "i live", "i work",
         "i study")),
    (1, ("المفضل", "المفضلة", "بحب", "مبحبش", "بكره", "دايمًا", "دايما",
         "عمري ما", "لوني", "أكلتي", "هدفي", "حلمي", "هوايتي",
         "i like", "i love", "i hate",
         "my favourite", "my favorite", "my goal")),
    (2, ("قررت", "اتفقنا", "غيرت رأيي", "غيرت رايي", "ناوي", "مش هعمل",
         "عايز", "مش عايز", "i decided", "i want",
         "i don't want")),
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
    r"\s*[،,]\s*|\s+و(?=(?:أنا|انا)\s+من\s)"
    r"|\s+و(?=(?:أنا\s+|انا\s+)?(?:بحب|مبحبش|بكره|عايز|مش عايز|"
    r"قررت|اسمي|ساكن|عايش|عندي|لوني|ناوي|هدفي|حلمي|هوايتي|شغال|بدرس|"
    r"عمري|أكلتي|اكلتي))")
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
    # A goal is its own slot, never a tail glued onto the fact before it:
    # «بحب اللون الأزرق وهدفي أتعلم برمجة» is a colour *and* a goal.
    if any(w in text for w in ("هدفي", "حلمي")) or re.search(
            r"نفسي\s+(?:ا|أ)", sentence):
        return "goal"
    if any(w in text for w in ("ساكن", "عايش في", "انا من", "مش من")):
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


# The user-facing field a topic belongs to. Topics stay granular
# (``pref:شاي`` replaces only the tea fact); fields are the four slots a
# person actually asks about: home, colour, goal, preference.
def _field(topic: str | None) -> str | None:
    if topic == "fav:color":
        return "color"
    if topic and (topic.startswith("pref:") or topic.startswith("fav:")
                  or topic.startswith("want:")):
        return "preference"
    return topic


def _clean_value(value: str) -> str:
    return " ".join(str(value or "").split()).strip(" ،,.؛:!?؟")


def _structured(sentence: str, topic: str | None) -> tuple[str, str]:
    """(canonical text, value) for one fact clause.

    The canonical text is built from the marker that makes it a fact, so
    «اهلا انا ساكن في المعادي» is stored as «ساكن في المعادي» and
    «بحب اللون الأزرق» as «لوني المفضل الأزرق» — never the raw breath
    the facts arrived in, and never two facts in one row.
    """
    text = _clean_value(re.sub(r"^و(?=[\u0621-\u064A])", "", sentence.strip()))
    # A negated statement is a fact too, and it must never be stored as
    # its opposite: «مش بحب الشاي» is مبحبش الشاي, «مش ساكن في حلوان»
    # replaces the old home fact with the negation itself (same topic,
    # newest wins), instead of re-stating حلوان as where he lives.
    negated = re.search(
        r"(?:^|\s)(?:مش|مو|ما)\s+(بحب|ساكن|عايش|شغال|بدرس|اسمي)\b", text)
    if negated and topic not in ("fav:color",):
        verb = negated.group(1)
        rest = _clean_value(text[negated.end():])
        if verb == "بحب":
            return f"مبحبش {rest}", rest
        if verb in ("ساكن", "عايش"):
            rest = re.sub(r"^في\s+", "", rest)
            return f"مش {verb} في {rest}", rest
        return f"مش {verb} {rest}".strip(), rest
    if topic == "home":
        match = re.search(r"(?:مش|مو)\s+من\s+(.+)$", text)
        if match:
            value = _clean_value(match.group(1))
            return f"مش من {value}", value
        match = re.search(r"(ساكن|عايش)\s+في\s+(.+)$", text)
        if match:
            value = _clean_value(match.group(2))
            return f"{match.group(1)} في {value}", value
        match = re.search(r"(?:أنا|انا)\s+من\s+(.+)$", text)
        if match:
            value = _clean_value(match.group(1))
            return f"أنا من {value}", value
    if topic == "goal":
        match = re.search(r"(?:هدفي|حلمي|نفسي)\s+(?:إن|ان|إني|اني)?\s*(.+)$", text)
        if match:
            value = _clean_value(match.group(1))
            return f"هدفي {value}", value
    if topic == "fav:color":
        for token in text.split():
            if normalize(token.strip("،,.")) in _COLORS:
                color = token.strip("،,.")
                if re.search(r"(?:مش|مو)\s+(?:اللون\s+)?" + re.escape(color), text):
                    return f"لوني المفضل مش {color}", color
                return f"لوني المفضل {color}", color
    if topic == "name":
        match = re.search(r"اسمي\s+(.+)$", text)
        if match:
            value = _clean_value(match.group(1))
            return f"اسمي {value}", value
    if topic == "age":
        match = re.search(r"عمري\s+(.+)$", text) or re.search(
            r"عندي\s+(\d+\s*(?:سنة|سنين|سنه))", text)
        if match:
            value = _clean_value(match.group(1))
            return f"عمري {value}", value
    if topic and topic.startswith("pref:"):
        match = re.search(r"(مبحبش|بحب|بكره)\s+(.+)$", text)
        if match:
            value = _clean_value(match.group(2))
            return f"{match.group(1)} {value}", value
    if topic == "job":
        match = re.search(r"(شغال|شغلي)\s+(في\s+)?.+$", text)
        if match:
            value = _clean_value(text[match.end(1):])
            return f"{match.group(1)} {value}", _clean_value(
                re.sub(r"^في\s+", "", value))
    if topic == "school":
        match = re.search(r"(بدرس|مدرستي|جامعتي)\s+(في\s+)?.+$", text)
        if match:
            value = _clean_value(text[match.end(1):])
            return f"{match.group(1)} {value}", _clean_value(
                re.sub(r"^في\s+", "", value))
    # Anything else keeps its own words, minus a leading «أنا» that only
    # repeats who is speaking.
    text = re.sub(r"^(?:أنا|انا)\s+", "", text)
    return text, text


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
    """Structured facts in one user message, in order.

    Each fact is ``{text, tier, topic, field, value, key}``: ``text`` is
    the canonical clause («لوني المفضل الأزرق»), ``topic`` the slot it
    replaces (``fav:color``, ``goal``, ``home``, ``pref:شاي``), ``field``
    the slot a person asks about (``color`` / ``goal`` / ``home`` /
    ``preference``) and ``value`` just the answer («الأزرق»).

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
        topic = _topic(sentence)
        canonical, value = _structured(sentence, topic)
        if len(canonical) < 4:
            continue
        fact = {
            "text": canonical,
            "tier": tier,
            "topic": topic,
            "field": _field(topic),
            "value": value,
            "key": normalize(canonical),
        }
        # The newest statement on a topic wins inside one message too, so
        # «لوني أخضر، لأ لوني أزرق» saves and acknowledges blue only.
        if topic:
            facts = [old for old in facts if old["topic"] != topic]
        facts.append(fact)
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
    # Newest first. Topic/key duplicates are O(1) set lookups; the
    # near-duplicate (Jaccard) check only runs against facts that could
    # still fit the summary, so a years-long conversation cannot turn
    # one refresh into an O(n^2) scan over every fact ever stated.
    kept: list[dict] = []
    seen_topics: set[str] = set()
    seen_keys: set[str] = set()
    for fact in reversed(facts):
        if fact["topic"] and fact["topic"] in seen_topics:
            continue
        if fact["key"] in seen_keys:
            continue
        words = set(fact["key"].split())
        near = False
        for other in kept[:MAX_FACTS * 4]:
            b = set(other["key"].split())
            if words and b and len(words & b) / len(words | b) >= 0.85:
                near = True
                break
        if near:
            continue
        kept.append(fact)
        if fact["topic"]:
            seen_topics.add(fact["topic"])
        seen_keys.add(fact["key"])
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
        # Only the user's own statements become facts, so only those
        # rows are read; the recent window is still counted over all
        # messages, which the subquery preserves.
        older = c.execute(
            "SELECT id, role, content FROM messages WHERE conversation_id=? "
            "AND role='user' AND id NOT IN ("
            "  SELECT id FROM messages WHERE conversation_id=? "
            "  ORDER BY id DESC LIMIT ?) "
            "ORDER BY id",
            (conversation_id, conversation_id, KEEP_RECENT),
        ).fetchall()
        older = [dict(r) for r in older]
        summary = "\n".join(_fact_lines(older))
        # A concurrent refresh that already covered newer messages wins:
        # this (older) computation must not overwrite it.
        c.execute(
            "UPDATE conversations SET summary=?, summary_up_to=? "
            "WHERE id=? AND summary_up_to<=?",
            (summary, total["last"], conversation_id, total["last"]),
        )
    return summary


def summary_for(conversation_id: int | None) -> str:
    if conversation_id is None:
        return ""
    return refresh_summary(conversation_id)
