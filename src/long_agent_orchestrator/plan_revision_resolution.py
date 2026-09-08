"""Apply explicit human decisions to pending PLAN revision requests."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Literal

from long_agent_orchestrator.audit_runtime import (
    stamp_plan_requirement_provenance,
)
from long_agent_orchestrator.autonomous_plan import (
    AutonomousPlanDocument,
    AutonomousPlanError,
    AutonomousPlanStage,
    all_plan_stages_completed,
    autonomous_plan_path,
    completed_plan_stage_count,
    get_plan_stage,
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
    load_human_resolution,
)
from long_agent_orchestrator.human_required_plan_revision_reentry import (
    exhausted_stage_boundary_error,
    restore_development_blocked_boundary,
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
    load_plan_revision_audit,
    save_plan_revision_audit,
)
from long_agent_orchestrator.terminal_producer import (
    declare_terminal_producer,
)
from long_agent_orchestrator.verification_definition_admission import (
    preflight_plan_verification_definitions,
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
        and current.repair_for == proposed.repair_for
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
    # A human-approved revision may reset or replace the failed stage while
    # KEEPING its stage ID; the one-shot context-enriched retry keyed by
    # that ID must not leak into the revised incarnation.
    state.context_enriched_retry_stage_id = None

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
    declare_terminal_producer(
        "plan_revision_resolution._block_resolution"
    )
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
) -> PlanRevisionAuditRecord | PlanRevisionResolutionResult:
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

    return record


def _adopt_state_fields(
    *,
    target: AutonomousState,
    source: AutonomousState,
) -> None:
    """Mirror every field of ``source`` onto the caller's live state object."""

    if target is source:
        return

    for field_name in AutonomousState.model_fields:
        setattr(
            target,
            field_name,
            getattr(source, field_name),
        )


def _restore_human_required_after_unapproved_decision(
    *,
    state: AutonomousState,
    task_directory: Path,
    repository_path: Path,
    current_plan: AutonomousPlanDocument,
    audit: PlanRevisionAuditRecord,
) -> PlanRevisionResolutionResult | None:
    """Return a task to HUMAN_REQUIRED(development_blocked) after reject/revise.

    A proposal that originated from the explicit
    HUMAN_REQUIRED(development_blocked) revision workflow may only be
    concluded by returning to that boundary: ordinary next-ready-stage
    selection can never resume the exhausted stage, and reject/revise must
    not silently authorize Development beyond the spent stage budget. The
    authoritative PLAN stays unchanged; only the suspended macro-state
    boundary is restored. Returns a blocked result when the durable shape
    cannot be proven (fail closed).
    """

    stage_id = audit.request.requested_by_stage_id

    try:
        exhausted = get_plan_stage(
            current_plan,
            stage_id,
        )
    except AutonomousPlanError as exc:
        return _block_resolution(
            state=state,
            task_directory=task_directory,
            message=(
                "cannot restore HUMAN_REQUIRED(development_blocked): "
                f"request target {stage_id} is missing ({exc})"
            ),
        )

    boundary_error = (
        exhausted_stage_boundary_error(
            exhausted
        )
    )

    if boundary_error is not None:
        return _block_resolution(
            state=state,
            task_directory=task_directory,
            message=(
                "cannot restore HUMAN_REQUIRED(development_blocked): "
                f"{stage_id} {boundary_error}; the authoritative PLAN no "
                "longer proves the exhausted stage boundary"
            ),
        )

    restored = (
        restore_development_blocked_boundary(
            state,
            repository_path=repository_path,
            plan=current_plan,
            exhausted_stage=exhausted,
        )
    )

    _adopt_state_fields(
        target=state,
        source=restored,
    )

    return None


def _resolution_action(
    decision: PlanRevisionDecision,
) -> PlanRevisionResolutionAction:
    if decision == "approve":
        return "applied"
    if decision == "reject":
        return "rejected"
    return "revision_requested"


def _resolution_message(
    audit: PlanRevisionAuditRecord,
) -> str:
    if audit.decision == "approve":
        return (
            f"PLAN revision request {audit.request_id} approved and "
            f"applied as revision {audit.resulting_plan.revision}"
        )

    if audit.decision == "reject":
        return (
            f"PLAN revision request {audit.request_id} was rejected; "
            "the current PLAN remains authoritative"
        )

    return (
        f"PLAN revision request {audit.request_id} requires revision; "
        "the current PLAN remains authoritative and a new request is required"
    )


