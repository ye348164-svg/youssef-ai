"""Tool primitives shared by every tool.

A tool declares, at the moment it is written, six things: its name, one sentence
saying what it does, the schema of its arguments, its permission tier, how long
it may run, and whether it can say what it would do without doing it. The
registry refuses a tool that leaves any of them vague, and the executor decides
what may run from the tier, never from what the caller says.
"""

import inspect
import json
import re
import threading
import time
from dataclasses import dataclass, field
from typing import Any, Callable

# The two levels the rest of the application already speaks in. They stay as the
# compatibility surface; the tier below is the real model.
RISK_SAFE = "safe"
RISK_CONFIRM = "confirm"

# Permission tiers.
#   read_only   - cannot change anything: it runs.
#   write       - changes something, but only inside its sandbox: it runs.
#   destructive - deletes, overwrites, sends, spends or runs a command: it never
#                 runs without a human approving the exact preview of this call.
TIER_READ_ONLY = "read_only"
TIER_WRITE = "write"
TIER_DESTRUCTIVE = "destructive"
TIERS = (TIER_READ_ONLY, TIER_WRITE, TIER_DESTRUCTIVE)

SANDBOX_NONE = "none"
SANDBOX_WORKSPACE = "workspace"
SANDBOX_PROCESS = "process"
SANDBOXES = (SANDBOX_NONE, SANDBOX_WORKSPACE, SANDBOX_PROCESS)

NAME_PATTERN = re.compile(r"^[a-z][a-z0-9_]{1,63}$")
MAX_DESCRIPTION = 240
MAX_TIMEOUT_SECONDS = 300


def tier_for_risk(risk: str) -> str:
    return TIER_DESTRUCTIVE if risk == RISK_CONFIRM else TIER_READ_ONLY


def risk_for_tier(tier: str) -> str:
    return RISK_CONFIRM if tier == TIER_DESTRUCTIVE else RISK_SAFE


_DEADLINE = threading.local()


def set_deadline(seconds: float | None) -> None:
    """Give the current tool run a wall-clock budget it can check itself."""
    _DEADLINE.value = None if seconds is None else time.monotonic() + float(seconds)


def deadline_passed() -> bool:
    """True when the tool has used up its budget and should stop working."""
    value = getattr(_DEADLINE, "value", None)
    return value is not None and time.monotonic() > value


class ToolError(Exception):
    """Raised by a tool for an expected, reportable failure (bad input, refused path)."""


@dataclass
class ToolResult:
    ok: bool
    output: Any = None
    error: str | None = None

    def to_dict(self) -> dict:
        return {"ok": self.ok, "output": self.output, "error": self.error}


_JSON_TYPES = {
    str: "string",
    int: "integer",
    float: "number",
    bool: "boolean",
    dict: "object",
    list: "array",
}


def _json_type(annotation: Any) -> str:
    """The JSON type of one annotated argument; an unannotated one is unknown."""
    if annotation is inspect.Parameter.empty or annotation is Any:
        return "any"
    for python_type, name in _JSON_TYPES.items():
        if annotation is python_type:
            return name
    return "any"


