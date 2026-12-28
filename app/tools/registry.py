"""The tool registry: the one place that knows which tools exist.

Registration is explicit and checked. A tool that is not registered cannot be
called, because the executor resolves every name through this object and a name
it does not hold is refused with a clear error instead of a crash.
"""

from .base import (
    Tool,
    ToolError,
    RISK_CONFIRM,
    TIER_DESTRUCTIVE,
    TIER_WRITE,
    TIER_READ_ONLY,
)
from .calculator import CALCULATOR_TOOL
from .creation import CREATION_TOOLS
from .dev_media import DEV_MEDIA_TOOLS
from .memory_tools import MEMORY_TOOLS
from .practical import PRACTICAL_TOOLS
from .shell import SHELL_TOOL
from .video import VIDEO_TOOLS
from .web import WEB_TOOL
from .workspace import WORKSPACE_TOOLS


class ToolRegistry:
    def __init__(self):
        self._tools: dict[str, Tool] = {}

    def register(self, tool: Tool) -> Tool:
        """Register one tool, or refuse it with the reason it cannot be registered."""
        if not isinstance(tool, Tool):
            raise ValueError("only a Tool can be registered")
        problems = tool.validate_definition()
        if problems:
            raise ValueError(f"tool {getattr(tool, 'name', '?')!r} cannot be registered: " + "; ".join(problems))
        if tool.name in self._tools:
            raise ValueError(f"tool already registered: {tool.name}")
        self._tools[tool.name] = tool
        return tool

    def names(self) -> list[str]:
        return sorted(self._tools)

    def describe(self) -> list[dict]:
        return [self._tools[name].to_dict() for name in self.names()]

    def get(self, name: str) -> Tool:
        tool = self._tools.get(name)
        if tool is None:
            known = ", ".join(self.names()) or "none"
            raise ToolError(f"unknown tool: {name!r}; registered tools are: {known}")
        return tool

    def has(self, name: str) -> bool:
        return isinstance(name, str) and name in self._tools

    def needs_approval(self, name: str) -> bool:
        return self.get(name).tier == TIER_DESTRUCTIVE

    def tier(self, name: str) -> str:
        return self.get(name).tier

    def by_tier(self, tier: str) -> list[str]:
        return [name for name in self.names() if self._tools[name].tier == tier]

    # There is deliberately no execute() here: the only execution path is
    # app.tools.executor.ToolExecutor, which applies policy and the approval gate.


def build_default_registry() -> ToolRegistry:
    registry = ToolRegistry()
    registry.register(CALCULATOR_TOOL)
    for tool in WORKSPACE_TOOLS:
        registry.register(tool)
    registry.register(SHELL_TOOL)
    registry.register(WEB_TOOL)
    for tool in MEMORY_TOOLS:
        registry.register(tool)
    for tool in DEV_MEDIA_TOOLS:
        registry.register(tool)
    for tool in VIDEO_TOOLS:
        registry.register(tool)
    for tool in PRACTICAL_TOOLS:
        registry.register(tool)
    for tool in CREATION_TOOLS:
        registry.register(tool)
    return registry
