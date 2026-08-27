from pathlib import Path

from long_agent_orchestrator.backends.claude.process import ClaudeRunner


def test_claude_runner_timeout() -> None:
    project_path = Path.cwd()
    fake_claude = project_path / "tests/fixtures/fake_claude_sleep.sh"

    runner = ClaudeRunner(
        working_directory=project_path,
        executable=str(fake_claude),
        timeout_seconds=0.2,
    )

    result = runner.run(
        "This prompt will be ignored.",
        max_turns=1,
    )

    assert result.success is False
    assert result.timed_out is True
    assert result.terminal_reason == "timeout"
    assert result.subtype == "error_timeout"
    assert result.failure_kind == "timeout"
    assert result.duration_seconds < 6
    assert result.errors
