import subprocess
from pathlib import Path
from types import SimpleNamespace
from typing import Any, cast

import pytest

import long_agent_orchestrator.autonomous_runtime as runtime_module
import long_agent_orchestrator.backends.claude.probe as probe_module
from long_agent_orchestrator.autonomous_environment_capabilities import (
    EnvironmentCapabilitySnapshot,
    McpServerCapability,
)
from long_agent_orchestrator.autonomous_runtime import (
    AutonomousInvocationContext,
)
from long_agent_orchestrator.autonomous_state import AutonomousState
from long_agent_orchestrator.context_guard import (
    ContextGuardConfig,
    UsageContextMonitor,
)


def test_autonomous_invocation_context_exposes_runtime_paths(
    tmp_path: Path,
) -> None:
    task_directory = tmp_path / "task"
    repository_path = tmp_path / "repository"

    runtime = AutonomousInvocationContext(
        task_directory=task_directory,
        repository_path=repository_path,
        claude_executable="/usr/local/bin/claude",
    )

    assert runtime.task_directory == task_directory
    assert runtime.repository_path == repository_path
    assert runtime.claude_executable == "/usr/local/bin/claude"
    assert runtime.logs_directory == task_directory / "logs"


def test_create_runner_uses_runtime_paths_and_restores_budget(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    created: dict[str, Any] = {}
    resolved: dict[str, Any] = {}
    fake_backend = SimpleNamespace(backend_id="claude")

    def fake_resolve_backend(
        backend_id: str,
        **kwargs: object,
    ) -> object:
        resolved["backend_id"] = backend_id
        resolved["kwargs"] = kwargs
        return fake_backend

    class FakeRunner:
        def __init__(self, **kwargs: object) -> None:
            created["kwargs"] = kwargs

        def restore_usage(self, usage: object) -> None:
            created["usage"] = usage

    monkeypatch.setattr(
        runtime_module,
        "resolve_backend",
        fake_resolve_backend,
    )
    monkeypatch.setattr(
        runtime_module,
        "BackendInvoker",
        FakeRunner,
    )

    task_directory = tmp_path / "task"
    repository_path = tmp_path / "repository"
    runtime = AutonomousInvocationContext(
        task_directory=task_directory,
        repository_path=repository_path,
        claude_executable="fake-claude",
    )
    budget_usage = {"total_tokens": 123}
    state = cast(
        AutonomousState,
        SimpleNamespace(
            budget_usage=budget_usage,
        ),
    )

    runner = runtime.create_runner(state)

    assert isinstance(runner, FakeRunner)
    assert runtime.logs_directory.is_dir()
    assert created["usage"] is budget_usage

    assert resolved["backend_id"] == "claude"
    backend_kwargs = cast(dict[str, object], resolved["kwargs"])
    assert backend_kwargs["working_directory"] == repository_path
    assert backend_kwargs["run_directory"] == task_directory / "logs"
    assert backend_kwargs["executable"] == "fake-claude"

    kwargs = cast(dict[str, object], created["kwargs"])
    assert kwargs["backend"] is fake_backend
    assert kwargs["run_directory"] == task_directory / "logs"
    assert kwargs["limits"] is runtime_module.EFFECT_FIRST_LIMITS


def test_create_runner_accepts_working_directory_override(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    created: dict[str, Any] = {}

    class FakeRunner:
        def __init__(
            self,
            **kwargs: object,
        ) -> None:
            created["kwargs"] = kwargs

        def restore_usage(
            self,
            usage: object,
        ) -> None:
            created["usage"] = usage

    resolved: dict[str, Any] = {}
    fake_backend = SimpleNamespace(backend_id="claude")

    def fake_resolve_backend(
        backend_id: str,
        **kwargs: object,
    ) -> object:
        resolved["kwargs"] = kwargs
        return fake_backend

    monkeypatch.setattr(
        runtime_module,
        "resolve_backend",
        fake_resolve_backend,
    )
    monkeypatch.setattr(
        runtime_module,
        "BackendInvoker",
        FakeRunner,
    )

    task_directory = (
        tmp_path / "task"
    )
    repository_path = (
        tmp_path / "repository"
    )
    isolated = (
        tmp_path / "isolated"
    )
    isolated.mkdir()

    runtime = AutonomousInvocationContext(
        task_directory=task_directory,
        repository_path=repository_path,
        claude_executable="fake-claude",
    )

    budget_usage = {
        "total_tokens": 123,
    }
    state = cast(
        AutonomousState,
        SimpleNamespace(
            budget_usage=budget_usage,
        ),
    )

    runner = runtime.create_runner(
        state,
        working_directory=isolated,
    )

    assert isinstance(
        runner,
        FakeRunner,
    )

    backend_kwargs = cast(
        dict[str, object],
        resolved["kwargs"],
    )

    assert (
        backend_kwargs["working_directory"]
        == isolated
    )
    assert (
        backend_kwargs["run_directory"]
        == task_directory / "logs"
    )
    assert (
        created["kwargs"]["run_directory"]
        == task_directory / "logs"
    )
    assert created["usage"] is budget_usage


def test_create_context_monitor_returns_none_when_disabled(
    tmp_path: Path,
) -> None:
    runtime = AutonomousInvocationContext(
        task_directory=tmp_path / "task",
        repository_path=tmp_path / "repository",
        claude_executable="fake-claude",
    )
    state = cast(
        AutonomousState,
        SimpleNamespace(
            context_guard_enabled=False,
        ),
    )

    assert runtime.create_context_monitor(state) is None


def test_create_context_monitor_uses_persisted_settings(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    created: dict[str, object] = {}

    class FakeMonitor:
        def __init__(self, config: object) -> None:
            created["config"] = config

    monkeypatch.setattr(
        runtime_module,
        "ContextMetricsMonitor",
        FakeMonitor,
    )

    metrics_file = tmp_path / "metrics.ndjson"
    runtime = AutonomousInvocationContext(
        task_directory=tmp_path / "task",
        repository_path=tmp_path / "repository",
        claude_executable="fake-claude",
    )
    state = cast(
        AutonomousState,
        SimpleNamespace(
            context_guard_enabled=True,
            context_metrics_file=str(metrics_file),
            context_warning_bytes=400_000,
            context_hard_limit_bytes=520_000,
            context_window_tokens=200_000,
            context_warning_tokens=140_000,
            context_hard_limit_tokens=170_000,
            context_poll_seconds=2.5,
        ),
    )

    monitor = runtime.create_context_monitor(state)

    assert isinstance(monitor, FakeMonitor)

    config = created["config"]
    assert isinstance(config, ContextGuardConfig)
    assert config.enabled is True
    assert config.metrics_file == str(metrics_file)
    assert config.warning_bytes == 400_000
    assert config.hard_limit_bytes == 520_000
    assert config.poll_seconds == 2.5


def test_create_context_monitor_defaults_to_usage_source(
    tmp_path: Path,
) -> None:
    # 3.6 generalization: without an explicit shim metrics file the guard
    # uses the provider-agnostic usage-based monitor.
    runtime = AutonomousInvocationContext(
        task_directory=tmp_path / "task",
        repository_path=tmp_path / "repository",
        claude_executable="fake-claude",
    )
    state = cast(
        AutonomousState,
        SimpleNamespace(
            context_guard_enabled=True,
            context_metrics_file=None,
            context_warning_bytes=400_000,
            context_hard_limit_bytes=520_000,
            context_window_tokens=128_000,
            context_warning_tokens=90_000,
            context_hard_limit_tokens=110_000,
            context_poll_seconds=2.5,
        ),
    )

    monitor = runtime.create_context_monitor(state)

    assert isinstance(monitor, UsageContextMonitor)
    assert monitor.config.metrics_file is None
    assert monitor.config.warning_tokens == 90_000
    assert monitor.config.hard_limit_tokens == 110_000
    assert monitor.config.context_window_tokens == 128_000


def test_load_permission_allow_rules_reads_only_string_rules(
    tmp_path: Path,
) -> None:
    settings_path = tmp_path / "settings.json"
    settings_path.write_text(
        """
        {
          "apiKey": "must-not-be-returned",
          "permissions": {
            "allow": [
              "mcp__tavily__*",
              123,
              "Read"
            ]
          }
        }
        """,
        encoding="utf-8",
    )

    rules = probe_module.load_permission_allow_rules(
        settings_path
    )

    assert rules == [
        "mcp__tavily__*",
        "Read",
    ]


def test_load_permission_allow_rules_returns_none_for_bad_json(
    tmp_path: Path,
) -> None:
    settings_path = tmp_path / "settings.json"
    settings_path.write_text(
        "{broken",
        encoding="utf-8",
    )

    assert (
        probe_module.load_permission_allow_rules(
            settings_path
        )
        is None
    )


def test_probe_environment_capabilities_returns_connected_snapshot(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    settings_path = tmp_path / "settings.json"
    settings_path.write_text(
        """
        {
          "permissions": {
            "allow": [
              "mcp__tavily__*"
            ]
          }
        }
        """,
        encoding="utf-8",
    )

    captured: dict[str, object] = {}

    def fake_run(
        command: list[str],
        **kwargs: object,
    ) -> subprocess.CompletedProcess[str]:
        captured["command"] = command
        captured["kwargs"] = kwargs

        return subprocess.CompletedProcess(
            command,
            0,
            stdout=(
                "tavily: https://mcp.tavily.com/mcp/ "
                "(HTTP) - ✔ Connected\n"
            ),
            stderr="",
        )

    monkeypatch.setattr(
        probe_module.subprocess,
        "run",
        fake_run,
    )

    runtime = AutonomousInvocationContext(
        task_directory=tmp_path / "task",
        repository_path=tmp_path / "repository",
        claude_executable="fake-claude",
    )

    snapshot = runtime.probe_environment_capabilities(
        settings_path=settings_path,
    )

    assert captured["command"] == [
        "fake-claude",
        "mcp",
        "list",
    ]
    assert snapshot.probe_status == "success"
    assert snapshot.mcp_servers["tavily"].status == "connected"
    assert (
        snapshot.mcp_servers["tavily"]
        .noninteractive_permission
        == "allowed"
    )

    serialized = snapshot.model_dump_json()
    assert "mcp.tavily.com" not in serialized


def test_probe_environment_capabilities_timeout_is_nonfatal(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def fake_run(
        _command: list[str],
        **_kwargs: object,
    ) -> subprocess.CompletedProcess[str]:
        raise subprocess.TimeoutExpired(
            cmd="fake-claude mcp list",
            timeout=12,
        )

    monkeypatch.setattr(
        probe_module.subprocess,
        "run",
        fake_run,
    )

    runtime = AutonomousInvocationContext(
        task_directory=tmp_path / "task",
        repository_path=tmp_path / "repository",
        claude_executable="fake-claude",
    )

    snapshot = runtime.probe_environment_capabilities(
        settings_path=tmp_path / "missing.json",
    )

    assert snapshot.probe_status == "timeout"
    assert snapshot.mcp_servers == {}


def test_probe_environment_capabilities_process_failure_is_nonfatal(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def fake_run(
        command: list[str],
        **_kwargs: object,
    ) -> subprocess.CompletedProcess[str]:
        return subprocess.CompletedProcess(
            command,
            1,
            stdout="",
            stderr="connection failed",
        )

    monkeypatch.setattr(
        probe_module.subprocess,
        "run",
        fake_run,
    )

    runtime = AutonomousInvocationContext(
        task_directory=tmp_path / "task",
        repository_path=tmp_path / "repository",
        claude_executable="fake-claude",
    )

    snapshot = runtime.probe_environment_capabilities(
        settings_path=tmp_path / "missing.json",
    )

    assert snapshot.probe_status == "failed"
    assert snapshot.mcp_servers == {}


def test_probe_environment_capabilities_os_error_is_nonfatal(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def fake_run(
        _command: list[str],
        **_kwargs: object,
    ) -> subprocess.CompletedProcess[str]:
        raise FileNotFoundError("fake-claude")

    monkeypatch.setattr(
        probe_module.subprocess,
        "run",
        fake_run,
    )

    runtime = AutonomousInvocationContext(
        task_directory=tmp_path / "task",
        repository_path=tmp_path / "repository",
        claude_executable="fake-claude",
    )

    snapshot = runtime.probe_environment_capabilities(
        settings_path=tmp_path / "missing.json",
    )

    assert snapshot.probe_status == "failed"
    assert snapshot.mcp_servers == {}



def test_probe_environment_capabilities_uses_injected_probe(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    expected = EnvironmentCapabilitySnapshot(
        probe_status="success",
        mcp_servers={
            "tavily": McpServerCapability(
                status="connected",
                noninteractive_permission="allowed",
            )
        },
    )

    def fail_subprocess(
        *_args: object,
        **_kwargs: object,
    ) -> subprocess.CompletedProcess[str]:
        raise AssertionError(
            "subprocess must not run when probe is injected"
        )

    monkeypatch.setattr(
        probe_module.subprocess,
        "run",
        fail_subprocess,
    )

    runtime = AutonomousInvocationContext(
        task_directory=tmp_path / "task",
        repository_path=tmp_path / "repository",
        claude_executable="fake-claude",
        environment_capability_probe=lambda: expected,
    )

    assert (
        runtime.probe_environment_capabilities()
        == expected
    )


def test_injected_probe_failure_is_nonfatal(
    tmp_path: Path,
) -> None:
    def failing_probe() -> EnvironmentCapabilitySnapshot:
        raise RuntimeError("probe failed")

    runtime = AutonomousInvocationContext(
        task_directory=tmp_path / "task",
        repository_path=tmp_path / "repository",
        claude_executable="fake-claude",
        environment_capability_probe=failing_probe,
    )

    snapshot = runtime.probe_environment_capabilities()

    assert snapshot.probe_status == "failed"
    assert snapshot.mcp_servers == {}
