from typing import Final

READ_ONLY_CLAUDE_TIMEOUT_SECONDS: Final = 900.0
# Maximum wall-clock protection.
# Real termination should be controlled by activity watchdog.
WRITE_CLAUDE_TIMEOUT_SECONDS: Final = 86400.0

# Kill only when the active Claude session shows no progress for this duration.
IDLE_ACTIVITY_TIMEOUT_SECONDS: Final = 1800.0
