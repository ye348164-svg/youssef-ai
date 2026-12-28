"""Deterministic Egyptian-Arabic understanding layer.

This module does not replace the user's words and it does not generate an
answer.  It produces a small, inspectable interpretation hint for the model
and a canonical routing form for the deterministic fast paths:

* Egyptian slang and common spelling variants are folded to clear Egyptian;
* Franco-Arabic (Arabizi, including 2/3/5/7/8/9) is decoded with a dictionary
  first and a conservative phonetic fallback second;
* technical terms stay technical, in their original spelling;
* code, URLs, e-mail addresses, paths, file names, quoted titles and
  identifiers are protected byte-for-byte before any rewriting happens;
* negation, constraints, corrections and references to earlier turns are
  surfaced explicitly, because those are the parts a small model most often
  drops in a long conversation.

The original message is always authoritative.  ``prompt_note`` says so in the
prompt itself, and ``prompt_assembly`` still sends the original user turn
verbatim.  Everything here is rule-based and offline: no model call, no
network, no randomness.
"""

from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass

# --------------------------------------------------------------------- types


@dataclass(frozen=True)
class EgyptianAnalysis:
    """One message, understood deterministically.

    ``canonical`` is a clear-Egyptian rendering of the same request, never a
    replacement for ``original``.  ``corrections`` records every dictionary
    rewrite as ``(written, understood_as)`` so a test (or a person) can audit
    exactly why the hint says what it says.
    """

    original: str
    canonical: str
    signals: tuple[str, ...] = ()
    protected: tuple[str, ...] = ()
    technical_terms: tuple[str, ...] = ()
    constraints: tuple[str, ...] = ()
    negations: tuple[str, ...] = ()
    references: tuple[str, ...] = ()
    history_hints: tuple[str, ...] = ()
    corrections: tuple[tuple[str, str], ...] = ()
    intent: str = "statement"
    confidence: str = "high"
    needs_clarification: bool = False

    @property
    def relevant(self) -> bool:
        """Whether a prompt note would add anything over the base rules.

        A protected identifier or a technical term in an otherwise English
        message is not enough: the hint is for Egyptian/Franco speech, and
        an English turn should not grow an Arabic section.
        """
        if not (set(self.signals) & _PROMPT_SIGNALS):
            return False
        return bool(re.search(r"[\u0621-\u064A]", self.canonical)
                    or "franco_arabic" in self.signals)


_PROMPT_SIGNALS = frozenset({
    "egyptian_slang", "franco_arabic", "spelling_variant", "technical",
    "long_message", "long_context", "reference", "constraint", "correction",
    "protected_span", "ambiguous",
})

# ---------------------------------------------------------------- protection
# Order matters: fences before inline code, URLs before paths, quoted titles
# before the words inside them can be "corrected".
_PROTECTED_RE = re.compile(
    r"```.*?```"                                   # fenced code
    r"|`[^`\n]+`"                                  # inline code
    r"|https?://[^\s<>\"']+"                       # URL
    r"|www\.[^\s<>\"']+"                           # bare URL
    r"|[\w.+-]+@[\w-]+(?:\.[\w-]+)+"              # e-mail
    r"|[A-Za-z]:\\[^\s\"']+"                       # windows path
    r"|(?:~|\.{1,2})?/(?:[\w.\-]+/)+[\w.\-]*"     # unix path
    r"|[\w.\-]+(?:/[\w.\-]+)+"                    # relative path
    r"|«[^»\n]{1,120}»"                           # quoted title/name
    r"|\"[^\"\n]{1,120}\""                         # quoted title/name
    r"|(?<![\w])@[\w.\-]{2,}"                     # mention
    r"|(?<![\w])#[\w\-]{2,}"                      # hashtag
    r"|\.env(?:\.[\w]+)?\b"                       # env file
    r"|\b[\w\-]+\.(?:py|js|ts|tsx|jsx|json|md|html|css|apk|txt|db|sqlite|"
    r"ya?ml|toml|png|jpe?g|webp|mp4|mp3|wav|pdf|zip|kt|java|gradle|sh|bat)\b"
    r"|\b[A-Za-z]+(?:_[A-Za-z0-9]+)+\b"            # snake_case identifier
    r"|\b[A-Z][A-Z0-9]*(?:_[A-Z0-9]+)+\b"         # CONST_NAME
    r"|\b[a-z]+(?:[A-Z][a-z0-9]*)+\b"             # camelCase identifier
    r"|\b[A-Z][a-z]+(?:[A-Z][a-z0-9]*)+\b"        # PascalCase identifier
    r"|\bv?\d+\.\d+(?:\.\d+)?\b"                   # version number
    r"|\b[A-Z]{2,}-?\d{1,3}\b(?=\s|$|[،,.؟?!:؛])"  # SDK35 / GPT4-ish
    r"|\b[A-Za-z][A-Za-z0-9]*(?:-[A-Za-z0-9]+)+\b",  # hyphenated name/id
    re.S,
)
_PLACEHOLDER = "\ue000{}\ue001"
_PLACEHOLDER_RE = re.compile(r"\ue000(\d+)\ue001")

# Technical vocabulary that must survive exactly as written, in either script.
_TECHNICAL_EN = frozenset("""
api sdk ui ux ai ml backend frontend fullstack database server client deploy
deployment hosting domain ssl http https json xml sql sqlite postgres mysql
redis cache token auth login logout signup password username account admin
dashboard prompt model llm agent chatbot streaming websocket rest graphql
android ios kotlin java python javascript typescript react vue angular node
fastapi flask django railway github gitlab docker kubernetes linux windows
bug error crash exception timeout latency bandwidth cpu gpu ram storage
backup restore migration schema query index table column row endpoint route
middleware framework library package module function variable class object
array string boolean integer float null undefined async await callback
promise thread process memory disk network wifi bluetooth gps camera mic
screenshot notification permission settings version update download upload
install uninstall build release debug test testing production staging
development repository commit branch merge pull push clone fork issue
""".split())
# Arabic-script technical transliterations -> clear form that keeps the term.
_TECHNICAL_AR = {
    "ابلكيشن": "تطبيق", "أبلكيشن": "تطبيق", "ابليكيشن": "تطبيق",
    "داتابيز": "قاعدة بيانات (database)", "داتا بيز": "قاعدة بيانات (database)",
    "باك اند": "backend", "باك إند": "backend", "باكند": "backend",
    "فرونت اند": "frontend", "فرونت إند": "frontend", "فرونتند": "frontend",
    "اي بي اي": "API", "إي بي آي": "API", "ايه بي اي": "API",
    "يو اي": "UI", "يو اكس": "UX", "اس دي كيه": "SDK",
    "باج": "bug (خطأ برمجي)", "ايرور": "error (خطأ)", "إيرور": "error (خطأ)",
    "كراش": "crash (بيقع)", "ديبلوي": "deploy (نشر)", "ديبلويمينت": "deployment (نشر)",
    "ابديت": "update (تحديث)", "أبديت": "update (تحديث)",
    "داونلود": "download (تنزيل)", "ابلود": "upload (رفع)",
    "لينك": "رابط", "باسورد": "كلمة السر", "يوزر": "مستخدم",
    "اكونت": "حساب", "أكونت": "حساب", "سكرين شوت": "لقطة شاشة",
    "سكرينشوت": "لقطة شاشة", "نوتفيكيشن": "إشعار", "نوتيفيكيشن": "إشعار",
    "داتا": "بيانات", "فايل": "ملف", "فولدر": "مجلد",
    "بروجكت": "مشروع", "سيرفر": "خادم (server)", "هوستنج": "استضافة (hosting)",
    "دومين": "نطاق (domain)", "توكن": "token", "برومبت": "prompt",
    "موديل": "نموذج (model)", "شات بوت": "chatbot", "ايجنت": "agent",
    "أيجنت": "agent", "ستريمنج": "streaming (بث مباشر)",
    "كاش": "cache", "باك اب": "backup (نسخة احتياطية)",
    "باكاب": "backup (نسخة احتياطية)", "ريستور": "restore (استرجاع)",
    "مايجريشن": "migration", "اسكيما": "schema", "اندبوينت": "endpoint",
    "فريم ورك": "framework", "فريمورك": "framework", "لايبرري": "library (مكتبة)",
    "فانكشن": "function (دالة)", "فاريابل": "variable (متغير)",
    "اراي": "array (مصفوفة)", "استرنج": "string (نص)",
    "اندرويد": "Android", "أندرويد": "Android", "ايفون": "iPhone",
    "واتساب": "WhatsApp", "واتس اب": "WhatsApp", "تيك توك": "TikTok",
    "تيكتوك": "TikTok", "يوتيوب": "YouTube", "فيسبوك": "Facebook",
    "انستجرام": "Instagram", "انستا": "Instagram", "جوجل": "Google",
    "جيت هب": "GitHub", "جيتهب": "GitHub", "بايثون": "Python",
    "جافاسكريبت": "JavaScript", "تايب سكريبت": "TypeScript",
    "كوتلن": "Kotlin", "ريلوي": "Railway",
}

