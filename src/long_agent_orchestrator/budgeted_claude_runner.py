from collections.abc import Callable, Sequence
from pathlib import Path
from typing import Any

from pydantic import BaseModel

from long_agent_orchestrator.budget import (
    EFFECT_FIRST_LIMITS,
    BudgetDecision,
    BudgetLimits,
    BudgetTracker,
    BudgetUsage,
)
from long_agent_orchestrator.claude_runner import ClaudeRunResult
from long_agent_orchestrator.logged_claude_runner import LoggedClaudeRunner


class BudgetedRunResult(BaseModel):
    """一次带预算控制的 Claude Code 调用结果。"""

    result: ClaudeRunResult
    log_path: Path
    budget_usage: BudgetUsage
    budget_decision: BudgetDecision

    @property
    def success(self) -> bool:
        return self.result.success


class BudgetedClaudeRunner:
    """在 Claude Code 调用前后检查并累计任务预算。"""

    def __init__(
        self,
        *,
        working_directory: Path,
        run_directory: Path,
        limits: BudgetLimits = EFFECT_FIRST_LIMITS,
        usage: BudgetUsage | None = None,
        executable: str = "claude",
        timeout_seconds: float = 300,
    ) -> None:
        self.runner = LoggedClaudeRunner(
            working_directory=working_directory,
            run_directory=run_directory,
            executable=executable,
            timeout_seconds=timeout_seconds,
        )
        self.budget = BudgetTracker(
            limits=limits,
            usage=usage,
        )

    def restore_usage(self, usage: BudgetUsage) -> None:
        """用持久化状态覆盖当前内存中的预算用量。"""

        self.budget.usage = usage.model_copy(deep=True)

    def run(
        self,
        prompt: str,
        *,
        json_schema: dict[str, Any] | None = None,
        max_turns: int = 5,
        timeout_seconds: float | None = None,
        resume_session_id: str | None = None,
        effort: str = "max",
        permission_mode: str | None = None,
        allowed_tools: Sequence[str] | None = None,
        task_id: str | None = None,
        node_name: str | None = None,
        metadata: dict[str, object] | None = None,
        process_started_callback: Callable[[int], None] | None = None,
        process_monitor_callback: Callable[[int], str | None] | None = None,
        process_monitor_interval_seconds: float = 1.0,
    ) -> BudgetedRunResult:
        decision_before = self.budget.check()

        if not decision_before.allowed:
            result = ClaudeRunResult(
                exit_code=2,
                duration_seconds=0,
                is_error=True,
                terminal_reason="budget_exhausted",
                subtype="error_budget_exhausted",
                errors=decision_before.reasons,
            )

            log_path = self.runner.logger.log(
                prompt=prompt,
                result=result,
                task_id=task_id,
                node_name=node_name,
                metadata={
                    **(metadata or {}),
                    "budget_blocked_before_call": True,
                    "budget_usage": {
                        **self.budget.usage.model_dump(),
                        "total_tokens": self.budget.usage.total_tokens,
                    },
                },
            )

            return BudgetedRunResult(
                result=result,
                log_path=log_path,
                budget_usage=self.budget.usage.model_copy(deep=True),
                budget_decision=decision_before,
            )

        result, log_path = self.runner.run(
            prompt,
            json_schema=json_schema,
            max_turns=max_turns,
            timeout_seconds=timeout_seconds,
            resume_session_id=resume_session_id,
            effort=effort,
            permission_mode=permission_mode,
            allowed_tools=allowed_tools,
            task_id=task_id,
            node_name=node_name,
            metadata=metadata,
            process_started_callback=process_started_callback,
            process_monitor_callback=process_monitor_callback,
            process_monitor_interval_seconds=process_monitor_interval_seconds,
        )

        self.budget.record(result)
        decision_after = self.budget.check()

        return BudgetedRunResult(
            result=result,
            log_path=log_path,
            budget_usage=self.budget.usage.model_copy(deep=True),
            budget_decision=decision_after,
        )
