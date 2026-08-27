from pathlib import Path

from long_agent_orchestrator.backends.claude.process import ClaudeRunner


def test_runner_parses_usage_metrics(tmp_path: Path) -> None:
    fake_claude = tmp_path / "fake_claude.sh"

    fake_claude.write_text(
        """#!/usr/bin/env bash
cat <<'JSON'
{
  "is_error": false,
  "terminal_reason": "completed",
  "subtype": "success",
  "session_id": "usage-session",
  "num_turns": 3,
  "total_cost_usd": 0.125,
  "usage": {
    "input_tokens": 1200,
    "output_tokens": 80,
    "cache_read_input_tokens": 300,
    "cache_creation_input_tokens": 100
  }
}
JSON
""",
        encoding="utf-8",
    )
    fake_claude.chmod(0o755)

    runner = ClaudeRunner(
        working_directory=Path.cwd(),
        executable=str(fake_claude),
    )

    result = runner.run("测试用量解析。")

    assert result.success is True
    assert result.total_cost_usd == 0.125
    assert result.input_tokens == 1200
    assert result.output_tokens == 80
    assert result.cache_read_input_tokens == 300
    assert result.cache_creation_input_tokens == 100
