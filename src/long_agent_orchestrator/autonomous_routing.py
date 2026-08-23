"""Compatibility adapter for the Controller-owned recovery policy."""

from long_agent_orchestrator.autonomous_state import AutonomousState
from long_agent_orchestrator.recovery_policy import (
    AUTO_SAME_STAGE_RETRY_RESULTS,
    AutonomousNextAction,
    decide_recovery_policy,
)

# Kept as a compatibility export for callers and assertions that audit the
# intentionally narrower continuous-loop retry registry.
_AUTO_SAME_STAGE_RETRY_RESULTS = AUTO_SAME_STAGE_RETRY_RESULTS


def decide_autonomous_next_action(
    state: AutonomousState,
    *,
    stages_started: int,
    max_stages: int,
) -> AutonomousNextAction:
    """Return the legacy action selected by the typed Controller policy."""

    return decide_recovery_policy(
        state,
        stages_started=stages_started,
        max_stages=max_stages,
    ).next_action


__all__ = [
    "AutonomousNextAction",
    "decide_autonomous_next_action",
]
