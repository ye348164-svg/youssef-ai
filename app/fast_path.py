"""Deterministic fast path: answers that must never wait on a model.

Three live failures put this here:

* «انت مين ومين اللي عملك؟» went to a free provider, came back empty,
  and the user got a 503. Identity is a fixed fact, not a generation.
* «ساكن في حدايق حلوان وبحب الأخضر» was only ever in that conversation's
  summary, so a new conversation knew nothing. Facts are now saved to
  long-term memory the moment they are said, and personal questions are
  answered from those rows directly.
* Arithmetic went to the model, which is slow and can be wrong. It goes
  to the calculator tool instead.

Everything here is rule-based, Egyptian, and milliseconds-fast. Anything
it does not recognise returns None and the normal tool/model path runs.
"""

from __future__ import annotations

import re

from . import identity as _identity
from . import memory
from .conversation_summary import extract_facts
from .relevance import normalize
from .tools.base import ToolError
from .tools.calculator import calculate

# ------------------------------------------------------------------- identity
_IDENTITY_AR = (
    "انت مين", "إنت مين", "مين انت", "مين إنت", "اسمك ايه", "اسمك إيه",
    "انت اسمك", "إنت اسمك", "عرف نفسك", "عرّف نفسك", "عرفني بنفسك",
    "عرّفني بنفسك", "مين اللي عملك", "مين عملك", "اللي عملك مين",
    "مين اللي طورك", "مين طورك", "مين اللي صممك", "مين صممك",
    "مين اللي صنعك", "مين صنعك", "مين صاحبك", "مين مالكك",
    "صاحب المشروع مين", "مين صاحب المشروع", "مالك المشروع مين",
)
_IDENTITY_EN = (
    "who are you", "what is your name", "what's your name",
    "who made you", "who created you", "who developed you",
    "who owns you", "who is your owner", "who is your creator",
    "introduce yourself",
)
# «انت مين في الصورة دي؟» is about a picture, not about X AI.
_IDENTITY_EXCLUDE = ("في الصوره", "في الصورة", "فيهم", "من دول", "في الفيديو")


def identity_answer(message: str) -> str | None:
    text = " ".join((message or "").strip().split())
    if not text or len(text) > 120:
        return None
    folded = normalize(text)
    if any(word in folded for word in _IDENTITY_EXCLUDE):
        return None
    if any(phrase in text.lower() for phrase in _IDENTITY_EN):
        answer = ("I am X AI, your personal assistant. I was created by "
                  "Youssef, who owns this project.")
        if _identity.current_is_owner():
            answer += " And you are Youssef — this account is verified as the owner."
        return answer
    if any(normalize(phrase) in folded for phrase in _IDENTITY_AR):
        answer = ("أنا X AI، مساعدك الشخصي. اللي عملني يوسف، "
                  "وهو صاحب المشروع ومالكه.")
        if _identity.current_is_owner():
            answer += " وإنت يوسف، وحسابك الحالي موثّق كصاحب المشروع."
        return answer
    return None


# ----------------------------------------------------------------- calculator
_DIGITS = str.maketrans("٠١٢٣٤٥٦٧٨٩۰۱۲۳۴۵۶۷۸۹", "01234567890123456789")
_NUMBER_WORDS = {
    "صفر": 0, "واحد": 1, "اتنين": 2, "اثنين": 2, "تلاته": 3, "تلاتة": 3,
    "ثلاثه": 3, "اربعه": 4, "أربعة": 4, "خمسه": 5, "خمسة": 5, "سته": 6,
    "ستة": 6, "سبعه": 7, "سبعة": 7, "تمانيه": 8, "ثمانيه": 8, "تسعه": 9,
    "تسعة": 9, "عشره": 10, "عشرة": 10, "حداشر": 11, "اتناشر": 12,
    "تلاتاشر": 13, "اربعتاشر": 14, "خمستاشر": 15, "ستاشر": 16,
    "سبعتاشر": 17, "تمنتاشر": 18, "تسعتاشر": 19, "عشرين": 20,
    "تلاتين": 30, "اربعين": 40, "خمسين": 50, "ستين": 60, "سبعين": 70,
    "تمانين": 80, "تسعين": 90, "ميه": 100, "مائة": 100, "مئه": 100,
    "الف": 1000, "ألف": 1000,
}
_CALC_INTENT = (
    "احسب", "احسبلي", "احسب لي", "حساب", "كام", "كم", "يساوي", "بكام",
    "الناتج", "ناتج", "حاصل", "اجمع", "اطرح", "اضرب", "اقسم",
    "calculate", "calc", "how much is", "what is",
)
_EXPR_RE = re.compile(r"[-+(]?\d[\d\s.+\-*/%()]*\d\)?|\(\s*[-+]?\d[\d\s.+\-*/%()]*\)")
_PERCENT_OF_RE = re.compile(
    r"(\d+(?:\.\d+)?)\s*(?:%|٪|في الميه|في المية|بالمية|بالمئه)\s+من\s+(\d+(?:\.\d+)?)")


