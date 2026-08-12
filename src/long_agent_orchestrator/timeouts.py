from typing import Final

READ_ONLY_CLAUDE_TIMEOUT_SECONDS: Final = 900.0
# Maximum wall-clock protection.
# Real termination should be controlled by the Progress Monitor watchdog.
WRITE_CLAUDE_TIMEOUT_SECONDS: Final = 86400.0

# Progress Monitor V1 actor-aware timeouts.
#
# ``model_progress_timeout`` applies ONLY while the MODEL actor is active: it
# fires when no trusted forward-progress event has been observed for longer than
# this interval.  It replaces the historical repository-mtime "idle timeout".
MODEL_PROGRESS_TIMEOUT_SECONDS: Final = 1800.0

# ``tool_execution_timeout`` applies ONLY while the TOOL actor is active.  It is
# an absolute execution/phase budget measured from when the tool phase started;
# it is NOT an idle timeout and repository changes do not extend it.
TOOL_EXECUTION_TIMEOUT_SECONDS: Final = 3600.0

# Controller-owned hard bound for one Task-Audit controlled execution.
# Browser/runtime verification may legitimately take several minutes; the
# Auditor has no authority to choose or extend this timeout.
CONTROLLED_EXECUTION_TIMEOUT_SECONDS: Final = 900.0
