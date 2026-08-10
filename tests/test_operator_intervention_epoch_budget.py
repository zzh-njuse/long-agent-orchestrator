"""Autonomy Epoch bounded-budget accounting tests."""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace

import pytest

import long_agent_orchestrator.operator_intervention_epoch_budget as epoch
from long_agent_orchestrator.audit_protocol_budget import (
    protocol_correction_record_path,
    record_phase_a_protocol_correction,
    record_phase_b_protocol_correction,
)
from long_agent_orchestrator.autonomous_state import (
    AutonomousState,
)
from long_agent_orchestrator.operator_intervention import (
    create_operator_intervention_intent,
    make_operator_intervention_activation,
    persist_operator_intervention_activation,
)
from long_agent_orchestrator.operator_intervention_epoch_budget import (
    AUDIT_REPAIR_ROUND_BUDGET_KEY,
    OperatorEpochBudgetError,
    audit_protocol_budget_key,
    collect_operator_intervention_budget_baselines,
    epoch_budget_usage,
    recovery_budget_key,
    stage_attempt_budget_key,
)


def _state(
    repository: Path,
    *,
    plan_required: bool = False,
) -> AutonomousState:
    return AutonomousState(
        task_id="task-1",
        repository_path=str(repository),
        task_description="test task",
        base_commit="abc123",
        status="paused",
        plan_required=plan_required,
    )


def _activate_with_baseline(
    *,
    task: Path,
    state: AutonomousState,
    baselines: dict[str, int],
) -> None:
    intent = (
        create_operator_intervention_intent(
            task_directory=task,
            state=state,
            operator_message="continue",
            budget_baselines=baselines,
            created_at="intent-time",
        )
    )

    activation = (
        make_operator_intervention_activation(
            intent=intent,
            recovery_anchor="ordinary_resume",
            activated_at="activation-time",
        )
    )

    persist_operator_intervention_activation(
        task_directory=task,
        document=activation,
    )

    state.active_operator_intervention_id = (
        intent.intervention_id
    )


def test_no_epoch_preserves_existing_cumulative_semantics(
    tmp_path: Path,
) -> None:
    repository = tmp_path / "repository"
    repository.mkdir()

    task = tmp_path / "task"
    task.mkdir()

    state = _state(repository)

    assert (
        epoch_budget_usage(
            task_directory=task,
            state=state,
            counter_name="counter",
            current_total=4,
        )
        == 4
    )


def test_active_epoch_subtracts_immutable_baseline(
    tmp_path: Path,
) -> None:
    repository = tmp_path / "repository"
    repository.mkdir()

    task = tmp_path / "task"
    task.mkdir()

    state = _state(repository)

    _activate_with_baseline(
        task=task,
        state=state,
        baselines={
            "counter": 3,
        },
    )

    assert (
        epoch_budget_usage(
            task_directory=task,
            state=state,
            counter_name="counter",
            current_total=5,
        )
        == 2
    )


def test_new_counter_scope_after_intervention_starts_at_zero(
    tmp_path: Path,
) -> None:
    repository = tmp_path / "repository"
    repository.mkdir()

    task = tmp_path / "task"
    task.mkdir()

    state = _state(repository)

    _activate_with_baseline(
        task=task,
        state=state,
        baselines={
            "existing": 7,
        },
    )

    assert (
        epoch_budget_usage(
            task_directory=task,
            state=state,
            counter_name="new-scope",
            current_total=2,
        )
        == 2
    )


def test_epoch_rejects_counter_moving_backwards(
    tmp_path: Path,
) -> None:
    repository = tmp_path / "repository"
    repository.mkdir()

    task = tmp_path / "task"
    task.mkdir()

    state = _state(repository)

    _activate_with_baseline(
        task=task,
        state=state,
        baselines={
            "counter": 5,
        },
    )

    with pytest.raises(
        OperatorEpochBudgetError
    ):
        epoch_budget_usage(
            task_directory=task,
            state=state,
            counter_name="counter",
            current_total=4,
        )


