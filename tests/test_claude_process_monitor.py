import time
from pathlib import Path

from long_agent_orchestrator.backends.claude.process import (
    ClaudeRunner,
    ClaudeRunResult,
)


def test_process_monitor_can_stop_claude_process(tmp_path: Path) -> None:
    script = tmp_path / "slow-claude.sh"
    script.write_text(
        "#!/usr/bin/env bash\n"
        "sleep 30\n",
        encoding="utf-8",
    )
    script.chmod(0o755)

    calls: list[int] = []

    def monitor(pid: int) -> str | None:
        calls.append(pid)
        return "context_guard"

    runner = ClaudeRunner(
        working_directory=tmp_path,
        executable=str(script),
        timeout_seconds=10,
    )

    started = time.monotonic()
    result = runner.run(
        "test prompt",
        process_monitor_callback=monitor,
        process_monitor_interval_seconds=0.05,
    )

    assert time.monotonic() - started < 5
    assert calls
    assert result.success is False
    assert result.terminal_reason == "context_guard"
    assert result.failure_kind == "context_limit"


def test_context_length_api_error_is_classified() -> None:
    result = ClaudeRunResult(
        exit_code=1,
        duration_seconds=1,
        terminal_reason="api_error",
        errors=[
            "the prompt length 220000 must less than the maximum input length 202752"
        ],
    )

    assert result.failure_kind == "context_limit"
