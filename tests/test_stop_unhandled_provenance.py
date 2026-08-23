"""Regression tests for durable ``stop_unhandled`` provenance."""

from pathlib import Path
from typing import Any

from long_agent_orchestrator.autonomous_graph import (
    create_autonomous_graph_state,
)
from long_agent_orchestrator.autonomous_graph_handlers import (
    create_autonomous_runtime_action_handlers,
)
from long_agent_orchestrator.autonomous_graph_store import (
    run_autonomous_graph_control_step,
)
from long_agent_orchestrator.autonomous_state import (
    AutonomousState,
    load_autonomous_state,
)


def _state(**updates: Any) -> AutonomousState:
    values: dict[str, Any] = {
        "task_id": "stop-unhandled-provenance",
        "repository_path": "/tmp/repository",
        "task_description": "Preserve an unhandled route",
        "base_commit": "abc123",
        "status": "running",
        "last_stage_result": "verification_setup_error",
        "failure_kind": "process_error",
        "handoff_ready": False,
        "plan_required": False,
        "stage_attempt_retry_pending": False,
    }
    values.update(updates)
    return AutonomousState.model_validate(values)


def test_stop_unhandled_preserves_signals_and_records_raw_route_facts(
    tmp_path: Path,
) -> None:
    saved_states: list[AutonomousState] = []
    recovery_calls: list[object] = []

    def fake_save_state(
        state: AutonomousState,
        task_directory: Path,
    ) -> Path:
        saved_states.append(state.model_copy(deep=True))
        return task_directory / "autonomous-state.json"

    def unexpected_recovery(**kwargs: object) -> tuple[AutonomousState, str]:
        recovery_calls.append(kwargs)
        raise AssertionError("stop_unhandled must not invoke recovery")

    handlers = create_autonomous_runtime_action_handlers(
        task_directory=tmp_path,
        repository_path=tmp_path / "repository",
        recovery_handler=unexpected_recovery,
        claude_executable="unused-claude",
        max_turns=7,
        save_state_handler=fake_save_state,
    )
    input_state = _state(plan_required=True)
    input_payload = input_state.model_dump(mode="json")
    graph_state = create_autonomous_graph_state(
        autonomous_state=input_state,
        stages_started=2,
        max_stages=5,
    )
    graph_state["next_action"] = "stop_unhandled"

    result = handlers.stop_unhandled(graph_state)

    assert set(result) == {
        "autonomous_state",
        "reached_node",
        "loop_directive",
    }
    assert result["reached_node"] == "stop_unhandled"
    assert result["loop_directive"] == "break"
    assert recovery_calls == []

    updated_state = result["autonomous_state"]
    assert isinstance(updated_state, AutonomousState)
    assert updated_state is not input_state
    assert input_state.last_unhandled_stop is None

    updated_payload = updated_state.model_dump(mode="json")
    provenance_payload = updated_payload.pop("last_unhandled_stop")
    input_payload.pop("last_unhandled_stop")
    assert updated_payload == input_payload
    assert provenance_payload == {
        "action": "stop_unhandled",
        "status": "running",
        "last_stage_result": "verification_setup_error",
        "failure_kind": "process_error",
        "handoff_ready": False,
        "plan_required": True,
        "stage_attempt_retry_pending": False,
        "stages_started": 2,
        "max_stages": 5,
    }
    assert saved_states == [updated_state]


def test_unknown_route_still_stops_without_recovery(
    tmp_path: Path,
) -> None:
    def unexpected_recovery(**_: object) -> tuple[AutonomousState, str]:
        raise AssertionError("unknown routes must not invoke recovery")

    handlers = create_autonomous_runtime_action_handlers(
        task_directory=tmp_path,
        repository_path=tmp_path / "repository",
        recovery_handler=unexpected_recovery,
        claude_executable="unused-claude",
        max_turns=7,
    )
    input_state = _state(task_id="stop-unhandled-control-step")

    result = run_autonomous_graph_control_step(
        autonomous_state=input_state,
        stages_started=3,
        max_stages=8,
        task_directory=tmp_path,
        action_handlers=handlers,
    )

    assert result.next_action == "stop_unhandled"
    assert result.loop_directive == "break"
    assert result.stages_started == 3
    assert result.autonomous_state.status == input_state.status
    assert result.autonomous_state.last_stage_result == (input_state.last_stage_result)
    assert result.autonomous_state.failure_kind == input_state.failure_kind
    assert result.autonomous_state.last_unhandled_stop is not None
    assert result.autonomous_state.last_unhandled_stop.stages_started == 3
    assert result.autonomous_state.last_unhandled_stop.max_stages == 8

    persisted_state = load_autonomous_state(tmp_path)
    assert persisted_state is not None
    assert persisted_state.last_unhandled_stop == (result.autonomous_state.last_unhandled_stop)
