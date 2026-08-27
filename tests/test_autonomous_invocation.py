"""Tests for the stage-neutral autonomous invocation control plane."""

import json
from pathlib import Path

import pytest

from long_agent_orchestrator.autonomous_environment_capabilities import (
    EnvironmentCapabilitySnapshot,
)
from long_agent_orchestrator.autonomous_invocation import (
    AutonomousInvocationService,
)
from long_agent_orchestrator.autonomous_runtime import (
    AutonomousInvocationContext,
)
from long_agent_orchestrator.autonomous_state import (
    AutonomousState,
    load_autonomous_state,
)


def _write_fake_claude(
    *,
    executable: Path,
    captured_arguments: Path,
    is_error: bool = False,
) -> None:
    payload = {
        "is_error": is_error,
        "terminal_reason": (
            "invalid_json"
            if is_error
            else "completed"
        ),
        "subtype": (
            "error_invalid_json"
            if is_error
            else "success"
        ),
        "session_id": (
            "task-audit-phase-a-session"
        ),
        "num_turns": 2,
        "total_cost_usd": 0.01,
        "usage": {
            "input_tokens": 100,
            "output_tokens": 50,
        },
        "structured_output": {
            "schema_version": 1,
            "requirements": {},
        },
        "result": "phase-a-result",
    }

    executable.write_text(
        f"""#!/usr/bin/env python3
import json
import sys
from pathlib import Path

Path({str(captured_arguments)!r}).write_text(
    json.dumps(sys.argv[1:]),
    encoding="utf-8",
)

print(json.dumps({payload!r}))
""",
        encoding="utf-8",
    )

    executable.chmod(
        0o755
    )


def _state(
    repository: Path,
) -> AutonomousState:
    return AutonomousState(
        task_id="audit-task",
        repository_path=str(
            repository
        ),
        task_description=(
            "Test stage-neutral invocation."
        ),
        base_commit="abc123",
        status="paused",
        plan_required=True,
        stage_count=7,
        segment_count=3,
        current_plan_stage_id=(
            "stage-008"
        ),
        current_plan_stage_title=(
            "Existing development stage"
        ),
        current_stage_session_id=(
            "development-stage-session"
        ),
        claude_session_id=(
            "development-session"
        ),
        session_generation=4,
        handoff_ready=False,
        last_stage_result=(
            "plan_exhausted"
        ),
        last_development_session_id=(
            "development-session"
        ),
        last_finalizer_session_id=(
            "finalizer-session"
        ),
        last_completion_audit_session_id=(
            "completion-session"
        ),
    )


def _service(
    *,
    repository: Path,
    task_directory: Path,
    executable: Path,
) -> AutonomousInvocationService:
    return AutonomousInvocationService(
        runtime=(
            AutonomousInvocationContext(
                task_directory=(
                    task_directory
                ),
                repository_path=repository,
                claude_executable=str(
                    executable
                ),
                environment_capability_probe=(
                    lambda: (
                        EnvironmentCapabilitySnapshot(
                            probe_status="failed"
                        )
                    )
                ),
            )
        ),
        utc_now_iso=(
            lambda: (
                "2026-08-03T12:00:00+00:00"
            )
        ),
        seconds_since=(
            lambda _value: 0.0
        ),
        repository_latest_mtime=(
            lambda _path: 0.0
        ),
    )


