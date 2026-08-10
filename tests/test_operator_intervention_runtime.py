"""Tests for Controller-side Operator Intervention activation."""

from __future__ import annotations

from pathlib import Path

import pytest

import long_agent_orchestrator.operator_intervention_runtime as runtime
from long_agent_orchestrator.autonomous_state import (
    AutonomousState,
    load_autonomous_state,
)
from long_agent_orchestrator.human_required_escalation import (
    enter_human_required,
)
from long_agent_orchestrator.operator_intervention import (
    create_operator_intervention_intent,
    make_operator_intervention_activation,
    operator_intervention_directory,
    persist_operator_intervention_activation,
)
from long_agent_orchestrator.operator_intervention_recovery import (
    OperatorRecoveryAnchor,
)
from long_agent_orchestrator.operator_intervention_runtime import (
    OperatorInterventionActivationError,
    activate_operator_intervention,
)


def _state(
    repository: Path,
    *,
    status: str = "paused",
    plan_required: bool = False,
) -> AutonomousState:
    return AutonomousState(
        task_id="task-1",
        repository_path=str(repository),
        task_description="test task",
        base_commit="abc123",
        status=status,
        plan_required=plan_required,
    )


def _fixed_anchor(
    monkeypatch: pytest.MonkeyPatch,
    *,
    kind: str,
    identities: dict[str, object] | None = None,
) -> None:
    monkeypatch.setattr(
        runtime,
        "resolve_operator_recovery_anchor",
        lambda **kwargs: OperatorRecoveryAnchor(
            kind=kind,
            identities=(
                {}
                if identities is None
                else identities
            ),
        ),
    )


