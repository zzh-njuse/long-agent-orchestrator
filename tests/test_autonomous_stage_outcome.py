from pathlib import Path

from long_agent_orchestrator.autonomous_runtime import (
    AutonomousInvocationContext,
)
from long_agent_orchestrator.autonomous_stage_outcome import (
    StageOutcomeProcessor,
)
from long_agent_orchestrator.autonomous_state import (
    AutonomousState,
)
from long_agent_orchestrator.handoff_docs import (
    HandoffValidationResult,
)
from long_agent_orchestrator.stage_result import (
    StageResultDocument,
)
from long_agent_orchestrator.stage_runner import (
    NO_MARKER_RESULT,
    STAGE_COMPLETE_RESULT,
    TASK_COMPLETE_RESULT,
    StageResult,
)


def make_state(
    repository_path: Path,
) -> AutonomousState:
    return AutonomousState(
        task_id="stage-outcome-test",
        repository_path=str(repository_path),
        task_description="Test stage outcome processing.",
        base_commit="abc123",
    )


def make_processor(
    *,
    task_directory: Path,
    repository_path: Path,
    validation: HandoffValidationResult | None,
    effective_result: StageResult,
    human_action: str = "none",
    recover: bool = False,
    create_pending: bool = False,
) -> tuple[
    StageOutcomeProcessor,
    list[str],
]:
    calls: list[str] = []

    def validate_handoff(
        _repository: Path,
        _task_directory: Path,
        _stage_result: StageResult,
    ) -> tuple[
        StageResult,
        HandoffValidationResult | None,
    ]:
        calls.append("validate")
        return effective_result, validation

    def apply_progress(
        _state: AutonomousState,
        _repository: Path,
        _task_directory: Path,
        stage_result: StageResult,
        _document: StageResultDocument | None,
    ) -> StageResult:
        calls.append("apply")
        return stage_result

    def process_human_requests(
        _state: AutonomousState,
        _task_directory: Path,
        _repository: Path,
        _wait_minutes: int,
        _document: StageResultDocument | None,
    ) -> str:
        calls.append("human")
        return human_action

    def can_recover(
        _state: AutonomousState,
        _stage_result: StageResult,
        _allow_incomplete: bool,
    ) -> bool:
        calls.append("can_recover")
        return recover

    def recover_once(
        state: AutonomousState,
        _max_turns: int,
    ) -> tuple[
        AutonomousState,
        StageResultDocument | None,
    ]:
        calls.append("recover")
        state.handoff_ready = True
        state.last_stage_result = "stage_complete"
        return state, None

    def pending(
        _state: AutonomousState,
        _task_directory: Path,
        _wait_minutes: int,
        _document: StageResultDocument | None,
    ) -> bool:
        calls.append("pending")
        return create_pending

    processor = StageOutcomeProcessor(
        runtime=AutonomousInvocationContext(
            task_directory=task_directory,
            repository_path=repository_path,
            claude_executable="fake-claude",
        ),
        validate_stage_handoff=validate_handoff,
        format_validation_errors=(lambda _: "bad handoff"),
        apply_plan_progress=apply_progress,
        process_post_stage_human_requests=(process_human_requests),
        can_attempt_recovery=can_recover,
        recover_stage_once=recover_once,
        create_pending=pending,
    )

    return processor, calls


def test_invalid_handoff_is_persisted_without_recovery(
    tmp_path: Path,
) -> None:
    task_directory = tmp_path / "task"
    repository_path = tmp_path / "repo"
    task_directory.mkdir()
    repository_path.mkdir()

    processor, calls = make_processor(
        task_directory=task_directory,
        repository_path=repository_path,
        validation=HandoffValidationResult(
            passed=False,
            errors=[],
        ),
        effective_result=NO_MARKER_RESULT,
    )

    state = make_state(repository_path)
    state.stage_count = 1
    state.handoff_ready = True

    result = processor.process(
        state=state,
        stage_result=STAGE_COMPLETE_RESULT,
        stage_document=None,
        max_turns=10,
        human_wait_minutes=15,
        allow_incomplete_result=False,
    )

    assert result.action == "continue"
    assert state.last_stage_result == "handoff_invalid"
    assert state.stage_count == 0
    assert calls == [
        "validate",
        "can_recover",
    ]


def test_valid_task_completion_stops_stage_loop(
    tmp_path: Path,
) -> None:
    task_directory = tmp_path / "task"
    repository_path = tmp_path / "repo"
    task_directory.mkdir()
    repository_path.mkdir()

    processor, calls = make_processor(
        task_directory=task_directory,
        repository_path=repository_path,
        validation=HandoffValidationResult(
            passed=True,
            errors=[],
        ),
        effective_result=TASK_COMPLETE_RESULT,
    )

    state = make_state(repository_path)
    state.handoff_ready = True
    state.last_stage_result = "task_complete"
    state.status = "completed"

    result = processor.process(
        state=state,
        stage_result=TASK_COMPLETE_RESULT,
        stage_document=None,
        max_turns=10,
        human_wait_minutes=15,
        allow_incomplete_result=False,
    )

    assert result.action == "task_complete"
    assert calls == [
        "validate",
        "apply",
        "human",
    ]


def test_recovery_human_request_returns_waiting_input(
    tmp_path: Path,
) -> None:
    task_directory = tmp_path / "task"
    repository_path = tmp_path / "repo"
    task_directory.mkdir()
    repository_path.mkdir()

    processor, calls = make_processor(
        task_directory=task_directory,
        repository_path=repository_path,
        validation=None,
        effective_result=NO_MARKER_RESULT,
        recover=True,
        create_pending=True,
    )

    state = make_state(repository_path)
    state.last_stage_result = "max_turns"

    result = processor.process(
        state=state,
        stage_result=NO_MARKER_RESULT,
        stage_document=None,
        max_turns=10,
        human_wait_minutes=15,
        allow_incomplete_result=False,
    )

    assert result.action == "waiting_input"
    assert calls == [
        "validate",
        "can_recover",
        "recover",
        "pending",
    ]
