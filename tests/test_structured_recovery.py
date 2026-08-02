import json
from pathlib import Path
from types import SimpleNamespace
from typing import Any

from long_agent_orchestrator.autonomous_plan import (
    AutonomousPlanStage,
)
from long_agent_orchestrator.autonomous_recovery import (
    RecoveryService,
    can_attempt_recovery,
)
from long_agent_orchestrator.autonomous_runtime import (
    AutonomousInvocationContext,
)
from long_agent_orchestrator.autonomous_state import (
    AutonomousState,
)
from long_agent_orchestrator.finalizer_result import (
    validate_finalizer_result_document,
)
from long_agent_orchestrator.handoff_docs import (
    HandoffValidationResult,
)
from long_agent_orchestrator.stage_result import (
    StageResultDocument,
    VerificationResult,
)
from long_agent_orchestrator.stage_runner import (
    NO_MARKER_RESULT,
    STAGE_COMPLETE_RESULT,
    StageResult,
)
from long_agent_orchestrator.structured_finalizer import (
    StructuredFinalizerRunResult,
)


def _state(repository: Path) -> AutonomousState:
    state = AutonomousState(
        task_id="structured-recovery",
        repository_path=str(repository),
        task_description="Test structured recovery.",
        base_commit="abc123",
        plan_required=True,
        plan_revision=1,
        plan_stage_count=2,
        completed_plan_stages=1,
        current_plan_stage_id="stage-002",
        current_plan_stage_title="Final stage",
        stage_count=1,
    )
    state.last_stage_result = "max_turns"
    return state


def _stage() -> AutonomousPlanStage:
    return AutonomousPlanStage(
        stage_id="stage-002",
        title="Final stage",
        objective="Finish the planned implementation.",
        dependencies=["stage-001"],
        acceptance_criteria=["External checks pass."],
        verification_commands=["uv run pytest -q"],
        status="in_progress",
        attempts=1,
        max_attempts=3,
    )


def _stage_document() -> StageResultDocument:
    return StageResultDocument(
        schema_version=1,
        stage_number=2,
        outcome="stage_complete",
        summary="Structured recovery completed.",
        verification=VerificationResult(
            passed=True,
            commands=["uv run pytest -q"],
        ),
        human_request=None,
    )


def _write_verification(
    task_directory: Path,
    *,
    stage_id: str = "stage-002",
    passed: bool = True,
) -> None:
    task_directory.mkdir(
        parents=True,
        exist_ok=True,
    )
    (
        task_directory / "verification-result.json"
    ).write_text(
        json.dumps(
            {
                "schema_version": 1,
                "stage_id": stage_id,
                "repository_path": "/tmp/repository",
                "started_at": (
                    "2026-07-31T08:00:00+00:00"
                ),
                "completed_at": (
                    "2026-07-31T08:05:00+00:00"
                ),
                "status": (
                    "passed" if passed else "failed"
                ),
                "passed": passed,
                "commands": [
                    {
                        "planned_command": (
                            "uv run pytest -q"
                        ),
                        "executed_command": (
                            "uv run pytest -q"
                        ),
                        "status": (
                            "passed"
                            if passed
                            else "failed"
                        ),
                        "exit_code": 0 if passed else 1,
                        "stdout_tail": (
                            "tests passed" if passed else ""
                        ),
                        "stderr_tail": (
                            "" if passed else "failure"
                        ),
                        "duration_seconds": 1.0,
                    }
                ],
                "error": None,
            }
        ),
        encoding="utf-8",
    )


class _LegacyStageExecution:
    def run(self, **_kwargs: object) -> Any:
        raise AssertionError(
            "legacy finalizer path must not run"
        )


class _StructuredFinalizer:
    def __init__(self) -> None:
        self.calls: list[dict[str, object]] = []

    def run(
        self,
        **kwargs: object,
    ) -> StructuredFinalizerRunResult:
        self.calls.append(kwargs)

        state = kwargs["state"]
        assert isinstance(state, AutonomousState)

        state.segment_count += 1
        state.stage_count += 1
        state.handoff_ready = True
        state.last_stage_result = "stage_complete"
        state.last_finalizer_session_id = "structured-session"

        outcome = SimpleNamespace(
            result=SimpleNamespace(
                terminal_reason="completed",
                subtype="success",
            )
        )

        return SimpleNamespace(
            state=state,
            stage_result=STAGE_COMPLETE_RESULT,
            stage_document=_stage_document(),
            finalizer_document=None,
            outcome=outcome,
        )


