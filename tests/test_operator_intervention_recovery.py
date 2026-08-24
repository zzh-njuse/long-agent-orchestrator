"""Tests for workflow-neutral Operator Intervention Recovery Anchors."""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace

import pytest

import long_agent_orchestrator.operator_intervention_recovery as recovery
from long_agent_orchestrator.autonomous_state import (
    AutonomousState,
)
from long_agent_orchestrator.operator_intervention_recovery import (
    OperatorRecoveryResolutionError,
    authorize_operator_recovery_anchor_state,
    resolve_operator_recovery_anchor,
)


def _state(
    repository: Path,
    *,
    status: str = "paused",
    plan_required: bool = True,
) -> AutonomousState:
    return AutonomousState(
        task_id="task-1",
        repository_path=str(repository),
        task_description="test task",
        base_commit="abc123",
        status=status,
        plan_required=plan_required,
    )


def _stage(
    stage_id: str,
    status: str,
    *,
    attempts: int = 1,
) -> SimpleNamespace:
    return SimpleNamespace(
        stage_id=stage_id,
        status=status,
        attempts=attempts,
    )


def _install_plan(
    monkeypatch: pytest.MonkeyPatch,
    *,
    stages: list[SimpleNamespace],
    all_completed: bool,
    ready_stage: (
        SimpleNamespace
        | None
    ) = None,
) -> SimpleNamespace:
    plan = SimpleNamespace(
        stages=stages,
    )

    monkeypatch.setattr(
        recovery,
        "load_autonomous_plan",
        lambda *args, **kwargs: plan,
    )

    monkeypatch.setattr(
        recovery,
        "all_plan_stages_completed",
        lambda document: all_completed,
    )

    monkeypatch.setattr(
        recovery,
        "next_ready_plan_stage",
        lambda document: ready_stage,
    )

    def get_stage(
        document: SimpleNamespace,
        stage_id: str,
    ) -> SimpleNamespace:
        for stage in document.stages:
            if stage.stage_id == stage_id:
                return stage

        raise AssertionError(
            f"missing test stage {stage_id}"
        )

    monkeypatch.setattr(
        recovery,
        "get_plan_stage",
        get_stage,
    )

    return plan


def test_completed_task_cannot_be_revived(
    tmp_path: Path,
) -> None:
    repository = tmp_path / "repository"
    repository.mkdir()

    state = _state(
        repository,
        status="completed",
    )

    with pytest.raises(
        OperatorRecoveryResolutionError,
        match="terminal",
    ):
        resolve_operator_recovery_anchor(
            state=state,
            repository_path=repository,
        )


def test_running_requires_lock_level_stale_proof(
    tmp_path: Path,
) -> None:
    repository = tmp_path / "repository"
    repository.mkdir()

    state = _state(
        repository,
        status="running",
    )

    with pytest.raises(
        OperatorRecoveryResolutionError,
        match="stale",
    ):
        resolve_operator_recovery_anchor(
            state=state,
            repository_path=repository,
        )


