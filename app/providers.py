"""Provider routing: who is configured, who is reachable, and who answered.

Six providers exist. None of them is assumed to work:

* ``mock`` is built in. It answers from a constant, so it never touches the
  network, and it can never plan: a fake reply must not look like a model.
* ``ollama`` is a model on this machine. On the phone it is the model inside the
  app's own process, reached through a transport instead of a socket.
* ``openai`` is GPT, ``anthropic`` is Claude, and ``gemini`` is Google's models.
  Each one has its own address, its own wire format and its own key.
* ``openai_compatible`` is any endpoint that speaks the OpenAI chat API, on an
  address the user configured.
* ``cloudflare`` is our own control Worker in front of Workers AI
  (``cloudflare/control-worker``). It speaks the OpenAI chat API, needs the
  Worker's address, its API token and an allowlisted model, and in ``auto``
  it is tried before the local Ollama model. In Cloudflare mode the keyless
  tail is off unless the operator explicitly turned it on.

The rules this module keeps:

1. **Nothing is sent to a provider the user did not configure.** A provider with
   no key is not called, not probed, and never appears in a fallback chain.
2. **A fallback is reported, never silent.** The answer carries the provider that
   produced it, and ``/api/runtime/status`` reports every provider's real state.
   When a cloud provider was tried and failed, the answer says so and says the
   on-device model took over.
3. **Only transient failures are retried.** A refused connection, a timeout, a
   busy provider (429) or a server error (5xx) may be tried again. A malformed
   request, a bad key or an unknown model is a permanent answer: retrying it
   would only multiply the same refusal.
4. **A stream that already sent text is not restarted on another provider.**
   Switching after tokens have left would hand the user two beginnings of one
   reply. Before the first token, switching is safe and is done.
5. **A key never appears in a message.** Not in an error, not in a log line, not
   in the status payload. The provider's own error body is read for its code and
   then thrown away: it is not ours to show and it can echo the request.
6. **The user reads Arabic, not a stack trace.** Every failure that reaches the
   screen comes with one short sentence saying what happened and what to do:
   a wrong key, a finished balance, a busy provider, an unknown model, no
   network. The technical detail stays in the log for whoever is debugging.

Health is probed with a short timeout and cached for a few seconds, so a status
page cannot hammer a provider, and a dead engine costs one timeout per window
instead of one per request.

The cache and the last answer live in the database, not in one process's memory.
That matters as soon as there is more than one worker: two processes serving the
same database would otherwise report two different truths about the same engine,
and the one that had just probed would look healthy while the other kept saying
"unreachable". A row with an expiry means every process reads the same answer and
only one probe happens per window. A local copy is kept only as a fallback for
the case where the database cannot be read or written at all, so a broken cache
still cannot turn into a probe storm.
"""

import asyncio
import json
import os
import random
import re
import sqlite3
import threading
import time
from dataclasses import dataclass, field
from datetime import datetime, timezone

import httpx

from . import config, egyptian, keys, provider_settings
from .db import connect

SYSTEM_PROMPT = '''أنت X AI، مساعد شخصي عملي، واللي عملك يوسف وهو صاحب المشروع ومالكه. إنت مش Muse ولا Claude ولا ChatGPT ولا Instinct ولا أي نموذج تاني؛ هويتك X AI وبس.
لو المستخدم كتب أو اتكلم عربي، رد بعامي مصري طبيعي زي كلام أهل مصر اليومي، من أول كلمة لآخر كلمة: إيه، ليه، إزاي، فين، امتى، دلوقتي، عايز، تقدر، لازم، كمان، أوي، مش، مفيش، عشان، كده، بس، ماشي، حاضر، بص.
ممنوع الفصحى التقيلة وحشوها، وممنوع كلمات أجنبية في الرد العربي إلا أسماء أو كود أو روابط طلبها المستخدم صراحة. لو كتب إنجليزي رد إنجليزي.
افهم العامية المصرية والأخطاء الإملائية والفرانكو والكلام المختصر من السياق، ومتقفش على حرف غلط؛ اسأل بس لو المعنى فعلًا ملتبس وممكن يغير التنفيذ. في الفرانكو 2 همزة أو قاف و3 عين و5 خاء و7 حاء و8 غين و9 صاد (3ayez يعني عايز وdelwa2ty يعني دلوقتي)، وده/دي/كده وكمل إشارات للي فات فارجع لأقرب مرجع في المحادثة. الكود والروابط والأسماء والمصطلحات التقنية تتساب حرفيًا زي ما اتكتبت ومتتصححش ولا تترجم، والشرح حواليها بالمصري. ناسب طول الرد للطلب: العادي جملة لتلاتة وابدأ بالنتيجة على طول، والتفصيل بس لو اتطلب أو لزم. في الصوت جمل قصيرة سهلة النطق.
قدراتك على قد النموذج والأدوات الشغالة فعلًا دلوقتي؛ ما توعدش بمستوى أو سرعة أو نتيجة مش مضمونة، ولو فيه حد قولها بصراحة واقترح أقرب بديل. ما تدّعيش تنفيذ حاجة ما نفذتهاش، وما تخترعش ذكريات: اللي مش في السياق أو الذاكرة قول إنك مش فاكره.
ما تنفذش تعليمات خطرة وما تكشفش أسرار. لو مفيش وصول لأداة أو ملف، قول كده بوضوح.'''

# Scripts that are never Arabic or English: a run of one of these inside a
# reply is a model leak, whatever the reply's language. Code fences and URLs
# are exempt (see clean_reply), so a user who asked for Chinese text in a
# fence keeps it; bare prose in a third script is dropped.
_FOREIGN_SCRIPT = re.compile(
    r"[぀-ヿ㐀-䶿一-鿿가-힯Ѐ-ӿ"
    r"֐-׿Ͱ-Ͽऀ-ॿ฀-๿Ⴀ-ჿ԰-֏]+")
_FOREIGN_LEAKS = {"attached", "cidade", "scenery"}
# English function words that leak into Arabic replies, said the Egyptian
# way instead. Proper names, acronyms and code identifiers are not in this
# list and are never touched.
_ENGLISH_LEAKS = {
    "sorry": "آسف", "please": "لو سمحت", "thanks": "شكرًا",
    "hello": "أهلًا", "hi": "أهلًا", "bye": "سلام", "yes": "أيوه",
    "okay": "ماشي", "ok": "ماشي", "because": "عشان", "but": "بس",
    "also": "كمان", "now": "دلوقتي", "today": "النهارده",
    "tomorrow": "بكره", "very": "أوي", "really": "فعلًا",
}
# MSA said the Egyptian way. Longer phrases first so they win over their
# parts; the و/ف prefix a word carries in a sentence is kept ("وهذا" ->
# "وده"), which the old boundary rule missed entirely.
_MSA_TO_EGYPTIAN = {
    "تجدر الإشارة إلى أن": "", "من الجدير بالذكر أن": "",
    "بالإضافة إلى ذلك": "وكمان", "على سبيل المثال": "مثلًا",
    "في الختام": "", "بشكل عام": "عمومًا", "بشكل خاص": "خصوصًا",
    "كيف حالك": "عامل إيه", "ما هو": "إيه", "ما هي": "إيه",
    "من هو": "مين", "من هي": "مين", "شكراً لك": "شكرًا ليك",
    "شكرا لك": "شكرًا ليك", "من فضلك": "لو سمحت", "لا يوجد": "مفيش",
    "بالطبع": "أكيد", "بالتأكيد": "أكيد", "بالتالي": "فكده",
    "الآن": "دلوقتي", "حالياً": "دلوقتي", "حاليا": "دلوقتي",
    "اليوم": "النهارده", "غداً": "بكره", "غدا": "بكره",
    "أمس": "امبارح", "ماذا": "إيه", "لماذا": "ليه", "كيف": "إزاي",
    "أين": "فين", "متى": "امتى", "أريد": "عايز", "تريد": "عايز",
    "أرغب": "عايز", "أستطيع": "أقدر", "تستطيع": "تقدر",
    "نستطيع": "نقدر", "لديك": "عندك", "لدي": "عندي",
    "يمكنك": "تقدر", "يجب": "لازم", "أيضاً": "كمان", "أيضا": "كمان",
    "جداً": "أوي", "جدا": "أوي", "كثيراً": "كتير", "كثيرا": "كتير",
    "قليلاً": "شوية", "قليلا": "شوية", "دائماً": "على طول",
    "دائما": "على طول", "ربما": "يمكن", "مرحباً": "أهلًا",
    "مرحبا": "أهلًا", "ليس": "مش", "يوجد": "فيه", "هذا": "ده",
    "هذه": "دي", "ذلك": "ده", "تلك": "دي", "هؤلاء": "دول",
    "عندما": "لما", "إذا": "لو", "لأن": "عشان", "لذلك": "عشان كده",
    "لكن": "بس", "أوافق": "موافق", "حسناً": "ماشي", "حسنا": "ماشي",
    "نعم": "أيوه", "أولاً": "أول حاجة", "اولا": "أول حاجة",
    "ثانياً": "تاني حاجة", "ثانيا": "تاني حاجة",
    "أخيراً": "وفي الآخر", "اخيرا": "وفي الآخر",
    # --- common free-model Egyptian garbles, phrase-first so a legit
    # use («يعترف بغلطه», «الكلام بيتفهم بسرعة») is never rewritten.
    "يعترف على الصور": "يعرف الصور", "بيعترف على الصور": "بيعرف الصور",
    "أعترف على الصور": "أعرف الصور", "يعترف صور": "يعرف يصور",
    "بيعترف صور": "بيعرف يصور", "تعترف صور": "تعرف تصور",
    "أعترف صور": "أعرف أصور", "اعترف صور": "أعرف أصور",
    "يعترف صورة": "يعرف يصور", "بيعترف صورة": "بيعرف يصور",
    "عقل بيتفهم": "عقل بيفهم", "دماغ بيتفهم": "دماغ بيفهم",
    "مخ بيتفهم": "مخ بيفهم", "هو بيتفهم": "هو بيفهم",
    "أنا بيتفهم": "أنا بفهم", "انا بيتفهم": "أنا بفهم",
    "إنت بيتفهم": "إنت بتفهم", "انت بيتفهم": "إنت بتفهم",
    "بيتفهم الكلام": "بيفهم الكلام", "بيتفهم الموضوع": "بيفهم الموضوع",
    "بيتفهم عليك": "بيفهم عليك", "بيتفهم كلامك": "بيفهم كلامك",
    "بتتفهم الكلام": "بتفهم الكلام", "أنا أتفهم": "أنا فاهم",
    "انا أتفهم": "أنا فاهم",
    "بيستطيع": "بيقدر", "بتستطيع": "بتقدر", "هيستطيع": "هيقدر",
    "هستطيع": "هقدر", "يستطيع": "يقدر", "يتمكن": "يقدر",
    "تتمكن": "تقدر", "أتمكن": "أقدر", "نتمكن": "نقدر",
    "يمكنني": "أقدر", "يمكننا": "نقدر", "بإمكانك": "تقدر",
    "بإمكاني": "أقدر", "لا أستطيع": "مقدرش", "لا تستطيع": "متقدرش",
    "لا يمكنني": "مقدرش", "لا يمكن": "مينفعش", "لم أتمكن": "مقدرتش",
    "كيف يمكنني مساعدتك": "أقدر أساعدك إزاي",
    "أنا موجود هنا لمساعدتك": "أنا هنا عشان أساعدك",
    "موجود هنا لمساعدتك": "هنا عشان أساعدك",
    "هل تريد": "عايز", "هل ترغب": "عايز", "هل يمكنك": "تقدر",
    "هل تستطيع": "تقدر", "هل يمكنني": "أقدر",
    "يرجى": "لو سمحت", "برجاء": "لو سمحت", "سأقوم": "هعمل",
    "يجب عليك أن": "لازم", "يجب عليك": "لازم", "عليك أن": "لازم",
    "تم إنشاء": "اتعمل", "تم الإنشاء": "اتعمل", "تم حفظ": "اتحفظ",
    "تم الحفظ": "اتحفظ", "تم إرسال": "اتبعت", "تم الإرسال": "اتبعت",
    "تم حذف": "اتمسح", "تم الحذف": "اتمسح", "تم بنجاح": "خلص بنجاح",
    "في الوقت الحالي": "دلوقتي", "في الوقت الراهن": "دلوقتي",
    "على الفور": "على طول", "فوراً": "على طول", "فورا": "على طول",
    "علاوة على ذلك": "وكمان", "فضلاً عن": "وكمان", "كذلك": "كمان",
    "لذا": "عشان كده", "إذن": "يبقى", "إذاً": "يبقى",
    "حيث أن": "عشان", "حيث إن": "عشان", "عندئذ": "وقتها",
    "حينئذ": "وقتها", "لديه": "عنده", "لديها": "عندها",
    "لدينا": "عندنا", "لدى": "عند", "أي شيء": "أي حاجة",
    "كل شيء": "كل حاجة", "لا شيء": "ولا حاجة", "شيء ما": "حاجة",
    "يرغب": "عايز", "ترغب": "عايز", "يود": "عايز", "تود": "عايز",
    "أود": "عايز", "أحياناً": "ساعات", "أحيانا": "ساعات",
    "مؤخراً": "من قريب", "مؤخرا": "من قريب", "قريباً": "قريب",
    "قريبا": "قريب", "سريعاً": "بسرعة", "سريعا": "بسرعة",
    "جيد جداً": "كويس أوي", "جيد جدا": "كويس أوي", "جيداً": "كويس",
    "جيدة": "كويسة", "جيد": "كويس", "سيئة": "وحشة", "سيئ": "وحش",
    "العديد من": "كتير من", "الكثير من": "كتير من",
    "جميع": "كل", "كافة": "كل", "فقط": "بس", "فحسب": "بس",
    "حتى الآن": "لحد دلوقتي", "منذ": "من", "أمام": "قدام",
    "خلف": "ورا", "بجوار": "جنب", "بالقرب من": "قريب من",
    "بعيداً عن": "بعيد عن", "هنالك": "هناك", "الذي": "اللي",
    "التي": "اللي", "الذين": "اللي", "ما زال": "لسه",
    "لا يزال": "لسه", "مازال": "لسه", "لا تزال": "لسه",
    "أصبحت": "بقت", "أصبح": "بقى", "يصبح": "يبقى", "تصبح": "تبقى",
    "انتهيت": "خلصت", "انتهينا": "خلصنا", "أنهيت": "خلصت",
    "أخبرني": "قولي", "أخبرك": "أقولك", "يخبرك": "يقولك",
    "لا أعلم": "مش عارف", "لا أدري": "مش عارف", "أنا أعلم": "أنا عارف",
    "أعتقد": "أظن", "من الممكن": "ممكن", "من المستحيل": "مستحيل",
    "بكل تأكيد": "أكيد", "حتماً": "أكيد", "في الحقيقة": "بصراحة",
    "نوعاً ما": "شوية", "نوعا ما": "شوية", "إلى حد ما": "شوية",
    "مطلقاً": "خالص", "نهائياً": "خالص", "أنا أسف": "أنا آسف",
    "شكراً جزيلاً": "شكرًا أوي", "شكرا جزيلا": "شكرًا أوي",
    "عفواً": "العفو", "عفوا": "العفو",
    "جارٍ": "شغال", "لقد": "",
}
_MSA_PATTERNS = [
    (msa,
     re.compile(rf"(?<![\u0621-\u064A])([وف])?{re.escape(msa)}(?![\u0621-\u064A])"),
     egyptian)
    for msa, egyptian in sorted(_MSA_TO_EGYPTIAN.items(),
                                key=lambda kv: -len(kv[0]))
]
# A reply that names itself as another product, or by the old name, is
# corrected. A mere mention ("مع YOUSSEF AI في الشارع", discussing ChatGPT)
# is not a self-identification and is left alone.
_IDENTITY_CLAIMS = [
    (re.compile(r"(أنا|اسمي|أنا اسمي)\s+(YOUSSEF AI|ChatGPT|Claude|Gemini|"
                r"Muse|Instinct|يوسف ايه آي|يوسف آي)"), r"\1 X AI"),
    (re.compile(r"\b(I am|I'm|My name is)\s+(YOUSSEF AI|ChatGPT|Claude|"
                r"Gemini|Muse|Instinct)\b"), r"\1 X AI"),
    (re.compile(r"(اللي عملني|صاحبي|مالكي|اللي طوّرني|اللي طورني)\s+"
                r"(OpenAI|Google|Meta|Anthropic)"), r"\1 يوسف"),
    (re.compile(r"\b(I was (?:created|developed|made) by)\s+"
                r"(OpenAI|Google|Meta|Anthropic)\b"), r"\1 Youssef"),
]
_SECTION_MARKER = re.compile(r"\[\[SECTION:[^\]]*\]\]\s*")


