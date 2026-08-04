"""Tests for committed repair PLAN runtime routing."""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace
from typing import cast

import pytest

import long_agent_orchestrator.repair_runtime_routing as routing
from long_agent_orchestrator.autonomous_plan import (
    AutonomousPlanDocument,
    AutonomousPlanStage,
    save_autonomous_plan,
)
from long_agent_orchestrator.autonomous_state import (
    AutonomousState,
    load_autonomous_state,
)
from long_agent_orchestrator.repair_plan_application import (
    RepairPlanApplicationReconcileResult,
)
from long_agent_orchestrator.repair_runtime_routing import (
    RepairRuntimeRoutingContextError,
    route_committed_repair_plan,
)


def _repair_plan() -> AutonomousPlanDocument:
    return AutonomousPlanDocument(
        task_id="task-1",
        objective="Complete the task.",
        revision=2,
        stages=[
            AutonomousPlanStage(
                stage_id="stage-001",
                title="Initial implementation",
                objective="Implement the initial task.",
                acceptance_criteria=[
                    "Initial implementation works.",
                ],
                verification_commands=[
                    "pytest -q",
                ],
                status="completed",
                attempts=1,
                completed_stage_number=1,
                last_summary="Initial stage completed.",
            ),
            AutonomousPlanStage(
                stage_id="stage-002",
                title="Repair requirement",
                objective="Repair the blocking requirement.",
                dependencies=[
                    "stage-001",
                ],
                acceptance_criteria=[
                    "The blocking behavior is repaired.",
                ],
                verification_commands=[
                    "pytest -q",
                ],
                repair_for=[
                    "REQ-001",
                ],
            ),
        ],
    )


def _state(
    repository_path: Path,
) -> AutonomousState:
    return AutonomousState(
        task_id="task-1",
        repository_path=str(repository_path),
        task_description="repair routing test",
        base_commit="deadbeef",
        status="paused",
        handoff_ready=False,
        last_stage_result="plan_exhausted",
        plan_required=True,
        plan_path=str(
            repository_path
            / "docs"
            / "agent"
            / "PLAN.json"
        ),
        plan_revision=2,
        plan_stage_count=2,
        completed_plan_stages=1,
    )


def _application(
    plan: AutonomousPlanDocument,
    *,
    committed: bool = True,
) -> RepairPlanApplicationReconcileResult:
    return cast(
        RepairPlanApplicationReconcileResult,
        SimpleNamespace(
            transaction=SimpleNamespace(
                committed=committed,
                intent=SimpleNamespace(
                    repair_request_id="RRQ-000001",
                    task_id="task-1",
                    resulting_plan=plan,
                ),
            ),
        ),
    )


def _setup(
    tmp_path: Path,
) -> tuple[
    Path,
    Path,
    AutonomousPlanDocument,
    AutonomousState,
]:
    repository_path = (
        tmp_path
        / "repo"
    )
    task_directory = (
        tmp_path
        / "task"
    )

    repository_path.mkdir()
    task_directory.mkdir()

    plan = _repair_plan()

    save_autonomous_plan(
        repository_path,
        plan,
    )

    state = _state(
        repository_path
    )

    return (
        repository_path,
        task_directory,
        plan,
        state,
    )


def test_routes_fresh_committed_repair_plan_to_development(
    tmp_path: Path,
) -> None:
    (
        repository_path,
        task_directory,
        plan,
        state,
    ) = _setup(
        tmp_path
    )

    result = route_committed_repair_plan(
        repository_path=repository_path,
        task_directory=task_directory,
        state=state,
        application=_application(plan),
    )

    assert result.action == "routed"
    assert result.development_ready is True
    assert result.state is state
    assert result.repair_request_id == "RRQ-000001"
    assert result.plan_revision == 2

    assert state.status == "paused"
    assert state.handoff_ready is True
    assert state.last_stage_result == "stage_complete"
    assert state.current_plan_stage_id is None
    assert state.current_plan_stage_title is None
    assert state.pending_input_type == "stage_decision"
    assert state.failure_kind is None
    assert state.last_error is None
    assert state.last_plan_error is None

    persisted = load_autonomous_state(
        task_directory
    )

    assert persisted is not None
    assert persisted.status == "paused"
    assert persisted.handoff_ready is True
    assert (
        persisted.last_stage_result
        == "stage_complete"
    )
    assert (
        persisted.current_plan_stage_id
        is None
    )


def test_repeated_routing_is_idempotent(
    tmp_path: Path,
) -> None:
    (
        repository_path,
        task_directory,
        plan,
        state,
    ) = _setup(
        tmp_path
    )

    application = _application(
        plan
    )

    first = route_committed_repair_plan(
        repository_path=repository_path,
        task_directory=task_directory,
        state=state,
        application=application,
    )

    assert first.action == "routed"

    second = route_committed_repair_plan(
        repository_path=repository_path,
        task_directory=task_directory,
        state=state,
        application=application,
    )

    assert (
        second.action
        == "already_routed"
    )
    assert (
        second.development_ready
        is True
    )


