"""Controller publication for explicit HUMAN_REQUIRED PLAN revision proposals.

This layer owns the narrow authority transition:

    in-memory validated PlanRevisionRequest
        -> durable PLAN_REVISION_REQUEST.json
        -> existing PLAN revision screening/runtime
        -> waiting_input(plan_revision)

It does not invoke a model and does not approve or apply a PLAN revision.
"""

from __future__ import annotations

from pathlib import Path

from long_agent_orchestrator.autonomous_state import (
    AutonomousState,
)
from long_agent_orchestrator.human_input import (
    load_pending_human_input,
)
from long_agent_orchestrator.plan_revision import (
    PlanRevisionRequest,
    PlanRevisionRequestError,
    load_plan_revision_request,
    save_plan_revision_request,
)
from long_agent_orchestrator.plan_revision_runtime import (
    PlanRevisionRuntimeResult,
    process_plan_revision_request,
)
from long_agent_orchestrator.requirement_source_authority import (
    enforce_requirement_source_authority,
)


class HumanRequiredPlanRevisionPublicationError(
    RuntimeError
):
    """The Controller cannot safely publish the proposed revision."""


def _validate_publication_context(
    *,
    state: AutonomousState,
    request: PlanRevisionRequest,
) -> None:
    """Validate the macro-state/request binding before repository writes."""

    if state.status != "human_required":
        raise HumanRequiredPlanRevisionPublicationError(
            "PLAN revision publication requires "
            "status='human_required'"
        )

    if (
        state.human_required_reason
        != "development_blocked"
    ):
        raise HumanRequiredPlanRevisionPublicationError(
            "PLAN revision publication only supports "
            "HUMAN_REQUIRED(development_blocked)"
        )

    if state.last_stage_result != "human_required":
        raise HumanRequiredPlanRevisionPublicationError(
            "HUMAN_REQUIRED state has inconsistent "
            "last_stage_result"
        )

    if not state.plan_required:
        raise HumanRequiredPlanRevisionPublicationError(
            "PLAN revision publication requires "
            "persistent PLAN mode"
        )

    if state.active_call:
        raise HumanRequiredPlanRevisionPublicationError(
            "cannot publish a PLAN revision while "
            "a model call is active"
        )

    if request.task_id != state.task_id:
        raise HumanRequiredPlanRevisionPublicationError(
            "PLAN revision request task_id does not "
            "match autonomous state"
        )

    if request.base_revision != state.plan_revision:
        raise HumanRequiredPlanRevisionPublicationError(
            "PLAN revision request base_revision does "
            "not match autonomous state"
        )

    if (
        request.requested_by_stage_id
        != state.current_plan_stage_id
    ):
        raise HumanRequiredPlanRevisionPublicationError(
            "PLAN revision request must target the "
            "current exhausted PLAN stage"
        )


def _validate_existing_pending(
    *,
    state: AutonomousState,
    task_directory: Path,
    request: PlanRevisionRequest,
) -> None:
    """Reject unrelated pending input while allowing crash-safe replay."""

    pending = load_pending_human_input(
        task_directory
    )

    if pending is None:
        return

    if (
        pending.task_id == state.task_id
        and pending.request_id
        == request.request_id
        and pending.input_type
        == "plan_revision"
    ):
        # This can occur if the pending artifact was persisted immediately
        # before a process crash but the corresponding state save did not
        # complete. Existing PLAN revision runtime is idempotent for this
        # exact request, so publication may continue.
        return

    raise HumanRequiredPlanRevisionPublicationError(
        "cannot publish PLAN revision while another "
        "human input request is unresolved"
    )


def _ensure_request_published(
    *,
    repository_path: Path,
    request: PlanRevisionRequest,
) -> None:
    """Persist once; identical residue is replay-safe, conflicts fail closed."""

    try:
        existing = load_plan_revision_request(
            repository_path
        )
    except PlanRevisionRequestError as exc:
        raise HumanRequiredPlanRevisionPublicationError(
            "existing PLAN revision request is invalid"
        ) from exc

    if existing is None:
        save_plan_revision_request(
            repository_path,
            request,
        )
        return

    if existing == request:
        # Crash/replay after request persistence but before state transition.
        return

    raise HumanRequiredPlanRevisionPublicationError(
        "a different unresolved PLAN revision request "
        "already exists; refusing to overwrite it"
    )


def _adopt_fail_closed_state(
    *,
    state: AutonomousState,
    fail_closed: AutonomousState,
) -> None:
    """Keep the caller's live state aligned with durable authority failure.

    Requirement authority enforcement returns a fail-closed state object and
    persists it. Publication callers continue to own one live AutonomousState
    instance, so mirror that authoritative state in place before returning.
    """

    if fail_closed is state:
        return

    for field_name in AutonomousState.model_fields:
        setattr(
            state,
            field_name,
            getattr(
                fail_closed,
                field_name,
            ),
        )


def publish_human_required_plan_revision_request(
    *,
    state: AutonomousState,
    task_directory: Path,
    repository_path: Path,
    request: PlanRevisionRequest,
) -> PlanRevisionRuntimeResult:
    """Publish one explicit-human PLAN proposal through existing Controller logic.

    No approval or PLAN application occurs here. A successful ordinary result
    is ``human_review`` and leaves the task at ``waiting_input(plan_revision)``.
    """

    _validate_publication_context(
        state=state,
        request=request,
    )

    # Publication is a Controller continuation boundary. Re-check Requirement
    # authority after the Planning invocation so drift that occurred while the
    # model was reading cannot be reduced to a transient exception. The
    # existing authority guard durably maps source drift to
    # HUMAN_REQUIRED(requirement_revision_required) and authority corruption
    # to blocked(requirement_revision_invalid).
    authority_failure = enforce_requirement_source_authority(
        state,
        task_directory,
        repository_path=repository_path,
    )

    if authority_failure is not None:
        _adopt_fail_closed_state(
            state=state,
            fail_closed=authority_failure,
        )

        # "blocked" describes this publication operation: no revision request
        # may be published. The AutonomousState remains authoritative for the
        # macro result and may itself be HUMAN_REQUIRED or blocked.
        return PlanRevisionRuntimeResult(
            action="blocked",
            message=(
                "Requirement source authority rejected "
                "PLAN revision publication"
            ),
        )

    _validate_existing_pending(
        state=state,
        task_directory=task_directory,
        request=request,
    )

    _ensure_request_published(
        repository_path=repository_path,
        request=request,
    )

    return process_plan_revision_request(
        state=state,
        task_directory=task_directory,
        repository_path=repository_path,
        has_stage_human_request=False,
    )
