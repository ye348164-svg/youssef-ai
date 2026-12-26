"""The tool layer: a checked registry, permission tiers, and the executor."""

from .base import (
    Tool,
    ToolError,
    ToolResult,
    RISK_SAFE,
    RISK_CONFIRM,
    TIER_READ_ONLY,
    TIER_WRITE,
    TIER_DESTRUCTIVE,
    TIERS,
    SANDBOX_NONE,
    SANDBOX_WORKSPACE,
    SANDBOX_PROCESS,
)
from .registry import ToolRegistry, build_default_registry

__all__ = [
    "Tool",
    "ToolError",
    "ToolResult",
    "RISK_SAFE",
    "RISK_CONFIRM",
    "TIER_READ_ONLY",
    "TIER_WRITE",
    "TIER_DESTRUCTIVE",
    "TIERS",
    "SANDBOX_NONE",
    "SANDBOX_WORKSPACE",
    "SANDBOX_PROCESS",
    "ToolRegistry",
    "build_default_registry",
]
