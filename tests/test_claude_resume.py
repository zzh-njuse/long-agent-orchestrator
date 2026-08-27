import json
from pathlib import Path

import pytest

from long_agent_orchestrator.backends.claude.logged_claude_runner import (
    LoggedClaudeRunner,
)


def test_logged_runner_passes_resume_session_id(tmp_path: Path) -> None:
    project_path = Path.cwd()
    fake_claude = project_path / "tests/fixtures/fake_claude_resume.sh"

    runner = LoggedClaudeRunner(
        working_directory=project_path,
        run_directory=tmp_path / "runs",
        executable=str(fake_claude),
        timeout_seconds=5,
    )

    result, log_path = runner.run(
        "继续上一轮任务。",
        max_turns=2,
        resume_session_id="resume-session-123",
        task_id="task-001",
        node_name="implement",
    )

    assert result.success is True
    assert result.session_id == "resume-session-123"
    assert result.structured_output == {
        "status": "ok",
        "resumed": True,
    }

    record = json.loads(log_path.read_text(encoding="utf-8"))
    assert record["result"]["session_id"] == "resume-session-123"


def test_blank_resume_session_id_is_rejected(tmp_path: Path) -> None:
    project_path = Path.cwd()
    fake_claude = project_path / "tests/fixtures/fake_claude_resume.sh"

    runner = LoggedClaudeRunner(
        working_directory=project_path,
        run_directory=tmp_path / "runs",
        executable=str(fake_claude),
    )

    with pytest.raises(
        ValueError,
        match="resume_session_id must not be blank",
    ):
        runner.run(
            "继续任务。",
            resume_session_id="   ",
        )