def _finalize_plan_revision_audit(
    *,
    state: AutonomousState,
    task_directory: Path,
    repository_path: Path,
    resolution: HumanResolution,
    audit: PlanRevisionAuditRecord,
) -> PlanRevisionResolutionResult:
    """Converge PLAN, request and state to one immutable audit record."""

    try:
        resolved_at = datetime.fromisoformat(
            resolution.resolved_at
        )
    except ValueError as exc:
        return _block_resolution(
            state=state,
            task_directory=task_directory,
            message=f"invalid resolution timestamp: {exc}",
        )

    expected_decision = parse_plan_revision_decision(
        resolution.resolution
    )
    if (
        audit.request_id != resolution.request_id
        or audit.task_id != state.task_id
        or audit.decision != expected_decision
        or audit.human_message != resolution.resolution
        or audit.resolved_at != resolved_at
    ):
        return _block_resolution(
            state=state,
            task_directory=task_directory,
            message=(
                "PLAN revision audit does not match the persisted "
                "human resolution"
            ),
        )

    try:
        request = load_plan_revision_request(repository_path)
    except PlanRevisionRequestError as exc:
        return _block_resolution(
            state=state,
            task_directory=task_directory,
            message=str(exc),
        )

    if request is not None and request != audit.request:
        return _block_resolution(
            state=state,
            task_directory=task_directory,
            message=(
                "persisted PLAN revision request does not match "
                "the immutable audit record"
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

    if current_plan == audit.current_plan:
        if audit.decision == "approve":
            try:
                save_autonomous_plan(
                    repository_path,
                    audit.resulting_plan,
                )
            except (OSError, AutonomousPlanError, ValueError) as exc:
                return _block_resolution(
                    state=state,
                    task_directory=task_directory,
                    message=(
                        "cannot recover approved PLAN revision: "
                        f"{exc}"
                    ),
                )
    elif current_plan != audit.resulting_plan:
        return _block_resolution(
            state=state,
            task_directory=task_directory,
            message=(
                "authoritative PLAN matches neither the audit's "
                "current_plan nor resulting_plan"
            ),
        )

    if (
        audit.decision in {"reject", "revise"}
        and audit.request.origin
        == "human_required_development_blocked"
    ):
        boundary_block = (
            _restore_human_required_after_unapproved_decision(
                state=state,
                task_directory=task_directory,
                repository_path=(
                    repository_path
                ),
                current_plan=current_plan,
                audit=audit,
            )
        )

        if boundary_block is not None:
            return boundary_block
    else:
        _sync_state_to_plan(
            state=state,
            repository_path=repository_path,
            plan=audit.resulting_plan,
        )

    state.last_plan_error = _resolution_message(audit)
    save_autonomous_state(state, task_directory)

    # State and PLAN are authoritative before transient files are removed.
    clear_plan_revision_request(repository_path)
    clear_human_resolution(task_directory)

    return PlanRevisionResolutionResult(
        action=_resolution_action(audit.decision),
        decision=audit.decision,
        message=state.last_plan_error,
    )


def prepare_plan_revision_recovery_state(
    *,
    state: AutonomousState,
    task_directory: Path,
) -> AutonomousState:
    """Route an incomplete PLAN revision transaction back to its handler.

    The function only inspects the private human-resolution.json and returns
    a copied state. It does not persist state or mutate transaction files.
    """

    resolution = load_human_resolution(task_directory)

    if (
        resolution is None
        or resolution.input_type != "plan_revision"
    ):
        return state

    if resolution.task_id != state.task_id:
        raise ValueError(
            "persisted PLAN revision resolution task_id does not "
            f"match autonomous state: {resolution.task_id!r} != "
            f"{state.task_id!r}"
        )

    if state.status not in {
        "paused",
        "running",
        "blocked",
        "waiting_input",
    }:
        return state

    prepared = state.model_copy(deep=True)
    prepared.status = "waiting_input"
    prepared.handoff_ready = False
    prepared.pending_input_type = "plan_revision"
    prepared.last_stage_result = "plan_revision_pending_input"

    # A previous blocked result may have represented a transient write
    # failure. The dedicated transaction handler will recreate an accurate
    # error if recovery still cannot proceed.
    prepared.failure_kind = None
    prepared.last_error = None

    return prepared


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
        existing_audit = load_plan_revision_audit(
            task_directory,
            resolution.request_id,
        )
    except (OSError, ValueError) as exc:
        return _block_resolution(
            state=state,
            task_directory=task_directory,
            message=f"cannot load PLAN revision audit: {exc}",
        )

    if existing_audit is not None:
        return _finalize_plan_revision_audit(
            state=state,
            task_directory=task_directory,
            repository_path=repository_path,
            resolution=resolution,
            audit=existing_audit,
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
    # cannot be approved against a newer PLAN revision. Screening includes
    # the canonical no-execution verification-definition admission.
    screening = screen_plan_revision_request(
        current_plan,
        request,
        repository_path=repository_path,
    )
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
            resulting_plan = merge_approved_plan(
                current_plan,
                request.proposed_plan,
            )
        except (AutonomousPlanError, ValueError) as exc:
            return _block_resolution(
                state=state,
                task_directory=task_directory,
                message=f"cannot apply approved PLAN revision: {exc}",
            )
    else:
        resulting_plan = current_plan

    # D3 sub-ruling 4: stamp the active Requirement Revision as pure
    # provenance before the PLAN revision is persisted to the audit
    # record, so audit equality checks and the saved PLAN carry the
    # same stamp.
    resulting_plan = stamp_plan_requirement_provenance(
        resulting_plan,
        task_directory=task_directory,
    )

    # Approved-revision application admits every verification
    # definition with the canonical no-execution preflight before the
    # revision becomes authoritative.
    admission_failure = preflight_plan_verification_definitions(
        resulting_plan,
        repository_path=repository_path,
    )
    if admission_failure is not None:
        return _block_resolution(
            state=state,
            task_directory=task_directory,
            message=(
                "approved PLAN revision fails canonical verification "
                f"admission: {admission_failure.summary}"
            ),
        )

    audit_result = _persist_plan_revision_audit(
        state=state,
        task_directory=task_directory,
        resolution=resolution,
        decision=decision,
        current_plan=current_plan,
        request=request,
        resulting_plan=resulting_plan,
    )
    if isinstance(
        audit_result,
        PlanRevisionResolutionResult,
    ):
        return audit_result

    return _finalize_plan_revision_audit(
        state=state,
        task_directory=task_directory,
        repository_path=repository_path,
        resolution=resolution,
        audit=audit_result,
    )
