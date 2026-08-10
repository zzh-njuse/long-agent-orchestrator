"""Tests for the task-level Operator Intervention ledger."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from long_agent_orchestrator.autonomous_state import (
    AutonomousState,
)
from long_agent_orchestrator.operator_intervention import (
    OperatorInterventionConflictError,
    OperatorInterventionIntegrityError,
    OperatorInterventionSchemaError,
    create_operator_intervention_intent,
    epoch_budget_used,
    list_operator_intervention_intents,
    load_operator_intervention_activation,
    load_operator_intervention_intent,
    make_operator_intervention_activation,
    make_operator_intervention_intent,
    next_operator_intervention_id,
    operator_intervention_activation_path,
    operator_intervention_directory,
    operator_intervention_intent_path,
    persist_operator_intervention_activation,
    persist_reserved_operator_intervention,
)


def _state(
    repository: Path,
    *,
    status: str = "human_required",
) -> AutonomousState:
    state = AutonomousState(
        task_id="task-1",
        repository_path=str(repository),
        task_description="test task",
        base_commit="abc123",
        status=status,
    )

    state.last_stage_result = (
        "human_required"
    )
    state.failure_kind = (
        "protocol"
    )
    state.human_required_reason = (
        "audit_protocol_failed"
    )
    state.human_required_detail = (
        "auditor produced invalid output"
    )
    state.human_required_at = (
        "2026-08-10T14:47:47+00:00"
    )

    return state


def test_create_persists_immutable_intent(
    tmp_path: Path,
) -> None:
    repository = (
        tmp_path / "repository"
    )
    repository.mkdir()

    task = tmp_path / "task"
    task.mkdir()

    message = (
        "  Preserve this message "
        "exactly.  \nSecond line.\n"
    )

    document = (
        create_operator_intervention_intent(
            task_directory=task,
            state=_state(repository),
            operator_message=message,
            workflow_identities={
                "audit_cycle": 4,
                "project_snapshot_id": (
                    "SNAP-000004"
                ),
            },
            budget_baselines={
                "phase_b_protocol_corrections": 3,
                "model_calls": 74,
            },
            created_at=(
                "2026-08-11T00:00:00+08:00"
            ),
        )
    )

    assert (
        document.intervention_id
        == "INT-000001"
    )
    assert (
        document.operator_message
        == message
    )
    assert (
        document.source_status
        == "human_required"
    )
    assert (
        document
        .source_human_required_reason
        == "audit_protocol_failed"
    )

    path = (
        operator_intervention_intent_path(
            task,
            "INT-000001",
        )
    )
    assert path.is_file()

    payload = json.loads(
        path.read_text(
            encoding="utf-8"
        )
    )

    assert (
        payload["operator_message"]
        == message
    )
    assert (
        payload[
            "workflow_identities"
        ][
            "audit_cycle"
        ]
        == 4
    )
    assert (
        payload[
            "budget_baselines"
        ][
            "phase_b_protocol_corrections"
        ]
        == 3
    )


def test_next_identity_is_task_global_and_monotonic(
    tmp_path: Path,
) -> None:
    repository = (
        tmp_path / "repository"
    )
    repository.mkdir()

    task = tmp_path / "task"
    task.mkdir()

    state = _state(repository)

    first = (
        create_operator_intervention_intent(
            task_directory=task,
            state=state,
            operator_message="first",
            created_at="t1",
        )
    )

    second = (
        create_operator_intervention_intent(
            task_directory=task,
            state=state,
            operator_message="second",
            created_at="t2",
        )
    )

    assert (
        first.intervention_id
        == "INT-000001"
    )
    assert (
        second.intervention_id
        == "INT-000002"
    )
    assert (
        next_operator_intervention_id(
            task
        )
        == "INT-000003"
    )


def test_reserved_persistence_is_idempotent(
    tmp_path: Path,
) -> None:
    repository = (
        tmp_path / "repository"
    )
    repository.mkdir()

    task = tmp_path / "task"
    task.mkdir()

    document = (
        make_operator_intervention_intent(
            state=_state(repository),
            intervention_id=(
                "INT-000001"
            ),
            operator_message="guidance",
            created_at="created",
        )
    )

    first = (
        persist_reserved_operator_intervention(
            task_directory=task,
            document=document,
        )
    )
    second = (
        persist_reserved_operator_intervention(
            task_directory=task,
            document=document,
        )
    )

    assert first == second
    assert (
        list_operator_intervention_intents(
            task,
            expected_task_id="task-1",
        )
        == (document,)
    )


def test_reserved_identity_conflict_fails_closed(
    tmp_path: Path,
) -> None:
    repository = (
        tmp_path / "repository"
    )
    repository.mkdir()

    task = tmp_path / "task"
    task.mkdir()

    first = (
        make_operator_intervention_intent(
            state=_state(repository),
            intervention_id=(
                "INT-000001"
            ),
            operator_message="first",
            created_at="same",
        )
    )

    second = (
        make_operator_intervention_intent(
            state=_state(repository),
            intervention_id=(
                "INT-000001"
            ),
            operator_message="different",
            created_at="same",
        )
    )

    persist_reserved_operator_intervention(
        task_directory=task,
        document=first,
    )

    with pytest.raises(
        OperatorInterventionConflictError
    ):
        persist_reserved_operator_intervention(
            task_directory=task,
            document=second,
        )


def test_blank_guidance_is_rejected_without_normalization(
    tmp_path: Path,
) -> None:
    repository = (
        tmp_path / "repository"
    )
    repository.mkdir()

    with pytest.raises(
        OperatorInterventionSchemaError
    ):
        make_operator_intervention_intent(
            state=_state(repository),
            intervention_id=(
                "INT-000001"
            ),
            operator_message=" \n\t ",
            created_at="created",
        )


def test_task_identity_mismatch_fails_closed(
    tmp_path: Path,
) -> None:
    repository = (
        tmp_path / "repository"
    )
    repository.mkdir()

    task = tmp_path / "task"
    task.mkdir()

    document = (
        create_operator_intervention_intent(
            task_directory=task,
            state=_state(repository),
            operator_message="message",
            created_at="created",
        )
    )

    with pytest.raises(
        OperatorInterventionIntegrityError,
        match="task_id mismatch",
    ):
        load_operator_intervention_intent(
            task,
            intervention_id=(
                document.intervention_id
            ),
            expected_task_id="other-task",
        )


def test_reserved_directory_without_intent_is_not_ignored(
    tmp_path: Path,
) -> None:
    task = tmp_path / "task"
    task.mkdir()

    (
        operator_intervention_directory(
            task,
            "INT-000001",
        )
    ).mkdir(
        parents=True
    )

    assert (
        next_operator_intervention_id(
            task
        )
        == "INT-000002"
    )

    with pytest.raises(
        OperatorInterventionIntegrityError,
        match="missing intent.json",
    ):
        list_operator_intervention_intents(
            task,
            expected_task_id="task-1",
        )


def test_malformed_persisted_intent_fails_closed(
    tmp_path: Path,
) -> None:
    task = tmp_path / "task"
    task.mkdir()

    path = (
        operator_intervention_intent_path(
            task,
            "INT-000001",
        )
    )
    path.parent.mkdir(
        parents=True
    )
    path.write_text(
        '{"task_id": "task-1"}\n',
        encoding="utf-8",
    )

    with pytest.raises(
        OperatorInterventionSchemaError
    ):
        load_operator_intervention_intent(
            task,
            intervention_id=(
                "INT-000001"
            ),
            expected_task_id="task-1",
        )


def test_budget_baseline_rejects_negative_or_bool(
    tmp_path: Path,
) -> None:
    repository = (
        tmp_path / "repository"
    )
    repository.mkdir()

    for invalid in (
        -1,
        True,
    ):
        with pytest.raises(
            OperatorInterventionSchemaError
        ):
            make_operator_intervention_intent(
                state=_state(repository),
                intervention_id=(
                    "INT-000001"
                ),
                operator_message="message",
                budget_baselines={
                    "counter": invalid,
                },
                created_at="created",
            )



def test_activation_is_immutable_and_idempotent(
    tmp_path: Path,
) -> None:
    repository = tmp_path / "repository"
    repository.mkdir()

    task = tmp_path / "task"
    task.mkdir()

    intent = (
        create_operator_intervention_intent(
            task_directory=task,
            state=_state(repository),
            operator_message="continue safely",
            budget_baselines={
                "protocol": 3,
            },
            created_at="intent-time",
        )
    )

    activation = (
        make_operator_intervention_activation(
            intent=intent,
            recovery_anchor=(
                "workflow-checkpoint"
            ),
            recovery_identities={
                "audit_cycle": 4,
            },
            activated_at="activation-time",
        )
    )

    first = (
        persist_operator_intervention_activation(
            task_directory=task,
            document=activation,
        )
    )

    second = (
        persist_operator_intervention_activation(
            task_directory=task,
            document=activation,
        )
    )

    assert first == second

    loaded = (
        load_operator_intervention_activation(
            task,
            intervention_id=(
                intent.intervention_id
            ),
            expected_task_id="task-1",
        )
    )

    assert loaded == activation
    assert (
        loaded.recovery_anchor
        == "workflow-checkpoint"
    )
    assert (
        operator_intervention_activation_path(
            task,
            "INT-000001",
        ).is_file()
    )


def test_conflicting_activation_fails_closed(
    tmp_path: Path,
) -> None:
    repository = tmp_path / "repository"
    repository.mkdir()

    task = tmp_path / "task"
    task.mkdir()

    intent = (
        create_operator_intervention_intent(
            task_directory=task,
            state=_state(repository),
            operator_message="guidance",
            created_at="intent-time",
        )
    )

    first = (
        make_operator_intervention_activation(
            intent=intent,
            recovery_anchor="anchor-a",
            activated_at="same-time",
        )
    )

    second = (
        make_operator_intervention_activation(
            intent=intent,
            recovery_anchor="anchor-b",
            activated_at="same-time",
        )
    )

    persist_operator_intervention_activation(
        task_directory=task,
        document=first,
    )

    with pytest.raises(
        OperatorInterventionConflictError
    ):
        persist_operator_intervention_activation(
            task_directory=task,
            document=second,
        )


def test_activation_requires_existing_intent(
    tmp_path: Path,
) -> None:
    repository = tmp_path / "repository"
    repository.mkdir()

    task = tmp_path / "task"
    task.mkdir()

    intent = (
        make_operator_intervention_intent(
            state=_state(repository),
            intervention_id="INT-000001",
            operator_message="guidance",
            created_at="intent-time",
        )
    )

    activation = (
        make_operator_intervention_activation(
            intent=intent,
            recovery_anchor="anchor",
            activated_at="activation-time",
        )
    )

    with pytest.raises(
        FileNotFoundError
    ):
        persist_operator_intervention_activation(
            task_directory=task,
            document=activation,
        )


def test_epoch_budget_usage_preserves_history(
    tmp_path: Path,
) -> None:
    repository = tmp_path / "repository"
    repository.mkdir()

    intent = (
        make_operator_intervention_intent(
            state=_state(repository),
            intervention_id="INT-000001",
            operator_message="guidance",
            budget_baselines={
                "phase_b_protocol": 3,
                "repair_round": 2,
            },
            created_at="intent-time",
        )
    )

    assert (
        epoch_budget_used(
            intent,
            counter_name="phase_b_protocol",
            current_total=3,
        )
        == 0
    )

    assert (
        epoch_budget_used(
            intent,
            counter_name="phase_b_protocol",
            current_total=5,
        )
        == 2
    )

    assert (
        intent.budget_baselines[
            "phase_b_protocol"
        ]
        == 3
    )


def test_epoch_budget_usage_rejects_backward_counter(
    tmp_path: Path,
) -> None:
    repository = tmp_path / "repository"
    repository.mkdir()

    intent = (
        make_operator_intervention_intent(
            state=_state(repository),
            intervention_id="INT-000001",
            operator_message="guidance",
            budget_baselines={
                "counter": 4,
            },
            created_at="intent-time",
        )
    )

    with pytest.raises(
        OperatorInterventionIntegrityError,
        match="moved backwards",
    ):
        epoch_budget_used(
            intent,
            counter_name="counter",
            current_total=3,
        )


def test_epoch_budget_usage_requires_declared_baseline(
    tmp_path: Path,
) -> None:
    repository = tmp_path / "repository"
    repository.mkdir()

    intent = (
        make_operator_intervention_intent(
            state=_state(repository),
            intervention_id="INT-000001",
            operator_message="guidance",
            created_at="intent-time",
        )
    )

    with pytest.raises(
        OperatorInterventionIntegrityError,
        match="no budget baseline",
    ):
        epoch_budget_used(
            intent,
            counter_name="unknown",
            current_total=0,
        )


def test_epoch_budget_usage_rejects_bool(
    tmp_path: Path,
) -> None:
    repository = tmp_path / "repository"
    repository.mkdir()

    intent = (
        make_operator_intervention_intent(
            state=_state(repository),
            intervention_id="INT-000001",
            operator_message="guidance",
            budget_baselines={
                "counter": 0,
            },
            created_at="intent-time",
        )
    )

    with pytest.raises(
        ValueError,
        match="non-negative numeric",
    ):
        epoch_budget_used(
            intent,
            counter_name="counter",
            current_total=True,
        )
