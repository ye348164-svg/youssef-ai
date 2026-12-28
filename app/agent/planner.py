"""A basic, deterministic planner.

It maps a goal written in Arabic or English to an ordered list of steps using
keyword rules. It never calls a model and never touches the network, so a plan
is reproducible and testable. An LLM-backed planner is not implemented yet.

A compound request («ابحث عن كذا وبعدين فكرني بكذا واعمل جدول…») is split
into its clauses first and each clause is planned on its own, so every part
becomes its own step in the order the user wrote it instead of the first
matching rule swallowing the whole request.

Creating something new inside the user's isolated workspace (project, game,
app, local video, CSV, poster, chart, reminder, ZIP) is direct execution:
one step, packaged in the same step, no approval stop and no raw preview.
Approval wording is kept only where the gate really applies: sending or
writing on the phone, shell/code execution, paid/key video generation,
memory saving, web fetch of an arbitrary URL, and overwriting a file.
"""

import re
from dataclasses import dataclass, field

FILENAME_RE = re.compile(r"([\w\-\u0600-\u06FF]+(?:\.[A-Za-z0-9]{1,8}))")
QUOTED_RE = re.compile(r"[\"«'“]([^\"»'”]+)[\"»'”]")
# «اكتب في note.txt: مرحبا» — the content after a colon, Arabic or Latin.
COLON_RE = re.compile(r"[:：]\s*(.+)$", re.S)
# Words that introduce the content after the file name.
CONTENT_LEAD_RE = re.compile(
    r"^(?:\s|فيه|بيه|فيها|محتواه|محتواها|بمحتوى|باللي|بقيمة|with|containing|that says|says|=\s*)+",
    re.I,
)
MATH_RE = re.compile(r"[-+]?\d[\d\s+\-*/%().]*")
URL_RE = re.compile(r"https?://[^\s\"'«»<>]+")
MEMORY_SAVE_WORDS = ("افتكر", "احفظ في الذاكرة", "احفظ في ذاكرتك", "سجل في الذاكرة",
                     "remember this", "save to memory", "memorize")
MEMORY_SEARCH_WORDS = ("دور في الذاكرة", "ابحث في الذاكرة", "ابحث في ذاكرتك",
                       "فاكر ايه عن", "فاكر إيه عن", "search memory", "recall")

LIST_WORDS = ("اعرض", "قائمه", "قائمة", "الملفات", "list", "show files", "ls ")
READ_WORDS = ("اقرا", "اقرأ", "read", "open file")
WRITE_WORDS = ("اكتب", "احفظ", "انشئ", "أنشئ", "سجل", "write", "save", "create file")
CALC_WORDS = ("احسب", "احسبلي", "كم", "calculate", "calc", "كم يساوي", "الناتج")
SCAFFOLD_WORDS = ("اعمل مشروع", "أنشئ مشروع", "انشئ مشروع", "اعمل لعبة", "أنشئ لعبة",
                  "انشئ لعبة", "اعمل تطبيق", "أنشئ تطبيق", "انشئ تطبيق", "اعملي تطبيق",
                  "اعملي لعبة", "اعملي مشروع", "ابني تطبيق", "ابني لعبة", "ابني مشروع",
                  "ابنِ تطبيق", "ابنِ لعبة", "برمج تطبيق", "برمج لعبة", "اكتب كود",
                  "create project", "new project", "scaffold", "build an app",
                  "build a game", "build a project",
                  "make a game", "create a game", "make an app", "create an app")
ZIP_WORDS = ("اضغط", "zip", "زيب", "سلمني المشروع", "نزل المشروع")
VERIFY_WORDS = ("اختبر المشروع", "تحقق من المشروع", "افحص المشروع",
                "verify project", "check the project")
TEST_WORDS = ("شغل الاختبارات", "شغّل الاختبارات", "run tests", "run the tests", "pytest")
CODE_SEARCH_WORDS = ("دور في الكود", "ابحث في الكود", "search code", "grep")
MEDIA_WORDS = ("افحص الملف", "معلومات الملف", "media info", "inspect file")
CHART_WORDS = ("رسم بياني", "رسمًا بيانيًا", "chart")
VIDEO_WORDS = ("اعمل فيديو", "أنشئ فيديو", "انشئ فيديو", "اعملي فيديو",
               "اعمل فيديو أنمي", "فيديو أنمي", "فيديو سينمائي",
               "make a video", "create a video", "slideshow")
WEB_SEARCH_WORDS = ("ابحث على النت", "دور على النت", "ابحث في النت", "دور في النت",
                    "ابحثلي", "دورلي", "فتش على النت", "هات من النت",
                    "هاتلي من النت", "شوف على النت",
                    "ابحث عن", "دور على", "search the web", "web search", "google")
