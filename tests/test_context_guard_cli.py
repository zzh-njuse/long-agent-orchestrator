import json
import subprocess
from pathlib import Path

from long_agent_orchestrator.autonomous_state import load_autonomous_state
from long_agent_orchestrator.cli import _task_directory, main
from tests.fake_claude_helpers import (
    claude_json_response,
    handoff_write_bash,
    stage_result_write_bash,
    write_fake_script,
)


def _run_git(repository_path: Path, *arguments: str) -> str:
    completed = subprocess.run(
        ["git", *arguments],
        cwd=repository_path,
        check=True,
        capture_output=True,
        text=True,
    )
    return completed.stdout.strip()


def _initialize_repository(repository_path: Path) -> None:
    repository_path.mkdir()
    _run_git(repository_path, "init")
    _run_git(repository_path, "config", "user.email", "test@example.com")
    _run_git(repository_path, "config", "user.name", "Test")
    (repository_path / "README.md").write_text("# test\n", encoding="utf-8")
    _run_git(repository_path, "add", "README.md")
    _run_git(repository_path, "commit", "-m", "Initial commit")


def test_context_guard_stops_large_session_and_runs_fresh_finalizer(
    tmp_path: Path,
) -> None:
    repository = tmp_path / "repository"
    _initialize_repository(repository)

    state_root = tmp_path / "state"
    metrics = tmp_path / "request-metrics.ndjson"
    metrics.write_text("", encoding="utf-8")
    invocation_counter = tmp_path / "invocations.txt"

    metric_payload = json.dumps(
        {
            "timestamp": "2026-07-27T00:00:00Z",
            "model": "glm-5.2",
            "rawBodyBytes": 550,
            "messages": {"totalBytes": 450, "count": 3},
            "tools": {"totalBytes": 100, "count": 2},
        }
    )

    fake_claude = write_fake_script(
        tmp_path / "fake-claude.sh",
        f"""
COUNT=0
if [ -f "{invocation_counter}" ]; then
  COUNT=$(cat "{invocation_counter}")
fi
COUNT=$((COUNT + 1))
printf '%s' "$COUNT" > "{invocation_counter}"

if [ "$COUNT" -eq 1 ]; then
  printf '%s\\n' '{metric_payload}' >> "{metrics}"
  sleep 30
  exit 0
fi

{handoff_write_bash()}
{stage_result_write_bash(outcome="stage_complete")}
{claude_json_response(session_id="fresh-finalizer")}
""",
    )

    exit_code = main(
        [
            "autonomous-start",
            "--task-id",
            "context-guard-task",
            "--state-root",
            str(state_root),
            "--repository",
            str(repository),
            "--description",
            "Perform one test stage.",
            "--claude-executable",
            str(fake_claude),
            "--context-guard",
            "--context-metrics-file",
            str(metrics),
            "--context-warning-bytes",
            "400",
            "--context-hard-limit-bytes",
            "500",
            "--context-poll-seconds",
            "0.05",
            # 本测试聚焦“context guard 触发 fresh finalizer”的单阶段契约；
            # Round 2 起 start 默认续跑后续阶段，这里限制阶段预算。
            "--max-stages",
            "1",
        ]
    )

    assert exit_code == 1
    task_directory = _task_directory(state_root, "context-guard-task")
    state = load_autonomous_state(task_directory)
    assert state is not None
    assert state.status == "paused"
    assert state.last_stage_result == "stage_complete"
    assert state.segment_count == 2
    assert state.stage_count == 1
    assert state.context_rotation_count == 1
    assert state.context_guard_triggered_at is not None
    assert state.latest_request_body_bytes == 550
    assert state.context_guard_level == "hard_limit"
    assert state.active_context_guard_level is None
    assert state.last_finalizer_session_id == "fresh-finalizer"
    assert invocation_counter.read_text(encoding="utf-8") == "2"


