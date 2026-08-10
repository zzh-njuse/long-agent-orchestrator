"""Operator Intervention continuity across HUMAN_REQUIRED."""

from pathlib import Path

from long_agent_orchestrator.autonomous_state import (
    AutonomousState,
)
from long_agent_orchestrator.human_required_escalation import (
    enter_human_required,
)


def _state(
    repository: Path,
    *,
    status: str = "paused",
) -> AutonomousState:
    return AutonomousState(
        task_id="task-1",
        repository_path=str(repository),
        task_description="test task",
        base_commit="abc123",
        status=status,
    )


def test_human_required_preserves_source_workflow(
    tmp_path: Path,
) -> None:
    repository = tmp_path / "repository"
    repository.mkdir()

    state = _state(repository)
    state.last_stage_result = "max_turns"
    state.handoff_ready = False
    state.pending_input_type = "stage_decision"

    escalated = enter_human_required(
        state,
        reason="human_decision_required",
        detail="operator review required",
        at="hr-time",
    )

    assert escalated.status == "human_required"
    assert escalated.last_stage_result == "human_required"

    assert (
        escalated.human_required_source_status
        == "paused"
    )
    assert (
        escalated.human_required_source_last_stage_result
        == "max_turns"
    )
    assert (
        escalated.human_required_source_handoff_ready
        is False
    )
    assert (
        escalated.human_required_source_pending_input_type
        == "stage_decision"
    )


def test_human_required_preserves_waiting_input_identity(
    tmp_path: Path,
) -> None:
    repository = tmp_path / "repository"
    repository.mkdir()

    state = _state(
        repository,
        status="waiting_input",
    )
    state.pending_input_type = (
        "requirement_verification"
    )
    state.pending_human_verification_cycle = 4

    escalated = enter_human_required(
        state,
        reason="human_decision_required",
        detail="review required",
        at="hr-time",
    )

    # Active HUMAN_REQUIRED pending-input semantics are still cleared.
    assert (
        escalated.pending_input_type
        == "stage_decision"
    )
    assert (
        escalated.pending_human_verification_cycle
        is None
    )

    # But historical workflow authority remains available to an
    # explicit later Operator Intervention.
    assert (
        escalated.human_required_source_status
        == "waiting_input"
    )
    assert (
        escalated.human_required_source_pending_input_type
        == "requirement_verification"
    )
    assert (
        escalated
        .human_required_source_pending_human_verification_cycle
        == 4
    )


def test_reescalation_does_not_overwrite_original_source(
    tmp_path: Path,
) -> None:
    repository = tmp_path / "repository"
    repository.mkdir()

    state = _state(
        repository,
        status="blocked",
    )
    state.last_stage_result = (
        "api_retry_exhausted"
    )
    state.handoff_ready = True

    first = enter_human_required(
        state,
        reason="human_decision_required",
        detail="first escalation",
        at="first-time",
    )

    second = enter_human_required(
        first,
        reason="audit_protocol_failed",
        detail="second escalation",
        at="second-time",
    )

    assert (
        second.human_required_source_status
        == "blocked"
    )
    assert (
        second.human_required_source_last_stage_result
        == "api_retry_exhausted"
    )
    assert (
        second.human_required_source_handoff_ready
        is True
    )


def test_existing_state_without_new_fields_remains_compatible(
    tmp_path: Path,
) -> None:
    repository = tmp_path / "repository"
    repository.mkdir()

    state = _state(repository)

    payload = state.model_dump(
        mode="json"
    )

    for key in (
        "human_required_source_status",
        "human_required_source_last_stage_result",
        "human_required_source_handoff_ready",
        "human_required_source_pending_input_type",
        "human_required_source_pending_human_verification_cycle",
    ):
        payload.pop(key)

    restored = AutonomousState.model_validate(
        payload
    )

    assert (
        restored.human_required_source_status
        is None
    )
    assert (
        restored.human_required_source_last_stage_result
        is None
    )


def test_human_required_terminates_active_autonomy_epoch(
    tmp_path: Path,
) -> None:
    repository = tmp_path / "repository"
    repository.mkdir()

    state = _state(repository)
    state.active_operator_intervention_id = (
        "INT-000007"
    )

    escalated = enter_human_required(
        state,
        reason="human_decision_required",
        detail="new human authority required",
        at="hr-time",
    )

    assert (
        escalated.active_operator_intervention_id
        is None
    )

    # The workflow continuation is still preserved independently.
    assert (
        escalated.human_required_source_status
        == "paused"
    )