def _calc_text(message: str) -> str:
    text = (message or "").translate(_DIGITS).lower()
    text = (text.replace("×", "*").replace("✕", "*").replace("÷", "/")
            .replace("−", "-").replace("–", "-").replace("،", ",")
            .replace(",", ""))
    # Number words, longest first so «اتناشر» wins over «اتنين» fragments.
    for word, value in sorted(_NUMBER_WORDS.items(), key=lambda kv: -len(kv[0])):
        text = re.sub(rf"(?<![\w]){re.escape(word)}(?![\w])", str(value), text)
    # Operator words. «في»/«على» only count between two numbers, so
    # «ساكن في حلوان» and «عايز أروح على البيت» are never arithmetic.
    text = re.sub(r"(\d)\s*(?:مضروب(?:ه)?\s+في|ضرب|في)\s*(\d)", r"\1*\2", text)
    text = re.sub(r"(\d)\s*(?:مقسوم(?:ه)?\s+على|قسمه\s+على|قسمة\s+على|على)\s*(\d)",
                  r"\1/\2", text)
    for word, op in (("زائد", "+"), ("زايد", "+"), ("جمع", "+"),
                     ("ناقص", "-"), ("طرح", "-"), ("أس", "**"),
                     ("قوة", "**"), ("باقي قسمة", "%"), ("باقي قسمه", "%")):
        text = re.sub(rf"(?<![\w]){re.escape(word)}(?![\w])", op, text)
    return text


def _format_number(value) -> str:
    if isinstance(value, float):
        if value.is_integer():
            return str(int(value))
        return f"{value:.6f}".rstrip("0").rstrip(".")
    return str(value)


def calculator_answer(message: str) -> str | None:
    """Arithmetic via the calculator tool, or None if this is not arithmetic."""
    raw = " ".join((message or "").strip().split())
    if not raw or len(raw) > 200:
        return None
    text = _calc_text(raw)
    percent = _PERCENT_OF_RE.search(text)
    if percent:
        expression = f"{percent.group(1)}/100*{percent.group(2)}"
        display = f"{percent.group(1)}% من {percent.group(2)}"
    else:
        match = _EXPR_RE.search(text)
        if not match:
            return None
        expression = " ".join(match.group(0).split())
        if re.match(r"0\d{2,}[- ]", expression):
            return None  # a phone number, not arithmetic
        if not re.search(r"\d\s*[-+*/%]\s*\(?\s*[-+]?\d", expression) \
                and "**" not in expression:
            return None
        # A bare expression («12*3») is a calculation. An expression inside
        # a sentence needs a calculation word, so «عندي 3 اخوات و2 ...»
        # style statements are not hijacked.
        rest = (text[:match.start()] + text[match.end():]).strip(" ؟?!.،,")
        intent = any(word in raw.lower() or word in text
                     for word in _CALC_INTENT)
        if rest and not intent:
            return None
        display = re.sub(r"\s*([+\-*/%])\s*",
                         lambda m: f" {'×' if m.group(1) == '*' else '÷' if m.group(1) == '/' else m.group(1)} ",
                         expression).strip()
    try:
        value = calculate(expression)
    except ToolError as exc:
        if "division by zero" in str(exc):
            return "مينفعش نقسم على صفر."
        return "الحساب ده مش واضح لي. اكتبه بأرقام، مثال: احسب 12 × 3."
    return f"{display} = {_format_number(value)}."