REMINDER_WORDS = ("فكرني", "ذكّرني", "ذكرني", "اعمل تذكير", "ضيف مهمة", "remind me")
REMINDER_LIST_WORDS = ("مهامي", "تذكيراتي", "اعرض المهام", "my reminders", "my tasks")
CSV_WORDS = ("اعمل جدول", "جدول csv", "make a table", "create csv")
CSV_SUMMARY_WORDS = ("لخص الجدول", "حلل الجدول", "summarize csv")
POSTER_WORDS = ("اعمل صورة", "اعملي صورة", "اعمل بوستر", "make an image", "make a poster")
PHONE_WORDS = ("افتح تيك توك", "افتح واتساب", "افتح يوتيوب", "افتح انستجرام",
               "open tiktok", "open whatsapp", "open youtube")
DEVICE_WORDS = ("عندك تليفون", "عندك كمبيوتر", "الأجهزة المتاحة", "الاجهزة المتاحة",
                "device status", "what devices")

# Compound requests: a new clause starts at an explicit sequence marker
# («وبعدين», "and then", «؛») or at «و»/","/"and" followed by a strong tool
# verb phrase. Generic verbs («واعمل صفحة») are deliberately not clause
# starters on their own — inside a project/video spec they are content, not
# a second request — so only phrases that name a tool start a clause.
_CLAUSE_VERBS = (
    "افتحلي", "افتح", "شغللي", "شغّل الاختبارات", "شغل الاختبارات",
    "ابحث على النت", "ابحث في النت", "دور على النت", "ابحثلي", "دورلي",
    "ابحث عن", "دور على", "ابحث", "دور في الكود", "ابحث في الكود",
    "دور في الذاكرة", "ابحث في الذاكرة",
    "فكرني", "ذكّرني", "ذكرني", "اعمل تذكير", "اعرض مهامي", "اعرض المهام",
    "اعمل جدول", "لخص الجدول", "حلل الجدول",
    "اعمل بوستر", "اعملي بوستر", "اعمل صورة", "اعملي صورة",
    "اعمل فيديو", "اعملي فيديو", "أنشئ فيديو", "انشئ فيديو",
    "اعمل مشروع", "اعملي مشروع", "أنشئ مشروع", "انشئ مشروع",
    "اعمل لعبة", "اعملي لعبة", "أنشئ لعبة", "انشئ لعبة",
    "اعمل تطبيق", "اعملي تطبيق", "أنشئ تطبيق", "انشئ تطبيق",
    "ابني تطبيق", "ابني لعبة", "ابني مشروع", "برمج تطبيق", "برمج لعبة",
    "اكتب كود", "اكتب في", "اقرا ملف", "اقرأ ملف", "اعرض الملفات",
    "اعرض ملفات", "احسبلي", "احسب", "اختبر المشروع", "تحقق من المشروع",
    "افحص المشروع", "افحص الملف", "اضغط المشروع", "اضغط",
    "افتكر", "احفظ في الذاكرة", "اعمل رسم بياني", "رسم بياني",
    "open", "search the web", "web search", "search", "google",
    "remind me", "make a table", "create csv", "summarize csv",
    "make a poster", "make an image", "make a video", "create a video",
    "make a game", "create a game", "make an app", "create an app",
    "build a game", "build an app", "build a project", "create project",
    "write to", "write in", "read file", "open file", "list files",
    "calculate", "run tests", "run the tests", "verify project",
    "check the project", "search code", "remember this", "save to memory",
    "my reminders", "my tasks", "zip",
)
_CLAUSE_VERB_RE = "(?:" + "|".join(
    re.escape(verb) for verb in sorted(_CLAUSE_VERBS, key=len, reverse=True)
) + r")(?=[\s:،,؛;]|$)"
# A boundary is consumed; the clause verb itself is kept (lookahead).
_CLAUSE_BOUNDARY_RE = re.compile(
    r"(?:\s*[;؛]\s*)"
    r"|(?:\s+(?:وبعدين|وبعد كده|وبعد ذلك|بعدين|بعد كده|بعد ذلك|بعدها|ثم)\s+)"
    r"|(?:\s+(?:and\s+then|then)\s+(?=" + _CLAUSE_VERB_RE + r"))"
    r"|(?:\s*[،,]\s*(?:و|and\s+)?(?=" + _CLAUSE_VERB_RE + r"))"
    r"|(?:\s+و(?=" + _CLAUSE_VERB_RE + r"))"
    r"|(?:\s+and\s+(?=" + _CLAUSE_VERB_RE + r"))"
    r"|(?:\n\s*(?=" + _CLAUSE_VERB_RE + r"))",
    re.I,
)


def _inside_quotes(text: str, position: int) -> bool:
    """True when position sits inside «…», “…” or \"…\" (content, not a clause)."""
    head = text[:position]
    if head.count("«") > head.count("»"):
        return True
    if head.count("“") > head.count("”"):
        return True
    return head.count('"') % 2 == 1


