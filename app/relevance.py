"""One relevance gate, shared by everything the prompt remembers.

Two sections of the prompt are retrieved by full-text search before a reply:
user context (``app/memory.py`` -> ``app/user_context.py``) and lessons
(``app/lessons.py``). Both had the same defect, and it was the same defect for
the same reason: the MATCH expression ORs the words of the message, so a single
shared "is", "the" or "في" is enough to drag in a row that has nothing to do
with what was asked. A question about the capital of Japan arrived at the model
with a garage door code, and later with two lessons about a failed
``workspace_read``, because a retrieval that cannot say "nothing matches" always
finds something.

Fixing that twice would mean fixing it twice again later, so the whole gate
lives here once:

* ``normalize`` folds case, Arabic harakat and punctuation, so "مِلَفّات" and
  "ملفات" are one word;
* ``content_tokens`` keeps only the words that name a topic, dropping stopwords
  and single letters;
* ``coverage`` says how much of those words a row actually contains;
* ``select`` is the gate itself: at least one content word, a coverage floor, a
  cap, and an empty result instead of padding.

The shapes differ between the two callers (a memory has one text column, a
lesson has a trigger, a mistake and a correction) and that difference is the
only thing each caller supplies: which text to score, and how to order what
survives. The decision about what is relevant is made in one place.
"""

import re

from . import config

# Arabic letters that people write differently but read the same. Folding them
# is what makes "مِلَفّات" and "ملفات" one word instead of two.
_FOLD = str.maketrans(
    {
        "أ": "ا",
        "إ": "ا",
        "آ": "ا",
        "ٱ": "ا",
        "ى": "ي",
        "ئ": "ي",
        "ؤ": "و",
        "ة": "ه",
    }
)
_ARABIC_DIGITS = str.maketrans("٠١٢٣٤٥٦٧٨٩۰۱۲۳۴۵۶۷۸۹", "01234567890123456789")
# Harakat, Quranic marks and tatweel carry no meaning for matching.
_MARKS = re.compile(r"[\u0610-\u061A\u064B-\u065F\u0670\u06D6-\u06ED\u0640]")
_PUNCT = re.compile(r"[^\w\s]+", re.UNICODE)
_SPACES = re.compile(r"\s+")
_WORDS = re.compile(r"\w+", re.UNICODE)


def normalize(text: str) -> str:
    """The comparison form of a row: case, marks and punctuation folded away."""
    value = (text or "").strip().lower()
    value = value.translate(_ARABIC_DIGITS).translate(_FOLD)
    value = _MARKS.sub("", value)
    value = _PUNCT.sub(" ", value)
    return _SPACES.sub(" ", value).strip()


def words(text: str) -> list[str]:
    """Every word of a row, in its comparison form."""
    return _WORDS.findall(normalize(text))


# --------------------------------------------------------------- stopwords
# Words that say how to answer, not what the question is about. They are
# stripped before a retrieval query is built, because that query ORs its words:
# one "is" or one "في" is enough to match almost every row ever written, and a
# row that has nothing to do with the question is worse than no row at all --
# the model reads it as context and answers about it. The lists are plain text
# on purpose: extending them is a one-line edit, no code change.
ENGLISH_STOPWORDS = """
a about above after again against all also am an and any are as at be because
been before being below between both but by can could did do does doing down
during each few for from further had has have having he her here hers him his
how i if in into is it its itself just me more most my no nor not now of off on
once only or other our out over own same she should so some such than that the
their them then there these they this those through to too under until up very
was we were what when where which while who whom why will with would you your
yours
"""

# The same idea in Arabic, the way people actually type it in Egypt and in MSA.
# They are folded by normalize(), so "إلى" and "الى" end up as one word.
ARABIC_STOPWORDS = """
في من على عن الى إلى ان أن إن انا أنا انت أنت انتي انتم نحن احنا هو هي هم هما
كان كانت كانوا يكون تكون اكون هذا هذه ده دي دة دول ذلك تلك هؤلاء الذي التي
الذين اللي ما ماذا لماذا ليه ليش متى اين أين كيف هل نعم ممكن يا و او أو ثم قد
لقد لا لم لن ليس كل بعض غير بين عند عندما مع بعد قبل حتى حتي زي برضو كمان بس
مش مفيش فيه فيها عشان علشان يعني خلاص طب كده كذا ايه إيه ايش ازيك إزيك ازاي
فين امتى إمتى مين كام انهي أي
عامل حكاية حكايه بتاع بتاعة
"""

# Words that tell the assistant what to do with the answer. They appear in most
# messages and say nothing about the topic, so they measure nothing.
INSTRUCTION_WORDS = """
please answer answers question questions tell say said explain give list write
wrote word words sentence اكتب جملة جمله كلمة كلمه
"""

STOPWORDS = frozenset(
    normalize(word) for word in (ENGLISH_STOPWORDS + ARABIC_STOPWORDS + INSTRUCTION_WORDS).split()
    if normalize(word)
)

