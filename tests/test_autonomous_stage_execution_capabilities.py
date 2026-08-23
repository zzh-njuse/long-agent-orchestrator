from pathlib import Path
from types import SimpleNamespace
from typing import Any, cast

from long_agent_orchestrator.autonomous_environment_capabilities import (
    EnvironmentCapabilitySnapshot,
    McpServerCapability,
)
from long_agent_orchestrator.autonomous_runtime import (
    AutonomousInvocationContext,
)
from long_agent_orchestrator.autonomous_stage_execution import (
    StageExecutionService,
)
from long_agent_orchestrator.autonomous_state import (
    AutonomousState,
    load_autonomous_state,
)
from long_agent_orchestrator.budget import BudgetUsage


def _snapshot(
    status: str,
    permission: str,
) -> EnvironmentCapabilitySnapshot:
    return EnvironmentCapabilitySnapshot.model_validate(
        {
            "probe_status": "success",
            "mcp_servers": {
                "tavily": {
                    "status": status,
                    "noninteractive_permission": permission,
                }
            },
        }
    )


def test_stage_execution_rotates_and_persists_capabilities(
    tmp_path: Path,
) -> None:
    task_directory = tmp_path / "task"
    repository_path = tmp_path / "repository"
    task_directory.mkdir()
    repository_path.mkdir()

    previous = _snapshot(
        "needs_auth",
        "not_allowed",
    )
    current = _snapshot(
        "connected",
        "allowed",
    )

    calls: list[str] = []
    captured_prompts: list[str] = []

    class FakeRunner:
        def run(
            self,
            *args: object,
            **_kwargs: object,
        ) -> object:
            calls.append("runner")

            assert args
            assert isinstance(args[0], str)
            captured_prompts.append(args[0])

            result = SimpleNamespace(
                result=None,
                failure_kind="process_error",
                subtype="fake_subprocess_error",
                error_text="fake failure",
                session_id=None,
                duration_seconds=0.1,
                terminal_reason="process_error",
                num_turns=0,
                exit_code=1,
            )

            return SimpleNamespace(
                result=result,
                success=False,
                budget_usage=BudgetUsage(),
                log_path=tmp_path / "fake-log.json",
                attempt_count=1,
                retry_count=0,
                retry_exhausted=False,
                retry_delays_seconds=[],
            )

    def injected_probe() -> EnvironmentCapabilitySnapshot:
        calls.append("probe")
        return current

    runtime = AutonomousInvocationContext(
        task_directory=task_directory,
        repository_path=repository_path,
        claude_executable="fake-claude",
        environment_capability_probe=injected_probe,
    )

    fake_runner = FakeRunner()

    runtime = cast(
        AutonomousInvocationContext,
        SimpleNamespace(
            task_directory=task_directory,
            repository_path=repository_path,
            claude_executable="fake-claude",
            probe_environment_capabilities=(
                runtime.probe_environment_capabilities
            ),
            create_runner=lambda _state: fake_runner,
            create_context_monitor=lambda _state: None,
        ),
    )

    state = AutonomousState(
        task_id="capability-stage",
        repository_path=str(repository_path),
        task_description="Test capability refresh",
        base_commit="abc123",
        environment_capabilities=previous,
    )

    service = StageExecutionService(
        runtime=runtime,
        utc_now_iso=lambda: (
            "2026-07-31T02:30:00+00:00"
        ),
        seconds_since=lambda _value: None,
        repository_latest_mtime=lambda _path: 0.0,
    )

    service.run(
        state=state,
        max_turns=1,
        prompt="Perform one stage.",
        require_stage_result_update=False,
    )

    assert calls == ["probe", "runner"]
    assert len(captured_prompts) == 1

    effective_prompt = captured_prompts[0]

    assert "Perform one stage." in effective_prompt
    assert (
        "## Current environment capabilities"
        in effective_prompt
    )
    assert "- MCP tavily: connected" in effective_prompt
    assert (
        "Non-interactive permission: allowed"
        in effective_prompt
    )
    assert (
        "Capability change since previous invocation:"
        in effective_prompt
    )
    assert "needs_auth" in effective_prompt
    assert "connected" in effective_prompt
    assert (
        "## Structured Stage Result Protocol (REQUIRED)"
        in effective_prompt
    )
    assert effective_prompt.index(
        "## Current environment capabilities"
    ) < effective_prompt.index(
        "## Structured Stage Result Protocol (REQUIRED)"
    )

    assert (
        state.previous_environment_capabilities
        == previous
    )
    assert state.environment_capabilities == current
    assert (
        state.environment_capabilities_updated_at
        == "2026-07-31T02:30:00+00:00"
    )

    provenance = state.failure_signal_provenance
    assert provenance is not None
    assert provenance.signal == "process_error"
    assert provenance.producer_domain == "model_subprocess"
    assert provenance.cause == "runner_reported_process_error"
    assert provenance.call_kind == "development"
    assert provenance.runner_subtype == "fake_subprocess_error"

    restored = load_autonomous_state(task_directory)

    assert restored is not None
    assert (
        restored.previous_environment_capabilities
        == previous
    )
    assert restored.environment_capabilities == current
    assert restored.failure_signal_provenance == provenance