def test_usage_source_stops_large_context_and_runs_fresh_finalizer(
    tmp_path: Path,
) -> None:
    # 3.6 generalization: no metrics file → provider-agnostic usage source.
    # The fake Claude emits one assistant usage event whose context tokens
    # exceed the hard limit, then idles; the guard must stop the session
    # and rotate to a fresh-session finalizer.
    repository = tmp_path / "repository"
    _initialize_repository(repository)

    state_root = tmp_path / "state"
    invocation_counter = tmp_path / "invocations.txt"

    usage_event = json.dumps(
        {
            "type": "assistant",
            "message": {
                "usage": {
                    "input_tokens": 120,
                    "cache_read_input_tokens": 60,
                    "cache_creation_input_tokens": 10,
                    "output_tokens": 5,
                }
            },
        }
    )

    fake_claude = write_fake_script(
        tmp_path / "fake-claude.sh",
        f"""
COUNT=0
if [ -f "{invocation_counter}" ]; then
  COUNT=$(cat "{invocation_counter}")
fi
COUNT=$((COUNT + 1))
printf '%s' "$COUNT" > "{invocation_counter}"

if [ "$COUNT" -eq 1 ]; then
  printf '%s\\n' '{usage_event}'
  sleep 30
  exit 0
fi

{handoff_write_bash()}
{stage_result_write_bash(outcome="stage_complete")}
{claude_json_response(session_id="fresh-finalizer")}
""",
    )

    exit_code = main(
        [
            "autonomous-start",
            "--task-id",
            "usage-guard-task",
            "--state-root",
            str(state_root),
            "--repository",
            str(repository),
            "--description",
            "Perform one test stage.",
            "--claude-executable",
            str(fake_claude),
            "--context-guard",
            "--context-window-tokens",
            "300",
            "--context-warning-tokens",
            "120",
            "--context-hard-limit-tokens",
            "150",
            "--context-poll-seconds",
            "0.05",
            "--max-stages",
            "1",
        ]
    )

    assert exit_code == 1
    task_directory = _task_directory(state_root, "usage-guard-task")
    state = load_autonomous_state(task_directory)
    assert state is not None
    assert state.status == "paused"
    assert state.context_rotation_count == 1
    assert state.context_guard_triggered_at is not None
    assert state.context_metrics_file is None
    assert state.latest_request_total_context_tokens == 190
    assert state.latest_request_input_tokens == 120
    assert state.latest_request_cache_read_input_tokens == 60
    assert state.latest_request_cache_creation_input_tokens == 10
    assert state.latest_request_body_bytes is None
    assert state.context_guard_level == "hard_limit"
    assert state.last_finalizer_session_id == "fresh-finalizer"
    assert invocation_counter.read_text(encoding="utf-8") == "2"


def test_resume_preserves_context_guard_settings_without_overrides(
    tmp_path: Path,
) -> None:
    repository = tmp_path / "repository"
    _initialize_repository(repository)
    state_root = tmp_path / "state"
    metrics = tmp_path / "metrics.ndjson"
    metrics.write_text("", encoding="utf-8")

    fake_claude = write_fake_script(
        tmp_path / "fake-claude.sh",
        f"""
{handoff_write_bash()}
{stage_result_write_bash(outcome="stage_complete")}
{claude_json_response(session_id="session-one")}
""",
    )

    start_code = main(
        [
            "autonomous-start",
            "--task-id",
            "preserve-context-settings",
            "--state-root",
            str(state_root),
            "--repository",
            str(repository),
            "--description",
            "Perform stages.",
            "--claude-executable",
            str(fake_claude),
            "--context-guard",
            "--context-metrics-file",
            str(metrics),
            "--context-warning-bytes",
            "1234",
            "--context-hard-limit-bytes",
            "2345",
            "--context-poll-seconds",
            "0.25",
        ]
    )
    assert start_code == 1

    resume_code = main(
        [
            "autonomous-resume",
            "--task-id",
            "preserve-context-settings",
            "--state-root",
            str(state_root),
            "--claude-executable",
            str(fake_claude),
        ]
    )
    assert resume_code == 1

    state = load_autonomous_state(
        _task_directory(state_root, "preserve-context-settings")
    )
    assert state is not None
    assert state.context_guard_enabled is True
    assert state.context_metrics_file == str(metrics.resolve())
    assert state.context_warning_bytes == 1234
    assert state.context_hard_limit_bytes == 2345
    assert state.context_poll_seconds == 0.25
    assert state.context_window_tokens == 200_000
    assert state.context_warning_tokens == 140_000
    assert state.context_hard_limit_tokens == 170_000