# ------------------------------------------------------- phrase-level slang
# Longest first at runtime.  The value is the clear-Egyptian meaning; the
# original wording stays in the user turn either way.
_PHRASES = {
    "هات من الاخر": "ادخل في الخلاصة على طول",
    "هات من الآخر": "ادخل في الخلاصة على طول",
    "من الاخر": "الخلاصة", "من الآخر": "الخلاصة",
    "كده كده": "في كل الأحوال", "كدا كدا": "في كل الأحوال",
    "خد بالك": "انتبه", "خلي بالك": "انتبه", "خد بالك من": "انتبه لـ",
    "على مهلك": "براحتك وببطء", "على قد ما تقدر": "على قد ما تقدر",
    "في السريع": "بسرعة", "على السريع": "بسرعة",
    "وقع مني": "نسيت", "طارت من دماغي": "نسيت خالص",
    "دماغي فصلت": "مش قادر أركز", "دماغي وقفت": "مش قادر أفكر",
    "الدنيا بايظة": "الدنيا ملخبطة", "حاجة على الماشي": "حاجة سريعة بسيطة",
    "كلامك على راسي": "كلامك مقبول ومحترم", "تسلم ايدك": "شكرًا على شغلك",
    "تسلم إيدك": "شكرًا على شغلك", "ربنا يخليك": "شكرًا ليك",
    "مش جاي معايا": "مش فاهم أو مش مقتنع", "مش داخل دماغي": "مش فاهمه",
    "مش واصل لي": "مش فاهم", "مش واصلة لي": "مش فاهم",
    "ايه الحكاية": "إيه الموضوع", "إيه الحكاية": "إيه الموضوع",
    "ايه الدنيا": "عامل إيه وإيه الأخبار", "إيه الدنيا": "عامل إيه وإيه الأخبار",
    "عامل ايه": "عامل إيه", "عامله ايه": "عاملة إيه",
    "اخبارك ايه": "أخبارك إيه", "أخبارك ايه": "أخبارك إيه",
    "ان شاء الله": "إن شاء الله", "انشاء الله": "إن شاء الله",
    "ما شاء الله": "ما شاء الله", "ماشاء الله": "ما شاء الله",
    "الحمد لله": "الحمد لله", "الحمدلله": "الحمد لله",
    "بسم الله": "بسم الله", "يا رب": "يا رب", "يارب": "يا رب",
    "زي ما قلت": "زي ما قلت قبل كده", "زي ما اتفقنا": "زي ما اتفقنا قبل كده",
    "نفس اللي فات": "نفس اللي فات", "اللي فات": "اللي فات",
    "قبل كده": "قبل كده", "من شوية": "من شوية",
    "واحدة واحدة": "خطوة خطوة", "واحده واحده": "خطوة خطوة",
    "خطوة خطوة": "خطوة خطوة", "خطوه خطوه": "خطوة خطوة",
    "من غير شرح طويل": "من غير شرح طويل", "رد قصير": "رد قصير",
    "على طول": "على طول", "مش عايز": "مش عايز", "مش عاوز": "مش عايز",
    "ما تعملش": "متعملش", "ما تعمل": "متعملش", "لا تعمل": "متعملش",
    "مش هينفع": "مش هينفع", "مش هقدر": "مش هقدر",
}