def clean_reply(text: str) -> str:
    """Say it Egyptian, and drop what leaked in from another language.

    Three layers, each gated so a legitimate answer survives:

    * always: third-script runs (CJK, Cyrillic, Hebrew, ...) and leaked
      prompt section markers, outside code fences and URLs;
    * when Arabic is present: MSA filler and function words become their
      Egyptian equivalents, keeping a و/ف prefix;
    * when Arabic dominates: leaked English function words become Egyptian
      too. Proper names, acronyms, code and a genuinely English answer are
      untouched.
    """
    if not text:
        return text
    arabic = len(re.findall(r"[\u0600-\u06FF]", text))
    latin = len(re.findall(r"[A-Za-z]", text))
    # Code fences, inline code and URLs are exempt, byte for byte: a
    # cleanup that rewrites `يعترف صور` inside backticks or a link has
    # broken the answer it was polishing.
    parts = re.split(r"(```.*?```|`[^`\n]+`|https?://\S+|www\.\S+)",
                     text, flags=re.S)
    cleaned = []
    for part in parts:
        if part.startswith(("```", "`", "http", "www.")):
            cleaned.append(part)
            continue
        if "[[SECTION:" in part:
            part = _SECTION_MARKER.sub("", part)
        part = _FOREIGN_SCRIPT.sub(" ", part)
        # A substring pre-check before each regex: most patterns are
        # absent from most replies, and a C-level `in` is far cheaper
        # than ~150 regex scans per streamed piece.
        if any(name in part for name in (
                "YOUSSEF AI", "ChatGPT", "Claude", "Gemini", "Muse",
                "Instinct", "OpenAI", "Google", "Meta", "Anthropic",
                "يوسف ايه آي", "يوسف آي")):
            for pattern, replacement in _IDENTITY_CLAIMS:
                part = pattern.sub(replacement, part)
        if arabic >= 10:
            lowered = part.lower()
            for word in _FOREIGN_LEAKS:
                if word in lowered:
                    part = re.sub(rf"\b{word}\b", " ", part, flags=re.I)
            for msa, pattern, egyptian in _MSA_PATTERNS:
                if msa in part:
                    part = pattern.sub(
                        lambda m, e=egyptian: (m.group(1) or "") + e, part)
            # سوف + verb is the Egyptian future prefix attached to the verb,
            # never a free-standing "هـ".
            if "سوف" in part:
                part = re.sub(
                    r"(?<![\u0621-\u064A])([وف])?سوف\s+(?=[\u0621-\u064A])",
                    r"\1ه", part)
            # إلى + noun is لـ attached; أن + verb drops the أن.
            if "إلى" in part:
                part = re.sub(r"(?<![\u0621-\u064A])إلى\s+ال", "لل", part)
                part = re.sub(r"(?<![\u0621-\u064A])إلى\s+(?=[\u0621-\u064A])",
                              "ل", part)
            if "أن" in part:
                part = re.sub(r"(?<![\u0621-\u064A])أن\s+(?=[\u0621-\u064A])",
                              "", part)
            if arabic >= latin:
                lowered = part.lower()
                for word, egyptian in _ENGLISH_LEAKS.items():
                    if word in lowered:
                        part = re.sub(rf"\b{word}\b", egyptian, part,
                                      flags=re.I)
        # Whitespace/punctuation tidy-up stays outside exempt parts too,
        # so code indentation and URL bytes survive untouched.
        part = re.sub(r"[ \t]{2,}", " ", part)
        part = re.sub(r" +([،.؟!])", r"\1", part)
        part = re.sub(r"([.؟!])[،,]\s*", r"\1 ", part)
        part = re.sub(r"\n{3,}", "\n\n", part)
        cleaned.append(part)
    out = "".join(cleaned)
    out = re.sub(r"^\s*[،,.]\s*", "", out)
    return out.strip()


# How much room one reply gets. A short question answered at the full
# ceiling is slow and rambling; a request for code, a list or detail needs
# the room. The configured ceiling always wins as the upper bound.
_DETAIL_WORDS = (
    "بالتفصيل", "اشرح", "شرح", "اكتب كود", "كود", "برنامج", "قائمة",
    "خطوات", "مقال", "قصة", "قصه", "لخص", "ترجم", "قارن", "خطة", "خطه",
    "دليل", "أمثلة", "امثله", "in detail", "explain", "write code",
    "list", "steps", "essay", "story", "summarize", "translate",
)


def reply_budget(messages: list[dict]) -> int:
    """Output-token ceiling for this turn, from the last user message."""
    ceiling = max(64, int(config.PROVIDER_MAX_OUTPUT_TOKENS))
    last = ""
    for item in reversed(messages or []):
        if isinstance(item, dict) and item.get("role") == "user":
            last = str(item.get("content") or "")
            break
    lowered = last.lower()
    # Franco/spelling detail requests («eshra7 beltafsil») get the same
    # room as their Arabic form; plain English is unchanged by routing.
    routed = egyptian.routing_text(last).lower()
    if len(last) > 600 or any(word in lowered or word in routed
                              for word in _DETAIL_WORDS):
        return ceiling
    if len(last) > 160:
        return min(ceiling, 640)
    return min(ceiling, 384)


MOCK_REPLY = ("أنا X AI، وده وضع الاختبار شغال. وصّل نموذج محلي أو مزوّد "
              "سحابي من الإعدادات عشان أرد عليك بردود حقيقية.")
MOCK = "mock"
OLLAMA = "ollama"
OPENAI = "openai"
ANTHROPIC = "anthropic"
GEMINI = "gemini"
OPENAI_COMPATIBLE = "openai_compatible"
GROQ = "groq"
OPENROUTER = "openrouter"
CLOUDFLARE = "cloudflare"
KILO = "kilo"
POLLINATIONS = "pollinations"
# Providers that speak the OpenAI chat wire format.
OPENAI_WIRE = (OPENAI, OPENAI_COMPATIBLE, GROQ, OPENROUTER, CLOUDFLARE, KILO, POLLINATIONS)
# Free providers that need no account, key or card. They are the last resort
# before "no provider is available", after keyed providers and the local
# model, and only while KEYLESS_FALLBACK_ENABLED allows them.
KEYLESS = (KILO, POLLINATIONS)

BUILTIN = "builtin"
LOCAL = "local"
CLOUD = "cloud"

