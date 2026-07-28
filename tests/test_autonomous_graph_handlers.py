"""Tests for runtime-bound autonomous Graph handlers."""

from pathlib import Path
from typing import Any

from long_agent_orchestrator.autonomous_graph_handlers import (
    create_autonomous_runtime_action_handlers,
)
from long_agent_orchestrator.autonomous_graph_store import (
    run_autonomous_graph_control_step,
)
from long_agent_orchestrator.autonomous_state import (
    AutonomousState,
)
from long_agent_orchestrator.human_input_runtime import (
    HumanResolution,
    WaitingInputResult,
)


def _state(**updates: Any) -> AutonomousState:
    values: dict[str, Any] = {
        "task_id": "waiting-input-graph-task",
        "repository_path": "/tmp/repository",
        "task_description": "Resolve a decision",
        "base_commit": "abc123",
        "status": "waiting_input",
        "handoff_ready": False,
        "last_stage_result": "stage_complete",
    }
    values.update(updates)
    return AutonomousState.model_validate(values)


def _resolution(
    *,
    source: str = "human",
) -> HumanResolution:
    return HumanResolution(
        schema_version=1,
        task_id="waiting-input-graph-task",
        request_id="request-1",
        question="Continue?",
        recommendation="Continue",
        fallback="Stop",
        resolution=("Continue" if source == "human" else "Stop"),
        source=source,
        resolved_at="2026-07-28T10:00:00+00:00",
    )


def test_corrupted_waiting_input_blocks_task(
    tmp_path: Path,
) -> None:
    saved_states: list[AutonomousState] = []

    def fake_waiting_input_handler(
        **_: object,
    ) -> WaitingInputResult:
        return WaitingInputResult(action="corrupted")

    def fake_save_state(
        state: AutonomousState,
        task_directory: Path,
    ) -> Path:
        saved_states.append(state.model_copy(deep=True))
        return task_directory / "autonomous-state.json"

    handlers = create_autonomous_runtime_action_handlers(
        task_directory=tmp_path,
        repository_path=tmp_path / "repository",
        waiting_input_handler=fake_waiting_input_handler,
        save_state_handler=fake_save_state,
    )

    input_state = _state()

    result = run_autonomous_graph_control_step(
        autonomous_state=input_state,
        stages_started=0,
        max_stages=3,
        task_directory=tmp_path,
        action_handlers=handlers,
    )

    assert result.next_action == "handle_waiting_input"
    assert result.loop_directive == "break"
    assert result.autonomous_state.status == "blocked"
    assert result.autonomous_state.last_error == (
        "waiting_input state corrupted: no pending and no resolution found"
    )
    assert len(saved_states) == 1
    assert input_state.status == "waiting_input"


def test_resolved_input_continues_to_next_stage(
    tmp_path: Path,
) -> None:
    saved_states: list[AutonomousState] = []
    resolution = _resolution(source="human")

    def fake_waiting_input_handler(
        **_: object,
    ) -> WaitingInputResult:
        return WaitingInputResult(
            action="resolved",
            resolution=resolution,
        )

    def fake_save_state(
        state: AutonomousState,
        task_directory: Path,
    ) -> Path:
        saved_states.append(state.model_copy(deep=True))
        return task_directory / "autonomous-state.json"

    handlers = create_autonomous_runtime_action_handlers(
        task_directory=tmp_path,
        repository_path=tmp_path / "repository",
        waiting_input_handler=fake_waiting_input_handler,
        save_state_handler=fake_save_state,
    )

    result = run_autonomous_graph_control_step(
        autonomous_state=_state(),
        stages_started=1,
        max_stages=3,
        task_directory=tmp_path,
        action_handlers=handlers,
    )

    assert result.loop_directive == "continue"
    assert result.autonomous_state.status == "paused"
    assert result.autonomous_state.handoff_ready is True
    assert result.autonomous_state.last_stage_result == "stage_complete"
    assert result.autonomous_state.last_decision_source == "human"
    assert len(saved_states) == 1


def test_completion_audit_decision_resumes_audit(
    tmp_path: Path,
) -> None:
    resolution = _resolution(source="fallback")

    def fake_waiting_input_handler(
        **_: object,
    ) -> WaitingInputResult:
        return WaitingInputResult(
            action="resolved",
            resolution=resolution,
        )

    handlers = create_autonomous_runtime_action_handlers(
        task_directory=tmp_path,
        repository_path=tmp_path / "repository",
        waiting_input_handler=fake_waiting_input_handler,
    )

    result = run_autonomous_graph_control_step(
        autonomous_state=_state(
            last_stage_result=("completion_audit_pending_input"),
        ),
        stages_started=1,
        max_stages=3,
        task_directory=tmp_path,
        action_handlers=handlers,
    )

    assert result.loop_directive == "continue"
    assert result.autonomous_state.handoff_ready is False
    assert result.autonomous_state.last_stage_result == "plan_exhausted"
    assert result.autonomous_state.last_decision_source == "fallback"


def test_resolved_input_breaks_at_stage_limit(
    tmp_path: Path,
) -> None:
    saved_states: list[AutonomousState] = []
    resolution = _resolution()

    def fake_waiting_input_handler(
        **_: object,
    ) -> WaitingInputResult:
        return WaitingInputResult(
            action="resolved",
            resolution=resolution,
        )

    def fake_save_state(
        state: AutonomousState,
        task_directory: Path,
    ) -> Path:
        saved_states.append(state.model_copy(deep=True))
        return task_directory / "autonomous-state.json"

    handlers = create_autonomous_runtime_action_handlers(
        task_directory=tmp_path,
        repository_path=tmp_path / "repository",
        waiting_input_handler=fake_waiting_input_handler,
        save_state_handler=fake_save_state,
    )

    result = run_autonomous_graph_control_step(
        autonomous_state=_state(),
        stages_started=3,
        max_stages=3,
        task_directory=tmp_path,
        action_handlers=handlers,
    )

    assert result.loop_directive == "break"
    assert result.autonomous_state.status == "paused"
    assert result.autonomous_state.handoff_ready is True
    assert len(saved_states) == 2