def split_compound(goal: str) -> list[str]:
    """Split a compound request into ordered clauses; one clause if simple.

    Quoted content is never split. A boundary only counts when both sides
    carry real text, so a leading/trailing conjunction changes nothing.
    """
    text = (goal or "").strip()
    if not text:
        return []
    clauses: list[str] = []
    start = 0
    for match in _CLAUSE_BOUNDARY_RE.finditer(text):
        if match.start() <= start or _inside_quotes(text, match.start()):
            continue
        clause = text[start:match.start()].strip(" ،,؛;")
        rest = text[match.end():].strip()
        if len(clause) < 2 or len(rest) < 2:
            continue
        clauses.append(clause)
        start = match.end()
    clauses.append(text[start:].strip(" ،,؛;"))
    return [clause for clause in clauses if clause]

# Opening an app on the paired phone is a direct command, not a question for
# the model. People write it many ways («افتح التيكتوك», «افتح تيكتوك»,
# «شغّل الواتس», "open TikTok"), so matching is done on a normalized form
# instead of a handful of exact phrases that silently miss most spellings.
_APP_ALIASES = {
    "تيكتوك": "TikTok", "تيك توك": "TikTok", "tiktok": "TikTok",
    "tik tok": "TikTok",
    "واتساب": "WhatsApp", "واتس اب": "WhatsApp", "واتس": "WhatsApp",
    "whatsapp": "WhatsApp",
    "يوتيوب": "YouTube", "youtube": "YouTube",
    "انستجرام": "Instagram", "انستغرام": "Instagram", "انستا": "Instagram",
    "instagram": "Instagram",
    "فيسبوك": "Facebook", "فيس بوك": "Facebook", "فيس": "Facebook",
    "facebook": "Facebook",
    "ماسنجر": "Messenger", "messenger": "Messenger",
    "تليجرام": "Telegram", "تيليجرام": "Telegram", "telegram": "Telegram",
    "اي فوتبول": "eFootball", "ايفوتبول": "eFootball", "بيس": "eFootball",
    "efootball": "eFootball",
    "كروم": "Chrome", "جوجل كروم": "Chrome", "chrome": "Chrome",
    "جيميل": "Gmail", "جميل": "Gmail", "gmail": "Gmail",
    "خرايط": "Maps", "خرائط": "Maps", "خرايط جوجل": "Maps",
    "خرائط جوجل": "Maps", "maps": "Maps", "google maps": "Maps",
    "كاميرا": "الكاميرا", "camera": "الكاميرا",
    "معرض": "المعرض", "صور": "المعرض", "gallery": "المعرض",
    "ساعه": "الساعة", "منبه": "الساعة", "clock": "الساعة",
    "حاسبه": "الحاسبة", "اله حاسبه": "الحاسبة", "calculator": "الحاسبة",
    "سبوتيفاي": "Spotify", "spotify": "Spotify",
    "نتفليكس": "Netflix", "netflix": "Netflix",
    "تويتر": "X", "اكس": "X", "twitter": "X",
    "سناب شات": "Snapchat", "سناب": "Snapchat", "snapchat": "Snapchat",
    "كاب كات": "CapCut", "كابكت": "CapCut", "capcut": "CapCut",
    "روبلوكس": "Roblox", "roblox": "Roblox",
    "ببجي": "PUBG", "pubg": "PUBG",
    "فري فاير": "Free Fire", "free fire": "Free Fire",
    "ماين كرافت": "Minecraft", "minecraft": "Minecraft",
    "اعدادات التليفون": "الإعدادات", "phone settings": "الإعدادات",
    "اعدادات": "الإعدادات", "settings": "الإعدادات",
    "متجر بلاي": "Google Play", "بلاي ستور": "Google Play",
    "play store": "Google Play", "المتجر": "Google Play", "google play": "Google Play",
    "شات جي بي تي": "ChatGPT", "تشات جي بي تي": "ChatGPT",
    "chat gpt": "ChatGPT", "جيمناي": "Gemini", "جيميناي": "Gemini",
    "كلود": "Claude", "كوبايلوت": "Copilot",
    "بينترست": "Pinterest", "لينكد ان": "LinkedIn", "ريديت": "Reddit",
    "ديسكورد": "Discord", "ساوند كلاود": "SoundCloud",
    "انغامي": "Anghami", "شاهد": "Shahid", "واتش ات": "Watch It",
    "امازون": "Amazon", "نون": "Noon", "جوميا": "Jumia",
    "طلبات": "Talabat", "اوبر": "Uber", "كريم": "Careem",
    "انستاباي": "InstaPay", "فوري": "Fawry",
    "فودافون": "Vodafone", "اورانج": "Orange",
    "اف سي موبايل": "FC Mobile", "فيفا موبايل": "FC Mobile",
    "كاندي كراش": "Candy Crush", "صب واي": "Subway Surfers",
    "تمبل ران": "Temple Run", "درايف": "Drive", "مستندات": "Docs",
    "ترجمه": "Translate", "مترجم": "Translate",
    "هاتف": "Phone", "مكالمات": "Phone", "رسايل": "Messages",
    "جهات الاتصال": "Contacts", "ملفات": "Files",
    "ملاحظات": "Notes", "طقس": "Weather", "محفظه": "Wallet",
}
# «افتح الملف/الرابط/المحادثة» is not a phone command.
_NOT_APPS = {"ملف", "رابط", "لينك", "محادثه", "شات", "كتاب", "صفحه", "موقع",
             "باب", "نافذه", "اختبارات", "الاختبارات",
             "file", "link", "chat", "tests", "test"}
