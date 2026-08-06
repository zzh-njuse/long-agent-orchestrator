"""Side-effect-free routing decisions for the autonomous workflow."""

from typing import Literal

from long_agent_orchestrator.autonomous_state import AutonomousState

AutonomousNextAction = Literal[
    "stop",
    "handle_waiting_input",
    "run_completion_audit",
    "pause_max_stages",
    "run_development_stage",
    "run_recovery",
    "stop_unhandled",
]


def decide_autonomous_next_action(
    state: AutonomousState,
    *,
    stages_started: int,
    max_stages: int,
) -> AutonomousNextAction:
    """Choose the next orchestration action without causing side effects.

    The precedence mirrors the legacy ``_continuous_loop`` implementation.

    ``human_required`` stops the loop exactly like ``completed``/``blocked``:
    no Development, Audit, or Repair may automatically continue from the
    HUMAN_REQUIRED macro state.
    """
    if state.status in ("completed", "blocked", "human_required"):
        return "stop"

    if state.status == "waiting_input":
        return "handle_waiting_input"

    if state.plan_required and state.last_stage_result == "plan_exhausted":
        return "run_completion_audit"

    if stages_started >= max_stages:
        return "pause_max_stages"

    if state.handoff_ready and state.last_stage_result in (
        "stage_complete",
        "task_complete_pending_input",
        None,
    ):
        return "run_development_stage"

    if (
        not state.handoff_ready
        and state.last_stage_result
        in {
            "verification_failed",
            "finalizer_stage_acceptance_incomplete",
            "finalizer_development_required",  # legacy persisted state
        }
    ):
        return "run_development_stage"

    if not state.handoff_ready and state.last_stage_result in (
        "max_turns",
        "no_marker",
        "api_retry_exhausted",
    ):
        return "run_recovery"

    return "stop_unhandled"