# ------------------------------------------------------------ word variants
# Slang spellings, hamza/ة/ى variants and common misspellings -> one clear
# Egyptian spelling.  Deliberately a dictionary, not a stemmer: a name that
# is not listed is never rewritten.
_WORDS = {
    # pronouns / question words / particles
    "انا": "أنا", "انت": "إنت", "انتي": "إنتي", "احنا": "إحنا",
    "هما": "همّا", "ده": "ده", "دي": "دي", "دول": "دول",
    "ايه": "إيه", "إيه": "إيه", "ليه": "ليه", "ازاي": "إزاي",
    "إزاي": "إزاي", "فين": "فين", "امتى": "امتى", "إمتى": "امتى",
    "مين": "مين", "كام": "كام", "انهي": "أنهي", "أنهي": "أنهي",
    "ازيك": "إزيك", "إزيك": "إزيك", "اخبارك": "أخبارك",
    "كده": "كده", "كدا": "كده", "كدة": "كده", "كذا": "كده",
    "عشان": "عشان", "علشان": "عشان", "عشان كده": "عشان كده",
    "بس": "بس", "كمان": "كمان", "برضه": "برضه", "برضو": "برضه",
    "بردو": "برضه", "برده": "برضه", "لسه": "لسه", "لسا": "لسه",
    "اهو": "أهو", "اهي": "أهي", "يلا": "يلا", "يلله": "يلا",
    "معلش": "معلش", "معليش": "معلش", "حاضر": "حاضر", "ماشي": "ماشي",
    "طيب": "طيب", "طب": "طب", "بص": "بص", "بصي": "بصي",
    "اوي": "أوي", "أوي": "أوي", "قويي": "أوي", "جدا": "أوي",
    "جداً": "أوي", "خالص": "خالص", "شويه": "شوية", "شوية": "شوية",
    "حاجه": "حاجة", "حاجة": "حاجة", "حجات": "حاجات",
    "دلوقتي": "دلوقتي", "دلوقت": "دلوقتي", "دلوأتي": "دلوقتي",
    "دلوقتى": "دلوقتي", "النهارده": "النهارده", "انهارده": "النهارده",
    "النهاردة": "النهارده", "بكره": "بكره", "بكرا": "بكره",
    "بكرة": "بكره", "امبارح": "امبارح", "إمبارح": "امبارح",
    "الصبح": "الصبح", "بالليل": "بالليل", "بليل": "بالليل",
    # wanting / ability / negation
    "عايز": "عايز", "عاوز": "عايز", "عايذ": "عايز", "عايزه": "عايزة",
    "عاوزه": "عايزة", "عايزين": "عايزين", "عاوزين": "عايزين",
    "عايزك": "عايزك", "عاوزك": "عايزك", "محتاج": "محتاج",
    "نفسي": "نفسي", "لازم": "لازم", "ضروري": "ضروري",
    "ممكن": "ممكن", "تقدر": "تقدر", "اقدر": "أقدر", "أقدر": "أقدر",
    "نقدر": "نقدر", "يقدر": "يقدر", "مش": "مش", "موش": "مش",
    "مو": "مش", "مفيش": "مفيش", "مافيش": "مفيش", "مافيه": "مفيش",
    "معرفش": "مش عارف", "ماعرفش": "مش عارف", "مشعارف": "مش عارف",
    "مفهمش": "مش فاهم", "مافهمش": "مش فاهم", "مش فاهم": "مش فاهم",
    "مقدرش": "مش قادر", "ماقدرش": "مش قادر",
    "مينفعش": "مش هينفع", "ماينفعش": "مش هينفع",
    "معنديش": "معنديش", "ماعنديش": "معنديش",
    "مبحبش": "مبحبش", "مابحبش": "مبحبش", "بحب": "بحب",
    "بكرهه": "بكرهه", "بلاش": "بلاش", "اوعى": "أوعى",
    "ممنوع": "ممنوع", "متعملش": "متعملش", "متغيرش": "متغيرش",
    "متشيلش": "متشيلش", "متحذفش": "متحذفش", "متمسحش": "متمسحش",
    # common verbs, imperative and attached-object forms
    "اعمل": "اعمل", "اعملي": "اعملي", "اعمللي": "اعملي",
    "اعمله": "اعمله", "اعملها": "اعملها", "اعملهم": "اعملهم",
    "اكتب": "اكتب", "اكتبلي": "اكتبلي", "اكتبها": "اكتبها",
    "اشرح": "اشرح", "اشرحلي": "اشرحلي", "اشرحه": "اشرحه",
    "ابعت": "ابعت", "ابعتلي": "ابعتلي", "ابعتها": "ابعتها",
    "افتح": "افتح", "افتحها": "افتحها", "افتحه": "افتحه",
    "اقفل": "اقفل", "اقفلها": "اقفلها", "شغله": "شغّله",
    "وقف": "وقّف", "وقفه": "وقّفه", "كمل": "كمّل", "كمله": "كمّله",
    "صلح": "صلّح", "صلحلي": "صلّحلي", "صلحه": "صلّحه",
    "ظبط": "ظبّط", "ظبطلي": "ظبّطلي", "ظبطه": "ظبّطه",
    "راجع": "راجع", "راجعلي": "راجعلي", "دور": "دوّر", "دورلي": "دوّرلي",
    "هات": "هات", "هاتلي": "هاتلي", "هاته": "هاته", "هاتها": "هاتها",
    "قول": "قول", "قولي": "قولي", "قوللي": "قولي", "قولها": "قولها",
    "وريني": "وريني", "فهمني": "فهمني", "لخص": "لخّص",
    "لخصلي": "لخّصلي", "لخصه": "لخّصه", "ترجم": "ترجم",
    "ترجملي": "ترجملي", "ترجمه": "ترجمه", "احسب": "احسب",
    "احسبلي": "احسبلي", "شوف": "شوف", "شوفلي": "شوفلي",
    "شوفه": "شوفه", "جرب": "جرّب", "جربها": "جرّبها",
    "خلص": "خلّص", "خلصت": "خلصت", "خلاص": "خلاص",
    "امسح": "امسح", "امسحه": "امسحه", "غيره": "غيّره",
    "بدله": "بدّله", "زود": "زوّد", "زوده": "زوّده",
    "قلل": "قلّل", "قلله": "قلّله", "ركز": "ركّز", "سيبك": "سيبك",
    "افتكر": "افتكر", "احفظ": "احفظ", "سجل": "سجّل",
    "ابحث": "ابحث", "اقرا": "اقرأ", "اقرأ": "اقرأ",
    "اسمع": "اسمع", "اتكلم": "اتكلم", "رد": "رد", "جاوب": "جاوب",
    # everyday nouns / spelling variants (ة/ه, hamza, ى/ي)
    "المدرسه": "المدرسة", "مدرسه": "مدرسة", "الجامعه": "الجامعة",
    "جامعه": "جامعة", "الشركه": "الشركة", "شركه": "شركة",
    "المشكله": "المشكلة", "مشكله": "مشكلة", "الحكايه": "الحكاية",
    "حكايه": "حكاية", "النهايه": "النهاية", "البدايه": "البداية",
    "الطريقه": "الطريقة", "طريقه": "طريقة", "الحقيقه": "الحقيقة",
    "الصوره": "الصورة", "صوره": "صورة", "اللعبه": "اللعبة",
    "لعبه": "لعبة", "النسخه": "النسخة", "نسخه": "نسخة",
    "الصفحه": "الصفحة", "صفحه": "صفحة", "الرساله": "الرسالة",
    "رساله": "رسالة", "المحادثه": "المحادثة", "محادثه": "محادثة",
    "الذاكره": "الذاكرة", "الاجابه": "الإجابة", "اجابه": "إجابة",
    "الاسئله": "الأسئلة", "اسئله": "أسئلة", "الساعه": "الساعة",
    "ساعه": "ساعة", "الدقيقه": "الدقيقة", "دقيقه": "دقيقة",
    "الثانيه": "الثانية", "ثانيه": "ثانية", "المدينه": "المدينة",
    "المنطقه": "المنطقة", "منطقه": "منطقة", "العربيه": "العربية",
    "عربيه": "عربية", "التليفون": "التليفون", "الموبايل": "الموبايل",
    "موبايل": "موبايل", "اللابتوب": "اللابتوب", "لابتوب": "لابتوب",
    "الكمبيوتر": "الكمبيوتر", "كمبيوتر": "كمبيوتر",
    "الفلوس": "الفلوس", "فلوس": "فلوس", "الشغل": "الشغل",
    "شغل": "شغل", "البيت": "البيت", "بيت": "بيت",
    "الاكل": "الأكل", "اكل": "أكل", "الشاي": "الشاي",
    "القهوه": "القهوة", "قهوه": "قهوة", "الكوره": "الكورة",
    "كوره": "كورة", "الدرس": "الدرس", "الامتحان": "الامتحان",
    "امتحان": "امتحان", "المذاكره": "المذاكرة", "مزاكره": "مذاكرة",
    "المزاكره": "المذاكرة", "زاكر": "ذاكر", "هزاكر": "هذاكر",
    "الموضوع": "الموضوع", "موضوع": "موضوع", "الكلام": "الكلام",
    "كلام": "كلام", "السؤال": "السؤال", "سؤال": "سؤال",
    "الجواب": "الجواب", "الفكره": "الفكرة", "فكره": "فكرة",
    "الخطه": "الخطة", "خطه": "خطة", "القائمه": "القائمة",
    "قائمه": "قائمة", "الخطوات": "الخطوات", "المثال": "المثال",
    "امثله": "أمثلة", "أمثله": "أمثلة", "التفاصيل": "التفاصيل",
    "بالتفصيل": "بالتفصيل", "بالتفاصيل": "بالتفصيل",
    "شكرن": "شكرًا", "شكرا": "شكرًا", "اسف": "آسف", "آسف": "آسف",
    "لو سمحت": "لو سمحت", "من فضلك": "لو سمحت",
    "لاكن": "بس", "لكن": "بس", "اصلا": "أصلًا", "فعلا": "فعلًا",
    "تقريبا": "تقريبًا", "حاليا": "دلوقتي", "الان": "دلوقتي",
    "الآن": "دلوقتي", "اليوم": "النهارده", "غدا": "بكره",
    "غداً": "بكره", "امس": "امبارح", "أمس": "امبارح",
    "ماذا": "إيه", "لماذا": "ليه", "كيف": "إزاي", "اين": "فين",
    "أين": "فين", "متى": "امتى", "اريد": "عايز", "أريد": "عايز",
    "استطيع": "أقدر", "أستطيع": "أقدر", "تستطيع": "تقدر",
    "يجب": "لازم", "ايضا": "كمان", "أيضا": "كمان", "أيضاً": "كمان",
    # colours / numbers as words (fast-path calculator + fact capture)
    "اخضر": "أخضر", "أخضر": "أخضر", "الاخضر": "الأخضر",
    "ازرق": "أزرق", "أزرق": "أزرق", "الازرق": "الأزرق",
    "احمر": "أحمر", "أحمر": "أحمر", "اصفر": "أصفر", "اسود": "أسود",
    "ابيض": "أبيض", "بني": "بني", "برتقالي": "برتقالي",
    "بنفسجي": "بنفسجي", "وردي": "وردي", "رمادي": "رمادي",
    "واحد": "واحد", "اتنين": "اتنين", "اثنين": "اتنين",
    "تلاته": "تلاتة", "تلاتة": "تلاتة", "اربعه": "أربعة",
    "خمسه": "خمسة", "سته": "ستة", "سبعه": "سبعة", "تمانيه": "تمانية",
    "تسعه": "تسعة", "عشره": "عشرة", "حداشر": "حداشر",
    "اتناشر": "اتناشر", "عشرين": "عشرين", "تلاتين": "تلاتين",
    "ميه": "مية", "مية": "مية", "الف": "ألف", "ألف": "ألف",
    "زائد": "زائد", "زايد": "زائد", "ناقص": "ناقص",
    "مضروب": "مضروب", "مقسوم": "مقسوم", "يساوي": "يساوي",
    "بكام": "بكام", "الناتج": "الناتج", "ناتج": "ناتج",
    # identity / profile vocabulary
    "اسمي": "اسمي", "عمري": "عمري", "ساكن": "ساكن", "عايش": "عايش",
    "لوني": "لوني", "المفضل": "المفضل", "هدفي": "هدفي",
    "حلمي": "حلمي", "هوايتي": "هوايتي", "مدرستي": "مدرستي",
    "جامعتي": "جامعتي", "شغلي": "شغلي", "شغال": "شغال",
    "بدرس": "بدرس", "عنواني": "عنواني", "منطقتي": "منطقتي",
    "فاكر": "فاكر", "فاكرني": "فاكرني", "عارف": "عارف",
    "فاهم": "فاهم", "شايف": "شايف", "سامع": "سامع",
    "رايح": "رايح", "جاي": "جاي", "جايه": "جاية", "رايحه": "رايحة",
    "حلوه": "حلوة", "جميله": "جميلة", "كبيره": "كبيرة",
    "صغيره": "صغيرة", "جديده": "جديدة", "الجديده": "الجديدة",
    "قديمه": "قديمة", "بعيده": "بعيدة", "قريبه": "قريبة",
    "زحمه": "زحمة", "بسرعه": "بسرعة", "احسن": "أحسن",
    "فى": "في", "الى": "إلى", "ان": "إن", "يزاكر": "يذاكر",
    "متزودش": "متزودش", "متفتحش": "متفتحش", "متبعتش": "متبعتش",
    "حدايق": "حدايق", "حلوان": "حلوان", "القاهره": "القاهرة",
    "القاهرة": "القاهرة", "مصر": "مصر", "المعادي": "المعادي",
    "مدينه نصر": "مدينة نصر", "مدينة نصر": "مدينة نصر",
}
_WORDS.update(_TECHNICAL_AR)

