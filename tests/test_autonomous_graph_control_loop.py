"""End-to-end tests for the LangGraph autonomous control loop."""

from pathlib import Path

import long_agent_orchestrator.cli as cli_module
from long_agent_orchestrator.autonomous_graph import (
    AutonomousLoopDirective,
)
from long_agent_orchestrator.autonomous_graph_store import (
    autonomous_graph_database_path,
    load_autonomous_graph_state,
)
from long_agent_orchestrator.autonomous_state import (
    AutonomousState,
)
from long_agent_orchestrator.human_input_runtime import (
    HumanResolution,
    WaitingInputResult,
)


def test_continuous_loop_crosses_all_runtime_graph_nodes(
    tmp_path: Path,
    monkeypatch,
) -> None:
    """Run one continuous loop across the migrated action nodes."""

    task_directory = tmp_path / "task-state"
    repository_path = tmp_path / "repository"
    task_directory.mkdir()
    repository_path.mkdir()

    calls: list[str] = []

    def fake_recovery_once(
        *,
        state: AutonomousState,
        task_directory: Path,
        repository_path: Path,
        claude_executable: str,
        max_turns: int,
        human_wait_minutes: int,
    ) -> tuple[
        AutonomousState,
        AutonomousLoopDirective,
    ]:
        calls.append("recovery")

        assert task_directory == tmp_path / "task-state"
        assert repository_path == tmp_path / "repository"
        assert claude_executable == "fake-claude"
        assert max_turns == 7
        assert human_wait_minutes == 11

        updated_state = state.model_copy(deep=True)
        updated_state.status = "waiting_input"
        updated_state.handoff_ready = False
        updated_state.last_stage_result = "max_turns"

        return updated_state, "continue"

    def fake_waiting_input_handler(
        *,
        task_directory: Path,
        repository_path: Path,
        continuous: bool,
    ) -> WaitingInputResult:
        calls.append("waiting_input")

        assert task_directory == tmp_path / "task-state"
        assert repository_path == tmp_path / "repository"
        assert continuous is True

        resolution = HumanResolution(
            schema_version=1,
            task_id="full-control-loop-task",
            request_id="request-1",
            question="Continue development?",
            recommendation="Continue",
            fallback="Stop",
            resolution="Continue",
            source="human",
            resolved_at="2026-07-28T10:00:00+00:00",
        )

        return WaitingInputResult(
            action="resolved",
            resolution=resolution,
        )

    def fake_development_stage_once(
        *,
        state: AutonomousState,
        stages_started: int,
        task_directory: Path,
        repository_path: Path,
        claude_executable: str,
        max_turns: int,
        human_wait_minutes: int,
    ) -> tuple[
        AutonomousState,
        int,
        AutonomousLoopDirective,
    ]:
        calls.append("development")

        assert stages_started == 0
        assert task_directory == tmp_path / "task-state"
        assert repository_path == tmp_path / "repository"
        assert claude_executable == "fake-claude"
        assert max_turns == 7
        assert human_wait_minutes == 11

        assert state.status == "paused"
        assert state.handoff_ready is True
        assert state.last_stage_result == "stage_complete"
        assert state.last_decision_source == "human"

        updated_state = state.model_copy(deep=True)
        updated_state.status = "paused"
        updated_state.plan_required = True
        updated_state.handoff_ready = False
        updated_state.last_stage_result = "plan_exhausted"
        updated_state.stage_count += 1

        return updated_state, stages_started + 1, "continue"

    def fake_completion_audit_once(
        *,
        state: AutonomousState,
        task_directory: Path,
        repository_path: Path,
        claude_executable: str,
        max_turns: int,
        human_wait_minutes: int,
    ) -> tuple[AutonomousState, object]:
        calls.append("completion_audit")

        assert task_directory == tmp_path / "task-state"
        assert repository_path == tmp_path / "repository"
        assert claude_executable == "fake-claude"
        assert max_turns == 7
        assert human_wait_minutes == 11

        assert state.plan_required is True
        assert state.handoff_ready is False
        assert state.last_stage_result == "plan_exhausted"
        assert state.stage_count == 1

        updated_state = state.model_copy(deep=True)
        updated_state.status = "completed"
        updated_state.handoff_ready = True
        updated_state.last_stage_result = "task_complete"

        return updated_state, None

    monkeypatch.setattr(
        cli_module,
        "_run_recovery_once",
        fake_recovery_once,
    )
    monkeypatch.setattr(
        cli_module,
        "handle_waiting_input",
        fake_waiting_input_handler,
    )
    monkeypatch.setattr(
        cli_module,
        "_run_development_stage_once",
        fake_development_stage_once,
    )
    monkeypatch.setattr(
        cli_module,
        "_run_completion_audit_once",
        fake_completion_audit_once,
    )

    initial_state = AutonomousState.model_validate(
        {
            "task_id": "full-control-loop-task",
            "repository_path": str(repository_path),
            "task_description": ("Exercise the complete Graph control loop"),
            "base_commit": "abc123",
            "status": "paused",
            "handoff_ready": False,
            "last_stage_result": "max_turns",
        }
    )

    result = cli_module._continuous_loop(
        state=initial_state,
        task_directory=task_directory,
        repository_path=repository_path,
        claude_executable="fake-claude",
        max_turns=7,
        max_stages=3,
        lock_fd=-1,
        stages_started=0,
        human_wait_minutes=11,
    )

    assert calls == [
        "recovery",
        "waiting_input",
        "development",
        "completion_audit",
    ]

    assert result.status == "completed"
    assert result.handoff_ready is True
    assert result.last_stage_result == "task_complete"
    assert result.last_decision_source == "human"
    assert result.stage_count == 1

    checkpoint = load_autonomous_graph_state(
        task_id=initial_state.task_id,
        database_path=autonomous_graph_database_path(task_directory),
    )

    assert checkpoint is not None
    assert checkpoint["next_action"] == ("run_completion_audit")
    assert checkpoint["reached_node"] == ("run_completion_audit")
    assert checkpoint["loop_directive"] == "break"
    assert checkpoint["stages_started"] == 1
    assert checkpoint["autonomous_state"].status == ("completed")
    assert checkpoint["autonomous_state"].last_stage_result == "task_complete"
