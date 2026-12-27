"""The words a lesson is written in.

A lesson is read by a person: it appears on the lessons screen and it is put in
front of the model. The interface is Arabic, so the sentence has to be Arabic
too. What stays exactly as it is: the tool name, the error the tool returned,
the source reference, the fingerprint, the status, the confidence and the
counts. Those are facts, not prose.

Two things this module deliberately does not do:

* it does not translate a tool's error message. That string is the tool's own
  output ("file does not exist"), it is what the model needs to see to fix the
  call, and rewriting it would be inventing a message the tool never produced.
  It is embedded in an Arabic sentence instead.
* it does not touch a lesson a person wrote by hand. Only the templates below,
  which this codebase generated itself, are rewritten by the migration.

Promotion reasons stay as the short English keys they were written as: they are
a closed set of three values, the interface maps each to its own label, and an
existing test pins one of them.
"""

import re

# A tool name is an identifier: lowercase, digits and underscores.
_TOOL = r"[a-z][a-z0-9_]*"


def tool_failure(tool: str, error: str, hint: str = "") -> tuple[str, str]:
    """What happened, and what to do instead, for a tool call that failed."""
    return (
        f"فشل نداء أداة {tool}: {error}",
        f"قبل ما تنادي {tool} تاني، صلّح اللي الخطأ بيقول عليه{hint}",
    )


def approval_rejected(tool: str) -> tuple[str, str]:
    """A person said no to this exact call."""
    return (
        f"شخص رفض تنفيذ {tool}",
        "اسأل قبل ما تقترح النداء ده تاني؛ الشخص قال لأ",
    )


def task_error(error: str) -> tuple[str, str]:
    """A whole task ended badly."""
    return (
        f"المهمة فشلت: {error}",
        "متكررش نفس الخطوات؛ الخطأ اللي فوق بيقول إيه اللي وقفها",
    )


def user_correction(message: str) -> tuple[str, str]:
    """The user said the agent got it wrong, and said what was right."""
    return (
        f"المستخدم صحّح الوكيل: {message}",
        f"اتبع تصحيح المستخدم: {message}",
    )


# ---------------------------------------------------------------- the migration
# Every template this module has ever written, in the order it was written.
# Matching is anchored, so ordinary prose that happens to contain "failed" is
# never rewritten.
_OLD_TRIGGERS = (
    (re.compile(rf"^({_TOOL}) failed: (.*)$", re.S), lambda m: f"فشل نداء أداة {m.group(1)}: {m.group(2)}"),
    (re.compile(r"^a person rejected (.*)$", re.S), lambda m: f"شخص رفض تنفيذ {m.group(1)}"),
    (re.compile(r"^the task failed: (.*)$", re.S), lambda m: f"المهمة فشلت: {m.group(1)}"),
    (re.compile(r"^the user corrected the agent: (.*)$", re.S), lambda m: f"المستخدم صحّح الوكيل: {m.group(1)}"),
)

_OLD_CORRECTS = (
    (re.compile(rf"^before calling ({_TOOL}) again, fix what the error names( \(.*\))?$", re.S),
     lambda m: f"قبل ما تنادي {m.group(1)} تاني، صلّح اللي الخطأ بيقول عليه{m.group(2) or ''}"),
    (re.compile(r"^ask before proposing this call again; a person said no$", re.S),
     lambda m: "اسأل قبل ما تقترح النداء ده تاني؛ الشخص قال لأ"),
    (re.compile(r"^do not repeat the same steps; the failure above names what stopped it$", re.S),
     lambda m: "متكررش نفس الخطوات؛ الخطأ اللي فوق بيقول إيه اللي وقفها"),
    (re.compile(r"^follow the user's correction: (.*)$", re.S),
     lambda m: f"اتبع تصحيح المستخدم: {m.group(1)}"),
)


def _rewrite(value: str, patterns) -> str | None:
    for pattern, replace in patterns:
        match = pattern.match((value or "").strip())
        if match:
            return replace(match)
    return None


def arabize(trigger: str, correct: str) -> tuple[str | None, str | None]:
    """The Arabic form of one stored lesson, or (None, None) if it is not ours.

    Both fields are checked together: a row is rewritten when either half is one
    of the templates above, and the half that is already something else (a note
    the user typed, a manual lesson) is left exactly as it is.
    """
    new_trigger = _rewrite(trigger, _OLD_TRIGGERS)
    new_correct = _rewrite(correct, _OLD_CORRECTS)
    return new_trigger, new_correct