# ------------------------------------------------------------ fact capture
_SECRET_MARKERS = (
    "باسورد", "كلمة السر", "كلمه السر", "password", "api key", "apikey",
    "مفتاح api", "token", "كود التحقق", "otp", "رقم الكارت",
    "الحساب البنكي", "حسابي البنكي",
)
_REMEMBER_PREFIX = re.compile(
    r"^(?:افتكر|احفظ|خلي بالك|خد بالك)\s+(?:إن|ان|إني|اني|أن|إنه|انه)?\s*[:：]?\s*")
_PROFILE_TOPICS = ("name", "age", "home", "job", "school", "fav:color")
# A message that is only facts gets a short acknowledgement; a fact inside
# a request is saved silently and the request itself is answered.
_REQUEST_MARKERS = (
    "اعمل", "اكتب", "افتح", "ابعت", "دور", "ابحث", "هات", "شغل", "اقفل",
    "اشرح", "رشح", "قول", "قولي", "ترجم", "لخص", "؟", "?",
)


def capture_facts(message: str) -> list[dict]:
    """Save stated user facts to long-term memory. Never raises."""
    text = " ".join((message or "").strip().split())
    if not text or len(text) > 600:
        return []
    lowered = text.lower()
    if any(marker in lowered for marker in _SECRET_MARKERS):
        return []
    explicit = bool(_REMEMBER_PREFIX.match(text))
    # A question states nothing («هو أنا ساكن في حلوان؟»); an explicit
    # «افتكر إني…» is the one exception, and it is not phrased as one.
    if ("؟" in text or "?" in text) and not explicit:
        return []
    saved: list[dict] = []
    try:
        for fact in extract_facts(text):
            clause = _REMEMBER_PREFIX.sub("", fact["text"]).strip(" ،,")
            if len(clause) < 4:
                continue
            # Profile facts and preferences are kept across conversations;
            # passing numbers/dates («عندي امتحان بكره») stay in the
            # conversation summary where they belong.
            if fact["tier"] > 1 and fact["topic"] not in ("age",) and not explicit:
                continue
            kind = "preference" if fact["tier"] == 1 else "fact"
            if fact["topic"] and fact["topic"].startswith("fav:"):
                kind = "preference"
            result = memory.upsert_auto_fact(clause, kind, fact["topic"])
            saved.append({**fact, "text": clause, "id": result.get("id")})
        if explicit and not saved:
            clause = _REMEMBER_PREFIX.sub("", text).strip(" ،,.")
            if 4 <= len(clause) <= 240:
                result = memory.upsert_auto_fact(clause, "fact", None)
                saved.append({"text": clause, "tier": 0, "topic": None,
                              "id": result.get("id")})
    except Exception:  # noqa: BLE001 - memory must never break a reply
        return saved
    return saved


def fact_acknowledgement(message: str, saved: list[dict]) -> str | None:
    """«تمام، حفظتها» when the whole message was the user stating facts."""
    if not saved:
        return None
    lowered = (message or "").lower()
    if any(marker in lowered for marker in _REQUEST_MARKERS):
        return None
    facts = "، و".join(fact["text"] for fact in saved)
    return f"تمام، حفظتها وهفتكرها حتى في محادثة جديدة: {facts}."


# --------------------------------------------------------------------- recall
_RECALL_TOPICS = (
    ("home", ("ساكن فين", "عايش فين", "انا منين", "أنا منين", "منطقتي",
              "عنواني ايه", "عنواني إيه", "ساكن", "عايش")),
    ("name", ("اسمي ايه", "اسمي إيه", "اسمي", "my name")),
    ("age", ("عمري كام", "عندي كام سنه", "عندي كام سنة", "سني كام", "عمري")),
    ("fav:color", ("لوني", "لون ايه", "لون إيه", "بحب لون", "اللون المفضل")),
    ("school", ("بدرس فين", "مدرستي", "جامعتي", "بدرس")),
    ("job", ("شغال ايه", "شغال إيه", "شغلي", "وظيفتي")),
    ("pref", ("بحب ايه", "بحب إيه", "مبحبش ايه", "هوايتي", "المفضل")),
)
_RECALL_ALL = (
    "فاكرني", "تعرف ايه عني", "تعرف إيه عني", "ايه اللي تعرفه عني",
    "إيه اللي تعرفه عني", "اللي فاكره عني", "فاكر ايه عني", "فاكر إيه عني",
    "قول اللي فاكره", "what do you know about me", "what do you remember",
)
_SECOND_PERSON = (
    ("مبحبش", "مبتحبش"), ("بحب", "بتحب"), ("اسمي", "اسمك"),
    ("لوني", "لونك"), ("عمري", "عمرك"), ("عندي", "عندك"),
    ("بدرس", "بتدرس"), ("أنا من", "إنت من"), ("انا من", "إنت من"),
    ("أنا ساكن", "إنت ساكن"), ("انا ساكن", "إنت ساكن"),
    ("أنا عايش", "إنت عايش"), ("انا عايش", "إنت عايش"),
    ("مدرستي", "مدرستك"), ("جامعتي", "جامعتك"), ("شغلي", "شغلك"),
    ("هوايتي", "هوايتك"), ("عنواني", "عنوانك"),
)