_OPEN_VERB_RE = re.compile(
    r"^(?:لو سمحت\s+|من فضلك\s+|please\s+)?"
    r"(?:(?:ممكن|تقدر|عايزك|عاوزك|ياريت)\s+(?:تفتح|تشغل|تفتحلي|تشغللي)\s+"
    r"|(?:افتح|افتحلي|افتح لي|شغل|شغللي|شغل لي|دخلني علي|وديني علي|"
    r"open|launch|start|run)\s+)"
    r"(?:لي\s+)?(?:تطبيق\s+|ابليكيشن\s+|app\s+|application\s+)?(.+)$"
)


def _normalize_command(text: str) -> str:
    value = (text or "").strip().lower()
    value = re.sub(r"[\u064b-\u0652\u0640]", "", value)  # diacritics/tatweel
    for src, dst in (("أ", "ا"), ("إ", "ا"), ("آ", "ا"), ("ٱ", "ا"),
                     ("ؤ", "و"), ("ئ", "ي"), ("ى", "ي"), ("ة", "ه")):
        value = value.replace(src, dst)
    value = re.sub(r"[؟?!.,،؛:;\"'«»“”()\[\]]", " ", value)
    return " ".join(value.split())


def parse_open_app_command(text: str) -> str | None:
    """Canonical app name for a direct «افتح …» command, else None.

    Deterministic and model-free: «افتح التيكتوك» and «افتح تيكتوك» both
    resolve to TikTok. Questions («ازاي افتح تيكتوك؟») do not match because
    the open verb must lead the message.
    """
    normalized = _normalize_command(text)
    match = _OPEN_VERB_RE.match(normalized)
    if not match:
        return None
    app = match.group(1).strip()
    for suffix in (" علي تليفوني", " في تليفوني", " علي التليفون",
                   " on my phone", " please", " لو سمحت"):
        if app.endswith(suffix):
            app = app[: -len(suffix)].strip()
    if app.startswith("ال") and len(app) > 2:
        app = app[2:].strip()
    if app in _APP_ALIASES:
        return _APP_ALIASES[app]
    if not app or app.split()[0] in _NOT_APPS or len(app) > 60 or len(app.split()) > 6:
        return None
    if not re.fullmatch(r"[\w\u0600-\u06ff ]+", app):
        return None
    return app


@dataclass
class PlanStep:
    index: int
    action: str  # "tool" or "answer"
    description: str
    tool: str | None = None
    args: dict = field(default_factory=dict)

    def to_dict(self) -> dict:
        return {
            "index": self.index,
            "action": self.action,
            "tool": self.tool,
            "args": self.args,
            "description": self.description,
        }