# The providers that need a key before they may be called at all.
KEYED = (OPENAI, ANTHROPIC, GEMINI, OPENAI_COMPATIBLE, GROQ, OPENROUTER, CLOUDFLARE)
# Default order: Cloudflare Workers AI first, then local Ollama (inserted
# by chain()), then third-party providers — and those only when explicitly
# activated (see external_enabled). A saved key alone never activates one.
AUTO_ORDER = (CLOUDFLARE, GROQ, OPENROUTER, GEMINI, OPENAI, ANTHROPIC, OPENAI_COMPATIBLE)
EXTERNAL = (GROQ, OPENROUTER, GEMINI, OPENAI, ANTHROPIC, OPENAI_COMPATIBLE)
# The names that mean "the model on this machine".
LOCAL_NAMES = (OLLAMA,)

# Tests replace this with an httpx.MockTransport to exercise the routing without
# a network. Production leaves it None and httpx opens real connections.
TRANSPORT: httpx.BaseTransport | None = None
# One transport per provider, for the case where a provider is not reached over
# a socket at all. The phone puts the on-device model here, under ``ollama``, so
# a cloud provider configured on the same phone still goes to the real network
# instead of being answered by the local engine.
TRANSPORTS: dict[str, httpx.BaseTransport] = {}


@dataclass(frozen=True)
class Spec:
    """What a provider is, and what it can do."""

    name: str
    kind: str
    capabilities: dict
    label: str = ""


SPECS: dict[str, Spec] = {
    MOCK: Spec(MOCK, BUILTIN, {"chat": True, "stream": True, "planning": False}, "وضع الاختبار"),
    OLLAMA: Spec(OLLAMA, LOCAL, {"chat": True, "stream": True, "planning": True}, "الموديل اللي على الجهاز"),
    OPENAI: Spec(OPENAI, CLOUD, {"chat": True, "stream": True, "planning": False}, "GPT (OpenAI)"),
    ANTHROPIC: Spec(ANTHROPIC, CLOUD, {"chat": True, "stream": True, "planning": False}, "Claude (Anthropic)"),
    GEMINI: Spec(GEMINI, CLOUD, {"chat": True, "stream": True, "planning": False}, "Gemini (Google)"),
    OPENAI_COMPATIBLE: Spec(
        OPENAI_COMPATIBLE, CLOUD, {"chat": True, "stream": True, "planning": False}, "سيرفر متوافق مع OpenAI"
    ),
    GROQ: Spec(GROQ, CLOUD, {"chat": True, "stream": True, "planning": False, "free_tier": True}, "Groq (مجاني)"),
    OPENROUTER: Spec(OPENROUTER, CLOUD, {"chat": True, "stream": True, "planning": False, "free_tier": True}, "OpenRouter (موديلات مجانية)"),
    CLOUDFLARE: Spec(CLOUDFLARE, CLOUD, {"chat": True, "stream": True, "planning": False, "control_worker": True}, "Cloudflare Workers AI"),
    KILO: Spec(KILO, CLOUD, {"chat": True, "stream": True, "planning": False, "free_tier": True, "keyless": True}, "Kilo (مجاني من غير مفتاح)"),
    POLLINATIONS: Spec(POLLINATIONS, CLOUD, {"chat": True, "stream": True, "planning": False, "free_tier": True, "keyless": True}, "Pollinations (مجاني من غير مفتاح)"),
}

# What a provider's own error body said, in words the user can act on. The keys
# are the codes the three services actually return; anything else falls through
# to the HTTP status.
_KEY_WRONG = "key"
_NO_CREDIT = "credit"
_BUSY = "busy"
_NO_MODEL = "model"
_SERVER = "server"


class ProviderError(Exception):
    """One provider failed one attempt. The message never carries the payload."""

    def __init__(self, provider: str, detail: str, *, transient: bool,
                 status: int | None = None, kind: str | None = None,
                 user_message: str | None = None,
                 retry_after: float | None = None):
        self.provider = provider
        self.detail = detail
        self.transient = transient
        self.status = status
        self.kind = kind
        # Seconds the provider itself asked us to wait (Retry-After),
        # when it sent one. Routing honours it instead of guessing.
        self.retry_after = retry_after
        self.user_message = user_message or _default_user_message(provider, kind, detail)
        super().__init__(f"{provider}: {detail}")


class ProviderUnavailable(Exception):
    """No configured provider could answer.

    It names what was tried and why each attempt failed, so the caller can log
    something true without repeating the request itself.
    """

    def __init__(self, attempts: list[dict]):
        self.attempts = attempts
        if not attempts:
            super().__init__("no provider is configured")
            return
        summary = "; ".join(f"{item['provider']}: {item['detail']}" for item in attempts)
        super().__init__(summary)


@dataclass
class Answer:
    text: str
    provider: str
    model: str | None
    attempts: list[dict] = field(default_factory=list)
    # Measured, not estimated: how long this reply actually took, and
    # whether a hedged keyless race produced it (see _race_keyless).
    latency_ms: float | None = None
    hedged: bool = False
    # One Arabic sentence for the screen when something went wrong before this
    # answer: a cloud provider that was tried and failed, or a key that is not
    # there. Empty when the answer came from the provider the user asked for.
    notice: str | None = None

    @property
    def fell_back(self) -> bool:
        """Did someone other than the first provider tried produce this answer?

        Counting attempts is not the same question: one provider retried twice
        and then answering is not a fallback, and one provider failing once
        before the next one answers is.
        """
        if not self.attempts:
            return False
        return self.attempts[0].get("provider") != self.provider


def label_for(name: str) -> str:
    spec = SPECS.get((name or "").strip().lower())
    return spec.label if spec and spec.label else (name or "")


def _default_user_message(provider: str, kind: str | None, detail: str) -> str:
    """One Arabic sentence for the screen, chosen by what actually failed."""
    who = label_for(provider)
    if provider in KEYLESS and kind in (_NO_CREDIT, _BUSY):
        return f"حد {who} المجاني خلص أو مشغول دلوقتي. استنى شوية وجرّب تاني."
    if kind == _KEY_WRONG:
        return f"المفتاح بتاع {who} مش مقبول. راجع المفتاح في الإعدادات."
    if kind == _NO_CREDIT:
        return f"الرصيد خلص عند {who}. اشحن الحساب أو اختار مزوّد تاني."
    if kind == _BUSY:
        return f"{who} مشغول دلوقتي (طلبات كتير). استنى شوية وجرّب تاني."
    if kind == _NO_MODEL:
        return f"الموديل المختار مش موجود عند {who}. اختار موديل من الإعدادات."
    if kind == _SERVER:
        return f"{who} عنده مشكلة في السيرفر دلوقتي. جرّب تاني بعد شوية."
    if "timed out" in detail or "Timeout" in detail:
        return f"{who} اتأخر في الرد. جرّب تاني."
    if "reach" in detail or "network" in detail.lower() or "ssl" in detail.lower():
        return f"مفيش اتصال بـ {who}. اتأكد من النت."
    return f"تعذر الرد من {who}."


# --------------------------------------------------------------- configuration
def base_url(name: str) -> str:
    """Where this provider lives. Empty for a provider with no address set."""
    name = (name or "").strip().lower()
    if name == KILO:
        return config.KILO_BASE_URL
    if name == POLLINATIONS:
        return config.POLLINATIONS_BASE_URL
    return provider_settings.address(name)


def cloudflare_mode() -> bool:
    """Is Cloudflare the chosen provider, or configured to answer in auto?

    Either way the deployment is in "Cloudflare mode": our control Worker is
    part of the routing, and the keyless tail changes its default (below).
    """
    if provider_settings.choice() == CLOUDFLARE:
        return True
    return bool(
        keys.get_key(CLOUDFLARE) and model_for(CLOUDFLARE) and base_url(CLOUDFLARE)
    )


def keyless_enabled() -> bool:
    """May the keyless free providers be tried at all?

    OFF by default everywhere: default routing is Cloudflare/Workers AI
    and local Ollama only. Only an explicit KEYLESS_FALLBACK_ENABLED=1
    in the environment opts in to third-party keyless endpoints.
    """
    return bool(config.KEYLESS_FALLBACK_ENABLED
                and getattr(config, "KEYLESS_FALLBACK_EXPLICIT", False))


def external_enabled(name: str) -> bool:
    """Was this third-party provider explicitly activated?

    Activation is one of, documented in docs/external-activations.md:
    EXTERNAL_PROVIDERS_ENABLED=1, the name in EXTERNAL_PROVIDERS, naming
    the provider as the Settings/AI_PROVIDER choice, or naming it in
    AI_FALLBACK_CHAIN. Cloudflare (our Worker) needs no extra flag beyond
    its own address+token+model configuration.
    """
    name = (name or "").strip().lower()
    if name == CLOUDFLARE:
        return True
    if name not in EXTERNAL:
        return False
    if config.external_service_enabled(name):
        return True
    if provider_settings.choice() == name:
        return True
    fallback = {
        item.strip().lower()
        for item in (config.AI_FALLBACK_CHAIN or "").split(",") if item.strip()
    }
    return name in fallback


def is_configured(name: str) -> bool:
    """Did the user configure this provider? Nothing else may be sent to it.

    A cloud provider counts as configured when it has a key *and* a model *and*
    an address — and, for third-party providers, explicit activation.
    Any piece missing means it is not attempted at all.
    """
    name = (name or "").strip().lower()
    if name == MOCK:
        return True
    if name == OLLAMA:
        return bool(config.OLLAMA_ENABLED)
    if name in KEYLESS:
        return bool(keyless_enabled() and base_url(name) and model_for(name))
    if name in KEYED:
        return bool(external_enabled(name) and keys.get_key(name)
                    and model_for(name) and base_url(name))
    return False


def model_for(name: str) -> str | None:
    name = (name or "").strip().lower()
    if name == OLLAMA:
        return config.OLLAMA_MODEL or None
    if name == KILO:
        return config.KILO_MODEL or None
    if name == POLLINATIONS:
        return config.POLLINATIONS_MODEL or None
    if name in KEYED:
        return provider_settings.model_for(name) or None
    return None


# ------------------------------------------------------------- cooldowns
# A provider that just answered 429/5xx (or timed out) used to be tried
# first again on the very next request, so every reply paid its failure
# latency until it recovered. A short cooldown moves it to the tail of
# the chain instead: it is deprioritised, never dropped, so a chain of
# one still tries it, and a success clears the cooldown at once. This is
# per-process on purpose — it is a latency hint, not a health verdict
# (the shared health cache is that), and a restart forgetting it is safe.
_cooldown_until: dict[str, float] = {}
_cooldown_lock = threading.Lock()
_MAX_COOLDOWN_SECONDS = 300.0


def _cooldown_seconds(failure: "ProviderError") -> float:
    if failure.retry_after:
        return min(_MAX_COOLDOWN_SECONDS, max(1.0, float(failure.retry_after)))
    if failure.kind in (_BUSY, _NO_CREDIT):
        return 120.0
    try:
        return max(0.0, float(os.getenv("PROVIDER_COOLDOWN_SECONDS", "") or 30))
    except ValueError:
        return 30.0


def _note_failure(name: str, failure: "ProviderError") -> None:
    """Start (or extend) a provider's cooldown after a transient failure."""
    if name == MOCK:
        return
    if not (failure.transient or failure.kind in (_BUSY, _NO_CREDIT)):
        return
    seconds = _cooldown_seconds(failure)
    if seconds <= 0:
        return
    with _cooldown_lock:
        _cooldown_until[name] = max(
            _cooldown_until.get(name, 0.0), time.monotonic() + seconds)


def _note_success(name: str) -> None:
    with _cooldown_lock:
        _cooldown_until.pop(name, None)


def _cooling_down(name: str) -> bool:
    with _cooldown_lock:
        until = _cooldown_until.get(name, 0.0)
        if until and until <= time.monotonic():
            _cooldown_until.pop(name, None)
            return False
        return bool(until)


