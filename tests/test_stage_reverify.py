from pathlib import Path
from unittest.mock import patch

import pytest

from long_agent_orchestrator.autonomous_plan import (
    AutonomousPlanStage,
)
from long_agent_orchestrator.autonomous_state import (
    AutonomousState,
)
from long_agent_orchestrator.cli import (
    _build_retry_failure_context,
    _normalize_human_diagnosis,
    _run_reverify_current_stage_once,
    build_parser,
)
from long_agent_orchestrator.verification import (
    VerificationCommandResult,
    VerificationRunResult,
    save_verification_result,
)


def _state(repository: Path) -> AutonomousState:
    state = AutonomousState(
        task_id="stage-reverify",
        repository_path=str(repository),
        task_description="Test stage re-verification.",
        base_commit="abc123",
        plan_required=True,
        plan_revision=1,
        plan_stage_count=2,
        completed_plan_stages=1,
        current_plan_stage_id="stage-002",
        current_plan_stage_title="Retry stage",
        stage_count=1,
    )
    state.status = "paused"
    state.last_stage_result = (
        "finalizer_stage_acceptance_incomplete"
    )
    state.last_error = (
        "Playwright current-stage acceptance check failed."
    )
    return state


def _stage() -> AutonomousPlanStage:
    return AutonomousPlanStage(
        stage_id="stage-002",
        title="Retry stage",
        objective="Finish the current stage.",
        dependencies=["stage-001"],
        acceptance_criteria=["All checks pass."],
        verification_commands=["npm test"],
        status="in_progress",
        attempts=1,
        max_attempts=3,
    )


def _write_failed_verification(
    task_directory: Path,
    repository: Path,
) -> None:
    result = VerificationRunResult(
        schema_version=1,
        stage_id="stage-002",
        repository_path=str(repository),
        started_at="2026-08-01T00:00:00+00:00",
        completed_at="2026-08-01T00:01:00+00:00",
        status="failed",
        passed=False,
        commands=(
            VerificationCommandResult(
                command="npm test",
                executed_command="npm test",
                status="failed",
                exit_code=1,
                stdout="41 passed, 1 failed",
                stderr=".drag-ghost was not visible",
                duration_seconds=1.0,
            ),
        ),
        error=None,
    )
    save_verification_result(
        task_directory,
        result,
    )


def test_resume_parser_accepts_reverify_and_human_diagnosis() -> None:
    args = build_parser().parse_args(
        [
            "autonomous-resume",
            "--task-id",
            "retry-task",
            "--reverify-current-stage",
            "--human-diagnosis",
            "Check the selector.",
        ]
    )

    assert args.reverify_current_stage is True
    assert args.human_diagnosis == "Check the selector."


def test_blank_human_diagnosis_is_rejected() -> None:
    with pytest.raises(
        ValueError,
        match="must not be blank",
    ):
        _normalize_human_diagnosis("   ")


def test_retry_context_contains_authoritative_failure_and_human_hint(
    tmp_path: Path,
) -> None:
    repository = tmp_path / "repo"
    repository.mkdir()
    task_directory = tmp_path / "task"

    state = _state(repository)
    _write_failed_verification(
        task_directory,
        repository,
    )

    context = _build_retry_failure_context(
        state=state,
        task_directory=task_directory,
        expected_stage_id="stage-002",
        human_diagnosis=(
            "The implementation may use a different selector."
        ),
    )

    assert "Previous Stage Failure Context" in context
    assert "finalizer_stage_acceptance_incomplete" in context
    assert "Playwright current-stage acceptance" in context
    assert "Authoritative External Verification" in context
    assert "Overall passed: False" in context
    assert "41 passed, 1 failed" in context
    assert ".drag-ghost was not visible" in context
    assert "Optional Human Diagnosis (NON-AUTHORITATIVE)" in context
    assert "may use a different selector" in context
    assert "Verify this diagnosis yourself" in context


def test_reverify_runs_verifier_before_finalizer_without_development(
    tmp_path: Path,
) -> None:
    repository = tmp_path / "repo"
    repository.mkdir()
    task_directory = tmp_path / "task"
    state = _state(repository)
    stage = _stage()

    calls: list[str] = []

    def fake_prepare(**_kwargs: object) -> None:
        calls.append("snapshot")

    def fake_record(**_kwargs: object) -> None:
        calls.append("verify")

    class FakeRecoveryService:
        def finalize_current_plan_stage_once(
            self,
            **kwargs: object,
        ):
            calls.append("finalize")
            assert (
                "Development Claude step was intentionally skipped"
                in str(kwargs["interruption_context"])
            )
            return state, None

    with (
        patch(
            "long_agent_orchestrator.cli._load_current_plan_stage",
            return_value=stage,
        ),
        patch(
            "long_agent_orchestrator.cli._prepare_stage",
            side_effect=fake_prepare,
        ),
        patch(
            "long_agent_orchestrator.cli."
            "_record_external_stage_verification",
            side_effect=fake_record,
        ),
        patch(
            "long_agent_orchestrator.cli._create_recovery_service",
            return_value=FakeRecoveryService(),
        ),
    ):
        returned_state, document = (
            _run_reverify_current_stage_once(
                state=state,
                task_directory=task_directory,
                repository_path=repository,
                claude_executable="fake-claude",
                max_turns=20,
                human_diagnosis="Check selector naming.",
            )
        )

    assert returned_state is state
    assert document is None
    assert calls == ["snapshot", "verify", "finalize"]


def test_reverify_accepts_handoff_invalid(
    tmp_path: Path,
) -> None:
    repository = tmp_path / "repo"
    repository.mkdir()
    task_directory = tmp_path / "task"

    state = _state(repository)
    state.last_stage_result = "handoff_invalid"
    state.last_error = (
        "snapshot_missing: Stage snapshot not found; "
        "cannot validate handoff."
    )
    stage = _stage()

    calls: list[str] = []

    class FakeRecoveryService:
        def finalize_current_plan_stage_once(
            self,
            **_kwargs: object,
        ):
            calls.append("finalize")
            return state, None

    with (
        patch(
            "long_agent_orchestrator.cli._load_current_plan_stage",
            return_value=stage,
        ),
        patch(
            "long_agent_orchestrator.cli._prepare_stage",
            side_effect=lambda **_kwargs: calls.append("snapshot"),
        ),
        patch(
            "long_agent_orchestrator.cli."
            "_record_external_stage_verification",
            side_effect=lambda **_kwargs: calls.append("verify"),
        ),
        patch(
            "long_agent_orchestrator.cli._create_recovery_service",
            return_value=FakeRecoveryService(),
        ),
    ):
        returned_state, document = (
            _run_reverify_current_stage_once(
                state=state,
                task_directory=task_directory,
                repository_path=repository,
                claude_executable="fake-claude",
                max_turns=20,
                human_diagnosis=None,
            )
        )

    assert returned_state is state
    assert document is None
    assert calls == [
        "snapshot",
        "verify",
        "finalize",
    ]


def test_reverify_rejects_non_failed_stage(
    tmp_path: Path,
) -> None:
    repository = tmp_path / "repo"
    repository.mkdir()
    state = _state(repository)
    state.last_stage_result = "stage_complete"

    with pytest.raises(
        ValueError,
        match="only valid after",
    ):
        _run_reverify_current_stage_once(
            state=state,
            task_directory=tmp_path / "task",
            repository_path=repository,
            claude_executable="fake-claude",
            max_turns=20,
            human_diagnosis=None,
        )