class BasicPlanner:
    """Turn a goal into steps. Rule based, no model calls."""

    def _after_colon(self, text: str) -> str | None:
        """The content that follows a colon: «اكتب في note.txt: مرحبا»."""
        match = COLON_RE.search(text)
        if not match:
            return None
        value = match.group(1).strip().strip('"«»“”').strip()
        return value or None

    def _after_filename(self, text: str, filename: str) -> str | None:
        """The content that follows the file name: «اكتب في note.txt مرحبا»."""
        index = text.find(filename)
        if index < 0:
            return None
        rest = text[index + len(filename):].strip()
        rest = CONTENT_LEAD_RE.sub("", rest, count=1).strip()
        rest = rest.lstrip(":：-–—").strip().strip('"«»“”').strip()
        return rest or None

    def plan(self, goal: str, max_steps: int = 8) -> list[PlanStep]:
        """Plan a goal; a compound goal becomes ordered steps, one per part."""
        text = (goal or "").strip()
        if not text:
            raise ValueError("goal is empty")
        clauses = split_compound(text)
        if len(clauses) <= 1:
            return self._plan_one(text, max_steps=max_steps)
        steps: list[PlanStep] = []
        for clause in clauses:
            part = self._plan_one(clause, max_steps=50)
            # Each part ends with its own final-answer step; the compound
            # plan keeps exactly one, at the very end.
            if part and part[-1].action == "answer" and \
                    part[-1].description.startswith("خلصت كل الخطوات"):
                part = part[:-1]
            for step in part:
                # A clause with no matching tool is chatter between real
                # parts; a clause missing its content is kept, because the
                # user still has to supply it.
                if step.action == "answer" and \
                        step.description.startswith("مفيش أداة مناسبة"):
                    continue
                if step.action == "answer" and \
                        step.description.startswith("النص المطلوب حفظه ناقص") and \
                        any(s.action == "tool" for s in steps):
                    # «ابحث عن كذا وبعدين افتكر النتيجة»: save the previous
                    # step's output instead of asking for the text again.
                    step = PlanStep(
                        index=0, action="tool", tool="memory_save",
                        args={"content": "{{prev}}"},
                        description="احفظ نتيجة الخطوة اللي فاتت في الذاكرة "
                                    "طويلة المدى (محتاج موافقة)")
                # Scaffold already packages a ZIP; an explicit «واضغطه»
                # clause for the same folder must not run twice in a row.
                if steps and step.action == "tool" and \
                        steps[-1].tool == step.tool and \
                        steps[-1].args == step.args:
                    continue
                steps.append(step)
        if not any(step.action == "tool" for step in steps):
            return self._plan_one(text, max_steps=max_steps)
        steps.append(PlanStep(
            index=0, action="answer",
            description="خلصت كل الخطوات. النتيجة النهائية: {{prev}}"))
        limit = max(1, max_steps)
        if len(steps) > limit:
            # Keep the final answer: a truncated plan still reports back.
            steps = steps[:limit - 1] + steps[-1:] if limit > 1 else steps[-1:]
        for position, step in enumerate(steps, start=1):
            step.index = position
        return steps

    def _plan_one(self, goal: str, max_steps: int = 8) -> list[PlanStep]:
        text = (goal or "").strip()
        if not text:
            raise ValueError("goal is empty")
        lowered = text.lower()
        intent = QUOTED_RE.sub(" ", lowered)
        steps: list[PlanStep] = []

        # A URL is a fetch, and it must be lifted out before the file rules
        # run: "example.com" looks like a file name and "https:" looks like
        # the colon that introduces write content.
        url_match = URL_RE.search(text)
        url = url_match.group(0).rstrip(".,;:!?؟") if url_match else None
        if url:
            steps.append(
                PlanStep(
                    index=0,
                    action="tool",
                    tool="web_fetch",
                    args={"url": url},
                    description=f"اجلب الصفحة {url} (محتاج موافقة)",
                )
            )
            text = (text[: url_match.start()] + " " + text[url_match.end():]).strip()
            lowered = text.lower()

        # Quoted text is content («اكتب في note.txt: "ابحث عن كذا"»), never a
        # command: intent matching runs on the text outside the quotes.
        intent = QUOTED_RE.sub(" ", lowered)

        # Memory: recall runs at once; saving waits for approval on the text.
        if any(word in intent for word in MEMORY_SEARCH_WORDS):
            query = self._quoted(text) or self._after_colon(text) or text
            steps.append(
                PlanStep(
                    index=0,
                    action="tool",
                    tool="memory_search",
                    args={"query": query},
                    description="ابحث في الذاكرة طويلة المدى",
                )
            )
        elif any(word in intent for word in MEMORY_SAVE_WORDS):
            content = self._quoted(text) or self._after_colon(text)
            if content is None and steps:
                content = "{{prev}}"
            if content is None:
                steps.append(
                    PlanStep(
                        index=0,
                        action="answer",
                        description=(
                            "النص المطلوب حفظه ناقص: اكتبه بعد نقطتين، "
                            "مثال: افتكر: اجتماعنا يوم الأحد"
                        ),
                    )
                )
            else:
                steps.append(
                    PlanStep(
                        index=0,
                        action="tool",
                        tool="memory_save",
                        args={"content": content},
                        description="احفظ في الذاكرة طويلة المدى (محتاج موافقة)",
                    )
                )

        # Opening an app on the paired phone wins over every other rule:
        # it is a direct command for the phone tool, never a model question.
        phone_app = None if url else (
            parse_open_app_command(QUOTED_RE.sub(" ", text))
            or (parse_open_app_command(text)
                if not any(word in intent for word in WRITE_WORDS + MEMORY_SAVE_WORDS)
                else None))
        if phone_app:
            steps.append(PlanStep(index=0, action="tool", tool="phone_command",
                                  args={"action": "open", "app": phone_app},
                                  description=f"افتح {phone_app} على تليفونك المقترن (محتاج موافقة)"))
        # Practical chat tools: search, reminders, tables, posters, phone.
        elif not url and any(word in intent for word in WEB_SEARCH_WORDS):
            query = self._after_colon(text) or self._quoted(text) or text
            for word in WEB_SEARCH_WORDS:
                query = query.replace(word, " ")
            query = " ".join(query.split()).strip(" :؟?")
            query = re.sub(r"^(?:for|about)\s+", "", query, flags=re.I) or text
            steps.append(PlanStep(index=0, action="tool", tool="web_search",
                                  args={"query": query, "limit": 5},
                                  description="ابحث على النت المفتوح"))
        elif any(word in intent for word in REMINDER_LIST_WORDS):
            steps.append(PlanStep(index=0, action="tool", tool="reminder_list",
                                  args={}, description="اعرض المهام والتذكيرات"))
        elif any(word in intent for word in REMINDER_WORDS):
            title = self._after_colon(text) or text
            for word in REMINDER_WORDS:
                title = title.replace(word, " ")
            title = " ".join(title.split()).strip(" :")
            title = re.sub(r"^to\s+", "", title, flags=re.I) or text
            steps.append(PlanStep(index=0, action="tool", tool="reminder_create",
                                  args={"title": title, "due": ""},
                                  description="احفظ التذكير مباشرة في حسابك"))
        elif any(word in intent for word in CSV_SUMMARY_WORDS):
            steps.append(PlanStep(index=0, action="tool", tool="csv_summary",
                                  args={"path": self._filename(text) or "table.csv"},
                                  description="لخص جدول CSV"))
        elif any(word in intent for word in CSV_WORDS):
            import time as _time
            data = self._after_colon(text) or "الاسم,القيمة\nمثال,1"
            steps.append(PlanStep(index=0, action="tool", tool="csv_create",
                                  args={"path": self._filename(text) if (self._filename(text) or "").endswith(".csv") else f"table-{int(_time.time() * 1000) % 100000000}.csv",
                                        "data": data},
                                  description="اعمل جدول CSV جديد مباشرة"))
        elif any(word in intent for word in POSTER_WORDS):
            import time as _time
            title = self._after_colon(text) or self._quoted(text) or "X AI"
            steps.append(PlanStep(index=0, action="tool", tool="image_poster",
                                  args={"path": f"poster-{int(_time.time() * 1000) % 100000000}.svg",
                                        "title": title[:80], "subtitle": "YE."},
                                  description="اعمل صورة بوستر جديدة مباشرة"))

        # Development and media: scaffold, tests, code search, media, charts.
        # These run before the generic file rules, whose keywords they share.
        dev_handled = bool(steps and steps[-1].tool in ("web_search","reminder_list","reminder_create","csv_summary","csv_create","image_poster","phone_command"))
        if not dev_handled and any(word in intent for word in VERIFY_WORDS):
            match = re.search(r"(?:مشروع|project)\s+([A-Za-z0-9][A-Za-z0-9_/-]*)", text)
            steps.append(PlanStep(index=0, action="tool", tool="project_verify",
                                  args={"path": match.group(1) if match else ""},
                                  description="اختبر المشروع فعليًا (محتاج موافقة)"))
            dev_handled = True
        elif not dev_handled and any(word in intent for word in ZIP_WORDS) \
                and not any(word in lowered for word in SCAFFOLD_WORDS):
            match = re.search(r"([A-Za-z0-9][A-Za-z0-9_-]*)", text.split("zip")[0]
                              if "zip" in lowered else text)
            folder = self._quoted(text) or (match.group(1) if match else "")
            steps.append(PlanStep(index=0, action="tool", tool="workspace_zip",
                                  args={"path": folder, "output": ""},
                                  description=f"اضغط {folder} في ZIP جديد للتنزيل مباشرة"))
            dev_handled = True
        elif not dev_handled and any(word in intent for word in SCAFFOLD_WORDS):
            # Creation agent: plan -> write multi-file -> test -> fix -> ZIP,
            # in ONE direct step (package=True). Splitting build and ZIP
            # into two approval stops was the live failure: the user saw a
            # raw JSON preview with package_zip=false and nothing was made.
            kind = ("word-game" if any(w in lowered for w in (
                        "أتوبيس كومبل", "اتوبيس كومبل", "لعبة كلمات", "لعبه كلمات",
                        "word game", "خانات وحرف"))
                    else "company-app" if any(w in lowered for w in ("شركة", "شركه", "company", "مشروع كبير", "كود كبير"))
                    else "android-game" if any(w in lowered for w in ("أندرويد", "اندرويد", "apk", "android")) and any(w in lowered for w in ("لعبة", "لعبه", "game"))
                    else "android-app" if any(w in lowered for w in ("أندرويد", "اندرويد", "apk", "android"))
                    else "python-app" if any(w in lowered for w in ("بايثون", "python"))
                    else "game" if any(w in lowered for w in ("لعبة", "game"))
                    else "web-app" if any(w in lowered for w in ("تطبيق", "موقع", "ويب", "web app"))
                    else "python-app")
            quoted = self._quoted(text)
            name = quoted if quoted and re.fullmatch(
                r"[A-Za-z0-9][A-Za-z0-9_-]{0,60}", quoted) else None
            if not name:
                match = re.search(r"(?:مشروع|لعبة|تطبيق|project|game|app)(?:\s+[^\sA-Za-z0-9][^\s]*){0,3}\s+([A-Za-z0-9][A-Za-z0-9_-]*)", text)
                name = match.group(1) if match else None
            if not name:
                import time as _time
                kind_name = "game" if kind in ("game", "word-game", "android-game") else "app"
                name = f"xai-{kind_name}-{int(_time.time() * 1000) % 100000000}"
            spec = self._after_colon(text) or text
            steps.append(PlanStep(
                index=0, action="tool", tool="project_build",
                args={"name": name, "kind": kind, "spec": spec[:500],
                      "package": True},
                description=(f"ابنِ واختبر وصلّح واضغط مشروع {name} ({kind}) "
                             "متعدد الملفات مباشرة، مع ZIP جاهز للتنزيل")))
            dev_handled = True

        elif not dev_handled and any(word in intent for word in DEVICE_WORDS):
            need = ("phone" if "تليفون" in lowered or "phone" in lowered
                    else "computer" if "كمبيوتر" in lowered or "computer" in lowered else "")
            steps.append(PlanStep(index=0, action="tool", tool="device_status",
                                  args={"need": need},
                                  description="افحص البيئة والأجهزة المتاحة فعليًا"))
            dev_handled = True
        elif not dev_handled and any(word in intent for word in VIDEO_WORDS):
            kind = ("anime" if any(w in lowered for w in ("أنمي", "انمي", "anime"))
                    else "cinematic" if any(w in lowered for w in ("سينمائي", "سينماي", "واقعي", "حقيقي", "cinematic", "realistic"))
                    else "cartoon" if any(w in lowered for w in ("كرتون", "cartoon"))
                    else "explainer" if any(w in lowered for w in ("شرح", "تعليمي", "explainer"))
                    else "social" if any(w in lowered for w in ("سوشيال", "تيك توك", "ريلز", "social"))
                    else "animation" if any(w in lowered for w in ("أنيميشن", "انيميشن", "animation"))
                    else None)
            images = re.findall(r"[\w\-\u0600-\u06FF]+\.(?:png|jpe?g|webp)", text, re.I)
            import time as _time
            output = f"video-{int(_time.time() * 1000) % 100000000}.mp4"
            prompt = self._after_colon(text) or text
            seconds_match = re.search(r"(\d{1,2})\s*(?:ثواني|ثانية|seconds?|sec)", lowered)
            seconds = max(3, min(int(seconds_match.group(1)), 30)) if seconds_match else 5
            aspect = ("16:9" if any(w in lowered for w in ("أفقي", "افقي", "يوتيوب", "16:9"))
                      else "1:1" if any(w in lowered for w in ("مربع", "1:1"))
                      else "9:16")
            # Real kinds (cinematic/anime/...) mean real generation, never
            # motion graphics in disguise: with an Agnes/Magic Hour key the
            # generator runs after approval; without a key the answer is the
            # explicit Arabic refusal.  Local motion graphics only when the
            # user asks for it by name ("فيديو محلي").
            explicit_local = any(w in lowered for w in
                                 ("محلي", "موشن", "متحرك بالنص",
                                  "motion graphics", "local video"))
            configured = False
            if kind and not explicit_local:
                try:
                    from ..video_provider import provider_status
                    configured = bool(provider_status().get("configured"))
                except Exception:
                    configured = False
            if kind and not explicit_local and not configured:
                from ..video_provider import NO_KEY_MESSAGE
                steps.append(PlanStep(index=0, action="answer",
                                      description=NO_KEY_MESSAGE))
            elif kind and not explicit_local:
                steps.append(PlanStep(index=0, action="tool", tool="video_generate",
                                      args={"kind": kind, "prompt": prompt,
                                            "output": output,
                                            "seconds": min(seconds, 10),
                                            "aspect_ratio": aspect},
                                      description=(f"ولّد فيديو {kind} حقيقي بـAgnes "
                                                   "أو Magic Hour (محتاج موافقة، "
                                                   "حدود مجانية)")))
            elif images and not kind:
                steps.append(PlanStep(index=0, action="tool", tool="video_slideshow",
                                      args={"images": ",".join(images), "output": output},
                                      description="جمّع الصور في فيديو MP4 محلي مباشرة"))
            else:
                style = kind or "social"
                note = (f"محليًا بأسلوب {style} زي ما طلبت صراحة (موشن "
                        "جرافيك، مش توليد سينمائي حقيقي)" if kind else "محليًا")
                steps.append(PlanStep(index=0, action="tool", tool="video_create",
                                      args={"output": output, "title": prompt[:80],
                                            "scenes": prompt, "style": style,
                                            "seconds": seconds,
                                            "aspect_ratio": aspect, "music": "energetic" if style in ("social","cartoon","anime") else "calm"},
                                      description=f"اعمل فيديو MP4 {note} مباشرة"))
            dev_handled = True
        elif not dev_handled and any(word in intent for word in TEST_WORDS):
            steps.append(PlanStep(index=0, action="tool", tool="code_test",
                                  args={"path": "", "framework": "pytest"},
                                  description="شغّل اختبارات المشروع (محتاج موافقة)"))
            dev_handled = True
        elif not dev_handled and any(word in intent for word in CODE_SEARCH_WORDS):
            query = self._quoted(text) or self._after_colon(text)
            if query:
                steps.append(PlanStep(index=0, action="tool", tool="code_search",
                                      args={"query": query},
                                      description="ابحث في كود مساحة العمل"))
            else:
                steps.append(PlanStep(index=0, action="answer",
                                      description="نص البحث ناقص: مثال: دور في الكود: def main"))
            dev_handled = True
        elif not dev_handled and any(word in intent for word in CHART_WORDS):
            data = self._after_colon(text)
            import time as _time
            chart_path = self._filename(text) or \
                f"chart-{int(_time.time() * 1000) % 100000000}.svg"
            if not chart_path.endswith(".svg"):
                chart_path = f"chart-{int(_time.time() * 1000) % 100000000}.svg"
            if data:
                steps.append(PlanStep(index=0, action="tool", tool="chart_svg",
                                      args={"path": chart_path, "title": "رسم بياني", "data": data},
                                      description="اعمل رسمًا بيانيًا SVG جديد مباشرة"))
            else:
                steps.append(PlanStep(index=0, action="answer",
                                      description="بيانات الرسم ناقصة: مثال: اعمل رسم بياني chart.svg: أ:3,ب:5"))
            dev_handled = True
        elif not dev_handled and any(word in intent for word in MEDIA_WORDS):
            media_file = self._filename(text)
            if media_file:
                steps.append(PlanStep(index=0, action="tool", tool="media_info",
                                      args={"path": media_file},
                                      description=f"افحص الملف {media_file}"))
                dev_handled = True


        filename = self._filename(text)

        if not dev_handled and any(word in intent for word in LIST_WORDS):
            steps.append(
                PlanStep(
                    index=0,
                    action="tool",
                    tool="workspace_list",
                    args={"path": ""},
                    description="اعرض ملفات مساحة العمل",
                )
            )

        if not dev_handled and filename and any(word in intent for word in READ_WORDS):
            steps.append(
                PlanStep(
                    index=0,
                    action="tool",
                    tool="workspace_read",
                    args={"path": filename},
                    description=f"اقرأ الملف {filename}",
                )
            )

        if not dev_handled and filename and any(word in intent for word in WRITE_WORDS):
            # The content comes from the request itself: quoted, then after a
            # colon, then after the file name. A plan with no content never
            # becomes a write step, because an empty write changes the file.
            content = self._quoted(text) or self._after_colon(text) or self._after_filename(text, filename)
            if content is None and steps:
                # A previous step produces the content this one writes.
                content = "{{prev}}"
            if content is None:
                steps.append(
                    PlanStep(
                        index=0,
                        action="answer",
                        description=(
                            "المحتوى ناقص: اكتب المطلوب بعد اسم الملف أو بعد النقطتين، "
                            "مثال: اكتب في note.txt: مرحبا"
                        ),
                    )
                )
            else:
                steps.append(
                    PlanStep(
                        index=0,
                        action="tool",
                        tool="workspace_write",
                        args={"path": filename, "content": content},
                        description=f"اكتب الملف {filename} (محتاج موافقة)",
                    )
                )

        expression = self._expression(text)
        wants_calc = any(word in intent for word in CALC_WORDS)
        if expression and (wants_calc or not steps):
            steps.insert(
                0,
                PlanStep(
                    index=0,
                    action="tool",
                    tool="calculator",
                    args={"expression": expression},
                    description=f"احسب {expression}",
                ),
            )

        if not steps:
            steps.append(
                PlanStep(
                    index=0,
                    action="answer",
                    description=(
                        "مفيش أداة مناسبة للطلب ده. الأدوات المتاحة: "
                        "calculator, workspace_list, workspace_read, workspace_write, "
                        "web_search, web_fetch, memory_search, memory_save, shell_run, code_search, code_test, "
                        "project_scaffold, media_info, chart_svg, csv_create, csv_summary, text_extract, "
                        "reminder_create, reminder_list, image_poster, text_video, video_generate, "
                        "project_build, project_verify, workspace_zip, phone_command."
                    ),
                )
            )
        else:
            steps.append(
                PlanStep(
                    index=0,
                    action="answer",
                    description="خلصت كل الخطوات. النتيجة النهائية: {{prev}}",
                )
            )

        steps = steps[: max(1, max_steps)]
        for position, step in enumerate(steps, start=1):
            step.index = position
        return steps

    @staticmethod
    def _filename(text: str):
        for match in FILENAME_RE.finditer(text or ""):
            candidate = match.group(1)
            # Skip things that look like decimals or version numbers.
            if re.fullmatch(r"\d+(\.\d+)?", candidate):
                continue
            return candidate
        return None

    @staticmethod
    def _quoted(text: str):
        match = QUOTED_RE.search(text or "")
        return match.group(1).strip() if match else None

    @staticmethod
    def _expression(text: str):
        # Arabic-Indic digits and ×/÷ are arithmetic too («احسب ١٢×٣»).
        text = (text or "").translate(
            str.maketrans("٠١٢٣٤٥٦٧٨٩۰۱۲۳۴۵۶۷۸۹", "01234567890123456789"))
        text = text.replace("×", "*").replace("÷", "/").replace("−", "-")
        for match in MATH_RE.finditer(text):
            candidate = match.group(0).strip()
            if len(candidate) < 3:
                continue
            if not re.search(r"\d", candidate):
                continue
            if not re.search(r"[+\-*/%]", candidate):
                continue
            if candidate.count("(") != candidate.count(")"):
                continue
            return candidate
        return None
