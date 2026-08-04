"""Route one committed repair PLAN back into ordinary Development execution.

The repair PLAN application transaction owns durable PLAN/state installation.

This module owns only the subsequent runtime handoff:

    committed repair PLAN
        -> ordinary Development-ready AutonomousState

It deliberately does not execute Development, modify PLAN.json, run Task Audit,
enforce repair-round limits, create human input, or grant TASK_COMPLETE.

A committed application may later be replayed after Development has already
advanced its PLAN runtime. Such replay must never reset Development progress.
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Literal

from long_agent_orchestrator.autonomous_plan import (
    AutonomousPlanDocument,
    AutonomousPlanError,
    AutonomousPlanStage,
    completed_plan_stage_count,
    load_autonomous_plan,
    next_ready_plan_stage,
)
from long_agent_orchestrator.autonomous_state import (
    AutonomousState,
    save_autonomous_state,
)
from long_agent_orchestrator.repair_plan_application import (
    RepairPlanApplicationReconcileResult,
)

RepairRuntimeRoutingAction = Literal[
    "routed",
    "already_routed",
    "development_progressed",
]


class RepairRuntimeRoutingError(
    RuntimeError
):
    """Base error for repair-to-Development runtime routing."""


class RepairRuntimeRoutingContextError(
    RepairRuntimeRoutingError
):
    """Committed repair state cannot be safely routed."""


@dataclass(
    frozen=True,
    slots=True,
)
class RepairRuntimeRoutingResult:
    """Result of one idempotent repair runtime routing attempt."""

    state: AutonomousState

    action: RepairRuntimeRoutingAction

    repair_request_id: str

    plan_revision: int

    @property
    def development_ready(
        self,
    ) -> bool:
        return self.action in {
            "routed",
            "already_routed",
        }


def _stage_semantics(
    stage: AutonomousPlanStage,
) -> tuple[
    object,
    ...,
]:
    return (
        stage.stage_id,
        stage.title,
        stage.objective,
        tuple(
            stage.dependencies
        ),
        tuple(
            stage.repair_for
        ),
        tuple(
            stage.acceptance_criteria
        ),
        tuple(
            stage.verification_commands
        ),
        stage.max_attempts,
    )


def _same_plan_semantics(
    left: AutonomousPlanDocument,
    right: AutonomousPlanDocument,
) -> bool:
    return (
        left.schema_version
        == right.schema_version
        and left.task_id
        == right.task_id
        and left.objective
        == right.objective
        and left.revision
        == right.revision
        and len(
            left.stages
        )
        == len(
            right.stages
        )
        and all(
            _stage_semantics(
                left_stage
            )
            == _stage_semantics(
                right_stage
            )
            for (
                left_stage,
                right_stage,
            ) in zip(
                left.stages,
                right.stages,
                strict=True,
            )
        )
    )


def _assert_no_completed_stage_regression(
    *,
    applied_plan: AutonomousPlanDocument,
    current_plan: AutonomousPlanDocument,
) -> None:
    for (
        applied_stage,
        current_stage,
    ) in zip(
        applied_plan.stages,
        current_plan.stages,
        strict=True,
    ):
        if (
            applied_stage.status
            != "completed"
        ):
            continue

        if (
            current_stage.status
            != "completed"
            or current_stage.attempts
            != applied_stage.attempts
            or (
                current_stage
                .completed_stage_number
                != applied_stage
                .completed_stage_number
            )
            or (
                current_stage.last_summary
                != applied_stage.last_summary
            )
        ):
            raise (
                RepairRuntimeRoutingContextError(
                    "Development runtime changed "
                    "historically completed PLAN "
                    f"stage {applied_stage.stage_id}"
                )
            )


def _state_plan_signature(
    state: AutonomousState,
) -> tuple[
    int,
    int,
    int,
]:
    return (
        state.plan_revision,
        state.plan_stage_count,
        state.completed_plan_stages,
    )


def _plan_signature(
    plan: AutonomousPlanDocument,
) -> tuple[
    int,
    int,
    int,
]:
    return (
        plan.revision,
        len(
            plan.stages
        ),
        completed_plan_stage_count(
            plan
        ),
    )


def _is_development_ready(
    state: AutonomousState,
) -> bool:
    return (
        state.status
        == "paused"
        and state.handoff_ready
        and state.last_stage_result
        == "stage_complete"
        and state.current_plan_stage_id
        is None
        and state.current_plan_stage_title
        is None
        and state.pending_input_type
        == "stage_decision"
        and state.failure_kind
        is None
        and state.last_error
        is None
    )


def _copy_routing_fields(
    *,
    target: AutonomousState,
    source: AutonomousState,
) -> None:
    target.status = (
        source.status
    )
    target.handoff_ready = (
        source.handoff_ready
    )
    target.last_stage_result = (
        source.last_stage_result
    )
    target.current_plan_stage_id = (
        source.current_plan_stage_id
    )
    target.current_plan_stage_title = (
        source.current_plan_stage_title
    )
    target.pending_input_type = (
        source.pending_input_type
    )
    target.failure_kind = (
        source.failure_kind
    )
    target.last_error = (
        source.last_error
    )
    target.last_plan_error = (
        source.last_plan_error
    )
    target.updated_at = (
        source.updated_at
    )


def route_committed_repair_plan(
    *,
    repository_path: Path,
    task_directory: Path,
    state: AutonomousState,
    application: (
        RepairPlanApplicationReconcileResult
    ),
) -> RepairRuntimeRoutingResult:
    """Idempotently hand one committed repair PLAN to Development routing.

    The surrounding task-level Controller lock is expected to be held.

    If Development has already changed runtime fields in the committed repair
    PLAN, this function returns ``development_progressed`` without mutating
    AutonomousState.
    """

    transaction = (
        application.transaction
    )

    if not transaction.committed:
        raise RepairRuntimeRoutingContextError(
            "repair runtime routing requires "
            "a committed PLAN application"
        )

    intent = transaction.intent

    if (
        intent.task_id
        != state.task_id
    ):
        raise RepairRuntimeRoutingContextError(
            "repair PLAN application task "
            "does not match AutonomousState"
        )

    if not state.plan_required:
        raise RepairRuntimeRoutingContextError(
            "repair runtime routing requires "
            "persistent PLAN mode"
        )

    if state.active_call:
        raise RepairRuntimeRoutingContextError(
            "repair runtime routing cannot "
            "run while a model call is active"
        )

    try:
        current_plan = (
            load_autonomous_plan(
                repository_path,
                expected_task_id=(
                    state.task_id
                ),
            )
        )
    except (
        FileNotFoundError,
        AutonomousPlanError,
        ValueError,
    ) as exc:
        raise (
            RepairRuntimeRoutingContextError(
                "cannot load authoritative "
                f"repair PLAN: {exc}"
            )
        ) from exc

    applied_plan = (
        intent.resulting_plan
    )

    if (
        current_plan
        != applied_plan
    ):
        if not _same_plan_semantics(
            current_plan,
            applied_plan,
        ):
            raise RepairRuntimeRoutingContextError(
                "authoritative PLAN differs "
                "semantically from the committed "
                "repair PLAN"
            )

        _assert_no_completed_stage_regression(
            applied_plan=(
                applied_plan
            ),
            current_plan=(
                current_plan
            ),
        )

        if (
            completed_plan_stage_count(
                current_plan
            )
            < completed_plan_stage_count(
                applied_plan
            )
        ):
            raise RepairRuntimeRoutingContextError(
                "authoritative PLAN regressed "
                "below committed repair progress"
            )

        return RepairRuntimeRoutingResult(
            state=state,
            action=(
                "development_progressed"
            ),
            repair_request_id=(
                intent.repair_request_id
            ),
            plan_revision=(
                current_plan.revision
            ),
        )

    if (
        _state_plan_signature(
            state
        )
        != _plan_signature(
            applied_plan
        )
    ):
        raise RepairRuntimeRoutingContextError(
            "AutonomousState PLAN progress "
            "does not match committed repair PLAN"
        )

    if (
        state.current_plan_stage_id
        is not None
        or state.current_plan_stage_title
        is not None
    ):
        raise RepairRuntimeRoutingContextError(
            "repair PLAN cannot be routed "
            "while a PLAN stage is active"
        )

    if (
        state.status
        != "paused"
    ):
        raise RepairRuntimeRoutingContextError(
            "fresh repair PLAN routing "
            "requires paused AutonomousState"
        )

    if (
        state.pending_input_type
        != "stage_decision"
    ):
        raise RepairRuntimeRoutingContextError(
            "repair PLAN routing found "
            "an unresolved non-stage input type"
        )

    if (
        state.last_stage_result
        not in {
            "plan_exhausted",
            "stage_complete",
        }
    ):
        raise RepairRuntimeRoutingContextError(
            "repair PLAN routing requires "
            "plan_exhausted or an already-routed "
            "stage_complete state"
        )

    if (
        next_ready_plan_stage(
            applied_plan
        )
        is None
    ):
        raise RepairRuntimeRoutingContextError(
            "committed repair PLAN has no "
            "dependency-ready pending stage"
        )

    if _is_development_ready(
        state
    ):
        return RepairRuntimeRoutingResult(
            state=state,
            action="already_routed",
            repair_request_id=(
                intent.repair_request_id
            ),
            plan_revision=(
                applied_plan.revision
            ),
        )

    routed_state = (
        state.model_copy(
            deep=True
        )
    )

    routed_state.status = "paused"
    routed_state.handoff_ready = True
    routed_state.last_stage_result = (
        "stage_complete"
    )
    routed_state.current_plan_stage_id = (
        None
    )
    routed_state.current_plan_stage_title = (
        None
    )
    routed_state.pending_input_type = (
        "stage_decision"
    )
    routed_state.failure_kind = None
    routed_state.last_error = None
    routed_state.last_plan_error = None

    try:
        save_autonomous_state(
            routed_state,
            task_directory,
        )
    except OSError as exc:
        raise (
            RepairRuntimeRoutingContextError(
                "cannot persist "
                "Development-ready repair "
                f"runtime state: {exc}"
            )
        ) from exc

    # Preserve in-memory atomicity: mutate the caller only after the durable
    # AutonomousState write succeeds.
    _copy_routing_fields(
        target=state,
        source=routed_state,
    )

    return RepairRuntimeRoutingResult(
        state=state,
        action="routed",
        repair_request_id=(
            intent.repair_request_id
        ),
        plan_revision=(
            applied_plan.revision
        ),
    )
