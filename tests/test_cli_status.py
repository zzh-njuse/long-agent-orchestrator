import json
from pathlib import Path

import pytest

from long_agent_orchestrator.cli import main
from long_agent_orchestrator.task_state import (
    TaskState,
    create_initial_task_state,
)


def _create_blocked_state() -> TaskState:
    state = create_initial_task_state(
        task_id="status-task",
        repository_path="/workspace/project",
        task_description="测试 status 命令",
        base_commit="abc123",
    )
    state["phase"] = "blocked"
    state["run_status"] = "blocked"
    state["blocked_from_phase"] = "execute"
    state["failure_kind"] = "timeout"
    state["last_error"] = "Claude Code timed out"
    state["budget_usage"] = {
        "calls": 4,
        "cost_usd": 1.0,
        "input_tokens": 9000,
        "output_tokens": 500,
        "total_tokens": 9500,
        "runtime_seconds": 200.0,
    }

    return state


def test_cli_status_reads_task_without_invocation(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    state = _create_blocked_state()

    def fake_load_task_state(
        *,
        task_id: str,
        database_path: Path,
    ) -> TaskState | None:
        assert task_id == "status-task"
        assert database_path.name == "checkpoints.sqlite3"
        return state

    monkeypatch.setattr(
        "long_agent_orchestrator.cli.load_task_state",
        fake_load_task_state,
    )

    exit_code = main(
        [
            "status",
            "--task-id",
            "status-task",
            "--state-root",
            str(tmp_path / "state"),
            "--json",
        ]
    )

    captured = capsys.readouterr()
    payload = json.loads(captured.out)

    assert exit_code == 0
    assert captured.err == ""

    assert payload["phase"] == "blocked"
    assert payload["run_status"] == "blocked"
    assert payload["blocked_from_phase"] == "execute"
    assert payload["failure_kind"] == "timeout"

    assert payload["resumed"] is True
    assert payload["invoked"] is False
    assert payload["budget_usage"]["calls"] == 4
    assert payload["budget_usage"]["total_tokens"] == 9500


def test_cli_status_requires_existing_task(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    exit_code = main(
        [
            "status",
            "--task-id",
            "missing-status-task",
            "--state-root",
            str(tmp_path / "state"),
        ]
    )

    captured = capsys.readouterr()

    assert exit_code == 2
    assert "Task does not exist" in captured.err