def test_does_not_reset_development_progress(
    tmp_path: Path,
) -> None:
    (
        repository_path,
        task_directory,
        applied_plan,
        state,
    ) = _setup(
        tmp_path
    )

    progressed_plan = (
        applied_plan.model_copy(
            deep=True
        )
    )

    repair_stage = (
        progressed_plan.stages[1]
    )
    repair_stage.status = "in_progress"
    repair_stage.attempts = 1

    save_autonomous_plan(
        repository_path,
        progressed_plan,
    )

    state.current_plan_stage_id = (
        "stage-002"
    )
    state.current_plan_stage_title = (
        "Repair requirement"
    )
    state.handoff_ready = False

    before = state.model_dump(
        mode="json"
    )

    result = route_committed_repair_plan(
        repository_path=repository_path,
        task_directory=task_directory,
        state=state,
        application=_application(
            applied_plan
        ),
    )

    assert (
        result.action
        == "development_progressed"
    )
    assert (
        result.development_ready
        is False
    )
    assert (
        state.model_dump(
            mode="json"
        )
        == before
    )


def test_semantic_plan_drift_fails_closed(
    tmp_path: Path,
) -> None:
    (
        repository_path,
        task_directory,
        applied_plan,
        state,
    ) = _setup(
        tmp_path
    )

    drifted_plan = (
        applied_plan.model_copy(
            deep=True
        )
    )

    drifted_plan.stages[
        1
    ].title = "Different repair"

    save_autonomous_plan(
        repository_path,
        drifted_plan,
    )

    before = state.model_dump(
        mode="json"
    )

    with pytest.raises(
        RepairRuntimeRoutingContextError,
        match=(
            "differs semantically"
        ),
    ):
        route_committed_repair_plan(
            repository_path=repository_path,
            task_directory=task_directory,
            state=state,
            application=_application(
                applied_plan
            ),
        )

    assert (
        state.model_dump(
            mode="json"
        )
        == before
    )


def test_completed_historical_stage_runtime_tamper_fails_closed(
    tmp_path: Path,
) -> None:
    (
        repository_path,
        task_directory,
        applied_plan,
        state,
    ) = _setup(
        tmp_path
    )

    tampered_plan = (
        applied_plan.model_copy(
            deep=True
        )
    )

    tampered_plan.stages[
        0
    ].attempts = 2

    save_autonomous_plan(
        repository_path,
        tampered_plan,
    )

    with pytest.raises(
        RepairRuntimeRoutingContextError,
        match=(
            "historically completed"
        ),
    ):
        route_committed_repair_plan(
            repository_path=repository_path,
            task_directory=task_directory,
            state=state,
            application=_application(
                applied_plan
            ),
        )


def test_state_write_failure_does_not_mutate_caller(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    (
        repository_path,
        task_directory,
        plan,
        state,
    ) = _setup(
        tmp_path
    )

    before = state.model_dump(
        mode="json"
    )

    def fail_save(
        *_args: object,
        **_kwargs: object,
    ) -> None:
        raise OSError(
            "simulated state write failure"
        )

    monkeypatch.setattr(
        routing,
        "save_autonomous_state",
        fail_save,
    )

    with pytest.raises(
        RepairRuntimeRoutingContextError,
        match=(
            "cannot persist "
            "Development-ready"
        ),
    ):
        route_committed_repair_plan(
            repository_path=repository_path,
            task_directory=task_directory,
            state=state,
            application=_application(
                plan
            ),
        )

    assert (
        state.model_dump(
            mode="json"
        )
        == before
    )

    assert (
        load_autonomous_state(
            task_directory
        )
        is None
    )


def test_uncommitted_application_fails_closed(
    tmp_path: Path,
) -> None:
    (
        repository_path,
        task_directory,
        plan,
        state,
    ) = _setup(
        tmp_path
    )

    with pytest.raises(
        RepairRuntimeRoutingContextError,
        match=(
            "requires a committed"
        ),
    ):
        route_committed_repair_plan(
            repository_path=repository_path,
            task_directory=task_directory,
            state=state,
            application=_application(
                plan,
                committed=False,
            ),
        )


def test_active_model_call_fails_closed(
    tmp_path: Path,
) -> None:
    (
        repository_path,
        task_directory,
        plan,
        state,
    ) = _setup(
        tmp_path
    )

    state.active_call = True

    with pytest.raises(
        RepairRuntimeRoutingContextError,
        match="model call is active",
    ):
        route_committed_repair_plan(
            repository_path=repository_path,
            task_directory=task_directory,
            state=state,
            application=_application(
                plan
            ),
        )


def test_wrong_pre_route_stage_result_fails_closed(
    tmp_path: Path,
) -> None:
    (
        repository_path,
        task_directory,
        plan,
        state,
    ) = _setup(
        tmp_path
    )

    state.last_stage_result = (
        "verification_failed"
    )

    with pytest.raises(
        RepairRuntimeRoutingContextError,
        match=(
            "requires plan_exhausted"
        ),
    ):
        route_committed_repair_plan(
            repository_path=repository_path,
            task_directory=task_directory,
            state=state,
            application=_application(
                plan
            ),
        )
