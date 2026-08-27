"""Claude Code effort-level configuration."""

from typing import Literal

ClaudeEffort = Literal[
    "low",
    "medium",
    "high",
    "xhigh",
    "max",
]

CLAUDE_EFFORT_LEVELS: tuple[ClaudeEffort, ...] = (
    "low",
    "medium",
    "high",
    "xhigh",
    "max",
)

DEFAULT_CLAUDE_EFFORT: ClaudeEffort = "max"


def validate_claude_effort(
    value: str,
) -> ClaudeEffort:
    """Validate and narrow a Claude Code effort level."""
    if value not in CLAUDE_EFFORT_LEVELS:
        allowed = ", ".join(CLAUDE_EFFORT_LEVELS)
        raise ValueError(
            f"effort must be one of: {allowed}"
        )

    return value
