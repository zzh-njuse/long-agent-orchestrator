from pathlib import Path
from types import SimpleNamespace
from typing import Any, cast

import pytest

import long_agent_orchestrator.autonomous_runtime as runtime_module
from long_agent_orchestrator.autonomous_runtime import (
    AutonomousInvocationContext,
)
from long_agent_orchestrator.autonomous_state import AutonomousState
from long_agent_orchestrator.context_guard import ContextGuardConfig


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

    class FakeRunner:
        def __init__(self, **kwargs: object) -> None:
            created["kwargs"] = kwargs

        def restore_usage(self, usage: object) -> None:
            created["usage"] = usage

    monkeypatch.setattr(
        runtime_module,
        "BudgetedClaudeRunner",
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

    kwargs = cast(dict[str, object], created["kwargs"])
    assert kwargs["working_directory"] == repository_path
    assert kwargs["run_directory"] == task_directory / "logs"
    assert kwargs["executable"] == "fake-claude"
    assert kwargs["limits"] is runtime_module.EFFECT_FIRST_LIMITS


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
