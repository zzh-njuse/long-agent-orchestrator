"""Deterministic re-entry into HUMAN_REQUIRED(development_blocked).

Two seams share this module:

- the PLAN revision resolution seam: when a human rejects or requests
  revision of a proposal that originated from the explicit
  HUMAN_REQUIRED(development_blocked) revision workflow, the task must
  return to that boundary instead of being routed through ordinary
  next-ready-stage selection (which can never resume an exhausted
  stage);
- the legacy compatibility seam: ``autonomous-revise-plan`` mechanically
  recognizes the persisted blocked/plan_blocked checkpoint produced by
  the pre-re-entry bug and normalizes it back to the same boundary.

The restored boundary preserves the authoritative PLAN, its revision
counters, the completed-stage history, the stage attempt budgets and the
original escalation facts. It never authorizes Development.
"""

from __future__ import annotations

import json
from pathlib import Path

from long_agent_orchestrator.autonomous_plan import (
    DEFAULT_MAX_STAGE_ATTEMPTS,
    AutonomousPlanDocument,
    AutonomousPlanError,
    AutonomousPlanStage,
    autonomous_plan_path,
    completed_plan_stage_count,
    load_autonomous_plan,
)
from long_agent_orchestrator.autonomous_state import (
    AutonomousState,
)
from long_agent_orchestrator.human_input import (
    load_pending_human_input,
)
from long_agent_orchestrator.plan_revision import (
    PlanRevisionRequest,
    load_plan_revision_request,
)
from long_agent_orchestrator.plan_revision_audit import (
    PlanRevisionAuditRecord,
    plan_revision_audit_directory,
)


def exhausted_stage_boundary_error(
    stage: AutonomousPlanStage,
) -> str | None:
    """Return why ``stage`` is not a preserved exhausted boundary.

    ``None`` means the stage is still ``in_progress`` with a fully spent
    stage-local attempt budget — exactly the boundary that
    HUMAN_REQUIRED(development_blocked) suspended for the revision
    workflow.
    """

    if stage.status != "in_progress":
        return (
            f"status is {stage.status!r}, expected 'in_progress'"
        )

    if stage.attempts < stage.max_attempts:
        return (
            f"attempts {stage.attempts} have not exhausted the "
            f"budget of {stage.max_attempts}"
        )

    return None


def restore_development_blocked_boundary(
    state: AutonomousState,
    *,
    repository_path: Path,
    plan: AutonomousPlanDocument,
    exhausted_stage: AutonomousPlanStage,
) -> AutonomousState:
    """Return a copy of ``state`` normalized to the durable boundary.

    The authoritative PLAN, its revision counters and the completed-stage
    history are mirrored unchanged; only the macro-state boundary that the
    revision workflow suspended is restored. The original escalation facts
    (reason, detail, timestamp, source routing facts) are preserved as
    persisted and never rewritten.
    """

    restored = state.model_copy(deep=True)

    restored.status = "human_required"
    restored.human_required_reason = "development_blocked"
    restored.last_stage_result = "human_required"
    restored.handoff_ready = False
    restored.pending_input_type = "stage_decision"
    restored.pending_human_verification_cycle = None
    restored.failure_kind = None
    restored.last_error = None
    restored.active_call = False
    restored.stage_attempt_retry_pending = False

    restored.plan_path = str(
        autonomous_plan_path(repository_path)
    )
    restored.plan_revision = plan.revision
    restored.plan_stage_count = len(plan.stages)
    restored.completed_plan_stages = (
        completed_plan_stage_count(plan)
    )
    restored.current_plan_stage_id = (
        exhausted_stage.stage_id
    )
    restored.current_plan_stage_title = (
        exhausted_stage.title
    )

    return restored


def _load_task_audit_records(
    *,
    task_directory: Path,
    task_id: str,
) -> list[PlanRevisionAuditRecord] | None:
    """Load this task's immutable PLAN revision audit records.

    Returns ``None`` (fail closed) when the history directory is missing,
    unreadable, or contains a record that does not strictly validate or
    belong to this task.
    """

    directory = plan_revision_audit_directory(
        task_directory
    )

    if not directory.is_dir():
        return None

    records: list[
        PlanRevisionAuditRecord
    ] = []

    for path in sorted(
        directory.glob("*.json")
    ):
        try:
            payload = json.loads(
                path.read_text(
                    encoding="utf-8"
                )
            )
            record = (
                PlanRevisionAuditRecord
                .model_validate(payload)
            )
        except (OSError, ValueError):
            # json.JSONDecodeError and pydantic ValidationError are
            # both ValueError subclasses: any unreadable or invalid
            # record fails the whole recognition closed.
            return None

        if record.task_id != task_id:
            return None

        records.append(record)

    return records


def _latest_audit_record(
    records: list[PlanRevisionAuditRecord],
) -> PlanRevisionAuditRecord | None:
    if not records:
        return None

    return max(
        records,
        key=lambda record: (
            record.resolved_at,
            record.request_id,
        ),
    )


