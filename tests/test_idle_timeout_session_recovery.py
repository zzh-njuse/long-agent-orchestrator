from pathlib import Path

import pytest

from long_agent_orchestrator.autonomous_state import AutonomousState
from long_agent_orchestrator.backends.claude.process import ClaudeRunner
from long_agent_orchestrator.cli import (
    _should_resume_interrupted_plan_session,
)


def test_monitor_stop_preserves_session_turns_usage_and_cost(
    tmp_path: Path,
) -> None:
    script = tmp_path / "claude-term-result.sh"
    script.write_text(
        """#!/usr/bin/env bash
emit_result() {
cat <<'JSON'
{
  "is_error": true,
  "terminal_reason": "aborted_streaming",
  "subtype": "error_during_execution",
  "session_id": "session-from-sigterm",
  "num_turns": 29,
  "total_cost_usd": 7.34441,
  "usage": {
    "input_tokens": 1017207,
    "output_tokens": 66257,
    "cache_read_input_tokens": 11,
    "cache_creation_input_tokens": 22
  },
  "errors": ["inner execution stopped"],
  "result": "partial result"
}
JSON
}
trap 'emit_result; exit 143' TERM
while true; do
  sleep 1
done
""",
        encoding="utf-8",
    )
    script.chmod(0o755)

    runner = ClaudeRunner(
        working_directory=tmp_path,
        executable=str(script),
        timeout_seconds=10,
    )

    result = runner.run(
        "test prompt",
        process_monitor_callback=lambda _pid: "idle_timeout",
        process_monitor_interval_seconds=0.05,
    )

    assert result.success is False

    # The outer monitor remains authoritative about why execution ended.
    assert result.terminal_reason == "idle_timeout"
    assert result.failure_kind == "idle_timeout"

    # But Claude's final JSON metadata must survive the termination.
    assert result.session_id == "session-from-sigterm"
    assert result.num_turns == 29
    assert result.input_tokens == 1_017_207
    assert result.output_tokens == 66_257
    assert result.cache_read_input_tokens == 11
    assert result.cache_creation_input_tokens == 22
    assert result.total_cost_usd == pytest.approx(7.34441)
    assert result.result == "partial result"
    assert "inner execution stopped" in result.errors


def test_monitor_stop_without_json_keeps_existing_failure_behavior(
    tmp_path: Path,
) -> None:
    script = tmp_path / "claude-no-json.sh"
    script.write_text(
        """#!/usr/bin/env bash
trap 'echo not-json; exit 143' TERM
while true; do
  sleep 1
done
""",
        encoding="utf-8",
    )
    script.chmod(0o755)

    runner = ClaudeRunner(
        working_directory=tmp_path,
        executable=str(script),
        timeout_seconds=10,
    )

    result = runner.run(
        "test prompt",
        process_monitor_callback=lambda _pid: "idle_timeout",
        process_monitor_interval_seconds=0.05,
    )

    assert result.success is False
    assert result.terminal_reason == "idle_timeout"
    assert result.session_id is None
    assert result.input_tokens == 0
    assert result.output_tokens == 0


def make_blocked_state(
    *,
    failure_kind: str | None = "idle_timeout",
    session_id: str | None = "resume-me",
    attempted_stage: int | None = None,
    stage_count: int = 2,
) -> AutonomousState:
    return AutonomousState(
        task_id="task-001",
        repository_path="/tmp/repository",
        task_description="test task",
        base_commit="abc123",
        status="blocked",
        failure_kind=failure_kind,
        claude_session_id=session_id,
        stage_count=stage_count,
        interrupted_resume_attempted_stage=attempted_stage,
    )


@pytest.mark.parametrize(
    ("failure_kind", "expected"),
    [
        ("idle_timeout", True),
        ("timeout", True),
        ("max_turns", False),
        ("context_limit", False),
        ("process_error", False),
        (None, False),
    ],
)
def test_only_timeout_failures_reuse_interrupted_session(
    failure_kind: str | None,
    expected: bool,
) -> None:
    state = make_blocked_state(failure_kind=failure_kind)

    assert (
        _should_resume_interrupted_plan_session(state)
        is expected
    )


def test_interrupted_resume_requires_session_id() -> None:
    state = make_blocked_state(session_id=None)

    assert _should_resume_interrupted_plan_session(state) is False


def test_same_stage_timeout_session_is_resumed_only_once() -> None:
    # stage_count=2 means the currently unfinished stage is stage 3.
    state = make_blocked_state(
        stage_count=2,
        attempted_stage=3,
    )

    assert _should_resume_interrupted_plan_session(state) is False


def test_prior_stage_recovery_does_not_block_new_stage_recovery() -> None:
    # Stage 3 was once recovered, but stage_count=3 means stage 4 is now the
    # unfinished stage and therefore gets its own single recovery allowance.
    state = make_blocked_state(
        stage_count=3,
        attempted_stage=3,
    )

    assert _should_resume_interrupted_plan_session(state) is True


def test_nonblocked_state_never_reuses_timeout_session() -> None:
    state = make_blocked_state()
    state.status = "paused"

    assert _should_resume_interrupted_plan_session(state) is False
