import json
from pathlib import Path

from long_agent_orchestrator.backends.claude.logged_claude_runner import (
    LoggedClaudeRunner,
)


def test_logged_runner_executes_and_writes_log(tmp_path: Path) -> None:
    project_path = Path.cwd()
    fake_claude = project_path / "tests/fixtures/fake_claude_success.sh"
    run_directory = tmp_path / "runs"

    runner = LoggedClaudeRunner(
        working_directory=project_path,
        run_directory=run_directory,
        executable=str(fake_claude),
        timeout_seconds=5,
    )

    result, log_path = runner.run(
        "测试提示词",
        max_turns=1,
        task_id="task-001",
        node_name="inspect",
        metadata={"attempt": 1},
    )

    assert result.success is True
    assert result.session_id == "fake-session"
    assert log_path.exists()

    record = json.loads(log_path.read_text(encoding="utf-8"))

    assert record["task_id"] == "task-001"
    assert record["node_name"] == "inspect"
    assert record["metadata"] == {
        "attempt": 1,
        "effort": "max",
    }
    assert record["result"]["session_id"] == "fake-session"
