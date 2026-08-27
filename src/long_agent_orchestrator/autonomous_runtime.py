"""Per-run invocation dependencies for the autonomous Controller.

Stage A2 (ADR-0001 §2.5): ``create_runner`` composes the neutral
Controller-side invoker over a registry-resolved backend — this module
does not import ``backends.claude``. The ``claude_executable`` name is
retained compatibility surface (persisted as
``active_claude_executable`` and consumed by the CLI's
``--claude-executable`` flag); it configures the default backend
adapter through the registry.
"""

from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

from long_agent_orchestrator.autonomous_environment_capabilities import (
    EnvironmentCapabilitySnapshot,
)
from long_agent_orchestrator.autonomous_state import AutonomousState
from long_agent_orchestrator.backend_invoker import BackendInvoker
from long_agent_orchestrator.backends.registry import (
    DEFAULT_BACKEND_ID,
    probe_default_backend_environment,
    resolve_backend,
)
from long_agent_orchestrator.budget import EFFECT_FIRST_LIMITS
from long_agent_orchestrator.context_guard import (
    ContextGuardConfig,
    ContextMetricsMonitor,
    UsageContextMonitor,
)

MCP_PROBE_TIMEOUT_SECONDS = 12.0

EnvironmentCapabilityProbe = Callable[
    [],
    EnvironmentCapabilitySnapshot,
]


@dataclass(frozen=True)
class AutonomousInvocationContext:
    """不可持久化的单次自主 Claude 调用依赖。

    该对象保存一个自主任务运行期间稳定的外部依赖，不包含
    AutonomousState，也不承担状态转换或业务决策。
    """

    task_directory: Path
    repository_path: Path
    claude_executable: str
    environment_capability_probe: (
        EnvironmentCapabilityProbe | None
    ) = None

    @property
    def logs_directory(self) -> Path:
        """返回当前自主任务的后端调用日志目录。"""
        return self.task_directory / "logs"

    def create_runner(
        self,
        state: AutonomousState,
        *,
        working_directory: Path | None = None,
    ) -> BackendInvoker:
        """创建 Controller 侧 invoker，并恢复当前任务已经消耗的预算。

        ``working_directory`` is a per-invocation override. When omitted,
        existing Development behavior continues to use ``repository_path``.
        """
        self.logs_directory.mkdir(
            parents=True,
            exist_ok=True,
        )

        effective_working_directory = (
            self.repository_path
            if working_directory is None
            else working_directory
        )

        backend = resolve_backend(
            DEFAULT_BACKEND_ID,
            working_directory=effective_working_directory,
            run_directory=self.logs_directory,
            executable=self.claude_executable,
        )

        runner = BackendInvoker(
            run_directory=self.logs_directory,
            limits=EFFECT_FIRST_LIMITS,
            backend=backend,
        )
        runner.restore_usage(state.budget_usage)
        return runner

    def create_context_monitor(
        self,
        state: AutonomousState,
    ) -> ContextMetricsMonitor | UsageContextMonitor | None:
        """根据持久化状态创建本次调用的上下文监控器。

        显式配置了 metrics 文件 → 外部 shim 字节源（opt-in）；否则
        使用 provider 无关的 usage token 源（3.6 通用化裁决）。
        """
        if not state.context_guard_enabled:
            return None

        config = ContextGuardConfig(
            enabled=True,
            metrics_file=state.context_metrics_file,
            warning_bytes=state.context_warning_bytes,
            hard_limit_bytes=state.context_hard_limit_bytes,
            context_window_tokens=state.context_window_tokens,
            warning_tokens=state.context_warning_tokens,
            hard_limit_tokens=state.context_hard_limit_tokens,
            poll_seconds=state.context_poll_seconds,
        )
        if state.context_metrics_file:
            return ContextMetricsMonitor(config)
        return UsageContextMonitor(config)

    def probe_environment_capabilities(
        self,
        *,
        settings_path: Path | None = None,
        timeout_seconds: float = MCP_PROBE_TIMEOUT_SECONDS,
    ) -> EnvironmentCapabilitySnapshot:
        """Probe current MCP availability without invoking a model.

        Probe failures are represented in the returned snapshot and never
        interrupt the autonomous task. The subprocess probe itself is the
        default backend's optional observation (ADR-0001 §2.2) and runs
        adapter-side through the registry.
        """

        if self.environment_capability_probe is not None:
            try:
                return self.environment_capability_probe()
            except Exception:
                return EnvironmentCapabilitySnapshot(
                    probe_status="failed",
                )

        return probe_default_backend_environment(
            executable=self.claude_executable,
            working_directory=self.repository_path,
            settings_path=settings_path,
            timeout_seconds=timeout_seconds,
        )
