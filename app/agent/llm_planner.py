"""A planner backed by the local model, behind a gate it cannot talk its way past.

The model is asked for a JSON plan and nothing else. What comes back is treated
as untrusted text: it is parsed strictly, every step is checked against the tool
registry, and every argument is validated against the tool's own signature. A
plan that names an unknown tool, carries an extra field, or tries to add a step
type that is not "tool" or "answer" is refused whole rather than repaired.

The planner has no execution authority: it never calls a tool, and the only path
to a tool is the executor, which is where the approval gate lives.
"""

import json

from .. import config
from ..llm import complete_json
from ..tools.base import ToolError
from ..tools.registry import build_default_registry
from .planner import PlanStep

MAX_PLAN_STEPS = 10

STEP_KEYS = {"action", "tool", "args", "description"}

PLANNER_SYSTEM = """You are the planner inside YOUSSEF AI.
You do not answer the user directly and you do not execute anything. You turn one
request into an ordered plan, as JSON, using only the tools listed below.

Rules you must follow:
- Reply with JSON only. No prose, no markdown, no code fences.
- The shape is {"steps": [{"action": "tool"|"answer", "tool": name, "args": {...}, "description": text}]}.
- A tool step uses exactly one tool from the list, with arguments that match its signature exactly. No extra arguments.
- An answer step has no tool and no args; its description is the text to show the user.
- Use "answer" alone when no tool is needed.
- You cannot run shell commands, python code, or anything that is not in the list.
- Keep the plan to the smallest number of steps that does the job, never more than <<LIMIT>>.
- Write descriptions in the language the user used.
"""


class PlanRejected(Exception):
    """Raised when the model's plan does not survive validation."""


def _loads(raw: str) -> dict:
    text = (raw or "").strip()
    if "```" in text:
        # A model that wraps JSON in a fence is common; take the object, nothing else.
        for part in text.split("```"):
            candidate = part.strip()
            start = candidate.find("{")
            if start != -1:
                text = candidate[start:]
                break
    try:
        data = json.loads(text)
    except ValueError:
        raise PlanRejected("the model did not return JSON") from None
    if not isinstance(data, dict):
        raise PlanRejected("the plan must be a JSON object")
    return data


class LLMPlanner:
    """Ask the local model for a plan, then decide whether it is allowed."""

    def __init__(self, registry=None, client=None, max_steps: int = MAX_PLAN_STEPS):
        self.registry = registry if registry is not None else build_default_registry()
        self.client = client or complete_json
        self.max_steps = max(1, min(int(max_steps), MAX_PLAN_STEPS))

    # ------------------------------------------------------------------ prompt
    def prompt(self, goal: str, limit: int) -> str:
        lines = [PLANNER_SYSTEM.replace("<<LIMIT>>", str(limit)), "", "Available tools:"]
        for tool in self.registry.describe():
            params = ", ".join(f"{name}: {spec}" for name, spec in (tool.get("params") or {}).items())
            risk = "needs human approval" if tool.get("risk") == "confirm" else "safe"
            lines.append(f"- {tool['name']}({params}) - {tool['description']} [{risk}]")
        lines += ["", "The request:", goal]
        return "\n".join(lines)

    # -------------------------------------------------------------------- plan
    def plan(self, goal: str, max_steps: int | None = None) -> list[PlanStep]:
        text = (goal or "").strip()
        if not text:
            raise ValueError("goal is empty")
        limit = max(1, min(int(max_steps or self.max_steps), self.max_steps))
        raw = self.client(self.prompt(text, limit))
        try:
            return self.parse(raw, limit)
        except PlanRejected as refused:
            # One corrective attempt, carrying the reason the first answer was
            # refused. The gate itself never loosens: a second refusal fails.
            correction = (
                f"{self.prompt(text, limit)}\n\nYour previous answer was refused: {refused}. "
                "Reply with the JSON object only, in exactly the shape given, using the action "
                "'tool' with the tool name in the tool field."
            )
            return self.parse(self.client(correction), limit)

    # ------------------------------------------------------------------- parse
    def parse(self, raw: str, limit: int) -> list[PlanStep]:
        data = _loads(raw)
        unknown_top = sorted(set(data) - {"steps"})
        if unknown_top:
            raise PlanRejected(f"the plan carries unknown fields: {', '.join(unknown_top)}")
        raw_steps = data.get("steps")
        if not isinstance(raw_steps, list) or not raw_steps:
            raise PlanRejected("the plan has no steps")
        if len(raw_steps) > limit:
            raise PlanRejected(f"the plan has {len(raw_steps)} steps and the cap is {limit}")

        steps: list[PlanStep] = []
        for position, raw_step in enumerate(raw_steps, start=1):
            steps.append(self._step(raw_step, position))

        if steps[-1].action == "tool":
            # A plan that ends in a tool has no final answer; give it one that
            # shows the last result rather than leaving the user with nothing.
            steps.append(
                PlanStep(
                    index=len(steps) + 1,
                    action="answer",
                    description="النتيجة: {{prev}}",
                )
            )
        return steps[: max(1, limit)] if len(steps) <= limit else steps[:limit]

    def _step(self, raw_step, position: int) -> PlanStep:
        if not isinstance(raw_step, dict):
            raise PlanRejected(f"step {position} is not an object")
        unknown = sorted(set(raw_step) - STEP_KEYS)
        if unknown:
            raise PlanRejected(f"step {position} carries unknown fields: {', '.join(unknown)}")
        action = raw_step.get("action")
        if action not in {"tool", "answer"}:
            raise PlanRejected(f"step {position} has an action this planner cannot run: {action!r}")
        description = raw_step.get("description") or ""

        if action == "answer":
            if raw_step.get("tool") or raw_step.get("args"):
                raise PlanRejected(f"step {position} is an answer and must not name a tool")
            return PlanStep(index=position, action="answer", description=str(description))

        name = raw_step.get("tool")
        if not isinstance(name, str) or not name:
            raise PlanRejected(f"step {position} names no tool")
        if name not in self.registry.names():
            raise PlanRejected(f"step {position} names a tool that does not exist: {name}")
        args = raw_step.get("args") or {}
        if not isinstance(args, dict):
            raise PlanRejected(f"step {position} has arguments that are not an object")
        try:
            self.registry.get(name).validate_args(args)
        except ToolError as exc:
            raise PlanRejected(f"step {position} arguments do not match {name}: {exc}") from None
        return PlanStep(index=position, action="tool", tool=name, args=args, description=str(description))
