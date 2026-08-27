from pathlib import Path

import pytest

from long_agent_orchestrator.backends.claude.process import ClaudeRunner


def test_claude_runner_passes_permission_arguments(
    tmp_path: Path,
) -> None:
    arguments_path = tmp_path / "arguments.txt"
    fake_claude = tmp_path / "fake_claude.sh"

    fake_claude.write_text(
        f"""#!/usr/bin/env bash
printf '%s\\n' "$@" > '{arguments_path}'
cat <<'JSON'
{{
  "is_error": false,
  "terminal_reason": "completed",
  "subtype": "success",
  "session_id": "permission-session",
  "num_turns": 1,
  "usage": {{
    "input_tokens": 10,
    "output_tokens": 5
  }},
  "result": "ok"
}}
JSON
""",
        encoding="utf-8",
    )
    fake_claude.chmod(0o755)

    runner = ClaudeRunner(
        working_directory=tmp_path,
        executable=str(fake_claude),
        timeout_seconds=5,
    )

    result = runner.run(
        "Test permission arguments",
        permission_mode="acceptEdits",
        allowed_tools=(
            "Read",
            "Write",
            "Bash(python -m unittest:*)",
        ),
    )

    arguments = arguments_path.read_text(encoding="utf-8").splitlines()

    assert result.success
    assert "--permission-mode" in arguments
    assert "acceptEdits" in arguments
    assert "--allowedTools" in arguments
    assert "Read,Write,Bash(python -m unittest:*)" in arguments


def test_claude_runner_rejects_invalid_permission_mode(
    tmp_path: Path,
) -> None:
    runner = ClaudeRunner(
        working_directory=tmp_path,
        executable="/missing/claude",
        timeout_seconds=5,
    )

    with pytest.raises(
        ValueError,
        match="Unsupported permission mode",
    ):
        runner.run(
            "Invalid permission mode",
            permission_mode="invalid-mode",
        )
