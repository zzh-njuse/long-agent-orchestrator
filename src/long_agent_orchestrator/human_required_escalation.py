"""Controller-owned HUMAN_REQUIRED macro-state transitions.

`HUMAN_REQUIRED` (docs/audit-repair-loop.md Part VIII) means the autonomous
loop cannot reliably continue without human intervention. It is mechanically
distinct from:

- `completed` (TASK_COMPLETE authority);
- `blocked` (task failure / hard execution error);
- `waiting_input` with `pending_input_type = "requirement_verification"`
  (AWAITING_HUMAN_VERIFICATION: the system knows exactly which Requirement
  a human must verify).

The transition records a structured `human_required_reason` (the authority)
plus optional human-readable detail, and the result is durable: resume and
reload preserve it, and routing must not automatically continue Development,
Audit, or Repair from it.
"""

from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path

from long_agent_orchestrator.autonomous_state import (
    HUMAN_REQUIRED_REASON_VALUES,
    AutonomousState,
    HumanRequiredReason,
    save_autonomous_state,
)


class HumanRequiredEscalationError(
    RuntimeError
):
    """A HUMAN_REQUIRED transition request is structurally invalid."""


def enter_human_required(
    state: AutonomousState,
    *,
    reason: HumanRequiredReason,
    detail: str | None = None,
    at: str | None = None,
) -> AutonomousState:
    """Return a durable-ready HUMAN_REQUIRED state derived from ``state``.

    The structured ``reason`` is authoritative. ``detail`` is free-form
    supporting context only and never replaces the reason code.

    This function does not persist; use ``escalate_to_human_required`` for
    the durable transition.
    """

    if reason not in HUMAN_REQUIRED_REASON_VALUES:
        raise HumanRequiredEscalationError(
            "unknown human_required_reason: "
            f"{reason!r}; allowed values: "
            + ", ".join(
                sorted(
                    HUMAN_REQUIRED_REASON_VALUES
                )
            )
        )

    if detail is not None and not detail.strip():
        raise HumanRequiredEscalationError(
            "human_required_detail must not be blank "
            "when provided"
        )

    escalated = state.model_copy(deep=True)

    # Capture continuation only when crossing into HUMAN_REQUIRED.
    # Re-escalating an already HUMAN_REQUIRED task must preserve the
    # original Controller workflow facts rather than replacing them
    # with the HUMAN_REQUIRED macro-state itself.
    if state.status != "human_required":
        escalated.human_required_source_status = (
            state.status
        )
        escalated.human_required_source_last_stage_result = (
            state.last_stage_result
        )
        escalated.human_required_source_handoff_ready = (
            state.handoff_ready
        )
        escalated.human_required_source_pending_input_type = (
            state.pending_input_type
        )
        escalated.human_required_source_pending_human_verification_cycle = (
            state.pending_human_verification_cycle
        )

    # HUMAN_REQUIRED terminates the currently authorized bounded
    # Autonomy Epoch. Historical INT artifacts remain immutable; a later
    # explicit human intervention allocates/activates a new epoch.
    escalated.active_operator_intervention_id = None

    escalated.status = "human_required"
    escalated.human_required_reason = reason
    escalated.human_required_detail = (
        detail.strip() if detail is not None else None
    )
    escalated.human_required_at = (
        at if at is not None else datetime.now(UTC).isoformat()
    )

    # HUMAN_REQUIRED 不是任何 waiting_input 流程：清空 pending 语义，
    # 防止路由把升级状态误读为可自动恢复的等待。
    escalated.handoff_ready = False
    escalated.pending_input_type = "stage_decision"
    escalated.pending_human_verification_cycle = None
    escalated.last_stage_result = "human_required"
    escalated.active_call = False

    return escalated


def escalate_to_human_required(
    state: AutonomousState,
    task_directory: Path,
    *,
    reason: HumanRequiredReason,
    detail: str | None = None,
) -> AutonomousState:
    """Transition to HUMAN_REQUIRED and atomically persist the state.

    Persistence happens inside the transition so the escalation is durable
    on every call path (continuous graph loop and non-continuous resume
    alike). The caller must hold the task-level autonomous lock.
    """

    escalated = enter_human_required(
        state,
        reason=reason,
        detail=detail,
    )

    save_autonomous_state(
        escalated,
        task_directory,
    )

    return escalated


def escalate_verification_environment_unavailable(
    state: AutonomousState,
    task_directory: Path,
    *,
    detail: str | None,
) -> AutonomousState:
    """Explicit Controller seam for verification-environment escalation.

    When Audit determines that a Required Requirement cannot be reliably
    verified because the necessary verification environment or capability
    remains unavailable after normal recovery attempts, the Controller
    escalates through this seam:

        HUMAN_REQUIRED
        human_required_reason = verification_environment_unavailable

    Version 0.1 provides the policy/state seam and the explicit call
    surface only; a later execution-environment phase supplies the real
    capability signals. No heuristic auto-detection is fabricated here.
    """

    if detail is None or not detail.strip():
        raise HumanRequiredEscalationError(
            "verification_environment_unavailable "
            "requires an explicit detail identifying "
            "the unavailable verification capability"
        )

    return escalate_to_human_required(
        state,
        task_directory,
        reason=(
            "verification_environment_unavailable"
        ),
        detail=detail,
    )


__all__ = [
    "HumanRequiredEscalationError",
    "enter_human_required",
    "escalate_to_human_required",
    "escalate_verification_environment_unavailable",
]