def _service(
    *,
    repository: Path,
    task_directory: Path,
    structured: _StructuredFinalizer,
    current_stage: AutonomousPlanStage | None,
) -> RecoveryService:
    runtime = AutonomousInvocationContext(
        task_directory=task_directory,
        repository_path=repository,
        claude_executable="fake-claude",
    )

    def apply_progress(
        state: AutonomousState,
        _repository: Path,
        _task_directory: Path,
        result: StageResult,
        _document: StageResultDocument | None,
    ) -> StageResult:
        state.last_stage_result = result.kind
        state.handoff_ready = True
        return result

    return RecoveryService(
        runtime=runtime,
        stage_execution=_LegacyStageExecution(),  # type: ignore[arg-type]
        load_current_plan_stage=(
            lambda _state, _repository: current_stage
        ),
        validate_stage_handoff=(
            lambda _repository, _task, result: (
                result,
                HandoffValidationResult(
                    passed=True,
                    errors=[],
                ),
            )
        ),
        format_validation_errors=lambda _result: "",
        apply_plan_progress=apply_progress,
        finalizer_max_turns=8,
        structured_finalizer=structured,  # type: ignore[arg-type]
        utc_now_iso=(
            lambda: "2026-07-31T08:06:00+00:00"
        ),
    )


def test_persistent_recovery_uses_structured_finalizer(
    tmp_path: Path,
) -> None:
    repository = tmp_path / "repository"
    task_directory = tmp_path / "task"
    repository.mkdir()
    _write_verification(task_directory)

    structured = _StructuredFinalizer()
    state = _state(repository)

    recovered, document = _service(
        repository=repository,
        task_directory=task_directory,
        structured=structured,
        current_stage=_stage(),
    ).recover_stage_once(
        state=state,
        max_turns=20,
    )

    assert document is not None
    assert len(structured.calls) == 1

    call = structured.calls[0]
    assert call["max_turns"] == 8
    assert call["all_plan_stages_completed"] is True
    assert call["updated_at"] == (
        "2026-07-31T08:06:00+00:00"
    )

    assert recovered.stage_count == 2
    assert recovered.handoff_ready is True
    assert recovered.last_stage_result == "stage_complete"
    assert recovered.recovery_required is False
    assert recovered.recovery_attempt_count == 0


def test_invalid_plan_pauses_without_calling_finalizer(
    tmp_path: Path,
) -> None:
    repository = tmp_path / "repository"
    task_directory = tmp_path / "task"
    repository.mkdir()
    task_directory.mkdir()

    structured = _StructuredFinalizer()
    state = _state(repository)

    recovered, document = _service(
        repository=repository,
        task_directory=task_directory,
        structured=structured,
        current_stage=None,
    ).recover_stage_once(
        state=state,
        max_turns=20,
    )

    assert document is None
    assert structured.calls == []
    assert recovered.status == "paused"
    assert recovered.handoff_ready is False
    assert recovered.last_stage_result == "plan_invalid"
    assert "missing or invalid" in (
        recovered.last_plan_error or ""
    )


def test_verification_binding_mismatch_pauses_before_finalizer(
    tmp_path: Path,
) -> None:
    repository = tmp_path / "repository"
    task_directory = tmp_path / "task"
    repository.mkdir()
    _write_verification(
        task_directory,
        stage_id="stage-001",
    )

    structured = _StructuredFinalizer()
    state = _state(repository)

    recovered, document = _service(
        repository=repository,
        task_directory=task_directory,
        structured=structured,
        current_stage=_stage(),
    ).recover_stage_once(
        state=state,
        max_turns=20,
    )

    assert document is None
    assert structured.calls == []
    assert recovered.status == "paused"
    assert recovered.failure_kind == "verification_invalid"
    assert recovered.last_stage_result == "verification_invalid"
    assert "stage_id mismatch" in (
        recovered.last_error or ""
    )


def test_plan_invalid_is_not_recoverable() -> None:
    state = AutonomousState(
        task_id="plan-invalid",
        repository_path="/tmp/repository",
        task_description="Invalid plan.",
        base_commit="abc123",
        plan_required=True,
    )
    state.last_stage_result = "plan_invalid"

    assert (
        can_attempt_recovery(
            state=state,
            stage_result=NO_MARKER_RESULT,
            allow_incomplete_result=True,
        )
        is False
    )



