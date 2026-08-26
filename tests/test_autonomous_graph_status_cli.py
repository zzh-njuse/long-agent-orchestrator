"""A3: read-only LangGraph checkpoint diagnostics tests.

Checkpoints are diagnostic evidence, never the task authority
(Phase 3E): these tests pin the read-only contract — no command on
this path writes task artifacts, and the consistency verdict is
advisory only.
"""

from __future__ import annotations

import json
from pathlib import Path

from long_agent_orchestrator.autonomous_graph_store import (
    autonomous_graph_database_path,
    inspect_autonomous_graph_checkpoints,
    run_autonomous_graph_once,
)
from long_agent_orchestrator.autonomous_state import (
    AutonomousState,
    save_autonomous_state,
)
from long_agent_orchestrator.cli import (
    _task_directory,
    main,
)


def _state(task_id: str, *, status: str) -> AutonomousState:
    return AutonomousState(
        task_id=task_id,
        repository_path="/tmp/repo",
        task_description="graph diagnostics",
        base_commit="abc123",
        status=status,
    )


def _run_control_step(
    task_id: str,
    database_path: Path,
) -> None:
    run_autonomous_graph_once(
        autonomous_state=_state(task_id, status="completed"),
        stages_started=0,
        max_stages=5,
        database_path=database_path,
    )


def test_inspect_missing_database_reports_empty(
    tmp_path: Path,
) -> None:
    diagnostics = inspect_autonomous_graph_checkpoints(
        task_id="diag-missing",
        database_path=tmp_path / "absent.sqlite3",
    )

    assert diagnostics.database_exists is False
    assert diagnostics.checkpoint_count == 0
    assert diagnostics.latest is None


def test_inspect_reports_checkpoint_count_and_latest(
    tmp_path: Path,
) -> None:
    database_path = tmp_path / "autonomous-graph.sqlite3"

    _run_control_step("diag-1", database_path)

    first = inspect_autonomous_graph_checkpoints(
        task_id="diag-1",
        database_path=database_path,
    )

    assert first.database_exists is True
    assert first.checkpoint_count >= 1

    assert first.latest is not None
    latest = first.latest
    assert latest["next_action"] == "stop"
    assert latest["reached_node"] == "stop"
    assert latest["loop_directive"] == "break"
    assert latest["stages_started"] == 0
    assert latest["autonomous_state"].status == "completed"
    assert latest["autonomous_state"].task_id == "diag-1"

    # A second control step grows the checkpoint history.
    _run_control_step("diag-1", database_path)

    second = inspect_autonomous_graph_checkpoints(
        task_id="diag-1",
        database_path=database_path,
    )
    assert second.checkpoint_count > first.checkpoint_count


def test_inspect_unknown_thread_returns_empty_latest(
    tmp_path: Path,
) -> None:
    database_path = tmp_path / "autonomous-graph.sqlite3"
    _run_control_step("diag-a", database_path)

    diagnostics = inspect_autonomous_graph_checkpoints(
        task_id="diag-b",
        database_path=database_path,
    )

    assert diagnostics.database_exists is True
    assert diagnostics.checkpoint_count == 0
    assert diagnostics.latest is None


def test_cli_graph_status_reports_consistent_checkpoint(
    tmp_path: Path,
    capsys,
) -> None:
    state_root = tmp_path / "state-root"
    task_id = "diag-task"
    task_directory = _task_directory(state_root, task_id)
    task_directory.mkdir(parents=True)

    save_autonomous_state(
        _state(task_id, status="completed"),
        task_directory,
    )
    _run_control_step(
        task_id,
        autonomous_graph_database_path(task_directory),
    )

    exit_code = main(
        [
            "autonomous-graph-status",
            "--task-id",
            task_id,
            "--state-root",
            str(state_root),
        ]
    )

    output = capsys.readouterr().out

    assert exit_code == 0
    assert (
        f"Autonomous graph diagnostics: {task_id}" in output
    )
    assert "(exists)" in output
    assert "Checkpoint count: " in output
    assert (
        "Latest checkpoint: status=completed, "
        "next_action=stop, reached_node=stop, "
        "loop_directive=break, stages_started=0"
    ) in output
    assert (
        "Authoritative state status: completed" in output
    )
    assert (
        "Consistency: checkpoint status matches "
        "authoritative state"
    ) in output


def test_cli_graph_status_mismatch_is_advisory(
    tmp_path: Path,
    capsys,
) -> None:
    state_root = tmp_path / "state-root"
    task_id = "diag-drift"
    task_directory = _task_directory(state_root, task_id)
    task_directory.mkdir(parents=True)

    _run_control_step(
        task_id,
        autonomous_graph_database_path(task_directory),
    )
    # The authoritative JSON moved on after the checkpoint:
    # the verdict must stay advisory, exit code must stay 0.
    save_autonomous_state(
        _state(task_id, status="paused"),
        task_directory,
    )

    exit_code = main(
        [
            "autonomous-graph-status",
            "--task-id",
            task_id,
            "--state-root",
            str(state_root),
        ]
    )

    output = capsys.readouterr().out

    assert exit_code == 0
    assert (
        "Consistency: checkpoint status differs from "
        "authoritative state (advisory only"
    ) in output


def test_cli_graph_status_handles_missing_database(
    tmp_path: Path,
    capsys,
) -> None:
    state_root = tmp_path / "state-root"
    task_id = "diag-empty"
    task_directory = _task_directory(state_root, task_id)
    task_directory.mkdir(parents=True)

    save_autonomous_state(
        _state(task_id, status="completed"),
        task_directory,
    )

    exit_code = main(
        [
            "autonomous-graph-status",
            "--task-id",
            task_id,
            "--state-root",
            str(state_root),
        ]
    )

    output = capsys.readouterr().out

    assert exit_code == 0
    assert "(missing)" in output
    assert "Checkpoint count: 0" in output
    assert "Latest checkpoint: none" in output
    assert "Consistency: no checkpoint to compare" in output


def test_cli_graph_status_json_payload(
    tmp_path: Path,
    capsys,
) -> None:
    state_root = tmp_path / "state-root"
    task_id = "diag-json"
    task_directory = _task_directory(state_root, task_id)
    task_directory.mkdir(parents=True)

    save_autonomous_state(
        _state(task_id, status="completed"),
        task_directory,
    )
    _run_control_step(
        task_id,
        autonomous_graph_database_path(task_directory),
    )

    exit_code = main(
        [
            "autonomous-graph-status",
            "--task-id",
            task_id,
            "--state-root",
            str(state_root),
            "--json",
        ]
    )

    assert exit_code == 0

    payload = json.loads(capsys.readouterr().out)

    assert payload["task_id"] == task_id
    assert payload["database_exists"] is True
    assert payload["checkpoint_count"] >= 1
    assert payload["latest_checkpoint"]["status"] == "completed"
    assert payload["latest_checkpoint"]["next_action"] == "stop"
    assert payload["latest_checkpoint"]["reached_node"] == "stop"
    assert (
        payload["latest_checkpoint"]["loop_directive"] == "break"
    )
    assert payload["authoritative_status"] == "completed"
    assert payload["checkpoint_matches_authority"] is True


def test_cli_graph_status_rejects_unknown_task(
    tmp_path: Path,
    capsys,
) -> None:
    exit_code = main(
        [
            "autonomous-graph-status",
            "--task-id",
            "diag-absent",
            "--state-root",
            str(tmp_path / "state-root"),
        ]
    )

    assert exit_code == 2
    assert (
        "Autonomous task does not exist"
        in capsys.readouterr().err
    )
