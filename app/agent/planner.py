"""A basic, deterministic planner.

It maps a goal written in Arabic or English to an ordered list of steps using
keyword rules. It never calls a model and never touches the network, so a plan
is reproducible and testable. An LLM-backed planner is not implemented yet.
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

LIST_WORDS = ("اعرض", "قائمه", "قائمة", "الملفات", "list", "show files", "ls ")
READ_WORDS = ("اقرا", "اقرأ", "read", "open file")
WRITE_WORDS = ("اكتب", "احفظ", "انشئ", "أنشئ", "سجل", "write", "save", "create file")
CALC_WORDS = ("احسب", "احسبلي", "كم", "calculate", "calc", "كم يساوي", "الناتج")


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
        text = (goal or "").strip()
        if not text:
            raise ValueError("goal is empty")
        lowered = text.lower()
        steps: list[PlanStep] = []

        filename = self._filename(text)

        if any(word in lowered for word in LIST_WORDS):
            steps.append(
                PlanStep(
                    index=0,
                    action="tool",
                    tool="workspace_list",
                    args={"path": ""},
                    description="اعرض ملفات مساحة العمل",
                )
            )

        if filename and any(word in lowered for word in READ_WORDS):
            steps.append(
                PlanStep(
                    index=0,
                    action="tool",
                    tool="workspace_read",
                    args={"path": filename},
                    description=f"اقرأ الملف {filename}",
                )
            )

        if filename and any(word in lowered for word in WRITE_WORDS):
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
        wants_calc = any(word in lowered for word in CALC_WORDS)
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
                        "مفيش أداة مناسبة للطلب ده في Phase 2. الأدوات المتاحة: "
                        "calculator, workspace_list, workspace_read, workspace_write."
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
        for match in MATH_RE.finditer(text or ""):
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