def test_new_human_required_restores_original_workflow(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    repository = tmp_path / "repository"
    repository.mkdir()

    task = tmp_path / "task"
    task.mkdir()

    source = _state(
        repository,
        status="paused",
    )
    source.last_stage_result = "max_turns"

    human_required = enter_human_required(
        source,
        reason="human_decision_required",
        detail="review",
        at="hr-time",
    )

    _fixed_anchor(
        monkeypatch,
        kind="ordinary_resume",
        identities={
            "last_stage_result": "max_turns",
        },
    )

    result = (
        activate_operator_intervention(
            task_directory=task,
            state=human_required,
            repository_path=repository,
            operator_message=(
                "Continue from the durable "
                "workflow state."
            ),
        )
    )

    assert result.state.status == "paused"
    assert (
        result.state.last_stage_result
        == "max_turns"
    )
    assert (
        result.state.human_required_reason
        is None
    )
    assert (
        result.state
        .active_operator_intervention_id
        == "INT-000001"
    )

    persisted = load_autonomous_state(
        task
    )
    assert persisted is not None
    assert (
        persisted
        .active_operator_intervention_id
        == "INT-000001"
    )


def test_waiting_input_authority_is_restored(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    repository = tmp_path / "repository"
    repository.mkdir()

    task = tmp_path / "task"
    task.mkdir()

    source = _state(
        repository,
        status="waiting_input",
    )
    source.pending_input_type = (
        "requirement_verification"
    )
    source.pending_human_verification_cycle = 4

    human_required = enter_human_required(
        source,
        reason="human_decision_required",
        detail="review",
        at="hr-time",
    )

    _fixed_anchor(
        monkeypatch,
        kind="structured_human_input",
        identities={
            "pending_input_type": (
                "requirement_verification"
            ),
            "pending_human_verification_cycle": 4,
        },
    )

    result = (
        activate_operator_intervention(
            task_directory=task,
            state=human_required,
            repository_path=repository,
            operator_message="Continue.",
        )
    )

    assert (
        result.state.status
        == "waiting_input"
    )
    assert (
        result.state.pending_input_type
        == "requirement_verification"
    )
    assert (
        result.state
        .pending_human_verification_cycle
        == 4
    )


def test_legacy_completed_plan_restores_completion_audit(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    repository = tmp_path / "repository"
    repository.mkdir()

    task = tmp_path / "task"
    task.mkdir()

    state = _state(
        repository,
        status="human_required",
        plan_required=True,
    )
    state.last_stage_result = (
        "human_required"
    )
    state.human_required_reason = (
        "audit_protocol_failed"
    )
    state.human_required_at = "old-time"

    _fixed_anchor(
        monkeypatch,
        kind="completion_audit",
        identities={
            "plan_revision": 7,
        },
    )

    result = (
        activate_operator_intervention(
            task_directory=task,
            state=state,
            repository_path=repository,
            operator_message="Continue safely.",
        )
    )

    assert result.state.status == "paused"
    assert (
        result.state.last_stage_result
        == "plan_exhausted"
    )


def test_legacy_ambiguous_human_required_fails_closed(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    repository = tmp_path / "repository"
    repository.mkdir()

    task = tmp_path / "task"
    task.mkdir()

    state = _state(
        repository,
        status="human_required",
    )
    state.last_stage_result = (
        "human_required"
    )
    state.human_required_reason = (
        "development_blocked"
    )

    _fixed_anchor(
        monkeypatch,
        kind="development_stage",
        identities={
            "stage_id": "stage-004",
        },
    )

    with pytest.raises(
        OperatorInterventionActivationError,
        match="no preserved continuation",
    ):
        activate_operator_intervention(
            task_directory=task,
            state=state,
            repository_path=repository,
            operator_message="Continue.",
        )


def test_same_active_intervention_is_replay_safe(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    repository = tmp_path / "repository"
    repository.mkdir()

    task = tmp_path / "task"
    task.mkdir()

    state = _state(repository)

    _fixed_anchor(
        monkeypatch,
        kind="ordinary_resume",
    )

    first = (
        activate_operator_intervention(
            task_directory=task,
            state=state,
            repository_path=repository,
            operator_message="same guidance",
        )
    )

    persisted = load_autonomous_state(
        task
    )
    assert persisted is not None

    second = (
        activate_operator_intervention(
            task_directory=task,
            state=persisted,
            repository_path=repository,
            operator_message="same guidance",
        )
    )

    assert (
        second.intent.intervention_id
        == first.intent.intervention_id
    )
    assert (
        second.resumed_activation
        is True
    )


def test_new_guidance_supersedes_active_intervention(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    repository = tmp_path / "repository"
    repository.mkdir()

    task = tmp_path / "task"
    task.mkdir()

    state = _state(repository)

    _fixed_anchor(
        monkeypatch,
        kind="ordinary_resume",
    )

    first = activate_operator_intervention(
        task_directory=task,
        state=state,
        repository_path=repository,
        operator_message="first",
    )

    persisted = load_autonomous_state(
        task
    )
    assert persisted is not None

    second = activate_operator_intervention(
        task_directory=task,
        state=persisted,
        repository_path=repository,
        operator_message="different",
    )

    assert first.intent.intervention_id == "INT-000001"
    assert second.intent.intervention_id == "INT-000002"
    assert second.resumed_activation is False
    assert (
        second.state.active_operator_intervention_id
        == "INT-000002"
    )


def test_same_guidance_at_new_source_state_starts_new_epoch(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    repository = tmp_path / "repository"
    repository.mkdir()

    task = tmp_path / "task"
    task.mkdir()

    state = _state(repository)

    _fixed_anchor(
        monkeypatch,
        kind="ordinary_resume",
    )

    first = activate_operator_intervention(
        task_directory=task,
        state=state,
        repository_path=repository,
        operator_message="continue",
    )

    persisted = load_autonomous_state(
        task
    )
    assert persisted is not None

    # Simulate later workflow progress while the first INT remains
    # the current epoch authority.
    persisted.last_stage_result = "max_turns"

    second = activate_operator_intervention(
        task_directory=task,
        state=persisted,
        repository_path=repository,
        operator_message="continue",
    )

    assert first.intent.intervention_id == "INT-000001"
    assert second.intent.intervention_id == "INT-000002"
    assert second.resumed_activation is False


def test_stale_running_source_can_be_preserved_separately(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    repository = tmp_path / "repository"
    repository.mkdir()

    task = tmp_path / "task"
    task.mkdir()

    source = _state(
        repository,
        status="running",
    )
    source.active_call_pid = 12345

    normalized = source.model_copy(
        deep=True
    )
    normalized.status = "paused"
    normalized.active_call = False
    normalized.active_call_pid = None

    _fixed_anchor(
        monkeypatch,
        kind="ordinary_resume",
    )

    result = (
        activate_operator_intervention(
            task_directory=task,
            state=normalized,
            intent_source_state=source,
            repository_path=repository,
            operator_message="Continue.",
        )
    )

    assert (
        result.intent.source_status
        == "running"
    )
    assert (
        result.state.status
        == "paused"
    )


def test_completed_task_cannot_be_intervened(
    tmp_path: Path,
) -> None:
    repository = tmp_path / "repository"
    repository.mkdir()

    task = tmp_path / "task"
    task.mkdir()

    state = _state(
        repository,
        status="completed",
    )

    with pytest.raises(
        OperatorInterventionActivationError,
        match="terminal",
    ):
        activate_operator_intervention(
            task_directory=task,
            state=state,
            repository_path=repository,
            operator_message="Continue.",
        )


def test_new_intervention_persists_epoch_budget_baselines(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    repository = tmp_path / "repository"
    repository.mkdir()

    task = tmp_path / "task"
    task.mkdir()

    state = _state(repository)

    _fixed_anchor(
        monkeypatch,
        kind="ordinary_resume",
    )

    monkeypatch.setattr(
        runtime,
        "collect_operator_intervention_budget_baselines",
        lambda **kwargs: {
            "audit_protocol:4:phase_b": 3,
            "audit_repair_round": 2,
            "recovery:0": 1,
        },
    )

    result = (
        activate_operator_intervention(
            task_directory=task,
            state=state,
            repository_path=repository,
            operator_message="Continue.",
        )
    )

    assert (
        result.intent.budget_baselines[
            "audit_protocol:4:phase_b"
        ]
        == 3
    )

    assert (
        result.intent.budget_baselines[
            "audit_repair_round"
        ]
        == 2
    )



def test_superseding_intent_crash_reuses_pending_identity(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    repository = tmp_path / "repository"
    repository.mkdir()

    task = tmp_path / "task"
    task.mkdir()

    _fixed_anchor(
        monkeypatch,
        kind="ordinary_resume",
    )

    activate_operator_intervention(
        task_directory=task,
        state=_state(repository),
        repository_path=repository,
        operator_message="first",
    )

    persisted = load_autonomous_state(task)
    assert persisted is not None

    baselines = (
        runtime.collect_operator_intervention_budget_baselines(
            task_directory=task,
            repository_path=repository,
            state=persisted,
        )
    )

    pending = create_operator_intervention_intent(
        task_directory=task,
        state=persisted,
        operator_message="second",
        workflow_identities={
            "recovery_anchor_kind": "ordinary_resume",
        },
        budget_baselines=baselines,
        created_at="pending-intent",
    )

    assert pending.intervention_id == "INT-000002"

    # Simulates crash after INT-2 intent persistence but before
    # activation/state-pointer persistence.
    resumed = activate_operator_intervention(
        task_directory=task,
        state=persisted,
        repository_path=repository,
        operator_message="second",
    )

    assert (
        resumed.intent.intervention_id
        == "INT-000002"
    )
    assert resumed.resumed_activation is True
    assert (
        resumed.state.active_operator_intervention_id
        == "INT-000002"
    )


def test_superseding_activation_crash_reuses_pending_identity(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    repository = tmp_path / "repository"
    repository.mkdir()

    task = tmp_path / "task"
    task.mkdir()

    _fixed_anchor(
        monkeypatch,
        kind="ordinary_resume",
    )

    activate_operator_intervention(
        task_directory=task,
        state=_state(repository),
        repository_path=repository,
        operator_message="first",
    )

    persisted = load_autonomous_state(task)
    assert persisted is not None

    baselines = (
        runtime.collect_operator_intervention_budget_baselines(
            task_directory=task,
            repository_path=repository,
            state=persisted,
        )
    )

    pending = create_operator_intervention_intent(
        task_directory=task,
        state=persisted,
        operator_message="second",
        workflow_identities={
            "recovery_anchor_kind": "ordinary_resume",
        },
        budget_baselines=baselines,
        created_at="pending-intent",
    )

    activation = make_operator_intervention_activation(
        intent=pending,
        recovery_anchor="ordinary_resume",
        activated_at="pending-activation",
    )

    persist_operator_intervention_activation(
        task_directory=task,
        document=activation,
    )

    # Simulates crash after activation persistence but before state
    # moved from INT-1 to INT-2.
    resumed = activate_operator_intervention(
        task_directory=task,
        state=persisted,
        repository_path=repository,
        operator_message="second",
    )

    assert (
        resumed.intent.intervention_id
        == "INT-000002"
    )
    assert resumed.resumed_activation is True
    assert (
        resumed.state.active_operator_intervention_id
        == "INT-000002"
    )


def test_abandoned_identity_reservation_does_not_wedge_activation(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    repository = tmp_path / "repository"
    repository.mkdir()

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

    _fixed_anchor(
        monkeypatch,
        kind="ordinary_resume",
    )

    result = activate_operator_intervention(
        task_directory=task,
        state=_state(repository),
        repository_path=repository,
        operator_message="continue",
    )

    # INT-1 remains permanently burned.
    assert (
        result.intent.intervention_id
        == "INT-000002"
    )


def test_stale_pending_intent_with_different_anchor_is_not_reused(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    repository = tmp_path / "repository"
    repository.mkdir()

    task = tmp_path / "task"
    task.mkdir()

    state = _state(repository)

    create_operator_intervention_intent(
        task_directory=task,
        state=state,
        operator_message="continue",
        workflow_identities={
            "recovery_anchor_kind": "ordinary_resume",
        },
        budget_baselines={},
        created_at="stale-intent",
    )

    _fixed_anchor(
        monkeypatch,
        kind="stage_recovery",
        identities={
            "stage_count": 0,
        },
    )

    result = activate_operator_intervention(
        task_directory=task,
        state=state,
        repository_path=repository,
        operator_message="continue",
    )

    assert (
        result.intent.intervention_id
        == "INT-000002"
    )
    assert (
        result.recovery_anchor.kind
        == "stage_recovery"
    )