_SLANG_MARKERS = frozenset({
    "عايز", "عايزة", "عايزين", "إزاي", "إيه", "ليه", "فين", "امتى",
    "دلوقتي", "النهارده", "بكره", "امبارح", "أوي", "مش", "مفيش",
    "عشان", "كده", "بس", "ماشي", "حاضر", "بص", "برضه", "لسه",
    "معلش", "يلا", "طب", "شوية", "حاجة", "خالص", "مبحبش", "معرفش",
    "مش عارف", "مش فاهم", "مش قادر", "مش هينفع", "بلاش", "أوعى",
    "ساكن", "عايش", "فاكر", "فاكرني", "إزيك", "أهو", "أهي",
})
_SPELLING_SOURCES = frozenset(
    source for source, target in _WORDS.items()
    if source != target and source not in _TECHNICAL_AR
) | frozenset({"انشاء الله", "الحمدلله", "ماشاء الله", "هات من الاخر"})

# ------------------------------------------------------------------- Franco
# Dictionary first: these are the words people actually type.  A token that
# is ordinary English (or a technical term) is never in this table, so an
# English sentence is left alone.
_FRANCO = {
    "ana": "أنا", "enta": "إنت", "enti": "إنتي", "enty": "إنتي",
    "e7na": "إحنا", "ehna": "إحنا", "homa": "همّا", "howa": "هو",
    "heya": "هي", "da": "ده", "di": "دي", "dol": "دول", "dool": "دول",
    "eh": "إيه", "eih": "إيه", "leh": "ليه", "leeh": "ليه",
    "ezay": "إزاي", "ezzay": "إزاي", "izzay": "إزاي", "feen": "فين",
    "fin": "فين", "emta": "امتى", "imta": "امتى", "meen": "مين",
    "min": "مين", "kam": "كام", "anhy": "أنهي", "anhi": "أنهي",
    "ezayak": "إزيك", "ezzayak": "إزيك", "ezayek": "إزيك",
    "akhbarak": "أخبارك", "a5barak": "أخبارك", "3amel": "عامل",
    "3amla": "عاملة", "3amleen": "عاملين",
    "keda": "كده", "kida": "كده", "3shan": "عشان", "3ashan": "عشان",
    "3alashan": "عشان", "bas": "بس", "bass": "بس", "kaman": "كمان",
    "bardo": "برضه", "bardu": "برضه", "bardoh": "برضه",
    "lesa": "لسه", "lissa": "لسه", "lessa": "لسه",
    "delwa2ty": "دلوقتي", "delwa2ti": "دلوقتي", "dlwa2ty": "دلوقتي",
    "delwaaty": "دلوقتي", "enharda": "النهارده", "elnaharda": "النهارده",
    "naharda": "النهارده", "bokra": "بكره", "bukra": "بكره",
    "embareh": "امبارح", "embare7": "امبارح", "imbareh": "امبارح",
    "awy": "أوي", "awi": "أوي", "awii": "أوي", "gedan": "أوي",
    "gidan": "أوي", "5ales": "خالص", "khales": "خالص",
    "shwaya": "شوية", "shweya": "شوية", "7aga": "حاجة",
    "haga": "حاجة", "7agat": "حاجات", "ma3lesh": "معلش",
    "yalla": "يلا", "yala": "يلا",
    "mashy": "ماشي", "mashi": "ماشي", "tayeb": "طيب", "tab": "طب",
    "bos": "بص", "boss": "بص", "bosi": "بصي",
    "3ayez": "عايز", "3awez": "عايز", "3ayza": "عايزة",
    "3ayzeen": "عايزين", "3ayzak": "عايزك", "3ayzek": "عايزك",
    "me7tag": "محتاج", "mo7tag": "محتاج", "nefsi": "نفسي",
    "lazem": "لازم", "darory": "ضروري", "momken": "ممكن",
    "mumken": "ممكن", "te2dar": "تقدر", "t2dar": "تقدر",
    "a2dar": "أقدر", "ne2dar": "نقدر", "ye2dar": "يقدر",
    "mesh": "مش", "mish": "مش", "msh": "مش", "mafish": "مفيش",
    "mafesh": "مفيش", "mafeesh": "مفيش", "ma3rafsh": "مش عارف",
    "ma3rfsh": "مش عارف", "mafhamsh": "مش فاهم",
    "ma2darsh": "مش قادر", "mayenfa3sh": "مش هينفع",
    "ma3andish": "معنديش", "ma7ebsh": "مبحبش", "maba7ebsh": "مبحبش",
    "ba7eb": "بحب", "ba7ebb": "بحب", "bakrah": "بكرهه",
    "balash": "بلاش", "ew3a": "أوعى", "mamnoo3": "ممنوع",
    "fe": "في", "fi": "في", "men": "من", "minn": "من",
    "3ala": "على", "ala": "على", "3an": "عن", "ma3a": "مع",
    "ma3aya": "معايا", "ma3ak": "معاك", "ma3aki": "معاكي",
    "leya": "ليا", "leek": "ليك", "leeki": "ليكي", "lena": "لينا",
    "hena": "هنا", "henak": "هناك", "fo2": "فوق", "ta7t": "تحت",
    "2odam": "قدام", "wara": "ورا", "ganb": "جنب", "2orayeb": "قريب",
    "be3eed": "بعيد", "ba3d": "بعد", "2abl": "قبل", "abl": "قبل",
    "lamma": "لما", "lama": "لما", "law": "لو", "iza": "لو",
    "w": "و", "wa": "و", "aw": "أو", "wala": "ولا",
    "aywa": "أيوه", "aiwa": "أيوه", "ah": "أيوه", "la2": "لأ",
    "laa": "لأ", "shokran": "شكرًا", "shukran": "شكرًا",
    "asef": "آسف", "asif": "آسف", "law sama7t": "لو سمحت",
    "saba7": "صباح", "masa2": "مساء", "elkheir": "الخير",
    "el5eir": "الخير", "salam": "سلام", "ahlan": "أهلًا",
    "mar7aba": "أهلًا",
    # verbs
    "e3mel": "اعمل", "e3mely": "اعملي", "e3melly": "اعملي",
    "e3melo": "اعمله", "e3melha": "اعملها", "a3mel": "أعمل",
    "te3mel": "تعمل", "ye3mel": "يعمل", "ne3mel": "نعمل",
    "ektb": "اكتب", "ekteb": "اكتب", "ektbly": "اكتبلي",
    "eshra7": "اشرح", "eshra7ly": "اشرحلي", "eshra7o": "اشرحه",
    "eb3at": "ابعت", "eb3atly": "ابعتلي", "eb3atha": "ابعتها",
    "efta7": "افتح", "efta7ha": "افتحها", "e2fel": "اقفل",
    "shaghal": "شغّل", "shaghalo": "شغّله", "wa2af": "وقّف",
    "kamel": "كمّل", "kamelo": "كمّله", "sala7": "صلّح",
    "sala7ly": "صلّحلي", "sala7o": "صلّحه", "zabat": "ظبّط",
    "zabatly": "ظبّطلي", "zabato": "ظبّطه", "raga3": "راجع",
    "raga3ly": "راجعلي", "dawar": "دوّر", "dawarly": "دوّرلي",
    "hat": "هات", "hatly": "هاتلي", "hato": "هاته", "hatha": "هاتها",
    "2ol": "قول", "2olly": "قولي", "2olha": "قولها", "olly": "قولي",
    "wariny": "وريني", "fahmny": "فهمني", "la5as": "لخّص",
    "la5asly": "لخّصلي", "targem": "ترجم", "targemly": "ترجملي",
    "e7seb": "احسب", "e7sebly": "احسبلي", "a7seb": "احسب",
    "shof": "شوف", "shoof": "شوف", "shofly": "شوفلي", "shofo": "شوفه",
    "garab": "جرّب", "5alas": "خلاص", "5alast": "خلصت",
    "emsa7": "امسح", "emsa7o": "امسحه", "ghayar": "غيّر",
    "ghayaro": "غيّره", "badal": "بدّل", "zawed": "زوّد",
    "2alel": "قلّل", "rakkez": "ركّز", "rakz": "ركّز",
    "efteker": "افتكر", "e7faz": "احفظ", "sagel": "سجّل",
    "eb7as": "ابحث", "e2ra": "اقرأ", "esma3": "اسمع",
    "etkalem": "اتكلم", "rod": "رد", "gaweb": "جاوب",
    "kalemny": "كلمني", "kalemni": "كلمني", "seebak": "سيبك",
    "seeb": "سيب", "5od": "خد", "5od balak": "انتبه",
    "5ally": "خلي", "5aleek": "خليك", "5aleena": "خلينا",
    "roo7": "روح", "ta3ala": "تعالى", "ta3aly": "تعالي",
    "estana": "استنى", "estanna": "استنى",
    # profile / everyday nouns
    "gheer": "غير", "shar7": "شرح", "taweel": "طويل",
    "wa7da": "واحدة", "matesta3gelsh": "متستعجلش",
    "sana": "سنة", "at3alem": "أتعلم", "barmaga": "برمجة",
    "3andy": "عندي", "riyadeyat": "رياضيات", "azaker": "أذاكر",
    "benafs": "بنفس", "taree2a": "طريقة", "eltaree2a": "الطريقة",
    "esm": "اسم", "esmy": "اسمي", "esmak": "اسمك", "esmek": "اسمك",
    "sa7bak": "صاحبك", "malekak": "مالكك", "eny": "إني", "eni": "إني",
    "7awel": "حوّل", "hawel": "حوّل", "le": "ل", "esmi": "اسمي", "3omry": "عمري", "omry": "عمري",
    "saken": "ساكن", "sakna": "ساكنة", "3ayesh": "عايش",
    "lony": "لوني", "lon": "لون", "elmofadal": "المفضل",
    "mofadal": "مفضل", "hadafy": "هدفي", "7elmy": "حلمي",
    "hewayty": "هوايتي", "madrasty": "مدرستي", "gam3ty": "جامعتي",
    "shoghly": "شغلي", "badres": "بدرس",
    "3enwany": "عنواني", "mante2ty": "منطقتي",
    "faker": "فاكر", "fakerny": "فاكرني", "3aref": "عارف",
    "fahem": "فاهم", "shayef": "شايف", "same3": "سامع",
    "raye7": "رايح", "gay": "جاي", "gaya": "جاية", "ray7a": "رايحة",
    "beit": "بيت", "elbeit": "البيت", "madrasa": "مدرسة",
    "elmadrasa": "المدرسة", "gam3a": "جامعة", "elgam3a": "الجامعة",
    "shoghl": "شغل", "elshoghl": "الشغل", "floos": "فلوس",
    "elfloos": "الفلوس", "wa2t": "وقت", "elwa2t": "الوقت",
    "youm": "يوم", "elyoum": "النهارده", "sa3a": "ساعة",
    "elsa3a": "الساعة", "da2ee2a": "دقيقة", "sanya": "ثانية",
    "kalam": "كلام", "elkalam": "الكلام", "mawdoo3": "موضوع",
    "elmawdoo3": "الموضوع", "so2al": "سؤال", "elso2al": "السؤال",
    "gawab": "جواب", "fekra": "فكرة", "elfekra": "الفكرة",
    "5eta": "خطة", "el5eta": "الخطة", "2a2ema": "قائمة",
    "5atawat": "خطوات", "masal": "مثال", "amsela": "أمثلة",
    "tafaseel": "تفاصيل", "beltafsil": "بالتفصيل",
    "beltafseel": "بالتفصيل", "dars": "درس", "eldars": "الدرس",
    "emte7an": "امتحان", "elemte7an": "الامتحان",
    "mozakra": "مذاكرة", "elmozakra": "المذاكرة",
    "mohem": "مهم", "elmohem": "المهم", "sa3b": "صعب",
    "sahl": "سهل", "kbeer": "كبير", "soghayyar": "صغير",
    "gdeed": "جديد", "2adeem": "قديم", "7elw": "حلو", "7elwa": "حلوة", "7elween": "حلوين",
    "we7esh": "وحش", "kwayes": "كويس", "kwayesa": "كويسة",
    "tammam": "تمام", "tamam": "تمام", "sa7": "صح", "ghalat": "غلط",
    "sa7by": "صاحبي", "sa7eb": "صاحب", "akhoya": "أخويا",
    "okhty": "أختي", "mama": "ماما", "baba": "بابا",
    "ahl": "أهل", "nas": "ناس", "elnas": "الناس",
    "hadayek": "حدايق", "sharika": "شركة", "elsharika": "الشركة", "helwan": "حلوان", "qahera": "القاهرة",
    "elqahera": "القاهرة", "cairo": "القاهرة", "masr": "مصر",
    "maadi": "المعادي", "elmaadi": "المعادي",
    "akhdar": "أخضر", "elakhdar": "الأخضر", "azra2": "أزرق",
    "elazra2": "الأزرق", "a7mar": "أحمر", "asfar": "أصفر",
    "eswed": "أسود", "abyad": "أبيض", "bonny": "بني",
    "bortoqaly": "برتقالي", "banafsagy": "بنفسجي",
    "wardy": "وردي", "romady": "رمادي",
    "shay": "شاي", "ne3na3": "نعناع", "belne3na3": "بالنعناع", "elshay": "الشاي", "2ahwa": "قهوة",
    "el2ahwa": "القهوة", "akl": "أكل", "elakl": "الأكل",
    "kora": "كورة", "elkora": "الكورة", "3arabeya": "عربية",
    "el3arabeya": "العربية", "mobile": "موبايل", "elmobile": "الموبايل",
    "laptop": "لابتوب", "computer": "كمبيوتر",
    # numbers as words
    "wa7ed": "واحد", "etneen": "اتنين", "etnen": "اتنين",
    "talata": "تلاتة", "arba3a": "أربعة", "khamsa": "خمسة",
    "5amsa": "خمسة", "setta": "ستة", "sab3a": "سبعة",
    "tamanya": "تمانية", "tes3a": "تسعة", "3ashara": "عشرة",
    "7edashar": "حداشر", "etnashar": "اتناشر", "3eshreen": "عشرين",
    "talateen": "تلاتين", "meya": "مية", "alf": "ألف",
    "za2ed": "زائد", "na2es": "ناقص", "madroob": "مضروب",
    "ma2soom": "مقسوم", "yesawy": "يساوي", "bekam": "بكام",
    "elnateg": "الناتج", "nateg": "ناتج",
    "kilo": "كيلو", "gram": "جرام", "metr": "متر",
    "santimetr": "سنتيمتر", "letr": "لتر", "melly": "مللي",
    # technical, said in Franco
    "elapp": "التطبيق", "eltatbe2": "التطبيق", "tatbe2": "تطبيق",
    "elcode": "الكود", "elkod": "الكود", "kod": "كود",
    "elserver": "الخادم (server)", "eldatabase": "قاعدة البيانات (database)",
    "elbackend": "backend", "elfrontend": "frontend",
    "elbug": "bug (خطأ برمجي)", "elerror": "error (خطأ)",
    "elcrash": "crash (بيقع)", "eldeploy": "deploy (نشر)",
    "elupdate": "update (تحديث)", "ellink": "الرابط",
    "link": "رابط", "elpassword": "كلمة السر",
    "elaccount": "الحساب", "account": "حساب", "eluser": "المستخدم",
    "elfile": "الملف", "file": "ملف", "elfolder": "المجلد",
    "folder": "مجلد", "elproject": "المشروع", "project": "مشروع",
    "elgame": "اللعبة", "game": "لعبة", "elvideo": "الفيديو",
    "video": "فيديو", "elsora": "الصورة", "sora": "صورة",
    "elneskha": "النسخة", "neskha": "نسخة", "elsaf7a": "الصفحة",
    "saf7a": "صفحة", "elresala": "الرسالة", "resala": "رسالة",
    "elmo7adsa": "المحادثة", "mo7adsa": "محادثة",
    "elzakera": "الذاكرة", "zakera": "ذاكرة",
    "elshasha": "الشاشة", "shasha": "شاشة", "elzorar": "الزرار",
    "zorar": "زرار", "el2a2ema": "القائمة",
    "e3mel game": "اعمل لعبة",
    "elly": "اللي", "elli": "اللي", "eli": "اللي",
    "3amalak": "عملك", "3amalek": "عملك", "3amal": "عمل",
    "3amalt": "عملت", "3amalo": "عمله", "3amalha": "عملها",
    "el": "الـ", "al": "الـ", "il": "الـ", "bel": "بالـ",
    "lel": "للـ", "mel": "من الـ", "3al": "على الـ",
    "matghayarsh": "متغيرش", "mat3melsh": "متعملش",
    "matemsahsh": "متمسحش", "matshilsh": "متشيلش",
    "matefta7sh": "متفتحش", "mate2felsh": "متقفلش",
    "mateb3atsh": "متبعتش", "matektbsh": "متكتبش",
    "matems7sh": "متمسحش", "mat7azefsh": "متحذفش",
    "app": "تطبيق", "code": "كود", "chat": "شات",
}
# Franco entries that are also ordinary English/technical words: they only
# decode inside an already-Franco sentence, never trigger one by themselves.
_FRANCO_WEAK = frozenset({
    "app", "code", "chat", "file", "link", "account", "project", "game",
    "video", "mobile", "laptop", "computer", "cairo", "mama", "baba",
    "salam", "ahlan", "hat", "min", "fi", "boss", "rod", "kilo", "gram",
    "album", "radio", "camera", "photo",
})