def _matches_human_required_planning_shape(
    *,
    current_plan: AutonomousPlanDocument,
    request: PlanRevisionRequest,
) -> bool:
    """Mechanically fingerprint a Controller-built current-stage proposal.

    The explicit HUMAN_REQUIRED(development_blocked) planning workflow
    produces one exact proposal shape through
    ``build_current_stage_plan_revision_request``: the same stage IDs, a
    single incremented revision, unchanged dependencies and repair
    coverage, Controller-reset runtime state, and semantic changes
    confined to the requested stage. Proving that shape from the audit
    record establishes that the audited proposal came from that workflow
    even when the persisted request predates explicit origin tracking.
    """

    proposed = request.proposed_plan

    if (
        proposed.revision
        != current_plan.revision + 1
    ):
        return False

    if len(proposed.stages) != len(
        current_plan.stages
    ):
        return False

    for (
        current_stage,
        proposed_stage,
    ) in zip(
        current_plan.stages,
        proposed.stages,
        strict=True,
    ):
        if (
            proposed_stage.stage_id
            != current_stage.stage_id
        ):
            return False

        if proposed_stage.status != "pending":
            return False

        if proposed_stage.attempts != 0:
            return False

        if (
            proposed_stage
            .completed_stage_number
            is not None
        ):
            return False

        if proposed_stage.last_summary is not None:
            return False

        if (
            proposed_stage.max_attempts
            != DEFAULT_MAX_STAGE_ATTEMPTS
        ):
            return False

        if (
            proposed_stage.dependencies
            != current_stage.dependencies
        ):
            return False

        if (
            proposed_stage.repair_for
            != current_stage.repair_for
        ):
            return False

        if (
            proposed_stage.stage_id
            == request.requested_by_stage_id
        ):
            continue

        if (
            proposed_stage.title
            != current_stage.title
            or proposed_stage.objective
            != current_stage.objective
            or proposed_stage.acceptance_criteria
            != current_stage.acceptance_criteria
            or proposed_stage.verification_commands
            != current_stage.verification_commands
        ):
            return False

    return True


def restore_development_blocked_from_legacy_plan_blocked(
    state: AutonomousState,
    *,
    task_directory: Path,
    repository_path: Path,
) -> AutonomousState | None:
    """Recognize and normalize the legacy blocked/plan_blocked checkpoint.

    The pre-re-entry bug destroyed the HUMAN_REQUIRED(development_blocked)
    boundary when a human answered a development_blocked-origin proposal
    with revision feedback: the unchanged PLAN was synchronized into
    ordinary runtime state, the following autonomous-resume could not
    select a next ready stage, and the task ended blocked/plan_blocked
    with no current stage.

    This function proves that exact durable shape — the only incomplete
    stage is exhausted, and the preserved state/history still proves the
    development_blocked revision workflow — and returns the normalized
    HUMAN_REQUIRED(development_blocked) state copy. It returns ``None``
    whenever the shape cannot be proven; generic blocked or plan_blocked
    states are never resumable through it.
    """

    if not state.plan_required:
        return None

    if state.status != "blocked":
        return None

    if state.failure_kind != "plan_blocked":
        return None

    if state.last_stage_result != "plan_blocked":
        return None

    # The preserved escalation authority is the strongest state-side
    # proof: the task escalated HUMAN_REQUIRED(development_blocked) and
    # no later transition replaced that reason.
    if state.human_required_reason != "development_blocked":
        return None

    # The legacy bug specifically destroyed the current-stage pointer.
    if state.current_plan_stage_id is not None:
        return None

    try:
        if (
            load_pending_human_input(
                task_directory
            )
            is not None
        ):
            return None
    except (OSError, ValueError):
        return None

    try:
        if (
            load_plan_revision_request(
                repository_path
            )
            is not None
        ):
            return None
    except (OSError, ValueError):
        return None

    try:
        plan = load_autonomous_plan(
            repository_path,
            expected_task_id=state.task_id,
        )
    except (
        FileNotFoundError,
        AutonomousPlanError,
        ValueError,
    ):
        return None

    if state.plan_revision != plan.revision:
        return None

    if state.plan_stage_count != len(plan.stages):
        return None

    if (
        state.completed_plan_stages
        != completed_plan_stage_count(plan)
    ):
        return None

    incomplete = [
        stage
        for stage in plan.stages
        if stage.status != "completed"
    ]

    if len(incomplete) != 1:
        return None

    exhausted = incomplete[0]

    if (
        exhausted_stage_boundary_error(
            exhausted
        )
        is not None
    ):
        return None

    records = _load_task_audit_records(
        task_directory=task_directory,
        task_id=state.task_id,
    )

    if not records:
        return None

    audit = _latest_audit_record(records)

    if audit is None:
        return None

    # The human's explicit revision feedback is the audited decision.
    if audit.decision != "revise":
        return None

    # The authoritative PLAN was preserved through that decision.
    if audit.current_plan != plan:
        return None

    if (
        audit.request.requested_by_stage_id
        != exhausted.stage_id
    ):
        return None

    if audit.request.base_revision != plan.revision:
        return None

    if not _matches_human_required_planning_shape(
        current_plan=plan,
        request=audit.request,
    ):
        return None

    return restore_development_blocked_boundary(
        state,
        repository_path=repository_path,
        plan=plan,
        exhausted_stage=exhausted,
    )


__all__ = [
    "exhausted_stage_boundary_error",
    "restore_development_blocked_boundary",
    "restore_development_blocked_from_legacy_plan_blocked",
]
