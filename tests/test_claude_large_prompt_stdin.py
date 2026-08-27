import json
from pathlib import Path

from long_agent_orchestrator.backends.claude.process import (
    ClaudeRunner,
)


def _response() -> str:
    return json.dumps(
        {
            "is_error": False,
            "terminal_reason": "completed",
            "subtype": "success",
            "session_id": "large-prompt-session",
            "num_turns": 1,
            "total_cost_usd": 0.0,
            "usage": {
                "input_tokens": 1,
                "output_tokens": 1,
                "cache_read_input_tokens": 0,
                "cache_creation_input_tokens": 0,
            },
            "result": "ok",
        }
    )


def test_large_prompt_uses_stdin(
    tmp_path: Path,
) -> None:
    stdin_path = tmp_path / "stdin.txt"
    args_path = tmp_path / "args.txt"
    fake = tmp_path / "fake_claude.sh"

    fake.write_text(
        f"""#!/usr/bin/env bash
set -euo pipefail
printf '%s\\n' "$@" > "{args_path}"
cat > "{stdin_path}"
cat <<'JSON'
{_response()}
JSON
""",
        encoding="utf-8",
    )
    fake.chmod(0o755)

    prompt = "large-prompt-" * 12_000

    assert len(prompt.encode("utf-8")) > 131_072

    result = ClaudeRunner(
        working_directory=tmp_path,
        executable=str(fake),
        timeout_seconds=5,
    ).run(
        prompt,
        max_turns=1,
    )

    assert result.success is True

    assert (
        stdin_path.read_text(encoding="utf-8")
        == prompt
    )

    arguments = args_path.read_text(
        encoding="utf-8"
    ).splitlines()

    assert "-p" in arguments
    assert prompt not in arguments
    assert "--output-format" in arguments
    assert "json" in arguments


def test_large_prompt_survives_monitor_checks(
    tmp_path: Path,
) -> None:
    stdin_path = tmp_path / "stdin.txt"
    fake = tmp_path / "fake_claude.sh"

    fake.write_text(
        f"""#!/usr/bin/env bash
set -euo pipefail
sleep 0.15
cat > "{stdin_path}"
cat <<'JSON'
{_response()}
JSON
""",
        encoding="utf-8",
    )
    fake.chmod(0o755)

    prompt = "monitor-large-prompt-" * 10_000

    assert len(prompt.encode("utf-8")) > 131_072

    monitor_calls: list[int] = []

    def monitor(pid: int) -> str | None:
        monitor_calls.append(pid)
        return None

    result = ClaudeRunner(
        working_directory=tmp_path,
        executable=str(fake),
        timeout_seconds=3,
    ).run(
        prompt,
        max_turns=1,
        process_monitor_callback=monitor,
        process_monitor_interval_seconds=0.02,
    )

    assert result.success is True

    assert (
        stdin_path.read_text(encoding="utf-8")
        == prompt
    )

    assert len(monitor_calls) >= 2


def test_large_prompt_timeout_does_not_deadlock(
    tmp_path: Path,
) -> None:
    fake = tmp_path / "fake_claude.sh"

    # Never reads stdin. A large write can fill the pipe.
    # The main runner must still be able to time out and
    # terminate the child process.
    fake.write_text(
        """#!/usr/bin/env bash
set -euo pipefail
sleep 5
""",
        encoding="utf-8",
    )
    fake.chmod(0o755)

    prompt = "timeout-large-prompt-" * 10_000

    assert len(prompt.encode("utf-8")) > 131_072

    result = ClaudeRunner(
        working_directory=tmp_path,
        executable=str(fake),
        timeout_seconds=0.1,
    ).run(
        prompt,
        max_turns=1,
    )

    assert result.success is False
    assert result.timed_out is True
    assert result.terminal_reason == "timeout"
    assert result.subtype == "error_timeout"


def test_small_prompt_retains_argv_transport(
    tmp_path: Path,
) -> None:
    args_path = tmp_path / "args.txt"
    fake = tmp_path / "fake_claude.sh"

    fake.write_text(
        f"""#!/usr/bin/env bash
set -euo pipefail
printf '%s\\n' "$@" > "{args_path}"
cat <<'JSON'
{_response()}
JSON
""",
        encoding="utf-8",
    )
    fake.chmod(0o755)

    prompt = "small prompt"

    result = ClaudeRunner(
        working_directory=tmp_path,
        executable=str(fake),
        timeout_seconds=5,
    ).run(
        prompt,
        max_turns=1,
    )

    assert result.success is True

    arguments = args_path.read_text(
        encoding="utf-8"
    ).splitlines()

    assert "-p" in arguments
    assert prompt in arguments