# Ordinary English that must never be transliterated into Arabic.
_ENGLISH_KEEP = frozenset("""
the a an and or but if then else when while who whom what which where why
how is are was were be been being am do does did done have has had having
can could will would shall should may might must i you he she it we they
me him her us them my your his its our their mine yours this that these
those here there now today tomorrow yesterday morning night please thanks
thank hello hi bye yes no ok okay sorry welcome good bad new old big small
fast slow free easy hard first last next same other more most less very
really just also too only even still already always never often sometimes
make create write explain translate summarize search open close play watch
listen read fix check test build run start stop continue help question
answer example detail details step steps plan story idea design color
colour name age home work school job goal memory project version settings
account password email phone camera screen button page list table data
user admin owner image photo picture music voice chat text word words
sentence language english arabic egyptian france french german spanish
cat dog book car house man woman boy girl child friend family money time
day week month year hour minute second world life hand part place case
week company system program group number point government problem fact
water room story area history result change morning reason research girl
boy moment air teacher force education love like hate want need know think
take see come give use find tell become leave feel put bring begin keep
hold write stand hear let mean set meet continue learn change lead
understand watch follow stop create speak read allow add spend grow walk
win offer remember consider appear buy wait serve die send expect build
stay fall cut reach kill remain suggest raise pass sell require report
decide pull return explain hope develop carry break receive agree support
hit produce base cover catch draw choose cause point listen realize place
""".split()) | _TECHNICAL_EN

