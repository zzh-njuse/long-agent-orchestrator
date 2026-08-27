from pathlib import Path

from long_agent_orchestrator.backends.claude.process import ClaudeRunner


def test_process_started_callback_receives_child_pid(tmp_path: Path) -> None:
    script = tmp_path / "fake_claude.sh"
    script.write_text(
        """#!/usr/bin/env bash
cat <<'JSON'
{
  "is_error": false,
  "terminal_reason": "completed",
  "subtype": "success",
  "session_id": "callback-session",
  "num_turns": 1,
  "total_cost_usd": 0,
  "usage": {},
  "result": "ok",
  "errors": []
}
JSON
""",
        encoding="utf-8",
    )
    script.chmod(0o755)

    seen: list[int] = []
    runner = ClaudeRunner(
        working_directory=tmp_path,
        executable=str(script),
    )

    result = runner.run(
        "test prompt",
        process_started_callback=seen.append,
    )

    assert result.success is True
    assert len(seen) == 1
    assert seen[0] > 0
