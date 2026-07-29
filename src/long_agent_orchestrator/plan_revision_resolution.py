"""Apply explicit human decisions to pending PLAN revision requests."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Literal

from long_agent_orchestrator.autonomous_plan import (
    AutonomousPlanDocument,
    AutonomousPlanError,
    AutonomousPlanStage,
    all_plan_stages_completed,
    autonomous_plan_path,
    completed_plan_stage_count,
    load_autonomous_plan,
    save_autonomous_plan,
)
from long_agent_orchestrator.autonomous_state import (
    AutonomousState,
    save_autonomous_state,
)
from long_agent_orchestrator.human_input_runtime import (
    HumanResolution,
    clear_human_resolution,
)
from long_agent_orchestrator.plan_revision import (
    PlanRevisionRequest,
    PlanRevisionRequestError,
    clear_plan_revision_request,
    load_plan_revision_request,
    screen_plan_revision_request,
)
from long_agent_orchestrator.plan_revision_audit import (
    PlanRevisionAuditRecord,
    save_plan_revision_audit,
)

PlanRevisionDecision = Literal["approve", "reject", "revise"]
PlanRevisionResolutionAction = Literal[
    "applied",
    "rejected",
    "revision_requested",
    "blocked",
]


@dataclass(frozen=True, slots=True)
class PlanRevisionResolutionResult:
    """Outcome of handling one explicit PLAN revision answer."""

    action: PlanRevisionResolutionAction
    decision: PlanRevisionDecision | None = None
    message: str | None = None


def parse_plan_revision_decision(message: str) -> PlanRevisionDecision:
    """Parse a conservative human decision.

    Only exact approval/rejection commands have authority. Any other
    non-empty response is treated as revision feedback, preventing an
    ambiguous message from accidentally approving a PLAN.
    """

    normalized = " ".join(message.strip().split())
    folded = normalized.casefold()

    if folded in {"approve", "approved", "批准", "同意"}:
        return "approve"

    if folded in {"reject", "rejected", "拒绝", "不同意"}:
        return "reject"

    return "revise"


def _same_stage_semantics(
    current: AutonomousPlanStage,
    proposed: AutonomousPlanStage,
) -> bool:
    return (
        current.title == proposed.title
        and current.objective == proposed.objective
        and current.dependencies == proposed.dependencies
        and current.acceptance_criteria == proposed.acceptance_criteria
        and current.verification_commands == proposed.verification_commands
    )


def _reset_stage_runtime(stage: AutonomousPlanStage) -> None:
    stage.status = "pending"
    stage.attempts = 0
    stage.max_attempts = 3
    stage.completed_stage_number = None
    stage.last_summary = None


def merge_approved_plan(
    current_plan: AutonomousPlanDocument,
    proposed_plan: AutonomousPlanDocument,
) -> AutonomousPlanDocument:
    """Merge an approved semantic PLAN with orchestrator-owned runtime state.

    Runtime state is preserved only for stages whose semantic definition did
    not change. Changed/new stages and stages with newly incomplete
    dependencies are reset to pending.
    """

    merged = proposed_plan.model_copy(deep=True)
    current_by_id = {
        stage.stage_id: stage for stage in current_plan.stages
    }

    for proposed_stage in merged.stages:
        current_stage = current_by_id.get(proposed_stage.stage_id)

        if (
            current_stage is None
            or not _same_stage_semantics(current_stage, proposed_stage)
        ):
            _reset_stage_runtime(proposed_stage)
            continue

        proposed_stage.status = current_stage.status
        proposed_stage.attempts = current_stage.attempts
        proposed_stage.max_attempts = current_stage.max_attempts
        proposed_stage.completed_stage_number = (
            current_stage.completed_stage_number
        )
        proposed_stage.last_summary = current_stage.last_summary

        # No Claude call is active while a human revision is being applied.
        if proposed_stage.status == "in_progress":
            proposed_stage.status = "pending"
            proposed_stage.completed_stage_number = None

    # Reset any preserved runtime state that is no longer valid after the
    # approved dependency/structure changes.
    completed_ids: set[str] = set()
    for stage in merged.stages:
        dependencies_ready = all(
            dependency in completed_ids
            for dependency in stage.dependencies
        )

        if not dependencies_ready and stage.status != "pending":
            _reset_stage_runtime(stage)

        if stage.status == "completed":
            completed_ids.add(stage.stage_id)

    return AutonomousPlanDocument.model_validate(
        merged.model_dump(mode="json")
    )


def _sync_state_to_plan(
    *,
    state: AutonomousState,
    repository_path: Path,
    plan: AutonomousPlanDocument,
) -> None:
    state.plan_path = str(autonomous_plan_path(repository_path))
    state.plan_revision = plan.revision
    state.plan_stage_count = len(plan.stages)
    state.completed_plan_stages = completed_plan_stage_count(plan)
    state.current_plan_stage_id = None
    state.current_plan_stage_title = None
    state.pending_input_type = "stage_decision"
    state.status = "paused"
    state.failure_kind = None
    state.last_error = None

    if all_plan_stages_completed(plan):
        state.handoff_ready = False
        state.last_stage_result = "plan_exhausted"
    else:
        state.handoff_ready = True
        state.last_stage_result = "stage_complete"


def _block_resolution(
    *,
    state: AutonomousState,
    task_directory: Path,
    message: str,
) -> PlanRevisionResolutionResult:
    state.status = "blocked"
    state.handoff_ready = False
    state.pending_input_type = "stage_decision"
    state.failure_kind = "plan_revision_resolution_invalid"
    state.last_stage_result = "plan_revision_resolution_invalid"
    state.last_plan_error = message
    state.last_error = f"PLAN revision resolution error: {message}"
    save_autonomous_state(state, task_directory)

    return PlanRevisionResolutionResult(
        action="blocked",
        message=message,
    )


def _persist_plan_revision_audit(
    *,
    state: AutonomousState,
    task_directory: Path,
    resolution: HumanResolution,
    decision: PlanRevisionDecision,
    current_plan: AutonomousPlanDocument,
    request: PlanRevisionRequest,
    resulting_plan: AutonomousPlanDocument,
) -> PlanRevisionResolutionResult | None:
    """Persist the immutable audit before mutating authoritative files."""

    try:
        record = PlanRevisionAuditRecord(
            request_id=resolution.request_id,
            task_id=state.task_id,
            decision=decision,
            resolved_at=datetime.fromisoformat(
                resolution.resolved_at
            ),
            human_message=resolution.resolution,
            current_plan=current_plan,
            request=request,
            resulting_plan=resulting_plan,
        )
        save_plan_revision_audit(task_directory, record)
    except (OSError, ValueError) as exc:
        return _block_resolution(
            state=state,
            task_directory=task_directory,
            message=(
                "cannot persist PLAN revision audit: "
                f"{exc}"
            ),
        )

    return None


def apply_plan_revision_resolution(
    *,
    state: AutonomousState,
    task_directory: Path,
    repository_path: Path,
    resolution: HumanResolution,
) -> PlanRevisionResolutionResult:
    """Apply approve/reject/revise semantics without trusting model runtime data."""

    if resolution.input_type != "plan_revision":
        raise ValueError(
            "apply_plan_revision_resolution requires a plan_revision resolution"
        )

    if resolution.source != "human":
        return _block_resolution(
            state=state,
            task_directory=task_directory,
            message="PLAN revisions cannot be resolved by fallback",
        )

    try:
        request = load_plan_revision_request(repository_path)
    except PlanRevisionRequestError as exc:
        return _block_resolution(
            state=state,
            task_directory=task_directory,
            message=str(exc),
        )

    if request is None:
        return _block_resolution(
            state=state,
            task_directory=task_directory,
            message="PLAN_REVISION_REQUEST.json is missing",
        )

    if request.request_id != resolution.request_id:
        return _block_resolution(
            state=state,
            task_directory=task_directory,
            message=(
                "PLAN revision request_id does not match the human resolution"
            ),
        )

    try:
        current_plan = load_autonomous_plan(
            repository_path,
            expected_task_id=state.task_id,
        )
    except (FileNotFoundError, AutonomousPlanError) as exc:
        return _block_resolution(
            state=state,
            task_directory=task_directory,
            message=f"cannot load authoritative PLAN.json: {exc}",
        )

    # Re-screen after the human wait so stale/concurrently changed requests
    # cannot be approved against a newer PLAN revision.
    screening = screen_plan_revision_request(current_plan, request)
    if screening.decision != "human_review":
        return _block_resolution(
            state=state,
            task_directory=task_directory,
            message=(
                "PLAN revision request is no longer eligible for approval: "
                + "; ".join(screening.reasons)
            ),
        )

    decision = parse_plan_revision_decision(resolution.resolution)

    if decision == "approve":
        try:
            approved_plan = merge_approved_plan(
                current_plan,
                request.proposed_plan,
            )
        except (AutonomousPlanError, ValueError) as exc:
            return _block_resolution(
                state=state,
                task_directory=task_directory,
                message=f"cannot apply approved PLAN revision: {exc}",
            )

        audit_failure = _persist_plan_revision_audit(
            state=state,
            task_directory=task_directory,
            resolution=resolution,
            decision=decision,
            current_plan=current_plan,
            request=request,
            resulting_plan=approved_plan,
        )
        if audit_failure is not None:
            return audit_failure

        try:
            save_autonomous_plan(repository_path, approved_plan)
        except (OSError, AutonomousPlanError, ValueError) as exc:
            return _block_resolution(
                state=state,
                task_directory=task_directory,
                message=f"cannot apply approved PLAN revision: {exc}",
            )

        clear_plan_revision_request(repository_path)
        _sync_state_to_plan(
            state=state,
            repository_path=repository_path,
            plan=approved_plan,
        )
        state.last_plan_error = (
            f"PLAN revision request {request.request_id} approved and "
            f"applied as revision {approved_plan.revision}"
        )
        save_autonomous_state(state, task_directory)
        clear_human_resolution(task_directory)

        return PlanRevisionResolutionResult(
            action="applied",
            decision=decision,
            message=state.last_plan_error,
        )

    # Reject and revise both keep the authoritative current PLAN unchanged.
    # Revision feedback is also recorded in DECISIONS.md by the generic
    # human-resolution pipeline.
    audit_failure = _persist_plan_revision_audit(
        state=state,
        task_directory=task_directory,
        resolution=resolution,
        decision=decision,
        current_plan=current_plan,
        request=request,
        resulting_plan=current_plan,
    )
    if audit_failure is not None:
        return audit_failure

    clear_plan_revision_request(repository_path)
    _sync_state_to_plan(
        state=state,
        repository_path=repository_path,
        plan=current_plan,
    )

    if decision == "reject":
        state.last_plan_error = (
            f"PLAN revision request {request.request_id} was rejected; "
            "the current PLAN remains authoritative"
        )
        action: PlanRevisionResolutionAction = "rejected"
    else:
        state.last_plan_error = (
            f"PLAN revision request {request.request_id} requires revision; "
            "the current PLAN remains authoritative and a new request is required"
        )
        action = "revision_requested"

    save_autonomous_state(state, task_directory)
    clear_human_resolution(task_directory)

    return PlanRevisionResolutionResult(
        action=action,
        decision=decision,
        message=state.last_plan_error,
    )