@dataclass
class Tool:
    name: str
    description: str
    params: dict
    func: Callable[..., Any]
    risk: str = RISK_SAFE
    # Permission tier. When it is not given, it is derived from risk; when it is,
    # it wins and risk is derived from it. One of the two is always authoritative.
    tier: str | None = None
    # Seconds. None means "the global ceiling applies"; a tool can ask for less,
    # never for more.
    timeout: float | None = None
    # A callable that returns what this call would do, without doing any of it.
    dry_run: Callable[..., Any] | None = None
    # Where the tool is allowed to act. A write tool must name a sandbox.
    sandbox: str = SANDBOX_NONE
    # Explicit argument schema (JSON Schema, object). When omitted it is derived
    # from the function signature, which is what validate_args enforces.
    schema: dict | None = field(default=None)

    def __post_init__(self) -> None:
        if self.tier is None:
            self.tier = tier_for_risk(self.risk)
        else:
            self.risk = risk_for_tier(self.tier)

    # ------------------------------------------------------------------ input
    def validate_args(self, args: dict) -> dict:
        """Strict argument check: unknown keys, missing keys and wrong types are refused.

        The tool's own function signature is the schema, so a caller cannot slip
        an extra parameter into a tool and hope it is ignored.
        """
        if not isinstance(args, dict):
            raise ToolError("tool arguments must be an object")
        signature = inspect.signature(self.func)
        allowed: dict[str, inspect.Parameter] = {}
        for param_name, param in signature.parameters.items():
            if param.kind in (inspect.Parameter.VAR_KEYWORD, inspect.Parameter.VAR_POSITIONAL):
                raise ToolError(f"tool {self.name} must not use *args or **kwargs")
            allowed[param_name] = param

        unknown = sorted(set(args) - set(allowed))
        if unknown:
            raise ToolError(f"unknown argument(s): {', '.join(unknown)}")

        cleaned: dict[str, Any] = {}
        for param_name, param in allowed.items():
            if param_name in args:
                cleaned[param_name] = self._check_type(param_name, args[param_name], param.annotation)
            elif param.default is inspect.Parameter.empty:
                raise ToolError(f"missing required argument: {param_name}")
        return cleaned

    @staticmethod
    def _check_type(name: str, value: Any, annotation: Any) -> Any:
        if annotation is inspect.Parameter.empty or annotation is Any:
            return value
        if annotation is bool:
            if not isinstance(value, bool):
                raise ToolError(f"argument {name} must be true or false")
            return value
        if annotation is int:
            if isinstance(value, bool) or not isinstance(value, int):
                raise ToolError(f"argument {name} must be an integer")
            return value
        if annotation is float:
            if isinstance(value, bool) or not isinstance(value, (int, float)):
                raise ToolError(f"argument {name} must be a number")
            return float(value)
        if annotation is str:
            if not isinstance(value, str):
                raise ToolError(f"argument {name} must be text")
            return value
        return value

    # ------------------------------------------------------------- definition
    def json_schema(self) -> dict:
        """The argument schema this tool publishes.

        An explicit schema is checked against the signature at registration, so
        the published shape and the enforced shape can never drift apart.
        """
        if isinstance(self.schema, dict) and self.schema:
            return self.schema
        signature = inspect.signature(self.func)
        properties: dict[str, dict] = {}
        required: list[str] = []
        for name, param in signature.parameters.items():
            properties[name] = {"type": _json_type(param.annotation)}
            if param.default is inspect.Parameter.empty:
                required.append(name)
        return {
            "type": "object",
            "properties": properties,
            "required": required,
            "additionalProperties": False,
        }

    def validate_definition(self) -> list[str]:
        """Everything wrong with this tool's declaration. Empty means registrable."""
        problems: list[str] = []
        name = self.name if isinstance(self.name, str) else ""
        if not NAME_PATTERN.match(name):
            problems.append("name must be lower_snake_case, 2-64 characters, starting with a letter")
        description = self.description if isinstance(self.description, str) else ""
        if not description.strip():
            problems.append("description must say what the tool does in one sentence")
        elif "\n" in description:
            problems.append("description must be one sentence on one line")
        elif len(description) > MAX_DESCRIPTION:
            problems.append(f"description is longer than {MAX_DESCRIPTION} characters")
        if not callable(self.func):
            problems.append("func must be callable")
            return problems
        if self.tier not in TIERS:
            problems.append(f"tier must be one of {', '.join(TIERS)}")
        if self.sandbox not in SANDBOXES:
            problems.append(f"sandbox must be one of {', '.join(SANDBOXES)}")
        if self.tier == TIER_WRITE and self.sandbox == SANDBOX_NONE:
            problems.append("a write tool must name the sandbox it runs in")
        if self.timeout is not None:
            if isinstance(self.timeout, bool) or not isinstance(self.timeout, (int, float)):
                problems.append("timeout must be a number of seconds")
            elif not 0 < float(self.timeout) <= MAX_TIMEOUT_SECONDS:
                problems.append(f"timeout must be between 0 and {MAX_TIMEOUT_SECONDS} seconds")
        if self.dry_run is not None and not callable(self.dry_run):
            problems.append("dry_run must be callable")
        if not isinstance(self.params, dict):
            problems.append("params must be a mapping of argument name to description")
        else:
            for key, value in self.params.items():
                if not isinstance(key, str) or not isinstance(value, str) or not value.strip():
                    problems.append("every param needs a name and a description")
                    break
        try:
            signature = inspect.signature(self.func)
        except (TypeError, ValueError):
            problems.append("the function has no readable signature")
            return problems
        for param in signature.parameters.values():
            if param.kind in (inspect.Parameter.VAR_KEYWORD, inspect.Parameter.VAR_POSITIONAL):
                problems.append("a tool must not use *args or **kwargs")
                break
        if isinstance(self.params, dict) and set(self.params) != set(signature.parameters):
            problems.append(
                "params must describe exactly the function's arguments "
                f"({', '.join(sorted(self.params))} vs {', '.join(sorted(signature.parameters))})"
            )
        if isinstance(self.schema, dict) and self.schema:
            properties = self.schema.get("properties")
            if not isinstance(properties, dict):
                problems.append("schema must carry a properties object")
            elif set(properties) != set(signature.parameters):
                problems.append("schema properties must match the function's arguments")
            else:
                for key, spec in properties.items():
                    if not isinstance(spec, dict) or not isinstance(spec.get("type"), str):
                        problems.append(f"schema property {key} must name a type")
                        break
        return problems

    # ------------------------------------------------------------- dry running
    def preview(self, args: dict) -> dict:
        """Exactly what this call would do, produced without doing any of it.

        A tool that ships a dry run describes its own effect in its own words (a
        real path, a real command, a real payload). A tool that does not still
        gets a concrete preview: the validated arguments themselves, which is the
        payload an approval is granted for.
        """
        base = {"tool": self.name, "tier": self.tier, "sandbox": self.sandbox}
        try:
            cleaned = self.validate_args(args)
        except ToolError as exc:
            return {**base, "valid": False, "error": str(exc)}
        base["valid"] = True
        if callable(self.dry_run):
            try:
                base["effect"] = self.dry_run(**cleaned)
            except ToolError as exc:
                return {**base, "ok": False, "error": str(exc)}
            except Exception as exc:  # noqa: BLE001 - a preview must never crash a caller
                return {**base, "ok": False, "error": f"{type(exc).__name__}: {exc}"}
            base["ok"] = True
            return base
        base["ok"] = True
        base["effect"] = {"arguments": cleaned}
        return base

    def preview_text(self, args: dict) -> str:
        """A stable rendering of the preview: same call, same text, byte for byte."""
        return json.dumps(self.preview(args), sort_keys=True, ensure_ascii=False, separators=(",", ":"))

    # --------------------------------------------------------------- execution
    def run(self, args: dict) -> ToolResult:
        try:
            cleaned = self.validate_args(args)
        except ToolError as exc:
            return ToolResult(ok=False, error=str(exc))
        try:
            return ToolResult(ok=True, output=self.func(**cleaned))
        except ToolError as exc:
            return ToolResult(ok=False, error=str(exc))
        except TypeError as exc:
            return ToolResult(ok=False, error=f"wrong arguments: {exc}")
        except Exception as exc:  # noqa: BLE001 - a tool must never crash the server
            return ToolResult(ok=False, error=f"{type(exc).__name__}: {exc}")

    def to_dict(self) -> dict:
        return {
            "name": self.name,
            "description": self.description,
            "params": self.params,
            "risk": self.risk,
            "tier": self.tier,
            "sandbox": self.sandbox,
            "timeout": self.timeout,
            "supports_dry_run": callable(self.dry_run),
            "schema": self.json_schema(),
            "needs_approval": self.tier == TIER_DESTRUCTIVE,
        }