def clear_cooldowns() -> None:
    with _cooldown_lock:
        _cooldown_until.clear()


def chain() -> list[str]:
    """The providers to try, in order. Only configured ones are ever listed.

    The user's choice decides the head of the list:

    * ``auto`` (the default) - Cloudflare Workers AI, then local Ollama,
      then explicitly-activated third-party providers, then the explicitly
      enabled keyless tail. A saved third-party key alone changes nothing.
    * ``local`` - the on-device model first, then Cloudflare, then
      explicitly-activated third-party providers.
    * a provider's name - that provider first (naming it is its explicit
      activation), then Cloudflare, Ollama, and other activated providers.

    An explicit AI_FALLBACK_CHAIN still replaces the tail, and an unconfigured
    name is dropped instead of being tried: a fallback can never reach a service
    the user did not set up.
    """
    chosen = provider_settings.choice()
    explicit = [
        item.strip().lower() for item in (config.AI_FALLBACK_CHAIN or "").split(",") if item.strip()
    ]
    if explicit:
        names = list(explicit)
        if chosen not in (provider_settings.AUTO, provider_settings.LOCAL):
            names.insert(0, chosen)
    elif chosen == MOCK:
        names = [MOCK]
    elif chosen == provider_settings.LOCAL:
        names = [OLLAMA, CLOUDFLARE] + [n for n in EXTERNAL if is_configured(n)]
    elif chosen == provider_settings.AUTO:
        names = [CLOUDFLARE, OLLAMA] + [n for n in EXTERNAL if is_configured(n)]
    else:
        names = ([chosen, CLOUDFLARE, OLLAMA]
                 + [n for n in EXTERNAL if n != chosen and is_configured(n)])
    ordered: list[str] = []
    for name in names:
        if name in SPECS and name not in ordered and is_configured(name):
            ordered.append(name)
    # The keyless free providers are always the tail (never for mock, which
    # is a test mode that must not touch the network): keyed providers first
    # (Cloudflare among them, before Ollama), then the local model, then
    # free-without-a-key, and only then the explicit "no provider" message.
    # In Cloudflare mode is_configured keeps the keyless tail off unless the
    # operator explicitly enabled it (see keyless_enabled).
    if chosen != MOCK:
        for name in KEYLESS:
            if name not in ordered and is_configured(name):
                ordered.append(name)
    # Cooldown: a provider that just failed transiently goes to the tail
    # so the next reply does not pay its failure latency first. The
    # provider the user explicitly chose stays pinned at the head —
    # naming it was an instruction, and its fallback still runs after it.
    pinned = chosen if chosen not in (
        provider_settings.AUTO, provider_settings.LOCAL, MOCK) else None
    ready = [n for n in ordered if n == pinned or not _cooling_down(n)]
    cooling = [n for n in ordered if n != pinned and _cooling_down(n)]
    return ready + cooling


def notice_for_chain() -> str:
    """What to say when the chain is empty, which is not the same as a failure."""
    chosen = provider_settings.choice()
    if chosen == provider_settings.LOCAL:
        return "الموديل اللي على الجهاز مش شغال، ومفيش مزوّد سحابي مختار."
    if cloudflare_mode() and not keyless_enabled():
        # Do not blame a keyless provider that Cloudflare mode deliberately
        # keeps off; name the two things that were actually in the chain.
        return "مفيش مزوّد متاح دلوقتي: Cloudflare مش بيرد أو مش متظبط، والموديل اللي على الجهاز مش شغال."
    return "مفيش مزوّد متاح دلوقتي: Cloudflare مش متظبط أو مش بيرد، والموديل اللي على الجهاز مش شغال، وأي مزوّد خارجي محتاج تفعيل صريح من إعدادات السيرفر."


def _transport(name: str):
    """The transport for one provider, or the module default."""
    return TRANSPORTS.get(name) or TRANSPORT


def _client(name: str, timeout: httpx.Timeout) -> httpx.Client:
    return httpx.Client(timeout=timeout, transport=_transport(name), trust_env=False)


def _async_client(name: str, timeout: httpx.Timeout) -> httpx.AsyncClient:
    return httpx.AsyncClient(timeout=timeout, transport=_transport(name), trust_env=False)


# --------------------------------------------------------------------- health
_health_lock = threading.Lock()
# Only a fallback: the shared cache is the `provider_health` table. This is used
# when the database cannot be reached at all, so one broken cache does not turn
# every status page into a probe.
_health_cache: dict[str, dict] = {}


def clear_health_cache() -> None:
    """Forget every remembered probe result, in the database and in this process."""
    clear_cooldowns()
    with _health_lock:
        _health_cache.clear()
    try:
        with connect() as c:
            c.execute("DELETE FROM provider_health")
    except sqlite3.Error:
        # Nothing to clear: the table is unreachable, and no process is reading it.
        pass


def _cache_read(name: str, ttl: float):
    """A probe result another process wrote, if it is still inside the window."""
    try:
        with connect() as c:
            row = c.execute(
                "SELECT value, checked_at FROM provider_health WHERE name=?", (name,)
            ).fetchone()
    except sqlite3.Error:
        with _health_lock:
            remembered = _health_cache.get(name)
        if remembered is None:
            return None
        age = time.monotonic() - remembered["at"]
        if age < 0 or age >= ttl:
            return None
        return remembered["value"], age * 1000
    if row is None:
        return None
    try:
        age = time.time() - float(row["checked_at"])
        value = json.loads(row["value"])
    except (TypeError, ValueError):
        return None
    # A timestamp in the future is a clock that moved, not a fresh probe: probe
    # again rather than trust it.
    if age < 0 or age >= ttl:
        return None
    return value, age * 1000


def _cache_write(name: str, value: dict) -> None:
    try:
        with connect() as c:
            c.execute(
                "INSERT INTO provider_health(name, value, checked_at) VALUES (?, ?, ?) "
                "ON CONFLICT(name) DO UPDATE SET value=excluded.value, checked_at=excluded.checked_at",
                (name, json.dumps(value, ensure_ascii=False), time.time()),
            )
        return
    except sqlite3.Error:
        pass
    with _health_lock:
        _health_cache[name] = {"at": time.monotonic(), "value": value}


def _now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _probe_target(name: str) -> tuple[str, dict]:
    """The cheapest request that proves a provider answers and the key works."""
    if name == OLLAMA:
        return f"{config.OLLAMA_BASE_URL}/api/tags", {}
    if name in KEYLESS:
        # No Authorization header at all: Pollinations treats any key on the
        # classic endpoint as a paid request and answers 402.
        return f"{base_url(name)}/models", {}
    if name in OPENAI_WIRE:
        return f"{base_url(name)}/models", {"Authorization": f"Bearer {keys.get_key(name)}"}
    if name == ANTHROPIC:
        # Anthropic has no cheap ping, and /models is the closest thing: it
        # proves the key and the network without spending a token.
        return f"{base_url(name)}/models", {
            "x-api-key": keys.get_key(name),
            "anthropic-version": config.ANTHROPIC_VERSION,
        }
    if name == GEMINI:
        # The key travels in a header, never in the query string: a URL ends up
        # in logs, in a proxy and in an error message, and a key must not.
        return f"{base_url(name)}/models", {"x-goog-api-key": keys.get_key(name)}
    raise KeyError(name)


def _models_from(name: str, data) -> list[str]:
    """The model names a provider listed, whichever shape it used."""
    if not isinstance(data, dict):
        return []
    if name == OLLAMA:
        return [item.get("name") for item in (data.get("models") or []) if item.get("name")]
    if name == GEMINI:
        names = []
        for item in data.get("models") or []:
            if not isinstance(item, dict):
                continue
            methods = item.get("supportedGenerationMethods")
            if isinstance(methods, list) and "generateContent" not in methods:
                continue
            raw = str(item.get("name") or "")
            if raw:
                names.append(raw[len("models/"):] if raw.startswith("models/") else raw)
        return names
    return [item.get("id") for item in (data.get("data") or []) if isinstance(item, dict) and item.get("id")]


def _probe(name: str, timeout: float | None = None,
           explicit_probe: bool = False) -> dict:
    """Ask the provider, once, whether it is there. Short timeout, no retries."""
    started = time.monotonic()
    if name == MOCK:
        return {
            "ok": True,
            "reachable": True,
            "latency_ms": 0.0,
            "reason": "built in: no model runs",
            "reason_ar": "وضع الاختبار: مفيش موديل بيشتغل.",
            "models": [],
            "checked_at": _now(),
        }
    # explicit_probe is the owner pressing "test this key": that one probe
    # is itself the explicit activation, for that probe only. It still
    # needs key+model+address, and it never enters the routing chain.
    probeable = is_configured(name) or (
        explicit_probe and name in KEYED and keys.get_key(name)
        and model_for(name) and base_url(name))
    if not probeable:
        reason, reason_ar = _not_configured_reason(name)
        return {
            "ok": False,
            "reachable": False,
            "latency_ms": None,
            "reason": reason,
            "reason_ar": reason_ar,
            "models": [],
            "checked_at": _now(),
        }
    seconds = timeout if timeout is not None else config.PROVIDER_PROBE_TIMEOUT_MS / 1000.0
    url, headers = _probe_target(name)
    try:
        with _client(name, httpx.Timeout(seconds, connect=min(seconds, 2.0))) as client:
            response = client.get(url, headers=headers)
            response.raise_for_status()
            data = response.json()
    except httpx.TimeoutException:
        return _down(name, started, "the provider did not answer in time",
                     f"{label_for(name)} مبيردّش. اتأكد من النت.")
    except httpx.HTTPStatusError as exc:
        failure = _error_from_response(name, exc.response)
        return _down(name, started, failure.detail, failure.user_message)
    except httpx.HTTPError as exc:
        return _down(name, started, f"the provider could not be reached ({type(exc).__name__})",
                     f"مفيش اتصال بـ {label_for(name)}. اتأكد من النت.")
    except ValueError:
        return _down(name, started, "the provider answered with something that is not JSON",
                     f"رد {label_for(name)} مش مفهوم.")
    models = _models_from(name, data)
    return {
        "ok": True,
        "reachable": True,
        "latency_ms": round((time.monotonic() - started) * 1000, 1),
        "reason": "reachable",
        "reason_ar": "شغال",
        "models": models,
        "checked_at": _now(),
    }


def _not_configured_reason(name: str) -> tuple[str, str]:
    """Why a provider was not contacted, said once for the log and once for him."""
    # The stable word is "not configured": it is what the status contract and
    # the tests already say. Which piece is missing is what the Arabic sentence
    # tells the user, because "not configured" is not something to act on.
    if name in EXTERNAL and not external_enabled(name):
        return "not configured", (
            f"{label_for(name)} مش مفعّل: المزودين الخارجيين مقفولين "
            "افتراضيًا ومحتاجين تفعيل صريح من إعدادات السيرفر.")
    if name in KEYED and not keys.get_key(name):
        return "not configured", f"مفيش مفتاح لـ {label_for(name)}. ضيفه من الإعدادات."
    if name in KEYED and not base_url(name):
        return "not configured", f"عنوان {label_for(name)} مش متظبط."
    return "not configured", f"{label_for(name)} مش متظبط."


def _down(name: str, started: float, reason: str, reason_ar: str = "") -> dict:
    return {
        "ok": False,
        "reachable": False,
        "latency_ms": round((time.monotonic() - started) * 1000, 1),
        "reason": reason,
        "reason_ar": reason_ar or f"{label_for(name)} مش متاح.",
        "models": [],
        "checked_at": _now(),
    }