def test_collector_captures_protocol_corrections(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    repository = tmp_path / "repository"
    repository.mkdir()

    task = tmp_path / "task"
    task.mkdir()

    state = _state(repository)

    record_path = (
        protocol_correction_record_path(
            task,
            audit_cycle=4,
        )
    )
    record_path.parent.mkdir(
        parents=True,
        exist_ok=True,
    )

    record_phase_a_protocol_correction(
        task,
        audit_cycle=4,
        expected_task_id="task-1",
    )

    record_phase_b_protocol_correction(
        task,
        audit_cycle=4,
        expected_task_id="task-1",
    )
    record_phase_b_protocol_correction(
        task,
        audit_cycle=4,
        expected_task_id="task-1",
    )

    monkeypatch.setattr(
        epoch,
        "current_repair_round",
        lambda **kwargs: 0,
    )

    baselines = (
        collect_operator_intervention_budget_baselines(
            task_directory=task,
            repository_path=repository,
            state=state,
        )
    )

    assert baselines[
        audit_protocol_budget_key(
            audit_cycle=4,
            phase="phase_a",
        )
    ] == 1

    assert baselines[
        audit_protocol_budget_key(
            audit_cycle=4,
            phase="phase_b",
        )
    ] == 2

    assert baselines[
        audit_protocol_budget_key(
            audit_cycle=4,
            phase="audit_result",
        )
    ] == 0


def test_collector_captures_repair_and_recovery(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    repository = tmp_path / "repository"
    repository.mkdir()

    task = tmp_path / "task"
    task.mkdir()

    state = _state(repository)
    state.stage_count = 6
    state.recovery_attempted_stage = 6
    state.recovery_attempt_count = 2

    monkeypatch.setattr(
        epoch,
        "current_repair_round",
        lambda **kwargs: 3,
    )

    baselines = (
        collect_operator_intervention_budget_baselines(
            task_directory=task,
            repository_path=repository,
            state=state,
        )
    )

    assert (
        baselines[
            AUDIT_REPAIR_ROUND_BUDGET_KEY
        ]
        == 3
    )

    assert (
        baselines[
            recovery_budget_key(
                stage_count=6
            )
        ]
        == 2
    )


def test_collector_captures_every_existing_plan_stage(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    repository = tmp_path / "repository"
    repository.mkdir()

    task = tmp_path / "task"
    task.mkdir()

    state = _state(
        repository,
        plan_required=True,
    )
    state.plan_revision = 7

    fake_plan = SimpleNamespace(
        stages=[
            SimpleNamespace(
                stage_id="stage-001",
                attempts=3,
            ),
            SimpleNamespace(
                stage_id="stage-002",
                attempts=1,
            ),
            SimpleNamespace(
                stage_id="stage-003",
                attempts=0,
            ),
        ]
    )

    monkeypatch.setattr(
        epoch,
        "load_autonomous_plan",
        lambda *args, **kwargs: (
            fake_plan
        ),
    )

    monkeypatch.setattr(
        epoch,
        "current_repair_round",
        lambda **kwargs: 0,
    )

    baselines = (
        collect_operator_intervention_budget_baselines(
            task_directory=task,
            repository_path=repository,
            state=state,
        )
    )

    assert baselines[
        stage_attempt_budget_key(
            plan_revision=7,
            stage_id="stage-001",
        )
    ] == 3

    assert baselines[
        stage_attempt_budget_key(
            plan_revision=7,
            stage_id="stage-002",
        )
    ] == 1

    assert baselines[
        stage_attempt_budget_key(
            plan_revision=7,
            stage_id="stage-003",
        )
    ] == 0


def test_protocol_correction_without_epoch_uses_cumulative_total(
    tmp_path: Path,
) -> None:
    from long_agent_orchestrator.operator_intervention_epoch_budget import (
        protocol_correction_usage_in_epoch,
    )

    repository = tmp_path / "repository"
    repository.mkdir()

    task = tmp_path / "task"
    task.mkdir()

    state = _state(repository)

    assert (
        protocol_correction_usage_in_epoch(
            task_directory=task,
            state=state,
            audit_cycle=4,
            phase="phase_b",
            cumulative_total=3,
        )
        == 3
    )


def test_phase_b_epoch_reauthorizes_finite_correction_window(
    tmp_path: Path,
) -> None:
    from long_agent_orchestrator.operator_intervention_epoch_budget import (
        protocol_correction_usage_in_epoch,
    )

    repository = tmp_path / "repository"
    repository.mkdir()

    task = tmp_path / "task"
    task.mkdir()

    state = _state(repository)

    key = audit_protocol_budget_key(
        audit_cycle=4,
        phase="phase_b",
    )

    # Historical record already contains three durable rejection records.
    # The third record is the rejection that originally crossed a 2-repair
    # budget boundary. Human intervention preserves all three records.
    _activate_with_baseline(
        task=task,
        state=state,
        baselines={
            key: 3,
        },
    )

    first = (
        protocol_correction_usage_in_epoch(
            task_directory=task,
            state=state,
            audit_cycle=4,
            phase="phase_b",
            cumulative_total=4,
        )
    )
    second = (
        protocol_correction_usage_in_epoch(
            task_directory=task,
            state=state,
            audit_cycle=4,
            phase="phase_b",
            cumulative_total=5,
        )
    )
    exhausted = (
        protocol_correction_usage_in_epoch(
            task_directory=task,
            state=state,
            audit_cycle=4,
            phase="phase_b",
            cumulative_total=6,
        )
    )

    assert first == 1
    assert second == 2
    assert exhausted == 3

    # Existing max=2 semantics remain finite:
    # first and second are permitted correction attempts;
    # the next rejected candidate crosses the same hard boundary.
    assert first <= 2
    assert second <= 2
    assert exhausted > 2


def test_new_audit_cycle_inside_epoch_starts_from_zero_scope(
    tmp_path: Path,
) -> None:
    from long_agent_orchestrator.operator_intervention_epoch_budget import (
        protocol_correction_usage_in_epoch,
    )

    repository = tmp_path / "repository"
    repository.mkdir()

    task = tmp_path / "task"
    task.mkdir()

    state = _state(repository)

    _activate_with_baseline(
        task=task,
        state=state,
        baselines={
            audit_protocol_budget_key(
                audit_cycle=4,
                phase="phase_b",
            ): 3,
        },
    )

    # Cycle 5 did not exist when INT was activated.
    assert (
        protocol_correction_usage_in_epoch(
            task_directory=task,
            state=state,
            audit_cycle=5,
            phase="phase_b",
            cumulative_total=1,
        )
        == 1
    )


def test_audit_repair_epoch_reauthorizes_finite_window(
    tmp_path: Path,
) -> None:
    from long_agent_orchestrator.operator_intervention_epoch_budget import (
        audit_repair_usage_in_epoch,
    )

    repository = tmp_path / "repository"
    repository.mkdir()

    task = tmp_path / "task"
    task.mkdir()

    state = _state(repository)

    _activate_with_baseline(
        task=task,
        state=state,
        baselines={
            AUDIT_REPAIR_ROUND_BUDGET_KEY: 3,
        },
    )

    # Three historical repair rounds remain durable.
    assert (
        audit_repair_usage_in_epoch(
            task_directory=task,
            state=state,
            cumulative_total=3,
        )
        == 0
    )

    # Two new repair rounds are available in a max=2 epoch.
    assert (
        audit_repair_usage_in_epoch(
            task_directory=task,
            state=state,
            cumulative_total=4,
        )
        == 1
    )

    assert (
        audit_repair_usage_in_epoch(
            task_directory=task,
            state=state,
            cumulative_total=5,
        )
        == 2
    )


def test_recovery_epoch_uses_monotonic_history_across_local_reset(
    tmp_path: Path,
) -> None:
    from long_agent_orchestrator.operator_intervention_epoch_budget import (
        recovery_usage_in_epoch,
    )

    repository = tmp_path / "repository"
    repository.mkdir()

    task = tmp_path / "task"
    task.mkdir()

    state = _state(repository)
    state.stage_count = 4
    state.recovery_attempted_stage = 4
    state.recovery_attempt_count = 2
    state.recovery_attempt_totals_by_stage = {
        "4": 2,
    }

    _activate_with_baseline(
        task=task,
        state=state,
        baselines={
            recovery_budget_key(
                stage_count=4
            ): 2,
        },
    )

    assert (
        recovery_usage_in_epoch(
            task_directory=task,
            state=state,
        )
        == 0
    )

    # First post-intervention Recovery is durably historical.
    state.recovery_attempt_totals_by_stage["4"] = 3

    # Existing runtime may legitimately reset its local Recovery counter.
    state.recovery_attempted_stage = None
    state.recovery_attempt_count = 0

    # Epoch accounting must not move backwards with that local reset.
    assert (
        recovery_usage_in_epoch(
            task_directory=task,
            state=state,
        )
        == 1
    )


def test_recovery_history_uses_legacy_active_chain_as_floor(
    tmp_path: Path,
) -> None:
    from long_agent_orchestrator.operator_intervention_epoch_budget import (
        recovery_cumulative_total,
    )

    repository = tmp_path / "repository"
    repository.mkdir()

    state = _state(repository)
    state.stage_count = 8
    state.recovery_attempted_stage = 8
    state.recovery_attempt_count = 2

    # Old state has no monotonic history yet.
    assert state.recovery_attempt_totals_by_stage == {}

    assert (
        recovery_cumulative_total(
            state=state,
        )
        == 2
    )


def test_stage_attempt_epoch_preserves_history_and_renews_window(
    tmp_path: Path,
) -> None:
    from long_agent_orchestrator.operator_intervention_epoch_budget import (
        stage_attempt_usage_in_epoch,
    )

    repository = tmp_path / "repository"
    repository.mkdir()

    task = tmp_path / "task"
    task.mkdir()

    state = _state(repository)
    state.plan_revision = 4

    key = stage_attempt_budget_key(
        plan_revision=4,
        stage_id="stage-022",
    )

    _activate_with_baseline(
        task=task,
        state=state,
        baselines={
            key: 3,
        },
    )

    assert (
        stage_attempt_usage_in_epoch(
            task_directory=task,
            state=state,
            plan_revision=4,
            stage_id="stage-022",
            cumulative_total=3,
        )
        == 0
    )

    assert (
        stage_attempt_usage_in_epoch(
            task_directory=task,
            state=state,
            plan_revision=4,
            stage_id="stage-022",
            cumulative_total=4,
        )
        == 1
    )

    assert (
        stage_attempt_usage_in_epoch(
            task_directory=task,
            state=state,
            plan_revision=4,
            stage_id="stage-022",
            cumulative_total=6,
        )
        == 3
    )


def test_audit_repair_missing_active_epoch_baseline_fails_closed(
    tmp_path: Path,
) -> None:
    from long_agent_orchestrator.operator_intervention_epoch_budget import (
        OperatorEpochBudgetError,
        audit_repair_usage_in_epoch,
    )

    repository = tmp_path / "repository"
    repository.mkdir()

    task = tmp_path / "task"
    task.mkdir()

    state = _state(repository)

    _activate_with_baseline(
        task=task,
        state=state,
        baselines={
            "recovery:0": 0,
        },
    )

    with pytest.raises(
        OperatorEpochBudgetError,
        match="required Audit Repair baseline",
    ):
        audit_repair_usage_in_epoch(
            task_directory=task,
            state=state,
            cumulative_total=0,
        )
