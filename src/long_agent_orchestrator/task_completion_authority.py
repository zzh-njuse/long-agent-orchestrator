"""Final Controller-owned TASK_COMPLETE authority for vNext Task Audit.

TASK_COMPLETE is derived from authoritative Requirement State.

This layer does not accept:

- Development task_complete claims;
- STAGE_RESULT completion claims;
- completion-audit prose;
- TASK_COMPLETE markers;
- test counts;
- Auditor natural-language justification.

It accepts only a Controller TaskAuditRuntimeDecision(action="complete") and
then independently reloads and mechanically revalidates the exact Requirement
State before returning a completed AutonomousState.

Persistence remains owned by the outer autonomous graph composition boundary.
"""

from __future__ import annotations

from pathlib import Path

from long_agent_orchestrator.autonomous_state import (
    AutonomousState,
)
from long_agent_orchestrator.requirement_state import (
    load_requirement_state,
    required_blocking_requirement_ids,
    required_pending_requirement_ids,
    requirement_state_matches_context,
    task_requirements_complete,
)
from long_agent_orchestrator.task_audit_runtime_decision import (
    TaskAuditRuntimeDecision,
)


class TaskCompletionAuthorityError(
    RuntimeError
):
    """Base final Controller completion-authority error."""


class TaskCompletionAuthorityContextError(
    TaskCompletionAuthorityError
):
    """Current Requirement State cannot authorize TASK_COMPLETE."""


def apply_task_completion_authority(
    *,
    task_directory: Path,
    state: AutonomousState,
    decision: TaskAuditRuntimeDecision,
) -> AutonomousState:
    """Return a completed state only after final mechanical revalidation."""

    if (
        decision.action
        != "complete"
    ):
        raise (
            TaskCompletionAuthorityContextError(
                "TASK_COMPLETE authority requires "
                "TaskAuditRuntimeDecision("
                "action='complete')"
            )
        )

    if (
        decision.blocking_requirement_ids
        or decision.pending_requirement_ids
    ):
        raise (
            TaskCompletionAuthorityContextError(
                "complete runtime decision must "
                "contain no blocking or pending "
                "Required Requirement IDs"
            )
        )

    requirement_state = (
        load_requirement_state(
            task_directory=(
                task_directory
            )
        )
    )

    if not requirement_state_matches_context(
        state=requirement_state,
        requirement_revision_id=(
            decision
            .requirement_revision_id
        ),
        project_snapshot_id=(
            decision
            .project_snapshot_id
        ),
        audit_cycle=(
            decision.audit_cycle
        ),
    ):
        raise (
            TaskCompletionAuthorityContextError(
                "Requirement State does not "
                "match the final Task Audit "
                "completion decision context"
            )
        )

    blocking_ids = (
        required_blocking_requirement_ids(
            requirement_state
        )
    )

    pending_ids = (
        required_pending_requirement_ids(
            requirement_state
        )
    )

    if blocking_ids:
        raise (
            TaskCompletionAuthorityContextError(
                "TASK_COMPLETE prohibited by "
                "blocking Required Requirements: "
                + ", ".join(
                    blocking_ids
                )
            )
        )

    if pending_ids:
        raise (
            TaskCompletionAuthorityContextError(
                "TASK_COMPLETE prohibited by "
                "pending Required Requirements: "
                + ", ".join(
                    pending_ids
                )
            )
        )

    if not task_requirements_complete(
        requirement_state
    ):
        raise (
            TaskCompletionAuthorityContextError(
                "TASK_COMPLETE prohibited because "
                "not every Required Requirement "
                "has final_status='verified'"
            )
        )

    completed_state = (
        state.model_copy(
            deep=True
        )
    )

    completed_state.status = "completed"
    completed_state.handoff_ready = True
    completed_state.last_stage_result = (
        "task_complete"
    )

    completed_state.pending_input_type = (
        "stage_decision"
    )
    completed_state.pending_human_verification_cycle = (
        None
    )

    completed_state.failure_kind = None
    completed_state.last_error = None
    completed_state.last_plan_error = None

    completed_state.recovery_required = False
    completed_state.recovery_last_failure = None

    return completed_state