def _second_person(clause: str) -> str:
    text = clause.strip()
    for first, second in _SECOND_PERSON:
        if text.startswith(first):
            return second + text[len(first):]
    text = re.sub(r"^أنا\s+", "إنت ", text)
    text = re.sub(r"^انا\s+", "إنت ", text)
    return text


def _topic_of_row(row: dict) -> str | None:
    tags = str(row.get("tags") or "")
    if tags.startswith("auto:"):
        topic = tags[len("auto:"):]
        return None if topic == "explicit" else topic
    from .conversation_summary import _topic

    return _topic(str(row.get("content") or ""))


def recall_answer(message: str) -> str | None:
    """Answer a personal question from saved facts, or None to fall through.

    Falling through matters: when nothing is saved, the conversation
    history or the model may still know, and inventing «مش فاكر» here
    would be its own failure.
    """
    text = " ".join((message or "").strip().split())
    if not text or len(text) > 160:
        return None
    folded = normalize(text)
    wants_all = any(normalize(p) in folded for p in _RECALL_ALL)
    asked: list[str] = []
    for topic, phrases in _RECALL_TOPICS:
        if any(normalize(p) in folded for p in phrases):
            asked.append(topic)
    if not wants_all and not asked:
        return None
    # A recall phrase must look like a question about the user, not a
    # statement that happens to contain «ساكن» (that is capture's job).
    if not wants_all and "؟" not in text and "?" not in text \
            and not any(w in folded for w in ("فاكر", "عارف", "تعرف", "ايه", "فين", "كام", "منين")):
        return None
    try:
        rows = memory.auto_facts(limit=50)
        seen = {row["id"] for row in rows}
        for row in memory.recent_memories(limit=100):
            if row["id"] not in seen and row.get("kind") in ("fact", "preference"):
                rows.append(row)
    except Exception:  # noqa: BLE001
        return None
    if wants_all:
        chosen = [row for row in rows if str(row.get("tags") or "").startswith("auto:")]
        if not chosen:
            return None
        facts = "، و".join(_second_person(row["content"]) for row in reversed(chosen[:8]))
        return f"أيوه فاكرك: {facts}."
    chosen: list[dict] = []
    for topic in asked:
        for row in rows:  # newest first; first match per topic wins
            row_topic = _topic_of_row(row)
            if row_topic == topic or (
                    topic == "pref" and row_topic
                    and (row_topic.startswith("pref:") or row_topic.startswith("fav:"))):
                if row not in chosen:
                    chosen.append(row)
                break
    if not chosen:
        return None
    facts = "، و".join(_second_person(row["content"]) for row in chosen)
    return f"أيوه فاكر: {facts}."


# ------------------------------------------------------------------ entry point
def fast_answer(message: str) -> dict | None:
    """{answer, tool} for identity / calculator / recall, else None.

    Capture is separate: the caller saves facts first, then asks here, so
    a statement is acknowledged and a question is answered from storage.
    """
    answer = identity_answer(message)
    if answer:
        return {"answer": answer, "tool": "identity"}
    answer = calculator_answer(message)
    if answer:
        return {"answer": answer, "tool": "calculator"}
    answer = recall_answer(message)
    if answer:
        return {"answer": answer, "tool": "memory_recall"}
    return None