def test_stage_neutral_invocation_keeps_stage_state_unchanged(
    tmp_path: Path,
) -> None:
    repository = (
        tmp_path / "repository"
    )
    task_directory = (
        tmp_path / "task"
    )

    repository.mkdir()
    task_directory.mkdir()

    captured = (
        tmp_path / "arguments.json"
    )
    executable = (
        tmp_path / "fake-claude.py"
    )

    _write_fake_claude(
        executable=executable,
        captured_arguments=captured,
    )

    state = _state(
        repository
    )

    service = _service(
        repository=repository,
        task_directory=task_directory,
        executable=executable,
    )

    result = service.run(
        state=state,
        max_turns=5,
        prompt=(
            "Create a candidate audit plan."
        ),
        call_kind=(
            "task_audit_phase_a"
        ),
        resume_session_id=None,
        json_schema={
            "type": "object",
        },
        permission_mode="default",
        allowed_tools=(
            "Read",
            "Glob",
            "Grep",
        ),
        node_name=(
            "task_audit_phase_a"
        ),
    )

    assert (
        result.outcome.result
        .structured_output
        == {
            "schema_version": 1,
            "requirements": {},
        }
    )

    assert state.status == "paused"
    assert state.stage_count == 7
    assert state.handoff_ready is False

    assert (
        state.last_stage_result
        == "plan_exhausted"
    )

    assert (
        state.current_plan_stage_id
        == "stage-008"
    )
    assert (
        state.current_plan_stage_title
        == "Existing development stage"
    )

    assert (
        state.claude_session_id
        == "development-session"
    )
    assert (
        state.current_stage_session_id
        == "development-stage-session"
    )
    assert (
        state.session_generation
        == 4
    )

    assert (
        state.last_development_session_id
        == "development-session"
    )
    assert (
        state.last_finalizer_session_id
        == "finalizer-session"
    )
    assert (
        state.last_completion_audit_session_id
        == "completion-session"
    )

    assert state.segment_count == 4
    assert state.budget_usage.calls == 1

    assert state.active_call is False
    assert (
        state.active_call_sequence
        == 1
    )
    assert (
        state.last_call_kind
        == "task_audit_phase_a"
    )

    assert (
        state.latest_log_path
        is not None
    )
    assert (
        state.last_result
        == "phase-a-result"
    )


def test_stage_neutral_invocation_uses_fresh_structured_call(
    tmp_path: Path,
) -> None:
    repository = (
        tmp_path / "repository"
    )
    task_directory = (
        tmp_path / "task"
    )

    repository.mkdir()
    task_directory.mkdir()

    captured = (
        tmp_path / "arguments.json"
    )
    executable = (
        tmp_path / "fake-claude.py"
    )

    _write_fake_claude(
        executable=executable,
        captured_arguments=captured,
    )

    service = _service(
        repository=repository,
        task_directory=task_directory,
        executable=executable,
    )

    service.run(
        state=_state(
            repository
        ),
        max_turns=4,
        prompt="Plan the audit.",
        call_kind=(
            "task_audit_phase_a"
        ),
        resume_session_id=None,
        json_schema={
            "type": "object",
        },
        permission_mode="default",
        allowed_tools=(
            "Read",
            "Glob",
        ),
        node_name=(
            "task_audit_phase_a"
        ),
    )

    arguments = json.loads(
        captured.read_text(
            encoding="utf-8"
        )
    )

    assert "--resume" not in arguments
    assert "--json-schema" in arguments
    assert "--permission-mode" in arguments
    assert "--allowedTools" in arguments

    tools_index = (
        arguments.index(
            "--allowedTools"
        )
        + 1
    )

    assert (
        arguments[tools_index]
        == "Read,Glob"
    )


def test_failed_model_result_does_not_become_stage_failure(
    tmp_path: Path,
) -> None:
    repository = (
        tmp_path / "repository"
    )
    task_directory = (
        tmp_path / "task"
    )

    repository.mkdir()
    task_directory.mkdir()

    captured = (
        tmp_path / "arguments.json"
    )
    executable = (
        tmp_path / "fake-claude.py"
    )

    _write_fake_claude(
        executable=executable,
        captured_arguments=captured,
        is_error=True,
    )

    state = _state(
        repository
    )

    result = _service(
        repository=repository,
        task_directory=task_directory,
        executable=executable,
    ).run(
        state=state,
        max_turns=3,
        prompt="Plan the audit.",
        call_kind=(
            "task_audit_phase_a"
        ),
    )

    assert (
        result.outcome.success
        is False
    )

    assert state.status == "paused"
    assert (
        state.last_stage_result
        == "plan_exhausted"
    )
    assert state.stage_count == 7

    assert state.failure_kind is None
    assert state.last_error is None

    assert state.segment_count == 4
    assert state.active_call is False
    assert (
        state.last_call_terminal_reason
        == "invalid_json"
    )


