"""Tool primitives shared by every tool in Phase 2."""

from dataclasses import dataclass
from typing import Any, Callable

# A safe tool may run immediately. A "confirm" tool changes something and must
# pass the human approval gate before it runs.
RISK_SAFE = "safe"
RISK_CONFIRM = "confirm"


class ToolError(Exception):
    """Raised by a tool for an expected, reportable failure (bad input, refused path)."""


@dataclass
class ToolResult:
    ok: bool
    output: Any = None
    error: str | None = None

    def to_dict(self) -> dict:
        return {"ok": self.ok, "output": self.output, "error": self.error}


@dataclass
class Tool:
    name: str
    description: str
    params: dict
    func: Callable[..., Any]
    risk: str = RISK_SAFE

    def run(self, args: dict) -> ToolResult:
        if not isinstance(args, dict):
            return ToolResult(ok=False, error="tool arguments must be an object")
        try:
            return ToolResult(ok=True, output=self.func(**args))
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
            "needs_approval": self.risk == RISK_CONFIRM,
        }
