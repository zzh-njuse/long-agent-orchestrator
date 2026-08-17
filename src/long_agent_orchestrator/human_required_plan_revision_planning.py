"""Read-only PLAN revision planning after explicit HUMAN_REQUIRED escalation.

This module does not resolve HUMAN_REQUIRED and does not mutate PLAN.json.

Authority boundary:

    HUMAN_REQUIRED(development_blocked)
        + explicit human diagnosis
        -> fresh read-only Planning invocation
        -> semantic CurrentStagePlanRevisionCandidate
        -> Controller-owned PlanRevisionRequest

Persistence, screening, human approval and PLAN application remain owned by
the existing PLAN revision runtime / resolution layers.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from uuid import uuid4

from pydantic import ValidationError

from long_agent_orchestrator.autonomous_invocation import (
    AutonomousInvocationRunResult,
    AutonomousInvocationService,
)
from long_agent_orchestrator.autonomous_plan import (
    AutonomousPlanDocument,
    AutonomousPlanError,
    AutonomousPlanStage,
    completed_plan_stage_count,
    get_plan_stage,
    load_autonomous_plan,
)
from long_agent_orchestrator.autonomous_state import (
    AutonomousState,
)
from long_agent_orchestrator.controller_lineage import (
    ERROR_FAMILY_MISSING_STRUCTURED_OUTPUT,
    ERROR_FAMILY_PROPOSAL_SCHEMA,
    ERROR_FAMILY_PROPOSAL_SEMANTIC,
    EVENT_CANONICALIZATION_SUCCEEDED,
    EVENT_PROPOSAL_REJECTED,
    append_controller_lineage_event,
    bound_error_detail,
    build_controller_lineage_event,
    canonical_protocol_digest,
    run_linkage_fields,
)
from long_agent_orchestrator.human_input import (
    load_pending_human_input,
)
from long_agent_orchestrator.plan_revision import (
    MAX_STAGE_REVISION_SLICES,
    CurrentStagePlanRevisionCandidate,
    PlanRevisionRequest,
    PlanRevisionRequestError,
    build_current_stage_plan_revision_request,
    current_stage_plan_revision_candidate_json_schema,
    load_plan_revision_request,
    non_final_suffix_renumber_error,
)
from long_agent_orchestrator.requirement_source_authority import (
    assert_active_requirement_sources_unchanged,
)

_READ_ONLY_PLANNING_TOOLS = (
    "Read",
    "Glob",
    "Grep",
)

RequestIdFactory = Callable[[], str]
UtcNow = Callable[[], datetime]


class HumanRequiredPlanRevisionPlanningError(
    RuntimeError
):
    """Base error for explicit HUMAN_REQUIRED PLAN revision planning."""


class HumanRequiredPlanRevisionContextError(
    HumanRequiredPlanRevisionPlanningError
):
    """Persisted state cannot safely enter revision planning."""


class HumanRequiredPlanRevisionInvocationError(
    HumanRequiredPlanRevisionPlanningError
):
    """The read-only planning model invocation failed."""


class HumanRequiredPlanRevisionProtocolError(
    HumanRequiredPlanRevisionPlanningError
):
    """The planner returned no valid bounded semantic candidate."""


@dataclass(
    frozen=True,
    slots=True,
)
class HumanRequiredPlanRevisionPlanningRunResult:
    """Successful read-only proposal generation."""

    state: AutonomousState
    current_plan: AutonomousPlanDocument
    current_stage: AutonomousPlanStage
    candidate: CurrentStagePlanRevisionCandidate
    request: PlanRevisionRequest
    invocation: AutonomousInvocationRunResult


def _default_request_id() -> str:
    return (
        "human-plan-revision-"
        + uuid4().hex
    )


def _utc_now() -> datetime:
    return datetime.now(UTC)


def _normalize_diagnosis(
    diagnosis: str,
) -> str:
    normalized = diagnosis.strip()

    if not normalized:
        raise HumanRequiredPlanRevisionContextError(
            "human diagnosis must not be blank"
        )

    return normalized


def _load_validated_context(
    *,
    state: AutonomousState,
    repository_path: Path,
    task_directory: Path,
) -> tuple[
    AutonomousPlanDocument,
    AutonomousPlanStage,
]:
    """Mechanically validate eligibility before any model invocation."""

    if state.status != "human_required":
        raise HumanRequiredPlanRevisionContextError(
            "PLAN revision planning requires "
            "status='human_required'"
        )

    if (
        state.human_required_reason
        != "development_blocked"
    ):
        raise HumanRequiredPlanRevisionContextError(
            "PLAN revision planning only supports "
            "HUMAN_REQUIRED(development_blocked)"
        )

    if not state.plan_required:
        raise HumanRequiredPlanRevisionContextError(
            "PLAN revision planning requires "
            "persistent PLAN mode"
        )

    if state.last_stage_result != "human_required":
        raise HumanRequiredPlanRevisionContextError(
            "HUMAN_REQUIRED state has inconsistent "
            "last_stage_result"
        )

    if state.stage_attempt_retry_pending:
        raise HumanRequiredPlanRevisionContextError(
            "an exhausted HUMAN_REQUIRED stage cannot "
            "retain a pending same-stage retry"
        )

    # Read-only authority check. The future Controller command will own the
    # durable fail-closed transition; this service merely guarantees that no
    # planning model is called after Requirement authority has drifted.
    assert_active_requirement_sources_unchanged(
        repository_path=repository_path,
        task_directory=task_directory,
    )

    try:
        pending = load_pending_human_input(
            task_directory
        )
    except (OSError, ValueError) as exc:
        raise HumanRequiredPlanRevisionContextError(
            "cannot inspect pending human input"
        ) from exc

    if pending is not None:
        raise HumanRequiredPlanRevisionContextError(
            "cannot propose a PLAN revision while "
            "human input is already pending"
        )

    try:
        existing_request = (
            load_plan_revision_request(
                repository_path
            )
        )
    except (
        OSError,
        PlanRevisionRequestError,
    ) as exc:
        raise HumanRequiredPlanRevisionContextError(
            "cannot inspect existing PLAN revision request"
        ) from exc

    if existing_request is not None:
        raise HumanRequiredPlanRevisionContextError(
            "cannot propose a PLAN revision while an "
            "unresolved PLAN_REVISION_REQUEST.json exists"
        )

    try:
        current_plan = load_autonomous_plan(
            repository_path,
            expected_task_id=state.task_id,
        )
    except (
        FileNotFoundError,
        AutonomousPlanError,
        ValueError,
    ) as exc:
        raise HumanRequiredPlanRevisionContextError(
            "cannot load authoritative PLAN.json"
        ) from exc

    if (
        state.plan_revision
        != current_plan.revision
    ):
        raise HumanRequiredPlanRevisionContextError(
            "PLAN/state revision mismatch: "
            f"state={state.plan_revision}, "
            f"PLAN={current_plan.revision}"
        )

    if (
        state.plan_stage_count
        != len(current_plan.stages)
    ):
        raise HumanRequiredPlanRevisionContextError(
            "PLAN/state stage-count mismatch"
        )

    if (
        state.completed_plan_stages
        != completed_plan_stage_count(
            current_plan
        )
    ):
        raise HumanRequiredPlanRevisionContextError(
            "PLAN/state completed-stage mismatch"
        )

    stage_id = (
        state.current_plan_stage_id
    )

    if stage_id is None:
        raise HumanRequiredPlanRevisionContextError(
            "development_blocked HUMAN_REQUIRED "
            "requires a current PLAN stage"
        )

    try:
        current_stage = get_plan_stage(
            current_plan,
            stage_id,
        )
    except AutonomousPlanError as exc:
        raise HumanRequiredPlanRevisionContextError(
            "current PLAN stage is missing"
        ) from exc

    if (
        state.current_plan_stage_title
        is not None
        and state.current_plan_stage_title
        != current_stage.title
    ):
        raise HumanRequiredPlanRevisionContextError(
            "PLAN/state current-stage title mismatch"
        )

    if current_stage.status != "in_progress":
        raise HumanRequiredPlanRevisionContextError(
            "development_blocked current stage must "
            "remain in_progress before revision"
        )

    if (
        current_stage.attempts
        != current_stage.max_attempts
    ):
        raise HumanRequiredPlanRevisionContextError(
            "development_blocked current stage must "
            "have an exactly exhausted attempt budget"
        )

    return (
        current_plan,
        current_stage,
    )


def build_human_required_plan_revision_prompt(
    *,
    state: AutonomousState,
    current_plan: AutonomousPlanDocument,
    current_stage: AutonomousPlanStage,
    diagnosis: str,
) -> str:
    """Build the bounded read-only planning prompt."""

    is_final_stage = (
        current_plan.stages[-1].stage_id
        == current_stage.stage_id
    )

    suffix_renumber_error = (
        None
        if is_final_stage
        else non_final_suffix_renumber_error(
            current_plan,
            current_stage.stage_id,
        )
    )

    if is_final_stage:
        availability = (
            "Multi-slice decomposition IS available here because the "
            "exhausted stage is the final PLAN stage; the Controller "
            "appends each continuation stage after it.\n"
        )
    elif suffix_renumber_error is None:
        availability = (
            "Multi-slice decomposition IS available here because every "
            "stage after the exhausted stage is still pristine pending "
            "work: the Controller mechanically inserts your continuation "
            "stages before that untouched suffix, renumbers the suffix, "
            "and preserves its semantics and dependency topology "
            "exactly.\n"
        )
    else:
        availability = (
            "Multi-slice decomposition is NOT available here because "
            f"the following suffix cannot be safely renumbered "
            f"({suffix_renumber_error}); propose exactly one "
            "replacement stage.\n"
        )

    slice_guidance = (
        "The top-level title/objective/acceptance_criteria/"
        "verification_commands fields are slice 1: they REPLACE the "
        "exhausted stage's semantics.\n"
        "\n"
        "When one replacement stage would still be too broad, you may "
        f"decompose it into up to {MAX_STAGE_REVISION_SLICES} bounded "
        "semantic slices total by filling continuation_slices: slice 1 "
        "replaces the exhausted stage and each continuation slice becomes "
        "a new continuation stage that the Controller inserts directly "
        "after it with mechanically assigned IDs and dependencies.\n"
        + availability
        + "\n"
    )

    return (
        "You are a read-only planning agent operating after an explicit "
        "HUMAN_REQUIRED(development_blocked) escalation.\n"
        "\n"
        "You are NOT a Development agent. Do not modify files, do not run "
        "commands, do not execute tests, and do not attempt to continue the "
        "failed Development session.\n"
        "\n"
        "Your only job is to propose replacement SEMANTICS for the currently "
        "exhausted PLAN stage. The Controller owns stage IDs, dependencies, "
        "repair metadata, runtime counters, request IDs, timestamps, PLAN "
        "revision numbers, persistence, approval and application.\n"
        "\n"
        "The human diagnosis is explicit guidance for the revision proposal. "
        "It is not permission to change the original Requirements or broaden "
        "the task.\n"
        "\n"
        "Read docs/agent/TASK.md and relevant repository files when needed. "
        "Use only the available read-only inspection tools.\n"
        "\n"
        "## HUMAN_REQUIRED\n"
        f"Reason: {state.human_required_reason}\n"
        f"Detail: {state.human_required_detail or '-'}\n"
        "\n"
        "## Human diagnosis\n"
        f"{diagnosis}\n"
        "\n"
        "## Exhausted current stage\n"
        f"Stage ID: {current_stage.stage_id}\n"
        f"Title: {current_stage.title}\n"
        f"Attempts: {current_stage.attempts}/"
        f"{current_stage.max_attempts}\n"
        f"Objective: {current_stage.objective}\n"
        "\n"
        "## Current authoritative PLAN\n"
        f"{current_plan.model_dump_json(indent=2)}\n"
        "\n"
        "## Bounded slice protocol\n"
        f"{slice_guidance}"
        "\n"
        "Return only the structured candidate requested by the supplied JSON "
        "schema.\n"
        "\n"
        "Rules:\n"
        "1. Change only the semantic definition of the exhausted current "
        "stage (optionally decomposed into bounded slices).\n"
        "2. Keep every slice bounded and independently verifiable.\n"
        "3. Do not propose changes to completed stages.\n"
        "4. Do not author stage IDs, dependencies, repair coverage, attempt "
        "budgets, or any runtime counters; the Controller assigns them "
        "mechanically.\n"
        f"5. Use at most {MAX_STAGE_REVISION_SLICES} slices total "
        "(slice 1 plus continuation_slices).\n"
        "6. Do not claim tests pass; specify verification commands that the "
        "Controller can run later.\n"
        "7. Do not rewrite original Requirements.\n"
        "8. Do not perform Development during this invocation.\n"
    )


@dataclass(
    frozen=True,
)
class HumanRequiredPlanRevisionPlanningService:
    """Produce one fresh read-only semantic PLAN revision proposal."""

    invocation: AutonomousInvocationService
    request_id_factory: RequestIdFactory = (
        _default_request_id
    )
    utc_now: UtcNow = _utc_now

    def run(
        self,
        *,
        state: AutonomousState,
        diagnosis: str,
        max_turns: int,
    ) -> HumanRequiredPlanRevisionPlanningRunResult:
        """Generate a candidate request without persisting or applying it."""

        normalized_diagnosis = (
            _normalize_diagnosis(
                diagnosis
            )
        )

        runtime = self.invocation.runtime
        repository_path = (
            runtime.repository_path
        )
        task_directory = (
            runtime.task_directory
        )

        (
            current_plan,
            current_stage,
        ) = _load_validated_context(
            state=state,
            repository_path=repository_path,
            task_directory=task_directory,
        )

        prompt = (
            build_human_required_plan_revision_prompt(
                state=state,
                current_plan=current_plan,
                current_stage=current_stage,
                diagnosis=normalized_diagnosis,
            )
        )

        invocation_result = (
            self.invocation.run(
                state=state,
                max_turns=max_turns,
                prompt=prompt,
                call_kind=(
                    "human_required_plan_revision_planning"
                ),
                resume_session_id=None,
                json_schema=(
                    current_stage_plan_revision_candidate_json_schema()
                ),
                permission_mode="default",
                allowed_tools=(
                    _READ_ONLY_PLANNING_TOOLS
                ),
                available_tools=(
                    _READ_ONLY_PLANNING_TOOLS
                ),
                safe_mode=False,
                additional_directories=None,
                include_environment_capabilities=False,
                working_directory=None,
                node_name=(
                    "human_required_plan_revision_planning"
                ),
                metadata={
                    "base_plan_revision": (
                        current_plan.revision
                    ),
                    "current_stage_id": (
                        current_stage.stage_id
                    ),
                    "current_stage_attempts": (
                        current_stage.attempts
                    ),
                    "current_stage_max_attempts": (
                        current_stage.max_attempts
                    ),
                    "human_required_reason": (
                        state.human_required_reason
                    ),
                },
            )
        )

        model_result = (
            invocation_result
            .outcome
            .result
        )

        def record_lineage(
            **event_fields: object,
        ) -> None:
            """Append the Controller-side lineage event for this run.

            Diagnostic only and fail-open: it never influences the
            planning outcome.  The compiled PlanRevisionRequest is not
            persisted by this boundary, so the event carries the
            existing ``request_id`` and a digest — the durable
            PLAN_REVISION_REQUEST.json / revision-history artifacts stay
            joinable through that identifier without duplicating any
            model output.
            """

            append_controller_lineage_event(
                task_directory,
                build_controller_lineage_event(
                    task_id=(state.task_id),
                    # Diagnostic-only access: tolerate result doubles
                    # without a log_path instead of affecting planning.
                    **run_linkage_fields(
                        getattr(
                            invocation_result.outcome,
                            "log_path",
                            None,
                        )
                    ),
                    node_name=(
                        "human_required_plan_revision_planning"
                    ),
                    call_kind=(
                        "human_required_plan_revision_planning"
                    ),
                    active_call_sequence=(
                        getattr(
                            state,
                            "active_call_sequence",
                            None,
                        )
                    ),
                    stage_id=(current_stage.stage_id),
                    plan_revision=(current_plan.revision),
                    proposal_type=(
                        "CurrentStagePlanRevisionCandidate"
                    ),
                    **event_fields,
                ),
            )

        if not model_result.success:
            reason = (
                model_result.terminal_reason
                or model_result.failure_kind
                or "unknown_failure"
            )

            raise (
                HumanRequiredPlanRevisionInvocationError(
                    "read-only PLAN revision planning "
                    "did not complete successfully: "
                    f"{reason}"
                )
            )

        structured_output = (
            model_result.structured_output
        )

        if structured_output is None:
            record_lineage(
                event_kind=(
                    EVENT_PROPOSAL_REJECTED
                ),
                error_family=(
                    ERROR_FAMILY_MISSING_STRUCTURED_OUTPUT
                ),
                error_detail=(
                    "PLAN revision planning completed "
                    "without structured_output"
                ),
            )

            raise (
                HumanRequiredPlanRevisionProtocolError(
                    "PLAN revision planning completed "
                    "without structured_output"
                )
            )

        try:
            candidate = (
                CurrentStagePlanRevisionCandidate
                .model_validate(
                    structured_output
                )
            )
        except ValidationError as exc:
            record_lineage(
                event_kind=(
                    EVENT_PROPOSAL_REJECTED
                ),
                error_family=(
                    ERROR_FAMILY_PROPOSAL_SCHEMA
                ),
                error_detail=(
                    bound_error_detail(
                        "planner returned an invalid "
                        "CurrentStagePlanRevisionCandidate"
                        f": {exc}"
                    )
                ),
            )

            raise (
                HumanRequiredPlanRevisionProtocolError(
                    "planner returned an invalid "
                    "CurrentStagePlanRevisionCandidate"
                )
            ) from exc

        try:
            request = (
                build_current_stage_plan_revision_request(
                    current_plan=current_plan,
                    requested_by_stage_id=(
                        current_stage.stage_id
                    ),
                    candidate=candidate,
                    request_id=(
                        self.request_id_factory()
                    ),
                    created_at=self.utc_now(),
                )
            )
        except (
            PlanRevisionRequestError,
            ValidationError,
            ValueError,
        ) as exc:
            record_lineage(
                event_kind=(
                    EVENT_PROPOSAL_REJECTED
                ),
                error_family=(
                    ERROR_FAMILY_PROPOSAL_SEMANTIC
                ),
                error_detail=(
                    bound_error_detail(
                        "planner candidate failed "
                        "Controller PLAN revision "
                        f"validation: {exc}"
                    )
                ),
            )

            raise (
                HumanRequiredPlanRevisionProtocolError(
                    "planner candidate failed "
                    "Controller PLAN revision validation"
                )
            ) from exc

        record_lineage(
            event_kind=(
                EVENT_CANONICALIZATION_SUCCEEDED
            ),
            canonical_protocol_type=(
                "PlanRevisionRequest"
            ),
            request_id=(request.request_id),
            canonical_digest=(
                canonical_protocol_digest(
                    request.model_dump(
                        mode="json"
                    )
                )
            ),
            proposed_plan_revision=(
                request
                .proposed_plan
                .revision
            ),
            change_types=(
                list(
                    request.change_types
                )
            ),
        )

        return (
            HumanRequiredPlanRevisionPlanningRunResult(
                state=invocation_result.state,
                current_plan=current_plan,
                current_stage=current_stage,
                candidate=candidate,
                request=request,
                invocation=invocation_result,
            )
        )
