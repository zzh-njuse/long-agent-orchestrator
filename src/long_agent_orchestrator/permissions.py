from typing import Final

EXECUTION_PERMISSION_MODE: Final = "acceptEdits"

EXECUTION_ALLOWED_TOOLS: Final[tuple[str, ...]] = (
    "Read",
    "Glob",
    "Grep",
    "Write",
    "Edit",
    "Bash(pwd:*)",
    "Bash(ls:*)",
    "Bash(mkdir:*)",
    "Bash(python -m unittest:*)",
    "Bash(python -m pytest:*)",
    "Bash(uv run pytest:*)",
    "Bash(pytest:*)",
    "Bash(git status:*)",
    "Bash(git diff:*)",
)

AUTONOMOUS_PERMISSION_MODE: Final = "acceptEdits"

AUTONOMOUS_ALLOWED_TOOLS: Final[tuple[str, ...]] = (
    "Read",
    "Glob",
    "Grep",
    "Write",
    "Edit",
    "Bash(pwd:*)",
    "Bash(ls:*)",
    "Bash(mkdir:*)",
    "Bash(python:*)",
    "Bash(python3:*)",
    "Bash(uv:*)",
    "Bash(pytest:*)",
    "Bash(git status:*)",
    "Bash(git diff:*)",
    "Bash(git log:*)",
    "Bash(npm:*)",
    "Bash(npx:*)",
    "Bash(node:*)",
    "mcp__tavily",
)