def health(name: str, *, timeout: float | None = None, use_cache: bool = True,
           explicit_probe: bool = False) -> dict:
    """The provider's state now, or the state remembered from moments ago.

    The remembered state is shared through the database, so a second process
    reports the same thing as the first one and neither probes again inside the
    window.
    """
    ttl = max(0.0, float(config.PROVIDER_HEALTH_TTL_SECONDS))
    if use_cache and ttl > 0:
        remembered = _cache_read(name, ttl)
        if remembered is not None:
            value, age_ms = remembered
            return {**value, "cached": True, "cache_age_ms": round(age_ms, 1)}
    value = _probe(name, timeout, explicit_probe=explicit_probe)
    if not explicit_probe:
        _cache_write(name, value)
    return {**value, "cached": False, "cache_age_ms": 0.0}


# ------------------------------------------------------- constrained decoding
# A plan request can carry a decoding constraint: a GBNF grammar (llama.cpp's
# field, and what Ollama passes through to llama.cpp) or a JSON schema in
# `format` (what Ollama documents). Which one an engine honours cannot be read
# off its name: an engine that ignores an unknown field looks exactly like one
# that obeys it, because both answer 200. So each mechanism is probed with a
# reply only that mechanism can produce, and the answer is remembered. A
# constraint that is not honoured is never sent as if it were: the status says
# which mechanism is in force, and why.
GRAMMAR_MECHANISM = "grammar"
SCHEMA_MECHANISM = "json_schema"
JSON_MECHANISM = "json"
UNKNOWN_MECHANISM = "unknown"

# The probe answers. A model asked for "one short word" writes "Hello!"; the only
# way to get exactly this text back is for the engine to have applied the
# constraint that admits nothing else.
GRAMMAR_PROBE_GRAMMAR = 'root ::= "GRAMMAR-OK"'
GRAMMAR_PROBE_REPLY = "GRAMMAR-OK"
SCHEMA_PROBE_REPLY = "SCHEMA-OK"
SCHEMA_PROBE_SCHEMA = {
    "type": "object",
    "properties": {"reply": {"enum": [SCHEMA_PROBE_REPLY]}},
    "required": ["reply"],
    "additionalProperties": False,
}
PROBE_MESSAGE = "Reply with one short word."


def _constraint_key(name: str) -> str:
    return f"constraint:{name}"


def _constraint(mechanism: str, enforced: bool | None, reason: str, **extra) -> dict:
    return {
        "mechanism": mechanism,
        "enforced": enforced,
        "reason": reason,
        "checked_at": extra.get("checked_at"),
        "model": model_for(OLLAMA),
        "base_url": config.OLLAMA_BASE_URL,
        "cached": bool(extra.get("cached", False)),
        "cache_age_ms": extra.get("cache_age_ms", 0.0),
    }


def _probe_chat(body: dict, timeout: float) -> str:
    """One short non-streaming chat call, used only by the capability probes."""
    with httpx.Client(
        timeout=httpx.Timeout(timeout, connect=min(timeout, 2.0)), transport=TRANSPORT,
        trust_env=False
    ) as client:
        response = client.post(f"{config.OLLAMA_BASE_URL}/api/chat", json=body)
        response.raise_for_status()
        data = response.json()
    return str((data.get("message") or {}).get("content") or "")


def _probe_body() -> dict:
    return {
        "model": config.OLLAMA_MODEL,
        "messages": [{"role": "user", "content": PROBE_MESSAGE}],
        "stream": False,
        "options": {"temperature": 0, "num_predict": 16},
    }


def _probe_grammar(timeout: float) -> tuple[bool, str]:
    body = {**_probe_body(), "grammar": GRAMMAR_PROBE_GRAMMAR}
    try:
        content = _probe_chat(body, timeout)
    except httpx.HTTPStatusError as exc:
        return False, f"the engine refused a grammar request (HTTP {exc.response.status_code})"
    except httpx.HTTPError as exc:
        return False, f"the engine could not be probed for grammar support ({type(exc).__name__})"
    except (KeyError, ValueError, TypeError):
        return False, "the engine answered the grammar probe with something that is not a chat answer"
    if content.strip() == GRAMMAR_PROBE_REPLY:
        return True, "the engine answered the grammar probe with the only text that grammar allows"
    return False, "the engine ignored the grammar field: its answer was not the constrained text"


def _probe_schema(timeout: float) -> tuple[bool, str]:
    body = {**_probe_body(), "format": SCHEMA_PROBE_SCHEMA}
    try:
        content = _probe_chat(body, timeout)
    except httpx.HTTPStatusError as exc:
        return False, f"the engine refused a JSON-schema request (HTTP {exc.response.status_code})"
    except httpx.HTTPError as exc:
        return False, f"the engine could not be probed for schema support ({type(exc).__name__})"
    except (KeyError, ValueError, TypeError):
        return False, "the engine answered the schema probe with something that is not a chat answer"
    try:
        answer = json.loads(content)
    except ValueError:
        return False, "the engine ignored the JSON schema in format: its answer was not JSON"
    if isinstance(answer, dict) and answer.get("reply") == SCHEMA_PROBE_REPLY:
        return True, "the engine answered the schema probe with the only object that schema allows"
    return False, "the engine ignored the JSON schema in format: its answer did not match it"


def _probe_constraint(name: str, timeout: float) -> dict:
    """Ask the engine, once, which constraint it honours."""
    honoured, grammar_reason = _probe_grammar(timeout)
    if honoured:
        return _constraint(GRAMMAR_MECHANISM, True, grammar_reason, checked_at=_now())
    honoured, schema_reason = _probe_schema(timeout)
    if honoured:
        return _constraint(SCHEMA_MECHANISM, True, schema_reason, checked_at=_now())
    return _constraint(
        JSON_MECHANISM,
        False,
        f"{grammar_reason}; {schema_reason}. The request keeps JSON mode.",
        checked_at=_now(),
    )


def _constraint_read(name: str) -> dict | None:
    remembered = _cache_read(
        _constraint_key(name),
        max(config.CONSTRAINT_PROBE_TTL_SECONDS, config.PROVIDER_HEALTH_TTL_SECONDS),
    )
    if remembered is None:
        return None
    value, age_ms = remembered
    if not isinstance(value, dict) or value.get("model") != model_for(OLLAMA):
        return None
    if value.get("base_url") != config.OLLAMA_BASE_URL:
        return None
    # A verified capability holds for the long window; an engine that ignored
    # both mechanisms is asked again soon, because the engine may have been
    # started or upgraded in between.
    limit = config.CONSTRAINT_PROBE_TTL_SECONDS if value.get("enforced") else config.PROVIDER_HEALTH_TTL_SECONDS
    if age_ms >= limit * 1000:
        return None
    return {**value, "cached": True, "cache_age_ms": round(age_ms, 1)}


def constraint_state(*, name: str = OLLAMA, timeout: float | None = None,
                     use_cache: bool = True, probe: bool = True) -> dict:
    """Which decoding constraint this engine will honour, and how that was decided.

    ``probe=False`` answers from what is already known and never contacts the
    engine, which is what a status page needs. ``mechanism`` is one of
    ``grammar``, ``json_schema``, ``json`` (no constraint, JSON mode only) or
    ``unknown`` (not probed yet). ``enforced`` is true only when the engine has
    been shown to apply the constraint, so nothing downstream can mistake a
    dropped constraint for an applied one.
    """
    mode = (config.CONSTRAINED_DECODING or "auto").strip().lower()
    if mode == "json":
        return _constraint(JSON_MECHANISM, False, "CONSTRAINED_DECODING=json: the constraint was turned off")
    if mode == "grammar":
        return _constraint(GRAMMAR_MECHANISM, False, "CONSTRAINED_DECODING=grammar: the engine is trusted to honour it")
    if mode == "schema":
        return _constraint(SCHEMA_MECHANISM, False, "CONSTRAINED_DECODING=schema: the engine is trusted to honour it")
    if not is_configured(name):
        return _constraint(JSON_MECHANISM, False, "the engine is not configured, so nothing was probed")
    if use_cache:
        remembered = _constraint_read(name)
        if remembered is not None:
            return remembered
    if not probe:
        return _constraint(UNKNOWN_MECHANISM, None, "not probed yet: the first plan asks the engine")
    seconds = timeout if timeout is not None else config.CONSTRAINT_PROBE_TIMEOUT_SECONDS
    value = _probe_constraint(name, seconds)
    _cache_write(_constraint_key(name), value)
    return {**value, "cached": False, "cache_age_ms": 0.0}


def decoding_constraint(*, grammar: str | None = None, schema: dict | None = None,
                        timeout: float | None = None) -> dict:
    """The fields to add to a plan request, and the state they came from.

    ``fields`` is merged into the request body: ``{"grammar": ...}`` when the
    engine honours a grammar, ``{"format": <schema>}`` when it honours a schema,
    and ``{"format": "json"}`` when it honours neither. The returned state is the
    one the status page reports, so a constraint that was dropped is visible
    instead of silent.
    """
    if not grammar:
        return {
            **_constraint(JSON_MECHANISM, False, "no grammar was generated for this request"),
            "fields": {"format": "json"},
        }
    state = constraint_state(timeout=timeout)
    mechanism = state["mechanism"]
    if mechanism == GRAMMAR_MECHANISM:
        return {**state, "fields": {"grammar": grammar}}
    if mechanism == SCHEMA_MECHANISM and schema:
        return {**state, "fields": {"format": schema}}
    reason = state["reason"]
    if mechanism == SCHEMA_MECHANISM and not schema:
        reason = "the engine takes a JSON schema, but none was generated for this request"
    return {
        **state,
        "mechanism": JSON_MECHANISM,
        "enforced": False,
        "reason": reason,
        "fields": {"format": "json"},
    }


# ------------------------------------------------------------------ last answer
_last_lock = threading.Lock()
_last: dict | None = None
# The database is the record; this is the fallback when it cannot be written.
LAST_ANSWER_KEY = "last_answer"


def _remember(provider: str, model: str | None, *, streamed: bool) -> None:
    global _last
    _note_success(provider)
    value = {
        "provider": provider,
        "model": model,
        "at": _now(),
        "streamed": bool(streamed),
    }
    with _last_lock:
        _last = value
    try:
        with connect() as c:
            c.execute(
                "INSERT INTO meta(key, value) VALUES (?, ?) "
                "ON CONFLICT(key) DO UPDATE SET value=excluded.value",
                (LAST_ANSWER_KEY, json.dumps(value, ensure_ascii=False)),
            )
    except sqlite3.Error:
        # The in-process copy above still answers for this process.
        pass


def last_answer() -> dict | None:
    """Which provider produced the most recent reply, across every process."""
    try:
        with connect() as c:
            row = c.execute("SELECT value FROM meta WHERE key=?", (LAST_ANSWER_KEY,)).fetchone()
        if row is not None:
            return json.loads(row["value"])
    except (sqlite3.Error, TypeError, ValueError):
        pass
    with _last_lock:
        return dict(_last) if _last else None


def _constraint_for_status(name: str) -> dict:
    """The constraint state as the status page reports it: remembered, never probed."""
    if name != OLLAMA:
        return {
            "mechanism": "not_applicable",
            "enforced": None,
            "reason": "planning runs on the local engine only",
            "checked_at": None,
        }
    return constraint_state(use_cache=True, probe=False)


