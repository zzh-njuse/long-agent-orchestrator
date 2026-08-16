"""Side-effect-free routing decisions for the autonomous workflow."""

from typing import Literal

from long_agent_orchestrator.autonomous_state import AutonomousState

# Same-stage retry results that the continuous loop re-routes into
# Development automatically. Verification-infrastructure failures
# (timeout / setup_error / rejected) are intentionally NOT here: they
# pause for explicit human resume or re-verification (Phase 3C decision).
# All entries are a subset of stage_attempt_budget.SAME_STAGE_RETRY_RESULTS
# and never consume the global max_stages budget.
_AUTO_SAME_STAGE_RETRY_RESULTS = frozenset(
    {
        "verification_failed",
        "finalizer_stage_acceptance_incomplete",
        "finalizer_development_required",  # legacy persisted state
    }
)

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

    # Same-stage re-development precedes the global stage budget check:
    # retries re-run the CURRENT logical stage and never consume a
    # max_stages slot, so an exhausted global budget must not pause them.
    # Their own bound is the stage-local attempt budget, enforced at the
    # attempt-commencement seam (HUMAN_REQUIRED development_blocked).
    #
    # The Controller's ``stage_attempt_retry_pending`` marker is the
    # durable authorization for exactly such a re-development: set when
    # a retryable same-stage failure was recorded, or when an exhausted
    # recovery epoch rerouted into the next authorized Development
    # attempt (recovery exhaustion is not an operator boundary). The
    # attempt-commencement seam commits the attempt and clears the
    # marker; without the marker, terminated results (``max_turns``
    # family, ``structured_finalizer_invalid``) still route to bounded
    # recovery — never straight to Development.
    if (
        not state.handoff_ready
        and (
            state.last_stage_result
            in _AUTO_SAME_STAGE_RETRY_RESULTS
            or state.stage_attempt_retry_pending
        )
    ):
        return "run_development_stage"

    if stages_started >= max_stages:
        return "pause_max_stages"

    if state.handoff_ready and state.last_stage_result in (
        "stage_complete",
        "task_complete_pending_input",
        None,
    ):
        return "run_development_stage"

    if not state.handoff_ready and state.last_stage_result in (
        "max_turns",
        "no_marker",
        "api_retry_exhausted",
        # Rejected structured-finalizer output: one bounded read-only
        # finalizer protocol-correction attempt may run. Eligibility and
        # the recovery budget are enforced by can_attempt_recovery.
        "structured_finalizer_invalid",
    ):
        return "run_recovery"

    return "stop_unhandled"
