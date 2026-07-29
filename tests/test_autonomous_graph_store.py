"""Tests for autonomous LangGraph SQLite persistence."""

from pathlib import Path
from typing import Any

import pytest

from long_agent_orchestrator.autonomous_graph_store import (
    load_autonomous_graph_state,
    make_autonomous_graph_config,
    run_autonomous_graph_control_step,
    run_autonomous_graph_once,
)
from long_agent_orchestrator.autonomous_state import AutonomousState
from long_agent_orchestrator.human_input_runtime import (
    HumanResolution,
    save_human_resolution,
)


def _state(
    *,
    task_id: str = "autonomous-graph-task",
    **updates: Any,
) -> AutonomousState:
    values: dict[str, Any] = {
        "task_id": task_id,
        "repository_path": "/tmp/repository",
        "task_description": "Implement the requested change",
        "base_commit": "abc123",
        "status": "paused",
        "handoff_ready": True,
        "last_stage_result": "stage_complete",
    }
    values.update(updates)
    return AutonomousState.model_validate(values)


def test_config_rejects_blank_task_id() -> None:
    with pytest.raises(
        ValueError,
        match="task_id must not be blank",
    ):
        make_autonomous_graph_config(task_id="   ")


def test_config_rejects_nonpositive_recursion_limit() -> None:
    with pytest.raises(
        ValueError,
        match="recursion_limit must be greater than zero",
    ):
        make_autonomous_graph_config(
            task_id="task-1",
            recursion_limit=0,
        )


def test_load_returns_none_when_database_does_not_exist(
    tmp_path: Path,
) -> None:
    result = load_autonomous_graph_state(
        task_id="missing-task",
        database_path=tmp_path / "missing.sqlite3",
    )

    assert result is None


def test_run_persists_and_loads_graph_state(
    tmp_path: Path,
) -> None:
    database_path = tmp_path / "autonomous-checkpoints.sqlite3"

    autonomous_state = _state(
        status="waiting_input",
    )

    result = run_autonomous_graph_once(
        autonomous_state=autonomous_state,
        stages_started=3,
        max_stages=3,
        database_path=database_path,
    )

    assert result["next_action"] == "handle_waiting_input"
    assert result["reached_node"] == "handle_waiting_input"
    assert database_path.exists()

    loaded = load_autonomous_graph_state(
        task_id=autonomous_state.task_id,
        database_path=database_path,
    )

    assert loaded is not None
    assert loaded["next_action"] == "handle_waiting_input"
    assert loaded["reached_node"] == "handle_waiting_input"
    assert loaded["stages_started"] == 3
    assert loaded["max_stages"] == 3
    assert loaded["autonomous_state"].task_id == autonomous_state.task_id
    assert loaded["autonomous_state"].status == "waiting_input"


def test_thread_ids_keep_independent_graph_states(
    tmp_path: Path,
) -> None:
    database_path = tmp_path / "independent.sqlite3"

    first_state = _state(
        task_id="first-task",
        status="completed",
    )
    second_state = _state(
        task_id="second-task",
        handoff_ready=False,
        last_stage_result="max_turns",
    )

    run_autonomous_graph_once(
        autonomous_state=first_state,
        stages_started=0,
        max_stages=3,
        database_path=database_path,
    )
    run_autonomous_graph_once(
        autonomous_state=second_state,
        stages_started=1,
        max_stages=3,
        database_path=database_path,
    )

    loaded_first = load_autonomous_graph_state(
        task_id="first-task",
        database_path=database_path,
    )
    loaded_second = load_autonomous_graph_state(
        task_id="second-task",
        database_path=database_path,
    )

    assert loaded_first is not None
    assert loaded_second is not None

    assert loaded_first["reached_node"] == "stop"
    assert loaded_second["reached_node"] == "run_recovery"

    assert loaded_first["autonomous_state"].task_id == "first-task"
    assert loaded_second["autonomous_state"].task_id == "second-task"


def test_autonomous_graph_database_path(
    tmp_path: Path,
) -> None:
    from long_agent_orchestrator.autonomous_graph_store import (
        autonomous_graph_database_path,
    )

    assert autonomous_graph_database_path(tmp_path) == (tmp_path / "autonomous-graph.sqlite3")