# A one-letter word is not a topic. Two letters can be ("UK", "3D").
MIN_CONTENT_CHARS = 2
# A content word of this length or more also matches a longer word that starts
# with it, so "start" finds "starts" and "school" finds "schools". The search
# tokenizer does not stem, and this is the smallest honest substitute for it.
PREFIX_FROM = 3
# A query never carries more than this many content words.
MAX_CONTENT_TOKENS = 16
# How many rows a search may look at before the gate decides.
CANDIDATE_POOL = 40
# How many recent rows the no-index fallback scans.
SUBSTRING_WINDOW = 500


# --------------------------------------------------------------- synonyms
# The same concept, said the Egyptian way, the MSA way, or in English.
# Retrieval counts a concept once: a query about a "car" is covered by a
# memory about a "عربية", and the coverage floor still measures concepts,
# not spellings, so the gate is not weakened by the expansion.
SYNONYM_GROUPS = (
    ("سياره", "عربيه", "car"),
    ("هاتف", "موبايل", "تليفون", "phone", "mobile"),
    ("اجتماع", "ميتنج", "meeting"),
    ("بريد", "ايميل", "email", "mail"),
    ("باسورد", "password"),
    ("بيت", "منزل", "home", "house"),
    ("شغل", "عمل", "work", "job"),
    ("فلوس", "مال", "money"),
    ("سعر", "تمن", "ثمن", "price", "cost"),
    ("بكره", "غدا", "tomorrow"),
    ("النهارده", "اليوم", "today"),
    ("عنوان", "address"),
    ("ملف", "file"),
    ("صوره", "photo", "picture", "image"),
    ("فيديو", "video"),
    ("دكتور", "طبيب", "doctor"),
    ("مدرسه", "school"),
    ("جامعه", "university", "college"),
    ("صاحب", "صديق", "friend"),
    ("عيله", "اسره", "family"),
    ("اكل", "طعام", "food"),
    ("سفر", "رحله", "travel", "trip"),
    ("كتاب", "book"),
    ("كمبيوتر", "حاسوب", "لابتوب", "computer", "laptop"),
    ("اسم", "name"),
    ("ساكن", "عايش", "عنوان", "منطقه", "حي"),
    ("سن", "عمر", "عمرك", "سنك"),
    ("مفضل", "المفضل"),
    ("مبحبش", "بكره", "كره"),
    ("امتحان", "اختبار"),
    ("مشروع", "ابلكيشن", "تطبيق", "برنامج", "app"),
    ("لعبه", "جيم", "game"),
    ("اخويا", "اخي", "اخ"),
    ("اختي", "اخت"),
    ("ماما", "امي", "والدتي"),
    ("بابا", "ابويا", "والدي"),
    ("كوره", "كره قدم", "football"),
    ("مذاكره", "دراسه", "study"),
    ("فلوس", "جنيه", "مصروف"),
    ("معاد", "موعد", "ميعاد"),
    ("عايز", "نفسي", "هدف", "حلم"),
)
_SYNONYMS: dict[str, frozenset] = {}
for _group in SYNONYM_GROUPS:
    _folded = frozenset(normalize(word) for word in _group)
    for _word in _folded:
        _SYNONYMS[_word] = _folded


def synonyms_of(token: str) -> frozenset:
    """Every spelling of this concept, including the token itself."""
    return _SYNONYMS.get(token, frozenset({token}))


def expand_tokens(tokens: list[str]) -> list[str]:
    """The tokens plus their synonyms, once each, originals first."""
    seen: set[str] = set()
    expanded: list[str] = []
    for token in tokens:
        for word in (token, *sorted(synonyms_of(token))):
            if word not in seen:
                seen.add(word)
                expanded.append(word)
    return expanded


# ---------------------------------------------------------------- the query
def content_tokens(text: str) -> list[str]:
    """The words of a query that say what it is about, in order, once each.

    Stopwords and single letters are dropped. What is left is the topic the
    stored rows have to share before any of them is worth showing.
    """
    seen: set[str] = set()
    tokens: list[str] = []
    for word in words(text):
        if len(word) < MIN_CONTENT_CHARS or word in STOPWORDS or word in seen:
            continue
        seen.add(word)
        tokens.append(word)
    return tokens[:MAX_CONTENT_TOKENS]


def match_expression(text: str) -> str:
    """A MATCH expression over the words of a free-text search.

    Quoting each token turns the user's words into data: a stray AND, NEAR or *
    cannot change the query into something else. Every word longer than one
    character is used: this is the search a person asked for, not the gate that
    decides what the prompt carries.
    """
    tokens = [word for word in words(text) if len(word) > 1][:MAX_CONTENT_TOKENS]
    tokens = expand_tokens(tokens)[:MAX_CONTENT_TOKENS * 3]
    return " OR ".join('"' + token.replace('"', '""') + '"' for token in tokens)


