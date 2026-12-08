"""Package constants for studio.settings."""

from __future__ import annotations

LIFECYCLE_VALUES = frozenset({"active", "archiving", "archived", "retired"})
READBACK_VALUES = frozenset({"unknown", "verified", "failed"})

SUPPORTED_PROVIDERS = (
    "codex_openai",
    "claude_anthropic",
    "deepseek",
    "openai_compatible",
)
SUPPORTED_REASONING_EFFORTS = (
    "none",
    "minimal",
    "low",
    "medium",
    "high",
    "xhigh",
    "max",
    "ultra",
)
