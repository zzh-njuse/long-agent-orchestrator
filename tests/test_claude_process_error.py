from pathlib import Path

from long_agent_orchestrator.backends.claude.process import ClaudeRunner


def test_missing_claude_executable_returns_process_error() -> None:
    runner = ClaudeRunner(
        working_directory=Path.cwd(),
        executable="/definitely/missing/claude",
        timeout_seconds=1,
    )

    result = runner.run(
        "不会真正执行。",
        max_turns=1,
    )

    assert result.success is False
    assert result.terminal_reason == "process_error"
    assert result.subtype == "error_process_start"
    assert result.failure_kind == "process_error"
    assert result.errors