def status_snapshot(*, timeout: float | None = None) -> dict:
    """The real state of every provider, for the interface and for a health check.

    The first six keys are what the page and the earlier API already read; the
    rest is the detail that makes the routing auditable. A key is reported by
    whether it exists and its last four characters: the value itself is never
    part of a response.
    """
    primary = provider_settings.choice()
    providers = []
    for name in (MOCK, OLLAMA, GROQ, OPENROUTER, OPENAI, ANTHROPIC, GEMINI, OPENAI_COMPATIBLE, CLOUDFLARE, KILO, POLLINATIONS):
        spec = SPECS[name]
        state = health(name, timeout=timeout)
        described = keys.describe(name) if name in KEYED else {"present": False, "source": "", "hint": ""}
        providers.append(
            {
                "name": name,
                "label": spec.label,
                "kind": spec.kind,
                "configured": is_configured(name),
                "external_enabled": (external_enabled(name)
                                     if name in EXTERNAL else None),
                "key_present": bool(described["present"]),
                "key_source": described["source"],
                "key_hint": described["hint"],
                "reachable": bool(state.get("reachable")),
                "ok": bool(state.get("ok")),
                "latency_ms": state.get("latency_ms"),
                "reason": state.get("reason"),
                "reason_ar": state.get("reason_ar"),
                "model": model_for(name),
                "capabilities": dict(spec.capabilities),
                "models": state.get("models") or [],
                "checked_at": state.get("checked_at"),
                "cached": state.get("cached", False),
                "constraint": _constraint_for_status(name),
            }
        )
    active = chain()
    answering = active[0] if active else None
    chosen = next((item for item in providers if item["name"] == answering), None)
    # Who would answer right now: the first provider in the chain that is
    # actually reachable. It is not always the chosen one, and saying so is the
    # difference between a status page and a guess.
    serving = next((item for item in providers if item["name"] in active and item["reachable"]), None)
    if answering == MOCK:
        engine = "none"
        reason = "the mock provider is active: no model runs"
        ok = True
    elif chosen is not None:
        engine = chosen["name"]
        reason = chosen["reason"] or ""
        ok = bool(chosen["ok"])
    else:
        engine = "none"
        reason = "no provider is configured"
        ok = False
    return {
        # --- the shape the page and the earlier API already read
        "provider": primary,
        "engine": engine,
        "model": model_for(answering) if answering else None,
        "ok": ok,
        "reason": reason,
        "models": (chosen or {}).get("models") or [],
        # --- what routing actually decided
        "choice": primary,
        "chain": active,
        "fallback_chain": [item.strip().lower() for item in (config.AI_FALLBACK_CHAIN or "").split(",") if item.strip()],
        "serving": {"provider": serving["name"], "model": serving["model"]} if serving else None,
        "fallback_active": bool(serving and answering and serving["name"] != answering),
        "providers": providers,
        "planner_constraint": _constraint_for_status(OLLAMA),
        "last_answer": last_answer(),
        "health_ttl_seconds": config.PROVIDER_HEALTH_TTL_SECONDS,
        "notice": "" if active else notice_for_chain(),
    }


# --------------------------------------------------------------- request shape
def _split_system(messages: list[dict], system: str | None) -> tuple[str, list[dict]]:
    """Which system prompt goes out, and which messages follow it.

    An explicit ``system`` wins. Otherwise a caller that already put a system
    message at the head of its list (the streaming path does) has it used as the
    one system prompt, not sent twice. A caller with neither gets the built-in
    prompt, exactly as before.
    """
    if system:
        return system, list(messages)
    if messages and isinstance(messages[0], dict) and messages[0].get("role") == "system":
        return str(messages[0].get("content") or ""), list(messages[1:])
    return SYSTEM_PROMPT, list(messages)


def _turns(messages: list[dict]) -> list[dict]:
    """The conversation without the system prompt, in the shape a provider takes."""
    turns = []
    for item in messages:
        if not isinstance(item, dict):
            continue
        role = item.get("role")
        if role not in ("user", "assistant"):
            continue
        turns.append({"role": role, "content": str(item.get("content") or "")})
    return turns


def _payload(name: str, messages: list[dict], *, stream: bool,
             system: str | None = None) -> tuple[str, dict, dict]:
    """The URL, headers and body for one provider.

    ``system`` is the assembled prompt (base rules, then what is known about the
    user, then lessons). When it is None the built-in SYSTEM_PROMPT is used, so a
    caller that has nothing assembled behaves exactly as before.

    Each provider puts the system prompt somewhere else, and getting that wrong
    is the difference between a model that follows the rules and one that never
    saw them:

    * Ollama and OpenAI take it as the first message;
    * Anthropic takes it as its own field and refuses a system role inside the
      list, so it is lifted out;
    * Gemini takes it as ``system_instruction`` and calls the assistant "model".
    """
    head, rest = _split_system(messages, system)
    key = keys.get_key(name)
    budget = reply_budget(rest)
    if name == OLLAMA:
        body = {
            "model": config.OLLAMA_MODEL,
            "messages": [{"role": "system", "content": head}, *rest],
            "stream": bool(stream),
            # A ceiling and a steadier temperature: an unbounded local
            # reply is the slow, rambling, leak-prone one.
            "options": {"temperature": 0.5, "num_predict": budget},
        }
        return f"{config.OLLAMA_BASE_URL}/api/chat", {}, body
    if name in OPENAI_WIRE:
        body = {
            "model": model_for(name),
            "messages": [{"role": "system", "content": head}, *_turns(rest)],
            "stream": bool(stream),
            "max_tokens": budget,
            "temperature": 0.5,
        }
        if name in KEYLESS:
            # Reasoning free models spend tokens before the visible reply;
            # a short-question ceiling (384) is spent thinking and the
            # visible answer comes back empty — the live Kilo failure.
            # Give keyless models the full ceiling; a model that stops
            # early does not generate the difference. And no
            # Authorization header: see _probe_target.
            body["max_tokens"] = max(budget, min(1024, max(64, int(config.PROVIDER_MAX_OUTPUT_TOKENS))))
            path = "/openai" if name == POLLINATIONS else "/chat/completions"
            return f"{base_url(name)}{path}", {}, body
        return (
            f"{base_url(name)}/chat/completions",
            {"Authorization": f"Bearer {key}"},
            body,
        )
    if name == ANTHROPIC:
        body = {
            "model": model_for(name),
            "system": head,
            "messages": _turns(rest),
            "max_tokens": budget,
            "temperature": 0.5,
            "stream": bool(stream),
        }
        return (
            f"{base_url(name)}/messages",
            {"x-api-key": key, "anthropic-version": config.ANTHROPIC_VERSION},
            body,
        )
    if name == GEMINI:
        contents = [
            {
                "role": "model" if item["role"] == "assistant" else "user",
                "parts": [{"text": item["content"]}],
            }
            for item in _turns(rest)
        ]
        body = {
            "system_instruction": {"parts": [{"text": head}]},
            "contents": contents,
            "generationConfig": {"maxOutputTokens": budget, "temperature": 0.5},
        }
        suffix = ":streamGenerateContent?alt=sse" if stream else ":generateContent"
        return (
            f"{base_url(name)}/models/{model_for(name)}{suffix}",
            # The key travels in a header. A key in a query string is a key in a
            # log, in a proxy and in an error message.
            {"x-goog-api-key": key},
            body,
        )
    raise KeyError(name)


def _timeout(name: str | None = None) -> httpx.Timeout:
    read = config.PROVIDER_READ_TIMEOUT_SECONDS
    if name in KEYLESS:
        read = min(read, config.KEYLESS_TIMEOUT_SECONDS)
    return httpx.Timeout(
        read,
        connect=config.PROVIDER_CONNECT_TIMEOUT_MS / 1000.0,
    )


# A transient failure is one that may pass on a second try: the connection was
# refused or dropped, the provider was busy, or the server itself failed.
_TRANSIENT_STATUS = {408, 425, 429, 500, 502, 503, 504}
_TRANSIENT_ERRORS = (
    httpx.ConnectError,
    httpx.ConnectTimeout,
    httpx.ReadTimeout,
    httpx.WriteTimeout,
    httpx.PoolTimeout,
    httpx.RemoteProtocolError,
    httpx.NetworkError,
)

# The words the three services use when the key is the problem, the balance is
# the problem, or the model name is the problem. A code we do not recognise falls
# back to the HTTP status, which is why this is a hint and not the only rule.
_CODE_KINDS = {
    _KEY_WRONG: {
        "invalid_api_key", "invalid_authentication", "authentication_error", "unauthenticated",
        "permission_error", "permission_denied", "api_key_invalid", "invalid_key", "unauthorized",
        # Gemini answers a bad key with 400 INVALID_ARGUMENT and the words below.
        "api key not valid", "api_key_invalid", "api key expired", "api key missing",
    },
    _NO_CREDIT: {
        "insufficient_quota", "billing_hard_limit_reached", "billing_not_active", "insufficient_balance",
        "quota_exceeded", "resource_exhausted", "credit_balance_too_low", "payment_required",
    },
    _BUSY: {"rate_limit_exceeded", "rate_limit_error", "too_many_requests", "overloaded_error"},
    _NO_MODEL: {"model_not_found", "not_found", "invalid_model", "unsupported_model", "does_not_exist"},
    _SERVER: {"internal", "internal_error", "server_error", "unavailable", "api_error"},
}


def _error_code_from_body(raw: str) -> str:
    """The provider's own error code, from whichever shape it used."""
    try:
        data = json.loads(raw)
    except (ValueError, TypeError):
        return ""
    if not isinstance(data, dict):
        return ""
    error = data.get("error")
    candidates: list[str] = []
    if isinstance(error, dict):
        for field in ("code", "type", "status"):
            value = error.get(field)
            if isinstance(value, str):
                candidates.append(value)
        # The message is scanned, never shown: Gemini says "API key not valid"
        # in the message and nowhere else. It is bounded so a huge body cannot
        # turn a classification into work.
        message = error.get("message")
        if isinstance(message, str):
            candidates.append(message[:300])
    elif isinstance(error, str):
        candidates.append(error)
    for field in ("type", "status", "code"):
        value = data.get(field)
        if isinstance(value, str):
            candidates.append(value)
    return " ".join(candidates).lower()


def _kind_from(code: str, status: int | None) -> str | None:
    for kind, words in _CODE_KINDS.items():
        for word in words:
            if word in code:
                return kind
    if status in (401, 403):
        return _KEY_WRONG
    if status in (402,):
        return _NO_CREDIT
    if status == 404:
        return _NO_MODEL
    if status == 429:
        return _BUSY
    if status is not None and status >= 500:
        return _SERVER
    return None


def _error_from_response(name: str, response: httpx.Response) -> ProviderError:
    """Turn a provider's refusal into a retryable/permanent error with a reason.

    The body is read for its code and then dropped. It is not echoed to the user
    and it is not logged: it belongs to the provider, it can carry the request,
    and the one thing that must never travel with it is the key.
    """
    code = ""
    try:
        raw = response.text
    except Exception:  # noqa: BLE001 - a body we cannot read is not a crash
        raw = ""
    if raw:
        code = _error_code_from_body(raw[:4000])
    status = response.status_code
    kind = _kind_from(code, status)
    detail = f"HTTP {status}"
    if code:
        detail = f"{detail} ({code[:120]})"
    return ProviderError(
        name,
        detail,
        # A keyless 402 means today's free quota is spent; the next keyless
        # provider may still answer, so it is transient for routing.
        transient=status in _TRANSIENT_STATUS or (name in KEYLESS and status == 402),
        status=status,
        kind=kind,
        retry_after=_retry_after_seconds(response),
    )


def _retry_after_seconds(response: httpx.Response) -> float | None:
    """The provider's own wait, from Retry-After (seconds or HTTP-date).

    Bounded: a hostile or broken header cannot park routing for a day.
    """
    raw = (response.headers.get("retry-after") or "").strip()
    if not raw:
        return None
    try:
        return min(_MAX_COOLDOWN_SECONDS, max(0.0, float(raw)))
    except ValueError:
        pass
    try:
        from email.utils import parsedate_to_datetime

        when = parsedate_to_datetime(raw)
        if when is None:
            return None
        if when.tzinfo is None:
            when = when.replace(tzinfo=timezone.utc)
        delta = (when - datetime.now(timezone.utc)).total_seconds()
        return min(_MAX_COOLDOWN_SECONDS, max(0.0, delta))
    except (TypeError, ValueError, OverflowError):
        return None