def test_finalizer_stage_acceptance_incomplete_does_not_accept_plan_stage(
    tmp_path: Path,
) -> None:
    repository = tmp_path / "repository"
    task_directory = tmp_path / "task"
    repository.mkdir()
    _write_verification(
        task_directory,
        passed=True,
    )

    state = _state(repository)
    apply_calls: list[str] = []

    finalizer_document = validate_finalizer_result_document(
        {
            "schema_version": 1,
            "summary": (
                "Verification passed, but code review found "
                "unfinished implementation."
            ),
            "sections": [
                {
                    "target": "known_issues",
                    "title": "Incomplete implementation",
                    "markdown": (
                        "The current PLAN stage still requires "
                        "development."
                    ),
                }
            ],
            "current_stage_acceptance_incomplete": True,
            "acceptance_gap_reason": (
                "The implementation is not ready to accept."
            ),
            "human_request": None,
        }
    )

    class DevelopmentRequiredFinalizer:
        def run(
            self,
            **kwargs: object,
        ) -> StructuredFinalizerRunResult:
            target_state = kwargs["state"]
            assert isinstance(
                target_state,
                AutonomousState,
            )

            # Development-required finalization is accounted
            # as a call, but not as an accepted stage.
            target_state.segment_count += 1
            target_state.handoff_ready = False
            target_state.last_stage_result = "no_marker"

            return SimpleNamespace(
                state=target_state,
                stage_result=NO_MARKER_RESULT,
                stage_document=_stage_document(),
                finalizer_document=finalizer_document,
                outcome=SimpleNamespace(
                    result=SimpleNamespace(
                        terminal_reason="completed",
                        subtype="success",
                    )
                ),
            )

    def apply_progress(
        _state: AutonomousState,
        _repository: Path,
        _task_directory: Path,
        result: StageResult,
        _document: StageResultDocument | None,
    ) -> StageResult:
        apply_calls.append("apply")
        return result

    runtime = AutonomousInvocationContext(
        task_directory=task_directory,
        repository_path=repository,
        claude_executable="fake-claude",
    )

    service = RecoveryService(
        runtime=runtime,
        stage_execution=_LegacyStageExecution(),  # type: ignore[arg-type]
        load_current_plan_stage=(
            lambda _state, _repository: _stage()
        ),
        validate_stage_handoff=(
            lambda _repository, _task, result: (
                result,
                HandoffValidationResult(
                    passed=True,
                    errors=[],
                ),
            )
        ),
        format_validation_errors=lambda _result: "",
        apply_plan_progress=apply_progress,
        finalizer_max_turns=8,
        structured_finalizer=(  # type: ignore[arg-type]
            DevelopmentRequiredFinalizer()
        ),
        utc_now_iso=(
            lambda: "2026-07-31T08:06:00+00:00"
        ),
    )

    recovered, document = service.recover_stage_once(
        state=state,
        max_turns=20,
    )

    assert document is not None
    assert apply_calls == []
    assert recovered.stage_count == 1
    assert recovered.completed_plan_stages == 1
    assert recovered.current_plan_stage_id == "stage-002"
    assert recovered.handoff_ready is False
    assert recovered.status == "paused"
    assert recovered.last_stage_result == (
        "finalizer_stage_acceptance_incomplete"
    )
    assert recovered.recovery_required is False


def test_current_stage_finalize_skips_recovery_accounting(
    tmp_path: Path,
) -> None:
    repository = tmp_path / "repository"
    task_directory = tmp_path / "task"
    repository.mkdir()
    _write_verification(task_directory)

    class AccountingFinalizer(_StructuredFinalizer):
        recovery_at_call: tuple[bool, int, int | None] | None = None

        def run(
            self,
            **kwargs: object,
        ) -> StructuredFinalizerRunResult:
            target_state = kwargs["state"]
            assert isinstance(
                target_state,
                AutonomousState,
            )
            self.recovery_at_call = (
                target_state.recovery_required,
                target_state.recovery_attempt_count,
                target_state.recovery_attempted_stage,
            )
            return super().run(**kwargs)

    structured = AccountingFinalizer()
    state = _state(repository)

    recovered, document = _service(
        repository=repository,
        task_directory=task_directory,
        structured=structured,
        current_stage=_stage(),
    ).finalize_current_plan_stage_once(
        state=state,
        max_turns=20,
        interruption_context=(
            "Explicit current-stage re-verification."
        ),
    )

    assert document is not None
    assert structured.recovery_at_call == (
        False,
        0,
        None,
    )
    assert recovered.last_stage_result == "stage_complete"