_FRANCO_DIGIT_RE = re.compile(r"^[a-z]*[235789][a-z0-9']*$")
_TOKEN_RE = re.compile(r"\ue000\d+\ue001|[A-Za-z0-9]*[A-Za-z][A-Za-z0-9']*|[\u0621-\u0652]+|\d+(?:\.\d+)?|[^\s]")
_ARABIC_RE = re.compile(r"[\u0621-\u064A]")
_LATIN_RE = re.compile(r"[A-Za-z]")

# ------------------------------------------------------------- signal rules
_REFERENCE_PHRASES = (
    "اللي فات", "اللي قلته", "اللي قلتها", "زي ما قلت", "زي ما اتفقنا",
    "نفس اللي فات", "نفس الطريقة", "بنفس الطريقة", "على نفس",
    "النسخة اللي فاتت", "الرسالة اللي فاتت", "آخر حاجة", "قبل كده",
    "من شوية", "طب وبعدين", "وبعدين", "كمل", "كمّل", "نفسه", "نفسها",
    "غيره", "غيّره", "بدله", "بدّله", "صلحه", "صلّحه", "ظبطه", "ظبّطه",
    "اشرحه", "لخصه", "لخّصه", "ترجمه", "اعمله", "هاته", "هاتها",
    "افتحه", "افتحها", "اقفلها", "شغّله", "وقّفه", "امسحه",
    "اللي عملته", "اللي عملتها", "ده", "دي", "دول", "كده",
)
_CONSTRAINT_PHRASES = (
    "من غير", "من غير ما", "بس", "متعملش", "متغيرش", "متشيلش",
    "متحذفش", "متمسحش", "بلاش", "أوعى", "ممنوع", "متزودش", "متفتحش", "متبعتش",
    "لازم", "ضروري",
    "قبل ما", "بعد ما", "على قد", "في حدود", "رد قصير",
    "من غير شرح طويل", "خطوة خطوة", "واحدة واحدة", "بالتفصيل",
    "بسرعة", "على مهلك", "خليك في", "ركّز على", "ركز على",
    "سيبك من", "مش عايز", "عايز بس", "في السريع", "على طول",
)
_CORRECTION_PHRASES = (
    "لأ غيرت رأيي", "غيرت رأيي", "مش قصدي", "قصدي", "لأ مش",
    "لا مش", "صحح", "صلّح المعلومة", "الصح هو", "الصح إني",
    "بدل كده", "مش كده", "لأ كده",
)
_NEGATION_RE = re.compile(
    r"(?:^|\s)[وف]?(مش|مفيش|معرفش|مش عارف|مش فاهم|مش قادر|مش هينفع|"
    r"مبحبش|معنديش|متعملش|متغيرش|بلاش|أوعى|ممنوع|لأ|لا)\s+"
    r"([\u0621-\u064A]+(?:\s+[\u0621-\u064A]+){0,2})")
_QUESTION_START = (
    "إيه", "ليه", "إزاي", "فين", "امتى", "مين", "كام", "أنهي",
    "هل", "فاكر", "عارف", "تعرف", "تقدر", "ممكن تقول",
)
_COMMAND_START = (
    "اعمل", "اكتب", "اشرح", "ابعت", "افتح", "اقفل", "شغّل", "وقّف",
    "كمّل", "صلّح", "ظبّط", "راجع", "دوّر", "هات", "قول", "وريني",
    "فهمني", "لخّص", "ترجم", "احسب", "شوف", "جرّب", "امسح", "غيّر",
    "بدّل", "زوّد", "قلّل", "ركّز", "افتكر", "احفظ", "ابحث", "اقرأ",
    "اسمع", "اتكلم", "رد", "جاوب", "كلمني", "روح", "تعالى", "استنى",
)
_AMBIGUOUS_PHRASES = {
    "مش جاي معايا": "مش فاهم أو مش مقتنع",
    "على طول": "فورًا أو دايمًا أو على استقامته",
    "حاجة": "حاجة غير محددة",
    "كده": "بالشكل اللي فات",
}
_DESTRUCTIVE_REFERENCES = ("امسحه", "امسحها", "احذفه", "احذفها", "ابعتها",
                           "ابعتها له", "غيره", "غيّره", "بدله", "بدّله")


def _protect(text: str) -> tuple[str, tuple[str, ...]]:
    protected: list[str] = []

    def _sub(match: re.Match) -> str:
        value = match.group(0)
        # A trailing Arabic/English sentence punctuation mark is not part of
        # a URL or path; give it back to the sentence.
        trail = ""
        while value and value[-1] in "،,.؟?!؛:)" and not value.endswith("```"):
            trail = value[-1] + trail
            value = value[:-1]
        if not value:
            return match.group(0)
        protected.append(value)
        return _PLACEHOLDER.format(len(protected) - 1) + trail

    return _PROTECTED_RE.sub(_sub, text), tuple(protected)


def _restore(text: str, protected: tuple[str, ...]) -> str:
    def _sub(match: re.Match) -> str:
        index = int(match.group(1))
        return protected[index] if index < len(protected) else match.group(0)

    return _PLACEHOLDER_RE.sub(_sub, text)


def _fold_arabic_token(token: str) -> str:
    """Light folding for dictionary lookup only (never for display)."""
    token = re.sub(r"[\u064B-\u0652\u0670\u0640]", "", token)
    # Elongation: اوووي -> اوي, جميييل -> جميل, حلووو -> حلو.
    token = re.sub(r"(.)\1{2,}", r"\1", token)
    return token


def _franco_phonetic(token: str) -> str:
    """Conservative Arabizi -> Arabic for a token the dictionary missed.

    Only called when the sentence already shows Franco signals, and never
    for ordinary English or a technical term.
    """
    value = token.lower()
    value = value.replace("3'", "غ").replace("5'", "غ")
    for source, target in (("sh", "ش"), ("kh", "خ"), ("gh", "غ"),
                           ("th", "ث"), ("dh", "ذ"), ("ch", "تش"),
                           ("aa", "ا"), ("ee", "ي"), ("oo", "و"),
                           ("ou", "و"), ("ei", "ي"), ("ai", "اي"),
                           ("aw", "او"), ("ay", "اي"), ("ey", "ي")):
        value = value.replace(source, target)
    digits = {"2": "ء", "3": "ع", "5": "خ", "6": "ط", "7": "ح",
              "8": "غ", "9": "ص", "4": "ش"}
    letters = {
        "a": "ا", "b": "ب", "c": "ك", "d": "د", "e": "ي", "f": "ف",
        "g": "ج", "h": "ه", "i": "ي", "j": "ج", "k": "ك", "l": "ل",
        "m": "م", "n": "ن", "o": "و", "p": "ب", "q": "ق", "r": "ر",
        "s": "س", "t": "ت", "u": "و", "v": "ف", "w": "و", "x": "كس",
        "y": "ي", "z": "ز", "'": "",
    }
    out = []
    for char in value:
        if char in digits:
            out.append(digits[char])
        elif char in letters:
            out.append(letters[char])
        else:
            out.append(char)
    return "".join(out)


def _split_compound(token: str) -> list[str] | None:
    """«عايزاعمل» / «مشعارف» typed without a space."""
    for head in ("عايز", "عاوز", "مش", "مفيش", "هات", "اعمل", "اكتب"):
        if token.startswith(head) and len(token) > len(head) + 2:
            rest = token[len(head):]
            if rest in _WORDS or rest in _COMMAND_START:
                return [head, rest]
    return None


