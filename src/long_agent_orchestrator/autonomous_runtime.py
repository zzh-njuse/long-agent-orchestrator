import json
import subprocess
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

from long_agent_orchestrator.autonomous_environment_capabilities import (
    EnvironmentCapabilitySnapshot,
    build_environment_capability_snapshot,
)
from long_agent_orchestrator.autonomous_state import AutonomousState
from long_agent_orchestrator.budget import EFFECT_FIRST_LIMITS
from long_agent_orchestrator.budgeted_claude_runner import (
    BudgetedClaudeRunner,
)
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


def _load_permission_allow_rules(
    settings_path: Path,
) -> list[str] | None:
    """Read only sanitized Claude permission allow rules."""

    if not settings_path.is_file():
        return None

    try:
        data = json.loads(
            settings_path.read_text(encoding="utf-8")
        )
    except (OSError, json.JSONDecodeError):
        return None

    permissions = data.get("permissions")

    if not isinstance(permissions, dict):
        return None

    allow = permissions.get("allow")

    if not isinstance(allow, list):
        return None

    return [
        rule
        for rule in allow
        if isinstance(rule, str)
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
        """返回当前自主任务的 Claude 调用日志目录。"""
        return self.task_directory / "logs"

    def create_runner(
        self,
        state: AutonomousState,
        *,
        working_directory: Path | None = None,
    ) -> BudgetedClaudeRunner:
        """创建 Runner，并恢复当前任务已经消耗的预算。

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

        runner = BudgetedClaudeRunner(
            working_directory=effective_working_directory,
            run_directory=self.logs_directory,
            executable=self.claude_executable,
            limits=EFFECT_FIRST_LIMITS,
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
        interrupt the autonomous task.
        """

        if self.environment_capability_probe is not None:
            try:
                return self.environment_capability_probe()
            except Exception:
                return EnvironmentCapabilitySnapshot(
                    probe_status="failed",
                )

        resolved_settings_path = (
            settings_path
            if settings_path is not None
            else Path.home() / ".claude" / "settings.json"
        )
        allow_rules = _load_permission_allow_rules(
            resolved_settings_path
        )

        try:
            completed = subprocess.run(
                [
                    self.claude_executable,
                    "mcp",
                    "list",
                ],
                cwd=self.repository_path,
                stdin=subprocess.DEVNULL,
                capture_output=True,
                text=True,
                timeout=timeout_seconds,
                check=False,
            )
        except subprocess.TimeoutExpired:
            return EnvironmentCapabilitySnapshot(
                probe_status="timeout",
            )
        except OSError:
            return EnvironmentCapabilitySnapshot(
                probe_status="failed",
            )

        if completed.returncode != 0:
            return EnvironmentCapabilitySnapshot(
                probe_status="failed",
            )

        return build_environment_capability_snapshot(
            completed.stdout,
            allow_rules,
        )
