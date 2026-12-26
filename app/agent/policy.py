"""The policy engine: the single decision point for what may run.

It is deliberately dumb and deterministic. It does not know about tasks, plans
or the model. It answers one question: for this tool and these exact arguments,
is the action allowed, does it need human approval, or is it denied?

The answer comes from the tool's declared permission tier and nothing else:

* read_only   - allow.
* write       - allow, because a write tool only acts inside its sandbox; a
                write tool that names no sandbox is denied rather than trusted.
* destructive - require approval, always. There is no argument, no actor and no
                "already confirmed" flag that turns this into an allow.
"""

from ..tools.base import (
    SANDBOX_NONE,
    TIER_DESTRUCTIVE,
    TIER_READ_ONLY,
    TIER_WRITE,
    ToolError,
)

ALLOW = "allow"
REQUIRE_APPROVAL = "require_approval"
DENY = "deny"


class PolicyEngine:
    def __init__(self, registry):
        self.registry = registry

    def decide(self, tool_name: str, args) -> tuple[str, str]:
        """Return (decision, reason). Anything unexpected is a DENY."""
        if not isinstance(tool_name, str) or not tool_name.strip():
            return DENY, "tool name is empty"
        if not isinstance(args, dict):
            return DENY, "tool arguments must be an object"
        try:
            tool = self.registry.get(tool_name)
        except ToolError as exc:
            # The registry's message names the tools that do exist, so a model or
            # a caller can correct itself instead of guessing.
            return DENY, str(exc)
        try:
            tool.validate_args(args)
        except ToolError as exc:
            return DENY, str(exc)
        if tool.tier == TIER_DESTRUCTIVE:
            return REQUIRE_APPROVAL, "tool changes something that cannot be undone and needs human approval"
        if tool.tier == TIER_WRITE:
            if tool.sandbox == SANDBOX_NONE:
                return DENY, "a write tool with no sandbox is refused"
            return ALLOW, "write tool inside its sandbox"
        if tool.tier == TIER_READ_ONLY:
            return ALLOW, "read-only tool"
        return DENY, f"unknown permission tier: {tool.tier}"
