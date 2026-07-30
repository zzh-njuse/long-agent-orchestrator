from dataclasses import dataclass
from pathlib import Path

from long_agent_orchestrator.autonomous_state import AutonomousState
from long_agent_orchestrator.budget import EFFECT_FIRST_LIMITS
from long_agent_orchestrator.budgeted_claude_runner import (
    BudgetedClaudeRunner,
)
from long_agent_orchestrator.context_guard import (
    ContextGuardConfig,
    ContextMetricsMonitor,
)


@dataclass(frozen=True)
class AutonomousInvocationContext:
    """不可持久化的单次自主 Claude 调用依赖。

    该对象保存一个自主任务运行期间稳定的外部依赖，不包含
    AutonomousState，也不承担状态转换或业务决策。
    """

    task_directory: Path
    repository_path: Path
    claude_executable: str

    @property
    def logs_directory(self) -> Path:
        """返回当前自主任务的 Claude 调用日志目录。"""
        return self.task_directory / "logs"

    def create_runner(
        self,
        state: AutonomousState,
    ) -> BudgetedClaudeRunner:
        """创建 Runner，并恢复当前任务已经消耗的预算。"""
        self.logs_directory.mkdir(
            parents=True,
            exist_ok=True,
        )

        runner = BudgetedClaudeRunner(
            working_directory=self.repository_path,
            run_directory=self.logs_directory,
            executable=self.claude_executable,
            limits=EFFECT_FIRST_LIMITS,
        )
        runner.restore_usage(state.budget_usage)
        return runner

    def create_context_monitor(
        self,
        state: AutonomousState,
    ) -> ContextMetricsMonitor | None:
        """根据持久化状态创建本次调用的上下文监控器。"""
        if not state.context_guard_enabled:
            return None

        config = ContextGuardConfig(
            enabled=True,
            metrics_file=state.context_metrics_file,
            warning_bytes=state.context_warning_bytes,
            hard_limit_bytes=state.context_hard_limit_bytes,
            poll_seconds=state.context_poll_seconds,
        )
        return ContextMetricsMonitor(config)