def _canonicalise(text: str) -> tuple[str, list[tuple[str, str]], dict]:
    """(canonical, corrections, stats) for text with protected spans out."""
    stats = {"franco": 0, "franco_fallback": 0, "spelling": 0,
             "slang": 0, "technical": []}
    corrections: list[tuple[str, str]] = []
    value = unicodedata.normalize("NFC", text or "")
    value = re.sub(r"[\u064B-\u0652\u0670]", "", value)
    value = value.translate(str.maketrans("٠١٢٣٤٥٦٧٨٩۰۱۲۳۴۵۶۷۸۹",
                                          "01234567890123456789"))
    # Phrase level first, longest wins, on word boundaries.
    for phrase, meaning in sorted(_PHRASES.items(), key=lambda kv: -len(kv[0])):
        pattern = re.compile(
            r"(?<![\w\u0621-\u064A])" + re.escape(phrase) +
            r"(?![\w\u0621-\u064A])")
        if pattern.search(value):
            if phrase != meaning:
                corrections.append((phrase, meaning))
                if phrase in _SPELLING_SOURCES:
                    stats["spelling"] += 1
                else:
                    stats["slang"] += 1
            value = pattern.sub(meaning, value)
    for phrase, meaning in sorted(_TECHNICAL_AR.items(),
                                  key=lambda kv: -len(kv[0])):
        if " " not in phrase:
            continue
        pattern = re.compile(
            r"(?<![\w\u0621-\u064A])" + re.escape(phrase) +
            r"(?![\w\u0621-\u064A])")
        if pattern.search(value):
            corrections.append((phrase, meaning))
            stats["technical"].append(meaning)
            value = pattern.sub(meaning, value)

    tokens = _TOKEN_RE.findall(value)
    # Franco context: a dictionary hit or a digit-letter token.  One stray
    # English word in an Arabic sentence is not Franco, and weak hits
    # (file/link/game/app...) only decode once real Franco is established,
    # so "open the file" stays English.
    lowered = [token.lower() for token in tokens]
    strong_franco = sum(
        1 for token in lowered
        if token in _FRANCO and token not in _FRANCO_WEAK)
    franco_context = (
        strong_franco >= 1
        or any(_FRANCO_DIGIT_RE.match(token) for token in lowered)
    ) and not (
        # A purely English sentence that happens to contain e.g. "hat"
        # is English, not Franco.
        sum(1 for token in lowered if token in _ENGLISH_KEEP) >= 3
        and strong_franco <= 1
        and not any(_FRANCO_DIGIT_RE.match(token) for token in lowered)
    )

    out: list[str] = []
    for index, token in enumerate(tokens):
        if _PLACEHOLDER_RE.fullmatch(token) or token in "،,.؟?!؛:()[]{}<>\"'«»-–—/\\|@#%*+=_~":
            out.append(token)
            continue
        if token.isdigit() or re.fullmatch(r"\d+\.\d+", token):
            out.append(token)
            continue
        if _ARABIC_RE.search(token):
            if token in ("الـ", "بالـ", "للـ", "والـ", "فالـ"):
                out.append(token)
                continue
            folded = _fold_arabic_token(token)
            compound = _split_compound(folded)
            if compound:
                stats["spelling"] += 1
                corrections.append((token, " ".join(compound)))
                out.extend(_WORDS.get(part, part) for part in compound)
                continue
            # و/ف prefix: وعايز -> وعايز (mapped stem, prefix kept).
            prefix = ""
            stem = folded
            if len(folded) >= 4 and folded[0] in "وف" and folded[1:] in _WORDS:
                prefix, stem = folded[0], folded[1:]
            mapped = _WORDS.get(stem)
            if mapped is None and stem.startswith("ال") and stem[2:] in _WORDS:
                mapped = "ال" + _WORDS[stem[2:]]
            if mapped is not None:
                if mapped != stem:
                    corrections.append((token, prefix + mapped))
                    if stem in _TECHNICAL_AR:
                        stats["technical"].append(mapped)
                    elif stem in _SPELLING_SOURCES:
                        stats["spelling"] += 1
                    else:
                        stats["slang"] += 1
                if mapped in _SLANG_MARKERS:
                    stats["slang"] += 1
                out.append(prefix + mapped)
            else:
                if folded != token:
                    stats["spelling"] += 1
                    corrections.append((token, folded))
                out.append(folded)
            continue
        # Latin token.
        low = token.lower()
        if low in _TECHNICAL_EN:
            stats["technical"].append(token)
            out.append(token)
            continue
        # A capitalised name mid-sentence ("my friend Ana") is a name, not
        # Franco, unless it carries a Franco digit.
        if (index > 0 and token[:1].isupper() and token[1:].islower()
                and low in _FRANCO and low not in _FRANCO_WEAK
                and not any(char.isdigit() for char in low)
                and sum(1 for word in lowered
                        if word in _ENGLISH_KEEP) >= 2):
            out.append(token)
            continue
        if franco_context and low in _FRANCO:
            mapped = _FRANCO[low]
            if low == "shaghal":
                # «ana shaghal fe...» (I work) vs «shaghal el app» (run it).
                prev = lowered[index - 1] if index else ""
                nxt = lowered[index + 1] if index + 1 < len(lowered) else ""
                if prev in ("ana", "enta", "enti", "howa", "heya") \
                        or nxt in ("fe", "fi"):
                    mapped = "شغال"
            stats["franco"] += 1
            corrections.append((token, mapped))
            if low in ("app", "code", "chat", "file", "link", "account",
                       "project", "game", "video"):
                stats["technical"].append(low)
            if mapped in _SLANG_MARKERS:
                stats["slang"] += 1
            out.append(mapped)
            continue
        if franco_context and low.startswith("el") and len(low) > 3:
            stem = low[2:]
            if stem in _FRANCO:
                mapped = "ال" + _FRANCO[stem]
                stats["franco"] += 1
                corrections.append((token, mapped))
                out.append(mapped)
                continue
            if stem in _TECHNICAL_EN:
                stats["franco"] += 1
                stats["technical"].append(stem)
                out.append("الـ" + stem)
                continue
        if franco_context and low not in _ENGLISH_KEEP and (
                _FRANCO_DIGIT_RE.match(low)
                or re.search(r"(sh|kh|gh|3|7|2|5|8|9)", low)
                or low.endswith(("ak", "ek", "na", "hom", "ha", "ny", "ly"))):
            mapped = _franco_phonetic(low)
            stats["franco"] += 1
            stats["franco_fallback"] += 1
            corrections.append((token, mapped))
            out.append(mapped)
            continue
        out.append(token)

    canonical = " ".join(out)
    # Franco articles/conjunctions re-attach the Egyptian way:
    # «الـ لون» -> «اللون», «بالـ كود» -> «بالكود», «و مين» -> «ومين».
    canonical = re.sub(r"(?<![\w\u0621-\u064A])الـ\s+(?=[\u0621-\u064A])",
                       "ال", canonical)
    canonical = re.sub(r"(?<![\w\u0621-\u064A])(بال|لل)ـ\s+(?=[\u0621-\u064A])",
                       r"\1", canonical)
    canonical = re.sub(r"(?<![\w\u0621-\u064A])و\s+(?=[\u0621-\u064A])",
                       "و", canonical)
    canonical = re.sub(r" +([،,.؟?!؛:])", r"\1", canonical)
    canonical = re.sub(r"([(\[«]) +", r"\1", canonical)
    canonical = re.sub(r" +([)\]»])", r"\1", canonical)
    canonical = re.sub(r"\s+", " ", canonical).strip()
    return canonical, corrections, stats


def _history_hints(history: list[dict] | None, canonical: str) -> tuple[str, ...]:
    """Nearest earlier turns a reference could point at, newest last."""
    if not history:
        return ()
    hints: list[str] = []
    for item in reversed(history):
        if not isinstance(item, dict):
            continue
        role = item.get("role")
        content = " ".join(str(item.get("content") or "").split())
        if role not in ("user", "assistant") or not content:
            continue
        label = "المستخدم قال" if role == "user" else "إنت رديت"
        hints.append(f"{label}: {content[:140]}")
        if len(hints) >= 2:
            break
    return tuple(reversed(hints))