def test_control_step_returns_graph_transitioned_state(
    tmp_path: Path,
) -> None:
    from long_agent_orchestrator.autonomous_graph_store import (
        run_autonomous_graph_control_step,
    )

    autonomous_state = _state(
        status="running",
        handoff_ready=True,
        last_stage_result="stage_complete",
    )

    result = run_autonomous_graph_control_step(
        autonomous_state=autonomous_state,
        stages_started=2,
        max_stages=2,
        task_directory=tmp_path,
    )

    assert result.next_action == "pause_max_stages"
    assert result.autonomous_state.status == "paused"

    # 输入对象不能被 Graph 原地修改。
    assert autonomous_state.status == "running"


def test_control_step_executes_injected_handler_and_persists_result(
    tmp_path: Path,
) -> None:
    from long_agent_orchestrator.autonomous_graph import (
        AutonomousGraphActionHandlers,
        AutonomousGraphState,
        default_autonomous_graph_action_handlers,
    )
    from long_agent_orchestrator.autonomous_graph_store import (
        autonomous_graph_database_path,
        run_autonomous_graph_control_step,
    )

    def custom_recovery_handler(
        state: AutonomousGraphState,
    ) -> dict[str, object]:
        assert state["next_action"] == "run_recovery"

        blocked_state = state["autonomous_state"].model_copy(deep=True)
        blocked_state.status = "blocked"
        blocked_state.last_error = "custom recovery handler ran"

        return {
            "autonomous_state": blocked_state,
            "reached_node": "run_recovery",
        }

    defaults = default_autonomous_graph_action_handlers()

    handlers = AutonomousGraphActionHandlers(
        stop=defaults.stop,
        handle_waiting_input=(defaults.handle_waiting_input),
        run_completion_audit=(defaults.run_completion_audit),
        run_development_stage=(defaults.run_development_stage),
        run_recovery=custom_recovery_handler,
        stop_unhandled=defaults.stop_unhandled,
    )

    autonomous_state = _state(
        task_id="injected-handler-task",
        status="paused",
        handoff_ready=False,
        last_stage_result="max_turns",
    )

    result = run_autonomous_graph_control_step(
        autonomous_state=autonomous_state,
        stages_started=1,
        max_stages=3,
        task_directory=tmp_path,
        action_handlers=handlers,
    )

    assert result.next_action == "run_recovery"
    assert result.autonomous_state.status == "blocked"
    assert result.autonomous_state.last_error == "custom recovery handler ran"

    assert autonomous_state.status == "paused"
    assert autonomous_state.last_error is None

    loaded = load_autonomous_graph_state(
        task_id=autonomous_state.task_id,
        database_path=autonomous_graph_database_path(tmp_path),
    )

    assert loaded is not None
    assert loaded["reached_node"] == "run_recovery"
    assert loaded["autonomous_state"].status == "blocked"
    assert loaded["autonomous_state"].last_error == "custom recovery handler ran"


def test_control_step_returns_loop_directive(
    tmp_path: Path,
) -> None:
    autonomous_state = _state(
        status="completed",
    )

    result = run_autonomous_graph_control_step(
        autonomous_state=autonomous_state,
        stages_started=0,
        max_stages=3,
        task_directory=tmp_path,
    )

    assert result.next_action == "stop"
    assert result.loop_directive == "break"



def test_control_step_reroutes_residual_plan_resolution(
    tmp_path: Path,
) -> None:
    state = _state(
        task_id="residual-plan-resolution",
        status="paused",
        handoff_ready=True,
        last_stage_result="stage_complete",
        pending_input_type="stage_decision",
    )

    save_human_resolution(
        HumanResolution(
            schema_version=1,
            task_id=state.task_id,
            request_id="revision-graph",
            question="Approve PLAN revision?",
            recommendation="Review it.",
            fallback="No fallback.",
            resolution="approve",
            source="human",
            resolved_at="2026-07-29T10:00:00+00:00",
            input_type="plan_revision",
        ),
        tmp_path,
    )

    result = run_autonomous_graph_control_step(
        autonomous_state=state,
        stages_started=0,
        max_stages=3,
        task_directory=tmp_path,
    )

    assert result.next_action == "handle_waiting_input"
    assert result.autonomous_state.status == "waiting_input"
    assert (
        result.autonomous_state.pending_input_type
        == "plan_revision"
    )
    assert (
        result.autonomous_state.last_stage_result
        == "plan_revision_pending_input"
    )

    # 输入对象不得被原地修改。
    assert state.status == "paused"
    assert state.pending_input_type == "stage_decision"