def token_expression(tokens: list[str]) -> str:
    """A MATCH expression over already-chosen content words, prefix-aware."""
    return " OR ".join('"' + token.replace('"', '""') + '"*' for token in tokens[:MAX_CONTENT_TOKENS])


# ---------------------------------------------------------------- the gate
def _bare(word: str) -> str:
    """The word without its attached و/ف and definite article.

    ولوني -> لوني، والمفضل -> مفضل. Short words keep their first letter:
    وقت and ورد are words, not و + قت/رد.
    """
    if len(word) >= 4 and word[0] in "وف":
        word = word[1:]
    return word[2:] if word.startswith("ال") and len(word) > 4 else word


def _bare_pool(pool: set[str]) -> set[str]:
    return {_bare(word) for word in pool}


def contains(token: str, pool: set[str], bare_pool: set[str] | None = None) -> bool:
    """Whether a row contains this word, allowing endings and the article.

    Egyptian attaches things to words: the article (المفضل/مفضل), a
    possessive (لوني/لون، بحبه/بحب), a plural. A token matches when it or
    its bare form is in the row, when a row word starts with it, or when
    it starts with a row word of at least three letters.
    """
    if bare_pool is None:
        bare_pool = _bare_pool(pool)
    token = _bare(token)
    if token in pool or token in bare_pool:
        return True
    if len(token) < PREFIX_FROM:
        return False
    return any(
        word.startswith(token) or (len(word) >= PREFIX_FROM
                                   and token.startswith(word))
        for word in bare_pool
    )


def matched(tokens: list[str], content: str) -> int:
    """How many of these content words the row contains."""
    if not tokens:
        return 0
    pool = set(words(content))
    bare_pool = _bare_pool(pool)
    return sum(
        1 for token in tokens
        if any(contains(word, pool, bare_pool) for word in synonyms_of(token))
    )


def coverage(tokens: list[str], content: str) -> float:
    """The fraction of the query's content words that this row contains."""
    if not tokens:
        return 0.0
    return matched(tokens, content) / len(tokens)


def floor_of(value: float | None) -> float:
    """The coverage floor in force: the setting, clamped to a sane range."""
    if value is None:
        return config.MEMORY_MIN_COVERAGE
    return max(0.0, min(float(value), 1.0))


def default_order(item: dict) -> tuple:
    """Best coverage first, then the search rank, then the newest.

    bm25 is negative, so a lower score is a better rank.
    """
    return (-float(item.get("coverage") or 0.0), float(item.get("score") or 0.0), -int(item["id"]))


def select(
    query: str,
    candidates: list[dict],
    *,
    cap: int,
    floor: float | None = None,
    tokens: list[str] | None = None,
    text_of=None,
    order=None,
) -> dict:
    """The candidates that genuinely bear on this query, or none at all.

    A row is kept only when it contains at least one of the query's content
    words *and* covers ``floor`` of them (``config.MEMORY_MIN_COVERAGE``, half by
    default). Nothing relevant means an empty list: an unrelated row is not
    neutral, it changes the answer, so an empty section is the correct output
    and a plausible-looking one is the bug.

    ``text_of`` says which text of a candidate is scored (a memory's content, a
    lesson's trigger, mistake and correction); ``order`` says how the survivors
    are ranked, and defaults to coverage first. Every candidate is a dict with an
    ``id`` and optionally a ``score`` from the search that found it.

    Returns the kept rows plus the numbers a prompt report needs: how many
    candidates were considered, how many were kept, and the floor used.
    """
    if text_of is None:
        text_of = lambda item: item.get("content") or ""  # noqa: E731 - the common shape
    if order is None:
        order = default_order
    tokens = content_tokens(query) if tokens is None else list(tokens)
    limit = max(1, int(cap))
    floor = floor_of(floor)
    report = {
        "results": [],
        "tokens": tokens,
        "considered": 0,
        "kept": 0,
        "min_coverage": floor,
        "reason": "",
    }
    if not tokens:
        # Nothing in the message names a topic: every row would be a guess.
        report["reason"] = "no-content-words"
        return report
    scored: list[dict] = []
    for candidate in candidates:
        hits = matched(tokens, text_of(candidate))
        score = hits / len(tokens)
        # At least one content word has to match, whatever the floor says; the
        # floor then decides how much of the message that word has to cover.
        if hits <= 0:
            continue
        if score + 1e-9 < floor and not (hits >= 2 and score >= 0.34
                                         and floor <= 0.5):
            continue
        item = dict(candidate)
        item["coverage"] = round(score, 3)
        item["matched"] = hits
        scored.append(item)
    # No padding to fill the cap: a row that is not relevant is not added to
    # make the list look complete.
    scored.sort(key=order)
    kept = scored[:limit]
    report.update({"results": kept, "considered": len(candidates), "kept": len(kept)})
    return report
