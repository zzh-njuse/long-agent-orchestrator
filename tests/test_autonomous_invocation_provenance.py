"""Durable provenance tests for autonomous model invocations."""

import json
from pathlib import Path

from long_agent_orchestrator.autonomous_invocation import (
    AutonomousInvocationService,
)
from long_agent_orchestrator.autonomous_runtime import (
    AutonomousInvocationContext,
)
from long_agent_orchestrator.autonomous_state import (
    AutonomousState,
    load_autonomous_state,
    save_autonomous_state,
)
from long_agent_orchestrator.failure_provenance import (
    FailureSignalProvenance,
    UnhandledStopProvenance,
)


def _state(repository: Path) -> AutonomousState:
    return AutonomousState(
        task_id="provenance-task",
        repository_path=str(repository),
        task_description="Persist invocation provenance.",
        base_commit="abc123",
    )


def _write_fake_claude(
    executable: Path,
    *,
    payload: dict[str, object],
) -> None:
    executable.write_text(
        f"""#!/usr/bin/env python3
import json

print(json.dumps({payload!r}))
""",
        encoding="utf-8",
    )
    executable.chmod(0o755)


def _service(
    *,
    repository: Path,
    task_directory: Path,
    executable: Path,
) -> AutonomousInvocationService:
    return AutonomousInvocationService(
        runtime=AutonomousInvocationContext(
            task_directory=task_directory,
            repository_path=repository,
            claude_executable=str(executable),
        ),
        utc_now_iso=lambda: "2026-08-24T00:00:00+00:00",
        seconds_since=lambda _value: 0.0,
        repository_latest_mtime=lambda _path: 0.0,
    )


def test_legacy_state_json_defaults_new_provenance_fields_to_none(
    tmp_path: Path,
) -> None:
    task_directory = tmp_path / "task"
    task_directory.mkdir()
    (task_directory / "autonomous-state.json").write_text(
        json.dumps(
            {
                "schema_version": 1,
                "task_id": "legacy-task",
                "repository_path": "/legacy/repository",
                "task_description": "Legacy state.",
                "base_commit": "abc123",
            }
        ),
        encoding="utf-8",
    )

    loaded = load_autonomous_state(task_directory)

    assert loaded is not None
    assert loaded.failure_signal_provenance is None
    assert loaded.last_call_failure_kind is None
    assert loaded.last_call_subtype is None
    assert loaded.last_unhandled_stop is None


def test_provenance_fields_survive_state_save_load_roundtrip(
    tmp_path: Path,
) -> None:
    repository = tmp_path / "repository"
    task_directory = tmp_path / "task"
    repository.mkdir()
    task_directory.mkdir()
    state = _state(repository)
    state.failure_signal_provenance = FailureSignalProvenance(
        signal="process_error",
        producer_domain="autonomous_invocation",
        cause="runner_process_exited_without_result",
        call_kind="development",
        runner_subtype="error_during_execution",
        stage_id="stage-001",
        attempts_used=1,
        max_attempts=2,
    )
    state.last_call_failure_kind = "process_error"
    state.last_call_subtype = "error_during_execution"
    state.last_unhandled_stop = UnhandledStopProvenance(
        status="blocked",
        last_stage_result="development_blocked",
        failure_kind="process_error",
        handoff_ready=False,
        plan_required=True,
        stage_attempt_retry_pending=False,
        stages_started=1,
        max_stages=40,
    )

    save_autonomous_state(state, task_directory)
    loaded = load_autonomous_state(task_directory)

    assert loaded is not None
    assert loaded.failure_signal_provenance == state.failure_signal_provenance
    assert loaded.last_call_failure_kind == "process_error"
    assert loaded.last_call_subtype == "error_during_execution"
    assert loaded.last_unhandled_stop == state.last_unhandled_stop


def test_invocation_persists_context_limit_cause_without_retry(
    tmp_path: Path,
) -> None:
    repository = tmp_path / "repository"
    task_directory = tmp_path / "task"
    executable = tmp_path / "fake-claude.py"
    repository.mkdir()
    task_directory.mkdir()
    _write_fake_claude(
        executable,
        payload={
            "is_error": True,
            "terminal_reason": "api_error",
            "subtype": "error_api",
            "session_id": "context-limit-session",
            "num_turns": 1,
            "total_cost_usd": 0.01,
            "usage": {
                "input_tokens": 10,
                "output_tokens": 2,
            },
            "result": (
                "API Error: 400 Inference failed: Prompt length exceeds the maximum input length"
            ),
        },
    )
    state = _state(repository)

    result = _service(
        repository=repository,
        task_directory=task_directory,
        executable=executable,
    ).run(
        state=state,
        max_turns=3,
        prompt="Produce a result.",
        call_kind="task_audit_phase_b_final_verdict",
        include_environment_capabilities=False,
    )

    assert result.outcome.result.terminal_reason == "api_error"
    assert result.outcome.result.failure_kind == "context_limit"
    assert result.outcome.retry_count == 0
    assert result.outcome.retry_exhausted is False
    assert state.last_call_terminal_reason == "api_error"
    assert state.last_call_failure_kind == "context_limit"
    assert state.last_call_subtype == "error_api"
    assert state.last_call_retry_count == 0

    loaded = load_autonomous_state(task_directory)

    assert loaded is not None
    assert loaded.last_call_terminal_reason == "api_error"
    assert loaded.last_call_failure_kind == "context_limit"
    assert loaded.last_call_subtype == "error_api"
    assert loaded.last_call_retry_count == 0


def test_successful_invocation_clears_stale_optional_result_provenance(
    tmp_path: Path,
) -> None:
    repository = tmp_path / "repository"
    task_directory = tmp_path / "task"
    executable = tmp_path / "fake-claude.py"
    repository.mkdir()
    task_directory.mkdir()
    _write_fake_claude(
        executable,
        payload={
            "is_error": False,
            "terminal_reason": "completed",
            "session_id": "success-session",
            "num_turns": 1,
            "total_cost_usd": 0.01,
            "usage": {
                "input_tokens": 4,
                "output_tokens": 2,
            },
            "result": "done",
        },
    )
    state = _state(repository)
    state.last_call_failure_kind = "context_limit"
    state.last_call_subtype = "error_api"

    result = _service(
        repository=repository,
        task_directory=task_directory,
        executable=executable,
    ).run(
        state=state,
        max_turns=3,
        prompt="Produce a result.",
        call_kind="development",
        include_environment_capabilities=False,
    )

    assert result.outcome.success is True
    assert state.last_call_failure_kind is None
    assert state.last_call_subtype is None

    loaded = load_autonomous_state(task_directory)

    assert loaded is not None
    assert loaded.last_call_failure_kind is None
    assert loaded.last_call_subtype is None
