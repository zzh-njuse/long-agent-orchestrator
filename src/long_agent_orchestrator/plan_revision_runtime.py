"""Runtime handling for model-proposed PLAN revision requests."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC
from pathlib import Path
from typing import Literal

from long_agent_orchestrator.autonomous_plan import (
    AutonomousPlanError,
    load_autonomous_plan,
)
from long_agent_orchestrator.autonomous_state import (
    AutonomousState,
    save_autonomous_state,
)
from long_agent_orchestrator.human_input import (
    HumanInputLockAcquireError,
    PendingHumanInput,
    acquire_human_input_lock,
    load_pending_human_input,
    release_human_input_lock,
    save_pending_human_input,
)
from long_agent_orchestrator.plan_revision import (
    PlanRevisionRequest,
    PlanRevisionRequestError,
    PlanRevisionScreeningResult,
    clear_plan_revision_request,
    load_plan_revision_request,
    screen_plan_revision_request,
)
from long_agent_orchestrator.terminal_producer import (
    declare_terminal_producer,
)

PlanRevisionRuntimeAction = Literal[
    "none",
    "human_review",
    "rejected",
    "blocked",
]


@dataclass(frozen=True, slots=True)
class PlanRevisionRuntimeResult:
    """Result of processing one PLAN_REVISION_REQUEST.json."""

    action: PlanRevisionRuntimeAction
    request: PlanRevisionRequest | None = None
    screening: PlanRevisionScreeningResult | None = None
    pending: PendingHumanInput | None = None
    message: str | None = None


class PlanRevisionPendingConflictError(RuntimeError):
    """A different unresolved human-input request already exists."""


def _create_plan_revision_pending(
    *,
    state: AutonomousState,
    task_directory: Path,
    request: PlanRevisionRequest,
    screening: PlanRevisionScreeningResult,
) -> PendingHumanInput:
    """Create an idempotent, no-deadline PLAN revision pending request."""

    lock_fd = acquire_human_input_lock(task_directory)
    try:
        existing = load_pending_human_input(task_directory)

        if existing is not None:
            if (
                existing.task_id == state.task_id
                and existing.request_id == request.request_id
                and existing.input_type == "plan_revision"
            ):
                return existing

            raise PlanRevisionPendingConflictError(
                "cannot create PLAN revision pending input while another "
                "unresolved pending-human-input.json exists"
            )

        detected = ", ".join(screening.detected_change_types) or "task_conflict"
        recommendation = (
            f"{request.summary.strip()} "
            f"Detected changes: {detected}. "
            f"Rationale: {request.rationale.strip()}"
        )

        pending = PendingHumanInput(
            schema_version=1,
            request_id=request.request_id,
            task_id=request.task_id,
            question=(
                f"Approve PLAN revision request {request.request_id} "
                f"from revision {request.base_revision} "
                f"to {request.proposed_plan.revision}?"
            ),
            recommendation=recommendation,
            fallback=(
                "No automatic fallback; explicit human approval is required."
            ),
            created_at=request.created_at.astimezone(UTC).isoformat(),
            deadline=None,
            stage_number=state.stage_count,
            input_type="plan_revision",
        )
        save_pending_human_input(pending, task_directory)
        return pending
    finally:
        release_human_input_lock(lock_fd)


def _block_invalid_request(
    *,
    state: AutonomousState,
    task_directory: Path,
    message: str,
) -> PlanRevisionRuntimeResult:
    """Block safely while preserving the invalid request for diagnosis."""

    declare_terminal_producer(
        "plan_revision_runtime._block_invalid_request"
    )
    state.status = "blocked"
    state.handoff_ready = False
    state.failure_kind = "plan_revision_invalid"
    state.last_stage_result = "plan_revision_invalid"
    state.last_plan_error = message
    state.last_error = f"PLAN revision request error: {message}"
    save_autonomous_state(state, task_directory)

    return PlanRevisionRuntimeResult(
        action="blocked",
        message=message,
    )


def process_plan_revision_request(
    *,
    state: AutonomousState,
    task_directory: Path,
    repository_path: Path,
    has_stage_human_request: bool = False,
) -> PlanRevisionRuntimeResult:
    """Process an unapplied PLAN revision request.

    Behavior:
    - no request: no-op;
    - invalid request/current PLAN: block and preserve the request;
    - ordinary human request plus PLAN revision request: block as ambiguous;
    - rejected pre-screening: clear the request and continue current PLAN;
    - human review: create a no-deadline ``plan_revision`` pending request.

    This function never modifies PLAN.json.
    """

    try:
        request = load_plan_revision_request(repository_path)
    except PlanRevisionRequestError as exc:
        return _block_invalid_request(
            state=state,
            task_directory=task_directory,
            message=str(exc),
        )

    if request is None:
        return PlanRevisionRuntimeResult(action="none")

    if has_stage_human_request:
        return _block_invalid_request(
            state=state,
            task_directory=task_directory,
            message=(
                "a development stage cannot submit both "
                "STAGE_RESULT.human_request and PLAN_REVISION_REQUEST.json"
            ),
        )

    try:
        current_plan = load_autonomous_plan(
            repository_path,
            expected_task_id=state.task_id,
        )
    except (FileNotFoundError, AutonomousPlanError) as exc:
        return _block_invalid_request(
            state=state,
            task_directory=task_directory,
            message=f"cannot load authoritative PLAN.json: {exc}",
        )

    screening = screen_plan_revision_request(
        current_plan,
        request,
        repository_path=repository_path,
    )

    if screening.decision == "rejected":
        reasons = "; ".join(screening.reasons)
        clear_plan_revision_request(repository_path)

        state.last_plan_error = (
            f"PLAN revision request {request.request_id} rejected: {reasons}"
        )
        save_autonomous_state(state, task_directory)

        return PlanRevisionRuntimeResult(
            action="rejected",
            request=request,
            screening=screening,
            message=reasons,
        )

    try:
        pending = _create_plan_revision_pending(
            state=state,
            task_directory=task_directory,
            request=request,
            screening=screening,
        )
    except (
        HumanInputLockAcquireError,
        PlanRevisionPendingConflictError,
        OSError,
    ) as exc:
        return _block_invalid_request(
            state=state,
            task_directory=task_directory,
            message=f"cannot create PLAN revision pending input: {exc}",
        )

    state.status = "waiting_input"
    state.pending_input_type = "plan_revision"
    state.handoff_ready = False
    state.failure_kind = None
    state.last_stage_result = "plan_revision_pending_input"
    state.last_plan_error = (
        f"PLAN revision request {request.request_id} awaits explicit review"
    )
    state.last_error = None
    save_autonomous_state(state, task_directory)

    return PlanRevisionRuntimeResult(
        action="human_review",
        request=request,
        screening=screening,
        pending=pending,
    )