def test_persisted_state_keeps_stage_and_session_ownership(
    tmp_path: Path,
) -> None:
    repository = (
        tmp_path / "repository"
    )
    task_directory = (
        tmp_path / "task"
    )

    repository.mkdir()
    task_directory.mkdir()

    captured = (
        tmp_path / "arguments.json"
    )
    executable = (
        tmp_path / "fake-claude.py"
    )

    _write_fake_claude(
        executable=executable,
        captured_arguments=captured,
    )

    _service(
        repository=repository,
        task_directory=task_directory,
        executable=executable,
    ).run(
        state=_state(
            repository
        ),
        max_turns=3,
        prompt="Plan the audit.",
        call_kind=(
            "task_audit_phase_a"
        ),
    )

    saved = load_autonomous_state(
        task_directory
    )

    assert saved is not None

    assert saved.stage_count == 7
    assert (
        saved.last_stage_result
        == "plan_exhausted"
    )
    assert (
        saved.claude_session_id
        == "development-session"
    )
    assert (
        saved.current_stage_session_id
        == "development-stage-session"
    )
    assert (
        saved.last_development_session_id
        == "development-session"
    )
    assert (
        saved.last_call_kind
        == "task_audit_phase_a"
    )

def test_stage_neutral_invocation_can_disable_all_tools(
    tmp_path: Path,
) -> None:
    repository = (
        tmp_path / "repository"
    )
    task_directory = (
        tmp_path / "task"
    )

    repository.mkdir()
    task_directory.mkdir()

    captured = (
        tmp_path / "arguments.json"
    )
    executable = (
        tmp_path / "fake-claude.py"
    )

    _write_fake_claude(
        executable=executable,
        captured_arguments=captured,
    )

    _service(
        repository=repository,
        task_directory=task_directory,
        executable=executable,
    ).run(
        state=_state(
            repository
        ),
        max_turns=3,
        prompt="Plan without tools.",
        call_kind="task_audit_phase_a",
        resume_session_id=None,
        json_schema={
            "type": "object",
        },
        permission_mode="default",
        available_tools=(),
        node_name="task_audit_phase_a",
    )

    arguments = json.loads(
        captured.read_text(
            encoding="utf-8"
        )
    )

    assert "--tools" in arguments

    tools_index = (
        arguments.index("--tools")
        + 1
    )

    assert arguments[tools_index] == ""
    assert "--allowedTools" not in arguments

def test_stage_neutral_invocation_can_omit_environment_capabilities(
    tmp_path: Path,
) -> None:
    repository = (
        tmp_path / "repository"
    )
    task_directory = (
        tmp_path / "task"
    )

    repository.mkdir()
    task_directory.mkdir()

    captured = (
        tmp_path / "arguments.json"
    )
    executable = (
        tmp_path / "fake-claude.py"
    )

    _write_fake_claude(
        executable=executable,
        captured_arguments=captured,
    )

    _service(
        repository=repository,
        task_directory=task_directory,
        executable=executable,
    ).run(
        state=_state(
            repository
        ),
        max_turns=3,
        prompt="Plan from frozen requirements only.",
        call_kind="task_audit_phase_a",
        resume_session_id=None,
        json_schema={
            "type": "object",
        },
        permission_mode="default",
        available_tools=(),
        include_environment_capabilities=False,
        node_name="task_audit_phase_a",
    )

    arguments = json.loads(
        captured.read_text(
            encoding="utf-8"
        )
    )
    command_text = "\n".join(
        str(argument)
        for argument in arguments
    )

    assert "Plan from frozen requirements only." in command_text
    assert "## Current environment capabilities" not in command_text
    assert "--tools" in arguments
    assert arguments[
        arguments.index("--tools") + 1
    ] == ""