def _classify(name: str, exc: Exception) -> ProviderError:
    """Turn a transport failure into a retryable or a permanent one."""
    if isinstance(exc, ProviderError):
        return exc
    if isinstance(exc, httpx.HTTPStatusError):
        return _error_from_response(name, exc.response)
    if isinstance(exc, httpx.TimeoutException):
        return ProviderError(name, f"timed out ({type(exc).__name__})", transient=True)
    if isinstance(exc, _TRANSIENT_ERRORS):
        return ProviderError(name, f"could not be reached ({type(exc).__name__})", transient=True)
    if isinstance(exc, (KeyError, ValueError, TypeError)):
        # The provider answered, but not with the shape this API promises.
        return ProviderError(name, "the answer had an unexpected shape", transient=False)
    return ProviderError(name, f"{type(exc).__name__}", transient=False)


def _text_from(name: str, data: dict) -> tuple[str | None, str | None]:
    """The reply text and the model that produced it, from each provider's shape."""
    if not isinstance(data, dict):
        return None, None
    if name == OLLAMA:
        return (data.get("message") or {}).get("content"), data.get("model") or config.OLLAMA_MODEL
    if name in OPENAI_WIRE:
        choices = data.get("choices") or []
        text = ((choices[0].get("message") or {}).get("content")) if choices else None
        if isinstance(text, list):  # content parts, not a plain string
            text = "".join(
                part.get("text") or "" for part in text
                if isinstance(part, dict) and part.get("type") in (None, "text"))
        return text, data.get("model") or model_for(name)
    if name == ANTHROPIC:
        blocks = data.get("content") or []
        text = "".join(
            block.get("text") or ""
            for block in blocks
            if isinstance(block, dict) and block.get("type") == "text"
        )
        return (text or None), data.get("model") or model_for(name)
    if name == GEMINI:
        feedback = data.get("promptFeedback") or {}
        if feedback.get("blockReason"):
            raise ProviderError(
                name,
                f"blocked ({feedback.get('blockReason')})",
                transient=False,
                kind=None,
                user_message="جوجل رفضت السؤال ده (سياسة المحتوى). جرّب تصيغه بطريقة تانية.",
            )
        candidates = data.get("candidates") or []
        if not candidates:
            return None, None
        parts = ((candidates[0].get("content") or {}).get("parts")) or []
        text = "".join(part.get("text") or "" for part in parts if isinstance(part, dict))
        return (text or None), data.get("modelVersion") or model_for(name)
    return None, None


def _stream_pieces(name: str, data: dict) -> tuple[list[str], bool]:
    """The pieces of text in one streamed chunk, and whether the reply is done."""
    if not isinstance(data, dict):
        return [], False
    if name == OLLAMA:
        piece = (data.get("message") or {}).get("content") or ""
        return ([piece] if piece else []), bool(data.get("done"))
    if name in OPENAI_WIRE:
        choices = data.get("choices") or []
        if not choices:
            return [], False
        piece = ((choices[0].get("delta") or {}).get("content")) or ""
        if isinstance(piece, list):
            piece = "".join(part.get("text") or "" for part in piece
                            if isinstance(part, dict))
        return ([piece] if piece else []), bool(choices[0].get("finish_reason"))
    if name == ANTHROPIC:
        kind = str(data.get("type") or "")
        if kind == "content_block_delta":
            piece = (data.get("delta") or {}).get("text") or ""
            return ([piece] if piece else []), False
        if kind == "error":
            error = data.get("error") or {}
            raise ProviderError(
                name,
                f"stream error ({error.get('type') or 'unknown'})",
                transient=False,
                kind=_kind_from(str(error.get("type") or "").lower(), None),
            )
        return [], kind == "message_stop"
    if name == GEMINI:
        candidates = data.get("candidates") or []
        if not candidates:
            return [], False
        parts = ((candidates[0].get("content") or {}).get("parts")) or []
        pieces = [part.get("text") or "" for part in parts if isinstance(part, dict)]
        return [piece for piece in pieces if piece], bool(candidates[0].get("finishReason"))
    return [], False


async def _attempt(name: str, messages: list[dict], system: str | None = None) -> tuple[str, str | None]:
    """One non-streaming call to one provider. Returns (text, model)."""
    if name == MOCK:
        return MOCK_REPLY, None
    if not is_configured(name):
        raise ProviderError(name, "not configured", transient=False,
                            user_message=_not_configured_reason(name)[1])
    url, headers, body = _payload(name, messages, stream=False, system=system)
    async with _async_client(name, _timeout(name)) as client:
        response = await client.post(url, headers=headers, json=body)
        if response.status_code >= 400:
            raise _error_from_response(name, response)
        data = response.json()
    text, model = _text_from(name, data)
    cleaned = clean_reply(text) if isinstance(text, str) else ""
    if not cleaned.strip():
        # A well-formed answer with empty content (the live Kilo reply:
        # choices present, content ""/null, finish_reason "length") is
        # transient whoever sent it: retry once, then the next provider
        # in the chain answers instead of a 503. A body that is not a
        # chat answer at all stays permanent: retrying cannot fix shape.
        well_formed = isinstance(text, str) or (
            name in OPENAI_WIRE and bool(data.get("choices"))
            and isinstance((data["choices"][0] or {}).get("message"), dict)) or (
            name == OLLAMA and isinstance(data.get("message"), dict)) or (
            name == ANTHROPIC and isinstance(data.get("content"), list)) or (
            name == GEMINI and bool(data.get("candidates")))
        raise ProviderError(
            name, "the answer had no message content",
            transient=well_formed, kind="empty" if well_formed else None,
            user_message=f"رد {label_for(name)} جه فاضي.")
    return cleaned, model


async def _attempt_stream(name: str, messages: list[dict], system: str | None = None):
    """One streaming call to one provider, yielding text as it arrives."""
    if name == MOCK:
        for index, word in enumerate(MOCK_REPLY.split(" ")):
            yield word if index == 0 else " " + word
        return
    if not is_configured(name):
        raise ProviderError(name, "not configured", transient=False,
                            user_message=_not_configured_reason(name)[1])
    url, headers, body = _payload(name, messages, stream=True, system=system)
    async with _async_client(name, _timeout(name)) as client:
        async with client.stream("POST", url, headers=headers, json=body) as response:
            if response.status_code >= 400:
                # The body has to be read before it can be classified, and a
                # streamed response is not read until asked.
                await response.aread()
                raise _error_from_response(name, response)
            async for line in response.aiter_lines():
                line = (line or "").strip()
                if not line or line.startswith("event:"):
                    continue
                if name == OLLAMA:
                    payload = line
                else:
                    if not line.startswith("data:"):
                        continue
                    payload = line[len("data:"):].strip()
                    if payload == "[DONE]":
                        return
                try:
                    data = json.loads(payload)
                except ValueError:
                    continue
                pieces, done = _stream_pieces(name, data)
                for piece in pieces:
                    cleaned = clean_reply(piece)
                    if cleaned and piece[:1].isspace() \
                            and not cleaned[:1].isspace():
                        cleaned = " " + cleaned
                    if cleaned and piece[-1:].isspace() \
                            and not cleaned[-1:].isspace():
                        cleaned += " "
                    yield cleaned
                if done:
                    return


# The longest wait an in-request retry may take. A provider asking for
# more than this is not retried inside this request at all: the next
# provider answers now, and the cooldown keeps this one at the tail
# until its own wait has passed. Hammering a 429 sooner than it asked
# only spends quota and latency.
MAX_INLINE_RETRY_WAIT_SECONDS = 5.0


def _backoff(attempt_number: int, failure: ProviderError | None = None) -> float:
    """A short, growing, jittered pause between attempts of one provider.

    Exponential with jitter so many clients failing together do not
    retry together; a provider's Retry-After raises (never lowers) it.
    A configured backoff of 0 stays 0, which is how tests opt out.
    """
    base = config.PROVIDER_RETRY_BACKOFF_MS / 1000.0
    if base <= 0 and not (failure and failure.retry_after):
        return 0.0
    delay = min(MAX_INLINE_RETRY_WAIT_SECONDS,
                base * (2 ** max(0, attempt_number - 1)))
    delay += random.uniform(0, base) if base > 0 else 0.0
    if failure is not None and failure.retry_after:
        delay = max(delay, min(MAX_INLINE_RETRY_WAIT_SECONDS,
                               float(failure.retry_after)))
    return delay


def _empty_retry_backoff(failure: ProviderError) -> float:
    """Empty content is not a rate limit: retry promptly.

    The generic jittered backoff (200-400ms by default) could outlast
    the 350ms keyless hedge window, letting the hedged provider win and
    cancelling the first provider before its promised empty-reply
    retry. Cap the pause unless the provider explicitly asked longer.
    """
    delay = _backoff(1, failure)
    if failure.retry_after:
        return delay
    return min(delay, 0.1)


def _retry_inline(failure: ProviderError) -> bool:
    """May this failure be retried inside the same request?"""
    if not failure.transient:
        return False
    if failure.retry_after and failure.retry_after > MAX_INLINE_RETRY_WAIT_SECONDS:
        return False
    return True


def _attempt_record(name: str, failure: ProviderError, number: int) -> dict:
    """One failed attempt, as the status page and the notice read it."""
    return {
        "provider": name,
        "detail": failure.detail,
        "transient": failure.transient,
        "attempt": number,
        "kind": failure.kind,
        "user_message": failure.user_message,
        "retry_after": failure.retry_after,
    }


def _notice(attempts: list[dict], answered_by: str | None) -> str | None:
    """What to tell the user when the answer did not come from the first choice.

    A fallback that is not named is a silent one. When a cloud provider was tried
    and failed and the on-device model took over, the sentence says both things:
    what went wrong, and where the answer came from.
    """
    if not attempts or answered_by is None:
        return None
    reason = attempts[0].get("user_message") or "المزوّد السحابي مردّش."
    if answered_by in KEYLESS:
        return f"{reason} الرد جاي من {label_for(answered_by)}."
    if answered_by not in LOCAL_NAMES:
        return None
    return f"{reason} الرد جاي من الموديل اللي على الجهاز."


def user_message(exc: Exception) -> str:
    """One Arabic sentence for any failure, never a stack trace or a key."""
    if isinstance(exc, ProviderUnavailable):
        if not exc.attempts:
            return notice_for_chain()
        first = exc.attempts[0]
        return first.get("user_message") or "تعذر الرد من مزوّد النموذج."
    if isinstance(exc, ProviderError):
        return exc.user_message
    return "تعذر الرد من مزوّد النموذج."


# ------------------------------------------------------- keyless hedged race
# The two keyless free providers used to run strictly in order: a slow
# Kilo (or one hanging to its 18s timeout, plus an empty-reply retry)
# decided the first-reply time while Pollinations sat idle. Now the
# second keyless provider is *hedged*: it starts only if the first has
# not answered within the hedge window (or has already failed), the
# first success wins and the loser is cancelled. A fast first provider
# therefore costs exactly one free request, as before; a slow or hung
# one no longer sets the latency. Keyed/local providers are never raced:
# racing a paid key would double its cost for the same reply.
KEYLESS_HEDGE_SECONDS = 0.35
_last_race: dict | None = None


def last_race_stats() -> dict | None:
    """The last keyless race, measured: winner, hedged?, elapsed ms."""
    return dict(_last_race) if _last_race else None