def analyze(message: str, history: list[dict] | None = None) -> EgyptianAnalysis:
    """Understand one message deterministically.  Never raises on text."""
    original = " ".join(str(message or "").split())
    if not original:
        return EgyptianAnalysis(original="", canonical="")
    masked, protected = _protect(original)
    canonical_masked, corrections, stats = _canonicalise(masked)
    canonical = _restore(canonical_masked, protected)

    signals: set[str] = set()
    if stats["slang"]:
        signals.add("egyptian_slang")
    if stats["franco"]:
        signals.add("franco_arabic")
    if stats["spelling"]:
        signals.add("spelling_variant")
    technical = tuple(dict.fromkeys(
        [term for term in stats["technical"] if term]
        + [span for span in protected
           if any(term in span.lower() for term in _TECHNICAL_EN)]))
    if technical or any(term in canonical for term in _TECHNICAL_AR.values()):
        signals.add("technical")
    if protected:
        signals.add("protected_span")
    words = canonical.split()
    if len(original) > 500 or len(words) > 80:
        signals.add("long_message")
    if history and len(history) >= 6:
        signals.add("long_context")

    references = tuple(dict.fromkeys(
        phrase for phrase in _REFERENCE_PHRASES
        if re.search(r"(?<![\w\u0621-\u064A])[وف]?" + re.escape(phrase) +
                     r"(?![\w\u0621-\u064A])", canonical)))
    if references:
        signals.add("reference")
        if history:
            signals.add("long_context")
    constraints = tuple(dict.fromkeys(
        phrase for phrase in _CONSTRAINT_PHRASES
        if re.search(r"(?<![\w\u0621-\u064A])[وف]?" + re.escape(phrase) +
                     r"(?![\w\u0621-\u064A])", canonical)))
    if constraints:
        signals.add("constraint")
    if any(phrase in canonical for phrase in _CORRECTION_PHRASES):
        signals.add("correction")
    negations = tuple(dict.fromkeys(
        f"{match.group(1)} {match.group(2)}".strip()
        for match in _NEGATION_RE.finditer(canonical)))
    if negations:
        signals.add("negation")
    ambiguous = [phrase for phrase in _AMBIGUOUS_PHRASES
                 if phrase in canonical]
    # ده/دي/كده with nothing before them is the classic dropped antecedent.
    bare_reference = bool(references) and not history and bool(
        set(references) & {"ده", "دي", "دول", "كده", "نفسه", "نفسها",
                           "غيره", "غيّره", "بدله", "بدّله", "امسحه"})
    if ambiguous or bare_reference:
        signals.add("ambiguous")

    lowered = canonical.lower()
    if "؟" in canonical or "?" in canonical or canonical.startswith(
            _QUESTION_START):
        intent = "question"
    elif any(phrase in canonical for phrase in _CORRECTION_PHRASES):
        intent = "correction"
    elif references and len(words) <= 8:
        intent = "continuation"
    elif canonical.startswith(_COMMAND_START) or any(
            f" {verb} " in f" {canonical} " for verb in _COMMAND_START[:12]):
        intent = "command"
    elif lowered.startswith(("who ", "what ", "where ", "when ", "why ",
                             "how ", "can you", "could you")):
        intent = "question"
    else:
        intent = "statement"

    needs_clarification = bool(
        bare_reference
        and any(phrase in canonical for phrase in _DESTRUCTIVE_REFERENCES))
    if stats["franco_fallback"] >= 3:
        confidence = "low"
    elif stats["franco_fallback"] or bare_reference:
        confidence = "medium"
    else:
        confidence = "high"

    return EgyptianAnalysis(
        original=original,
        canonical=canonical,
        signals=tuple(sorted(signals)),
        protected=protected,
        technical_terms=technical,
        constraints=constraints,
        negations=negations,
        references=references,
        history_hints=_history_hints(history, canonical) if references else (),
        corrections=tuple(dict.fromkeys(corrections)),
        intent=intent,
        confidence=confidence,
        needs_clarification=needs_clarification,
    )


def routing_text(message: str) -> str:
    """Canonical form for deterministic routing; original if nothing to do.

    Pure English and protected spans come back unchanged, so existing fast
    paths keep their exact behaviour for the messages they already handled.
    """
    text = " ".join(str(message or "").split())
    if not text:
        return text
    try:
        analysis = analyze(text)
    except Exception:  # noqa: BLE001 - understanding must never break chat
        return text
    return analysis.canonical or text


_SIGNAL_LABELS = {
    "egyptian_slang": "عامية مصرية",
    "franco_arabic": "فرانكو",
    "spelling_variant": "أخطاء/اختلافات إملائية",
    "technical": "كلام تقني",
    "long_message": "رسالة طويلة",
    "long_context": "سياق طويل",
    "reference": "إشارة لكلام فات",
    "constraint": "قيود صريحة",
    "correction": "تصحيح لمعلومة فاتت",
    "negation": "نفي لازم يتحترم",
    "protected_span": "أجزاء محمية حرفيًا",
    "ambiguous": "لبس محتمل",
}


def _clip(text: str, cap: int) -> str:
    text = " ".join(str(text or "").split())
    if len(text) <= cap:
        return text
    if cap <= 1:
        return "…"[:cap]
    head = max(1, cap * 2 // 3)
    tail = max(1, cap - head - 3)
    return text[:head].rstrip() + " … " + text[-tail:].lstrip()


def _long_message_digest(canonical: str) -> str:
    """Questions, commands and constraints from a long message, in order."""
    sentences = [part.strip() for part in re.split(r"[.!؟?؛\n]+", canonical)
                 if part.strip()]
    picked: list[str] = []
    for sentence in sentences:
        if (sentence.startswith(_QUESTION_START + _COMMAND_START)
                or any(phrase in sentence for phrase in _CONSTRAINT_PHRASES)
                or any(phrase in sentence for phrase in _CORRECTION_PHRASES)):
            picked.append(_clip(sentence, 120))
        if len(picked) >= 4:
            break
    if sentences and sentences[-1] not in picked:
        picked.append("آخر طلب: " + _clip(sentences[-1], 120))
    return "؛ ".join(picked[:5])


def prompt_note(message: str, history: list[dict] | None = None,
                cap: int = 700) -> str:
    """The advisory prompt section, or "" when it would add nothing.

    Lines are added in priority order and dropped from the bottom when the
    budget is tight: meaning first, then what must not be rewritten, then
    constraints and references.  The header itself carries the rule that the
    user's original words win over this hint.
    """
    cap = max(0, int(cap))
    if cap < 120:
        return ""
    analysis = analyze(message, history)
    if not analysis.relevant:
        return ""
    header = ("[[SECTION:egyptian-understanding|advisory-only]]\n"
              "فهم مصري (مساعدة تفسير بس؛ كلام المستخدم الأصلي هو المرجع، "
              "ولو تعارضوا الأصلي يكسب):")
    meaning = analysis.canonical
    if "long_message" in analysis.signals:
        digest = _long_message_digest(analysis.canonical)
        if digest:
            meaning = digest
    lines = [header, f"- المعنى المرجح: «{_clip(meaning, 260)}»"]
    labels = [_SIGNAL_LABELS[signal] for signal in analysis.signals
              if signal in _SIGNAL_LABELS]
    if labels:
        lines.append("- إشارات: " + "، ".join(labels) + ".")
    if analysis.protected:
        shown = "، ".join(f"`{_clip(span, 80)}`"
                          for span in analysis.protected[:4])
        lines.append(f"- محمي حرفيًا ومتغيرش: {shown}.")
    if analysis.technical_terms:
        terms = "، ".join(dict.fromkeys(analysis.technical_terms[:6]))
        lines.append(f"- مصطلحات تقنية تتساب زي ما هي: {terms}. "
                     "اشرح بالمصري حوالينها ومتترجمش أسماء أو أوامر أو أخطاء.")
    if analysis.constraints or analysis.negations:
        bits = list(analysis.constraints[:5]) + list(analysis.negations[:3])
        lines.append("- قيود ونفي لازم يتنفذوا زي ما اتقالوا: "
                     + "؛ ".join(dict.fromkeys(bits)) + ".")
    if analysis.references:
        refs = "، ".join(analysis.references[:5])
        line = (f"- إشارات سياق ({refs}): اربطها بأقرب مرجع مناسب في "
                "المحادثة أو الملخص، والجديد يلغي القديم لو تعارضوا، "
                "ومتخترعش مرجع مش موجود.")
        if analysis.history_hints:
            line += " أقرب سياق: " + " | ".join(
                _clip(hint, 110) for hint in analysis.history_hints)
        lines.append(line)
    if "correction" in analysis.signals:
        lines.append("- ده تصحيح: المعلومة الجديدة هي الصح، ومتكررش القديمة.")
    if analysis.needs_clarification:
        lines.append("- المرجع مش واضح والفعل ممكن يغير أو يمسح حاجة: "
                     "اسأل سؤال واحد قصير قبل التنفيذ.")
    lines.append("- رد بعامي مصري طبيعي، ومتقفش على إملاء أو فرانكو؛ "
                 "اسأل بس لو اللبس هيغير التنفيذ فعلًا.")

    kept: list[str] = []
    used = 0
    for line in lines:
        extra = len(line) + (1 if kept else 0)
        if used + extra <= cap:
            kept.append(line)
            used += extra
        elif len(kept) < 2:
            # Header + meaning are the minimum useful note; clip the meaning
            # rather than dropping the section entirely.
            room = cap - used - 1
            if room > 40:
                kept.append(_clip(line, room))
                used = cap
            break
        else:
            break
    note = "\n".join(kept)
    return note if len(note) <= cap else _clip(note, cap)