def test_stage_neutral_invocation_can_skip_capability_probe(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    repository = (
        tmp_path / "repository"
    )
    task_directory = (
        tmp_path / "task"
    )

    repository.mkdir()
    task_directory.mkdir()

    captured = (
        tmp_path / "arguments.json"
    )
    executable = (
        tmp_path / "fake-claude.py"
    )

    _write_fake_claude(
        executable=executable,
        captured_arguments=captured,
    )

    def fail_if_probed(
        self: AutonomousInvocationContext,
        **kwargs: object,
    ) -> object:
        raise AssertionError(
            "environment capability probe "
            "must not run"
        )

    monkeypatch.setattr(
        AutonomousInvocationContext,
        "probe_environment_capabilities",
        fail_if_probed,
    )

    state = _state(
        repository
    )

    result = _service(
        repository=repository,
        task_directory=task_directory,
        executable=executable,
    ).run(
        state=state,
        max_turns=3,
        prompt=(
            "Plan from frozen "
            "requirements only."
        ),
        call_kind="task_audit_phase_a",
        resume_session_id=None,
        json_schema={
            "type": "object",
        },
        permission_mode="default",
        available_tools=(),
        include_environment_capabilities=False,
        node_name="task_audit_phase_a",
    )

    assert (
        result.state
        .environment_capabilities
        is None
    )
    assert (
        result.state
        .previous_environment_capabilities
        is None
    )
    assert (
        result.state
        .environment_capabilities_updated_at
        is None
    )

    arguments = json.loads(
        captured.read_text(
            encoding="utf-8"
        )
    )

    command_text = "\n".join(
        str(argument)
        for argument in arguments
    )

    assert (
        "## Current environment capabilities"
        not in command_text
    )

def test_stage_neutral_invocation_can_use_safe_mode_and_add_dir(
    tmp_path: Path,
) -> None:
    repository = (
        tmp_path
        / "repository"
    )
    task_directory = (
        tmp_path
        / "task"
    )
    workspace = (
        tmp_path
        / "audit-workspace"
    )

    repository.mkdir()
    task_directory.mkdir()
    workspace.mkdir()

    captured = (
        tmp_path
        / "arguments.json"
    )
    executable = (
        tmp_path
        / "fake-claude.py"
    )

    _write_fake_claude(
        executable=executable,
        captured_arguments=captured,
    )

    _service(
        repository=repository,
        task_directory=task_directory,
        executable=executable,
    ).run(
        state=_state(
            repository
        ),
        max_turns=3,
        prompt=(
            "Audit the product without "
            "loading project customization."
        ),
        call_kind=(
            "task_audit_phase_b"
        ),
        resume_session_id=None,
        permission_mode="default",
        allowed_tools=(
            "Read",
            "Glob",
            "Grep",
        ),
        available_tools=(
            "Read",
            "Glob",
            "Grep",
        ),
        safe_mode=True,
        additional_directories=(
            repository,
        ),
        include_environment_capabilities=False,
        working_directory=workspace,
        node_name=(
            "task_audit_phase_b"
        ),
    )

    arguments = json.loads(
        captured.read_text(
            encoding="utf-8"
        )
    )

    assert "--safe-mode" in arguments
    assert "--add-dir" in arguments

    add_dir_index = (
        arguments.index(
            "--add-dir"
        )
        + 1
    )

    assert (
        arguments[
            add_dir_index
        ]
        == str(
            repository.resolve()
        )
    )

    assert "--tools" in arguments
    assert (
        arguments[
            arguments.index(
                "--tools"
            )
            + 1
        ]
        == "Read,Glob,Grep"
    )


def test_claude_runner_rejects_missing_additional_directory(
    tmp_path: Path,
) -> None:
    from long_agent_orchestrator.backends.claude.process import (
        ClaudeRunner,
    )

    runner = ClaudeRunner(
        working_directory=tmp_path,
        executable="/missing/claude",
        timeout_seconds=5,
    )

    with pytest.raises(
        ValueError,
        match=(
            "Additional directory "
            "does not exist"
        ),
    ):
        runner.run(
            "Audit the product.",
            safe_mode=True,
            additional_directories=(
                tmp_path
                / "missing-product",
            ),
        )

def test_stage_neutral_invocation_defaults_do_not_enable_audit_isolation_flags(
    tmp_path: Path,
) -> None:
    repository = (
        tmp_path
        / "repository"
    )
    task_directory = (
        tmp_path
        / "task"
    )

    repository.mkdir()
    task_directory.mkdir()

    captured = (
        tmp_path
        / "arguments.json"
    )
    executable = (
        tmp_path
        / "fake-claude.py"
    )

    _write_fake_claude(
        executable=executable,
        captured_arguments=captured,
    )

    _service(
        repository=repository,
        task_directory=task_directory,
        executable=executable,
    ).run(
        state=_state(
            repository
        ),
        max_turns=3,
        prompt="Ordinary invocation.",
        call_kind="development",
    )

    arguments = json.loads(
        captured.read_text(
            encoding="utf-8"
        )
    )

    assert "--safe-mode" not in arguments
    assert "--add-dir" not in arguments
