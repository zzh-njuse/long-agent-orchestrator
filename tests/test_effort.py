import json
from pathlib import Path

from long_agent_orchestrator.autonomous_state import (
    AutonomousState,
)
from long_agent_orchestrator.backends.claude.logged_claude_runner import (
    LoggedClaudeRunner,
)
from long_agent_orchestrator.cli import (
    _resolve_autonomous_effort,
    build_parser,
)


def test_legacy_autonomous_state_defaults_effort_to_max() -> None:
    state = AutonomousState.model_validate(
        {
            "task_id": "legacy-task",
            "repository_path": "/tmp/repository",
            "task_description": "Legacy state without effort.",
            "base_commit": "abc123",
        }
    )

    assert state.effort == "max"


def test_autonomous_parser_effort_defaults_and_override() -> None:
    parser = build_parser()

    start = parser.parse_args(
        [
            "autonomous-start",
            "--task-id",
            "effort-start",
            "--repository",
            "/tmp/repository",
            "--description",
            "Test effort.",
        ]
    )
    assert start.effort == "max"

    explicit_start = parser.parse_args(
        [
            "autonomous-start",
            "--task-id",
            "effort-xhigh",
            "--repository",
            "/tmp/repository",
            "--description",
            "Test xhigh effort.",
            "--effort",
            "xhigh",
        ]
    )
    assert explicit_start.effort == "xhigh"

    resume = parser.parse_args(
        [
            "autonomous-resume",
            "--task-id",
            "effort-resume",
        ]
    )
    assert resume.effort is None

    explicit_resume = parser.parse_args(
        [
            "autonomous-resume",
            "--task-id",
            "effort-resume",
            "--effort",
            "high",
        ]
    )
    assert explicit_resume.effort == "high"


def test_resume_effort_inherits_or_overrides() -> None:
    assert (
        _resolve_autonomous_effort(
            None,
            "xhigh",
        )
        == "xhigh"
    )
    assert (
        _resolve_autonomous_effort(
            "low",
            "max",
        )
        == "low"
    )


def test_logged_runner_passes_and_records_xhigh_effort(
    tmp_path: Path,
) -> None:
    args_path = tmp_path / "args.json"
    fake_claude = tmp_path / "fake_claude.py"

    fake_claude.write_text(
        f"""#!/usr/bin/env python3
import json
import sys
from pathlib import Path

Path({str(args_path)!r}).write_text(
    json.dumps(sys.argv[1:]),
    encoding="utf-8",
)

print(json.dumps({{
    "is_error": False,
    "terminal_reason": "completed",
    "subtype": "success",
    "session_id": "effort-session",
    "num_turns": 1,
    "usage": {{
        "input_tokens": 10,
        "output_tokens": 5
    }}
}}))
""",
        encoding="utf-8",
    )
    fake_claude.chmod(0o755)

    runner = LoggedClaudeRunner(
        working_directory=tmp_path,
        run_directory=tmp_path / "logs",
        executable=str(fake_claude),
    )

    result, log_path = runner.run(
        "Test xhigh effort.",
        effort="xhigh",
        metadata={"call_kind": "test"},
    )

    assert result.success is True

    arguments = json.loads(
        args_path.read_text(encoding="utf-8")
    )
    effort_index = arguments.index("--effort")

    assert arguments[effort_index + 1] == "xhigh"

    record = json.loads(
        log_path.read_text(encoding="utf-8")
    )
    assert record["metadata"] == {
        "call_kind": "test",
        "effort": "xhigh",
    }