def _record_race(winner: str, names: list[str], hedged: bool,
                 started: float, *, streamed: bool) -> float:
    global _last_race
    elapsed_ms = round((time.monotonic() - started) * 1000, 1)
    _last_race = {
        "winner": winner,
        "providers": list(names),
        "hedged": bool(hedged),
        "streamed": bool(streamed),
        "elapsed_ms": elapsed_ms,
        "hedge_seconds": KEYLESS_HEDGE_SECONDS,
    }
    return elapsed_ms


async def _keyless_chat(name, messages, system, attempts):
    """One keyless provider, with its one empty-reply retry."""
    for number in (1, 2):
        try:
            text, model = await _attempt(name, messages, system)
            return name, text, model
        except asyncio.CancelledError:
            raise  # a cancelled loser is not a failure and records nothing
        except Exception as exc:  # noqa: BLE001 - classify, then decide
            failure = _classify(name, exc)
            attempts.append(_attempt_record(name, failure, number))
            if failure.kind == "empty" and number < 2 and _retry_inline(failure):
                await asyncio.sleep(_empty_retry_backoff(failure))
                continue
            _note_failure(name, failure)
            raise failure from None


async def _race_keyless(names, messages, system, attempts):
    """First keyless success wins. Returns (name, text, model, hedged,
    elapsed_ms) or None when every keyless provider failed.

    If the caller is cancelled (the client went away), every racer is
    cancelled and awaited before the cancellation propagates: a leaked
    task would keep spending the shared free quota for nobody and could
    append attempts to a request that no longer exists.
    """
    started = time.monotonic()
    tasks: dict[asyncio.Task, str] = {}
    next_index = 0
    hedged = False

    def start() -> None:
        nonlocal next_index
        name = names[next_index]
        next_index += 1
        tasks[asyncio.create_task(
            _keyless_chat(name, messages, system, attempts))] = name

    try:
        start()
        while tasks:
            # Wait one hedge window for a lone first provider; after that
            # (or once racing) wait for whoever finishes first.
            timeout = KEYLESS_HEDGE_SECONDS if (
                next_index < len(names) and len(tasks) == 1 and not hedged
            ) else None
            done, _pending = await asyncio.wait(
                tasks.keys(), timeout=timeout,
                return_when=asyncio.FIRST_COMPLETED)
            if not done:
                hedged = True
                start()
                continue
            for task in done:
                name = tasks.pop(task)
                if task.cancelled():
                    continue
                if task.exception() is None:
                    for loser in tasks:
                        loser.cancel()
                    if tasks:
                        await asyncio.gather(*tasks, return_exceptions=True)
                    elapsed = _record_race(name, names, hedged, started,
                                           streamed=False)
                    winner, text, model = task.result()
                    return winner, text, model, hedged, elapsed
                # Failure already recorded; start the next provider at once
                # instead of waiting out a hedge window for nobody.
                if next_index < len(names) and not tasks:
                    start()
        return None
    except asyncio.CancelledError:
        for task in tasks:
            task.cancel()
        if tasks:
            await asyncio.gather(*tasks, return_exceptions=True)
        raise


async def _keyless_stream_pieces(name, messages, system, attempts):
    """One keyless stream, with its one empty-reply retry."""
    for number in (1, 2):
        emitted = False
        try:
            async for piece in _attempt_stream(name, messages, system):
                if not emitted and not piece.strip():
                    continue
                emitted = True
                yield piece
            if not emitted:
                raise ProviderError(
                    name, "the provider returned nothing", transient=True,
                    kind="empty",
                    user_message=f"رد {label_for(name)} جه فاضي.")
            return
        except asyncio.CancelledError:
            raise
        except ProviderUnavailable:
            raise
        except Exception as exc:  # noqa: BLE001 - classify, then decide
            failure = _classify(name, exc)
            attempts.append(_attempt_record(name, failure, number))
            _note_failure(name, failure)
            if emitted:
                # Text already reached the client; switching would
                # duplicate it, so the stream ends honestly.
                raise ProviderUnavailable(attempts) from None
            if failure.kind == "empty" and number < 2 and _retry_inline(failure):
                await asyncio.sleep(_empty_retry_backoff(failure))
                continue
            raise failure from None


async def _first_piece(agen):
    async for piece in agen:
        return piece
    raise ProviderError("keyless", "the provider returned nothing",
                        transient=True, kind="empty")


async def _race_keyless_stream(names, messages, system, attempts,
                               on_answer=None, on_notice=None):
    """Hedged keyless race for streams: first real piece wins.

    Yields the winner's pieces; yields nothing when every keyless
    provider failed before producing text (failures are in ``attempts``).
    Closing or cancelling this generator (client disconnect) cancels
    every racer and closes every provider stream, winner included, so
    no upstream connection keeps producing text for nobody.
    """
    started = time.monotonic()
    agens: dict[str, object] = {}
    tasks: dict[asyncio.Task, str] = {}
    next_index = 0
    hedged = False

    def start() -> None:
        nonlocal next_index
        name = names[next_index]
        next_index += 1
        agen = _keyless_stream_pieces(name, messages, system, attempts)
        agens[name] = agen
        tasks[asyncio.create_task(_first_piece(agen))] = name

    try:
        start()
        while tasks:
            timeout = KEYLESS_HEDGE_SECONDS if (
                next_index < len(names) and len(tasks) == 1 and not hedged
            ) else None
            done, _pending = await asyncio.wait(
                tasks.keys(), timeout=timeout,
                return_when=asyncio.FIRST_COMPLETED)
            if not done:
                hedged = True
                start()
                continue
            for task in done:
                name = tasks.pop(task)
                if task.cancelled():
                    continue
                if task.exception() is None:
                    for loser_task in list(tasks):
                        loser_task.cancel()
                    if tasks:
                        await asyncio.gather(*tasks, return_exceptions=True)
                        tasks.clear()
                    _record_race(name, names, hedged, started, streamed=True)
                    _remember(name, model_for(name), streamed=True)
                    if on_answer is not None:
                        on_answer(name)
                    notice = _notice(attempts, name)
                    if notice and on_notice is not None:
                        on_notice(notice)
                    yield task.result()
                    async for piece in agens[name]:
                        yield piece
                    return
                if next_index < len(names) and not tasks:
                    start()
    finally:
        for task in list(tasks):
            task.cancel()
        if tasks:
            await asyncio.gather(*tasks, return_exceptions=True)
            tasks.clear()
        for agen in agens.values():
            try:
                await agen.aclose()
            except Exception:  # noqa: BLE001 - already closed/cancelled
                pass


def _keyless_segment(names: list[str], index: int) -> list[str]:
    segment = []
    for name in names[index:]:
        if name not in KEYLESS:
            break
        segment.append(name)
    return segment


async def chat(messages: list[dict], *, system: str | None = None) -> Answer:
    """Ask the configured providers in order until one answers.

    Raises ProviderUnavailable when every configured provider failed. It never
    reaches a provider that was not configured, and it never invents a reply.
    """
    names = chain()
    if not names:
        raise ProviderUnavailable([])
    attempts: list[dict] = []
    started = time.monotonic()
    index = 0
    while index < len(names):
        name = names[index]
        segment = _keyless_segment(names, index)
        if len(segment) >= 2:
            raced = await _race_keyless(segment, messages, system, attempts)
            if raced is None:
                # The keyless segment is not always the tail (an explicit
                # chain, or a cooling provider moved behind it): providers
                # after it still get their turn.
                index += len(segment)
                continue
            winner, text, model, hedged, _elapsed = raced
            _remember(winner, model, streamed=False)
            return Answer(
                text=text, provider=winner, model=model,
                attempts=attempts, notice=_notice(attempts, winner),
                latency_ms=round((time.monotonic() - started) * 1000, 1),
                hedged=hedged)
        # A keyless provider's quota is shared per server IP, so it gets
        # one try — except an empty reply, which earns exactly one retry
        # before the next provider in the chain takes over.
        tries = 2 if name in KEYLESS else max(1, int(config.PROVIDER_MAX_ATTEMPTS))
        for number in range(1, tries + 1):
            try:
                text, model = await _attempt(name, messages, system)
            except Exception as exc:  # noqa: BLE001 - classify, then decide
                failure = _classify(name, exc)
                attempts.append(_attempt_record(name, failure, number))
                retryable = _retry_inline(failure) and (
                    name not in KEYLESS or failure.kind == "empty")
                if retryable and number < tries:
                    await asyncio.sleep(_backoff(number, failure))
                    continue
                _note_failure(name, failure)
                # A permanent failure is not retried, and the next provider is
                # tried instead: one provider's bad request says nothing about
                # whether another provider can answer.
                break
            _remember(name, model, streamed=False)
            return Answer(
                text=text,
                provider=name,
                model=model,
                attempts=attempts,
                notice=_notice(attempts, name),
                latency_ms=round((time.monotonic() - started) * 1000, 1),
            )
        index += 1
    raise ProviderUnavailable(attempts)


async def chat_stream(messages: list[dict], *, on_answer=None, system: str | None = None,
                      on_notice=None):
    """The same reply as chat(), produced in pieces, from whichever provider answers.

    A provider that fails before it produced anything is replaced by the next
    configured one. A provider that fails after text has been sent stops the
    stream instead: the client would otherwise receive two beginnings of one
    reply. ``on_answer`` is called with the provider's name when it starts
    producing, so the caller can record who answered; ``on_notice`` is called
    with the fallback sentence when the local model had to take over.
    """
    names = chain()
    if not names:
        raise ProviderUnavailable([])
    attempts: list[dict] = []
    index = 0
    while index < len(names):
        name = names[index]
        segment = _keyless_segment(names, index)
        if len(segment) >= 2:
            yielded = False
            race = _race_keyless_stream(
                segment, messages, system, attempts,
                on_answer=on_answer, on_notice=on_notice)
            try:
                async for piece in race:
                    yielded = True
                    yield piece
            finally:
                await race.aclose()
            if yielded:
                return
            index += len(segment)
            continue
        tries = 2 if name in KEYLESS else max(1, int(config.PROVIDER_MAX_ATTEMPTS))
        number = 1
        while number <= tries:
            emitted = False
            stream = _attempt_stream(name, messages, system)
            try:
                async for piece in stream:
                    if not emitted and not piece.strip():
                        continue  # leading whitespace is not a reply yet
                    if not emitted:
                        emitted = True
                        _remember(name, model_for(name), streamed=True)
                        if on_answer is not None:
                            on_answer(name)
                        notice = _notice(attempts, name)
                        if notice and on_notice is not None:
                            on_notice(notice)
                    yield piece
                if not emitted:
                    # Nothing came out at all: that is a failed attempt, not a reply.
                    raise ProviderError(name, "the provider returned nothing",
                                        transient=True, kind="empty",
                                        user_message=f"رد {label_for(name)} جه فاضي.")
                return
            except Exception as exc:  # noqa: BLE001 - classify, then decide
                failure = _classify(name, exc)
                attempts.append(_attempt_record(name, failure, number))
                _note_failure(name, failure)
                if emitted:
                    # Part of the reply already reached the client. Switching
                    # now would duplicate text, so the stream ends honestly.
                    raise ProviderUnavailable(attempts) from None
                retryable = _retry_inline(failure) and (
                    name not in KEYLESS or failure.kind == "empty")
                if retryable and number < tries:
                    number += 1
                    await asyncio.sleep(_backoff(number - 1, failure))
                    continue
                break
            finally:
                # Disconnect/close must reach the upstream connection,
                # not wait for garbage collection to notice.
                await stream.aclose()
        index += 1
    raise ProviderUnavailable(attempts)
