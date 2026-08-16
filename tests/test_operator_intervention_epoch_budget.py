"""Autonomy Epoch bounded-budget accounting tests."""

from __future__ import annotations

from pathlib import Path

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


def test_collector_excludes_stage_development_attempts(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Stage Development attempts are not epoch-renewable authority.

    This test replaced ``test_collector_captures_every_existing_plan_
    stage``, which pinned the removed contract that an Autonomy Epoch
    baseline renews a logical PLAN stage's Development budget. That
    contract let ANY intervention — regardless of Recovery Anchor or
    operator intent — silently reopen an exhausted 3/3 stage and
    persist attempt 4 (live R2 INT-000016: stage-032 completed 4/3
    over an explicit "Do NOT run another Development attempt"
    instruction). PLAN ``attempts``/``max_attempts`` is a hard
    lifetime budget enforced by ``stage_attempt_budget``; the supported
    renewal path is an explicit human-approved PLAN revision.

    The collector therefore must not even snapshot stage-attempt
    baselines: renewable epoch authority covers only the protocol,
    repair, and recovery families.
    """

    repository = tmp_path / "repository"
    repository.mkdir()

    task = tmp_path / "task"
    task.mkdir()

    state = _state(
        repository,
        plan_required=True,
    )
    state.plan_revision = 7
    state.stage_count = 2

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

    assert not any(
        key.startswith("stage_attempt:")
        for key in baselines
    )

    # The legitimately renewable families are still snapshotted.
    assert (
        baselines[
            recovery_budget_key(
                stage_count=2
            )
        ]
        == 0
    )
    assert (
        baselines[
            AUDIT_REPAIR_ROUND_BUDGET_KEY
        ]
        == 0
    )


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


def test_stage_attempt_epoch_renewal_contract_retired(
    tmp_path: Path,
) -> None:
    """Stage Development attempts keep lifetime semantics under an INT.

    This test replaced ``test_stage_attempt_epoch_preserves_history_
    and_renews_window``, which pinned the removed contract that an
    active Autonomy Epoch subtracts a stage-attempt baseline so an
    exhausted 3/3 stage reads as 0/3. That arithmetic is exactly what
    let the live R2 INT-000016 epoch persist stage-032 as 4/3. The
    renewable-usage reader for stage attempts
    (``stage_attempt_usage_in_epoch``) no longer exists, and the
    Stage Attempt Controller compares PLAN ``attempts`` directly.

    What remains provable at this module's level: the generic epoch
    primitive still exists for the legitimately renewable families,
    while no stage-attempt reader does — and a legacy INT intent that
    still carries an inert ``stage_attempt:...`` baseline (older
    framework versions wrote them) cannot reintroduce the semantics,
    because enforcement never consults that key family. The
    end-to-end refusal is pinned by
    tests/test_stage_attempt_hard_budget_invariant.py.
    """

    from long_agent_orchestrator import (
        operator_intervention_epoch_budget,
    )

    repository = tmp_path / "repository"
    repository.mkdir()

    task = tmp_path / "task"
    task.mkdir()

    state = _state(repository)

    # A legacy intent keeps its immutable historical baselines,
    # including the retired stage-attempt key family.
    _activate_with_baseline(
        task=task,
        state=state,
        baselines={
            "stage_attempt:4:stage-022": 3,
            "recovery:7": 2,
        },
    )

    # The generic primitive still renews the legitimate families...
    assert (
        epoch_budget_usage(
            task_directory=task,
            state=state,
            counter_name="recovery:7",
            current_total=3,
        )
        == 1
    )

    # ...and no stage-attempt renewal reader exists anymore.
    assert not hasattr(
        operator_intervention_epoch_budget,
        "stage_attempt_usage_in_epoch",
    )
    assert not hasattr(
        operator_intervention_epoch_budget,
        "stage_attempt_budget_key",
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