def test_capability_models_are_available_for_type_checking() -> None:
    capability = McpServerCapability(
        status="connected",
        noninteractive_permission="allowed",
    )

    data: dict[str, Any] = capability.model_dump()

    assert data["status"] == "connected"


def test_first_capability_snapshot_is_injected_without_change_section(
    tmp_path: Path,
) -> None:
    task_directory = tmp_path / "task-first"
    repository_path = tmp_path / "repository-first"
    task_directory.mkdir()
    repository_path.mkdir()

    current = _snapshot(
        "connected",
        "allowed",
    )
    captured_prompts: list[str] = []

    class FakeRunner:
        def run(
            self,
            *args: object,
            **_kwargs: object,
        ) -> object:
            assert args
            assert isinstance(args[0], str)
            captured_prompts.append(args[0])

            result = SimpleNamespace(
                result=None,
                failure_kind="process_error",
                error_text="fake failure",
                session_id=None,
                duration_seconds=0.1,
                terminal_reason="process_error",
                num_turns=0,
                exit_code=1,
            )

            return SimpleNamespace(
                result=result,
                success=False,
                budget_usage=BudgetUsage(),
                log_path=tmp_path / "first-log.json",
                attempt_count=1,
                retry_count=0,
                retry_exhausted=False,
                retry_delays_seconds=[],
            )

    runtime = cast(
        AutonomousInvocationContext,
        SimpleNamespace(
            task_directory=task_directory,
            repository_path=repository_path,
            claude_executable="fake-claude",
            probe_environment_capabilities=lambda: current,
            create_runner=lambda _state: FakeRunner(),
            create_context_monitor=lambda _state: None,
        ),
    )

    state = AutonomousState(
        task_id="first-capability-stage",
        repository_path=str(repository_path),
        task_description="Test first capability prompt",
        base_commit="abc123",
    )

    service = StageExecutionService(
        runtime=runtime,
        utc_now_iso=lambda: (
            "2026-07-31T02:40:00+00:00"
        ),
        seconds_since=lambda _value: None,
        repository_latest_mtime=lambda _path: 0.0,
    )

    service.run(
        state=state,
        max_turns=1,
        prompt="First invocation.",
        require_stage_result_update=False,
    )

    assert len(captured_prompts) == 1

    effective_prompt = captured_prompts[0]

    assert (
        "## Current environment capabilities"
        in effective_prompt
    )
    assert "- MCP tavily: connected" in effective_prompt
    assert (
        "Non-interactive permission: allowed"
        in effective_prompt
    )
    assert (
        "Capability change since previous invocation:"
        not in effective_prompt
    )
