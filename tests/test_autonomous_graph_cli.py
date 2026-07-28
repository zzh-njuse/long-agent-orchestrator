"""CLI integration tests for LangGraph autonomous routing."""

from pathlib import Path

from long_agent_orchestrator.autonomous_graph_store import (
    autonomous_graph_database_path,
    load_autonomous_graph_state,
)
from long_agent_orchestrator.autonomous_state import AutonomousState
from long_agent_orchestrator.cli import _continuous_loop


def test_continuous_loop_routes_through_langgraph(
    tmp_path: Path,
) -> None:
    task_directory = tmp_path / "task-state"
    repository_path = tmp_path / "repository"

    state = AutonomousState.model_validate(
        {
            "task_id": "completed-graph-task",
            "repository_path": str(repository_path),
            "task_description": "Already completed",
            "base_commit": "abc123",
            "status": "completed",
            "handoff_ready": True,
            "last_stage_result": "task_complete",
        }
    )

    result = _continuous_loop(
        state=state,
        task_directory=task_directory,
        repository_path=repository_path,
        claude_executable="claude",
        max_turns=1,
        max_stages=1,
        lock_fd=-1,
        stages_started=0,
    )

    assert result.status == "completed"

    database_path = autonomous_graph_database_path(task_directory)
    assert database_path.exists()

    checkpoint = load_autonomous_graph_state(
        task_id=state.task_id,
        database_path=database_path,
    )

    assert checkpoint is not None
    assert checkpoint["next_action"] == "stop"
    assert checkpoint["reached_node"] == "stop"
    assert checkpoint["loop_directive"] == "break"


def test_continuous_loop_uses_graph_pause_transition(
    tmp_path: Path,
) -> None:
    task_directory = tmp_path / "task-state"
    repository_path = tmp_path / "repository"

    state = AutonomousState.model_validate(
        {
            "task_id": "pause-graph-task",
            "repository_path": str(repository_path),
            "task_description": "Pause at stage limit",
            "base_commit": "abc123",
            "status": "running",
            "handoff_ready": True,
            "last_stage_result": "stage_complete",
        }
    )

    result = _continuous_loop(
        state=state,
        task_directory=task_directory,
        repository_path=repository_path,
        claude_executable="claude",
        max_turns=1,
        max_stages=1,
        lock_fd=-1,
        stages_started=1,
    )

    assert result.status == "paused"

    checkpoint = load_autonomous_graph_state(
        task_id=state.task_id,
        database_path=autonomous_graph_database_path(task_directory),
    )

    assert checkpoint is not None
    assert checkpoint["next_action"] == "pause_max_stages"
    assert checkpoint["reached_node"] == "pause_max_stages"
    assert checkpoint["autonomous_state"].status == "paused"