def test_waiting_input_preserves_structured_authority(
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

    anchor = (
        resolve_operator_recovery_anchor(
            state=state,
            repository_path=repository,
        )
    )

    assert (
        anchor.kind
        == "structured_human_input"
    )
    assert (
        anchor.identities[
            "pending_input_type"
        ]
        == "requirement_verification"
    )
    assert (
        anchor.identities[
            "pending_human_verification_cycle"
        ]
        == 4
    )


@pytest.mark.parametrize(
    "source_status",
    [
        "paused",
        "blocked",
        "human_required",
    ],
)
def test_completed_plan_resolves_completion_audit(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    source_status: str,
) -> None:
    repository = tmp_path / "repository"
    repository.mkdir()

    state = _state(
        repository,
        status=source_status,
    )

    state.last_stage_result = (
        "human_required"
        if source_status
        == "human_required"
        else "something-else"
    )
    state.plan_revision = 7
    state.plan_stage_count = 22
    state.completed_plan_stages = 22

    _install_plan(
        monkeypatch,
        stages=[
            _stage(
                "stage-001",
                "completed",
            ),
            _stage(
                "stage-002",
                "completed",
            ),
        ],
        all_completed=True,
    )

    anchor = (
        resolve_operator_recovery_anchor(
            state=state,
            repository_path=repository,
        )
    )

    assert (
        anchor.kind
        == "completion_audit"
    )
    assert (
        anchor.identities[
            "plan_revision"
        ]
        == 7
    )


def test_in_progress_plan_stage_resolves_development(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    repository = tmp_path / "repository"
    repository.mkdir()

    state = _state(repository)
    state.current_plan_stage_id = (
        "stage-004"
    )
    state.plan_revision = 3

    current = _stage(
        "stage-004",
        "in_progress",
        attempts=2,
    )

    _install_plan(
        monkeypatch,
        stages=[current],
        all_completed=False,
    )

    anchor = (
        resolve_operator_recovery_anchor(
            state=state,
            repository_path=repository,
        )
    )

    assert (
        anchor.kind
        == "development_stage"
    )
    assert (
        anchor.identities[
            "stage_id"
        ]
        == "stage-004"
    )
    assert (
        anchor.identities[
            "stage_attempts"
        ]
        == 2
    )


def test_recovery_required_uses_same_durable_stage(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    repository = tmp_path / "repository"
    repository.mkdir()

    state = _state(
        repository,
        status="blocked",
    )
    state.current_plan_stage_id = (
        "stage-004"
    )
    state.recovery_required = True

    current = _stage(
        "stage-004",
        "in_progress",
    )

    _install_plan(
        monkeypatch,
        stages=[current],
        all_completed=False,
    )

    anchor = (
        resolve_operator_recovery_anchor(
            state=state,
            repository_path=repository,
        )
    )

    assert (
        anchor.kind
        == "stage_recovery"
    )
    assert (
        anchor.identities[
            "stage_id"
        ]
        == "stage-004"
    )


def test_ready_pending_stage_resolves_development(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    repository = tmp_path / "repository"
    repository.mkdir()

    state = _state(
        repository,
        status="blocked",
    )

    ready = _stage(
        "stage-005",
        "pending",
        attempts=0,
    )

    _install_plan(
        monkeypatch,
        stages=[ready],
        all_completed=False,
        ready_stage=ready,
    )

    anchor = (
        resolve_operator_recovery_anchor(
            state=state,
            repository_path=repository,
        )
    )

    assert (
        anchor.kind
        == "development_stage"
    )
    assert (
        anchor.identities[
            "stage_id"
        ]
        == "stage-005"
    )


def test_state_plan_stage_identity_mismatch_fails_closed(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    repository = tmp_path / "repository"
    repository.mkdir()

    state = _state(repository)
    state.current_plan_stage_id = (
        "stage-004"
    )

    current = _stage(
        "stage-004",
        "completed",
    )

    _install_plan(
        monkeypatch,
        stages=[current],
        all_completed=True,
    )

    with pytest.raises(
        OperatorRecoveryResolutionError,
        match="not in-progress",
    ):
        resolve_operator_recovery_anchor(
            state=state,
            repository_path=repository,
        )


def test_plan_in_progress_without_state_identity_fails_closed(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    repository = tmp_path / "repository"
    repository.mkdir()

    state = _state(repository)

    current = _stage(
        "stage-004",
        "in_progress",
    )

    _install_plan(
        monkeypatch,
        stages=[current],
        all_completed=False,
    )

    with pytest.raises(
        OperatorRecoveryResolutionError,
        match="no current stage identity",
    ):
        resolve_operator_recovery_anchor(
            state=state,
            repository_path=repository,
        )


def test_unfinished_plan_without_ready_work_fails_closed(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    repository = tmp_path / "repository"
    repository.mkdir()

    state = _state(
        repository,
        status="blocked",
    )

    _install_plan(
        monkeypatch,
        stages=[
            _stage(
                "stage-005",
                "pending",
            ),
        ],
        all_completed=False,
        ready_stage=None,
    )

    with pytest.raises(
        OperatorRecoveryResolutionError,
        match="no safe ready stage",
    ):
        resolve_operator_recovery_anchor(
            state=state,
            repository_path=repository,
        )


def test_non_plan_paused_state_uses_ordinary_resume(
    tmp_path: Path,
) -> None:
    repository = tmp_path / "repository"
    repository.mkdir()

    state = _state(
        repository,
        status="paused",
        plan_required=False,
    )
    state.last_stage_result = (
        "max_turns"
    )

    anchor = (
        resolve_operator_recovery_anchor(
            state=state,
            repository_path=repository,
        )
    )

    assert (
        anchor.kind
        == "ordinary_resume"
    )
    assert (
        anchor.identities[
            "last_stage_result"
        ]
        == "max_turns"
    )


def test_legacy_non_plan_human_required_fails_closed(
    tmp_path: Path,
) -> None:
    repository = tmp_path / "repository"
    repository.mkdir()

    state = _state(
        repository,
        status="human_required",
        plan_required=False,
    )
    state.last_stage_result = (
        "human_required"
    )

    with pytest.raises(
        OperatorRecoveryResolutionError,
        match="no durable continuation",
    ):
        resolve_operator_recovery_anchor(
            state=state,
            repository_path=repository,
        )


def test_preserved_human_required_uses_original_workflow(
    tmp_path: Path,
) -> None:
    repository = tmp_path / "repository"
    repository.mkdir()

    source = _state(
        repository,
        status="paused",
        plan_required=False,
    )
    source.last_stage_result = "max_turns"

    state = source.model_copy(
        deep=True
    )
    state.status = "human_required"
    state.last_stage_result = (
        "human_required"
    )
    state.human_required_reason = (
        "human_decision_required"
    )
    state.human_required_source_status = (
        "paused"
    )
    state.human_required_source_last_stage_result = (
        "max_turns"
    )
    state.human_required_source_handoff_ready = (
        False
    )
    state.human_required_source_pending_input_type = (
        "stage_decision"
    )

    anchor = (
        resolve_operator_recovery_anchor(
            state=state,
            repository_path=repository,
        )
    )

    assert (
        anchor.kind
        == "ordinary_resume"
    )
    assert (
        anchor.identities[
            "last_stage_result"
        ]
        == "max_turns"
    )


def test_preserved_human_required_waiting_input_is_structured(
    tmp_path: Path,
) -> None:
    repository = tmp_path / "repository"
    repository.mkdir()

    state = _state(
        repository,
        status="human_required",
        plan_required=False,
    )
    state.last_stage_result = (
        "human_required"
    )
    state.human_required_source_status = (
        "waiting_input"
    )
    state.human_required_source_pending_input_type = (
        "requirement_verification"
    )
    state.human_required_source_pending_human_verification_cycle = (
        4
    )

    anchor = (
        resolve_operator_recovery_anchor(
            state=state,
            repository_path=repository,
        )
    )

    assert (
        anchor.kind
        == "structured_human_input"
    )
    assert (
        anchor.identities[
            "pending_human_verification_cycle"
        ]
        == 4
    )


def test_verification_recovery_anchor_precedes_generic_stage_recovery(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    repository = tmp_path / "repository"
    repository.mkdir()
    state = _state(repository, status="human_required")
    state.plan_revision = 3
    state.current_plan_stage_id = "stage-004"
    state.recovery_required = True
    state.verification_recovery_required = True
    state.verification_recovery_episode_id = "VREC-" + "a" * 64
    current = _stage("stage-004", "in_progress", attempts=2)
    _install_plan(monkeypatch, stages=[current], all_completed=False)

    anchor = resolve_operator_recovery_anchor(
        state=state,
        repository_path=repository,
    )

    assert anchor.kind == "verification_recovery"
    assert anchor.identities["stage_id"] == "stage-004"
    assert anchor.identities["stage_attempts"] == 2
    assert (
        anchor.identities["verification_recovery_episode_id"]
        == state.verification_recovery_episode_id
    )


def test_authorizing_verification_recovery_does_not_reset_its_state(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    repository = tmp_path / "repository"
    repository.mkdir()
    state = _state(repository, status="human_required")
    state.current_plan_stage_id = "stage-004"
    state.verification_recovery_required = True
    state.verification_recovery_episode_id = "VREC-" + "b" * 64
    current = _stage("stage-004", "in_progress", attempts=2)
    _install_plan(monkeypatch, stages=[current], all_completed=False)
    anchor = resolve_operator_recovery_anchor(
        state=state,
        repository_path=repository,
    )

    assert authorize_operator_recovery_anchor_state(state=state, anchor=anchor) is state
    assert state.verification_recovery_required is True
    assert state.verification_recovery_episode_id == "VREC-" + "b" * 64
