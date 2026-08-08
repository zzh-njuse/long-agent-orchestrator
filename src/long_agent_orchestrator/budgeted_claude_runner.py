import time
from collections.abc import Callable, Sequence
from pathlib import Path
from typing import Any

from pydantic import BaseModel, Field

from long_agent_orchestrator.budget import (
    EFFECT_FIRST_LIMITS,
    BudgetDecision,
    BudgetLimits,
    BudgetTracker,
    BudgetUsage,
)
from long_agent_orchestrator.claude_runner import ClaudeRunResult
from long_agent_orchestrator.effort import (
    DEFAULT_CLAUDE_EFFORT,
    ClaudeEffort,
)
from long_agent_orchestrator.logged_claude_runner import LoggedClaudeRunner
from long_agent_orchestrator.transient_api_retry import (
    DEFAULT_TRANSIENT_API_RETRY_POLICY,
    TransientApiRetryPolicy,
    is_transient_api_failure,
)


class BudgetedRunResult(BaseModel):
    """一次带预算控制的 Claude Code 逻辑调用结果。"""

    result: ClaudeRunResult
    log_path: Path
    budget_usage: BudgetUsage
    budget_decision: BudgetDecision

    # 一次逻辑调用可能包含多个底层 Claude CLI 尝试。
    attempt_count: int = 0
    retry_count: int = 0
    retry_exhausted: bool = False
    log_paths: list[Path] = Field(default_factory=list)
    retry_delays_seconds: list[float] = Field(default_factory=list)

    @property
    def success(self) -> bool:
        return self.result.success


class BudgetedClaudeRunner:
    """在 Claude Code 调用前后检查预算，并重试瞬时 API 故障。"""

    def __init__(
        self,
        *,
        working_directory: Path,
        run_directory: Path,
        limits: BudgetLimits = EFFECT_FIRST_LIMITS,
        usage: BudgetUsage | None = None,
        executable: str = "claude",
        timeout_seconds: float = 300,
        retry_policy: TransientApiRetryPolicy = (
            DEFAULT_TRANSIENT_API_RETRY_POLICY
        ),
        sleep_fn: Callable[[float], None] | None = None,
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
        self.retry_policy = retry_policy
        self.sleep_fn = sleep_fn

    def restore_usage(self, usage: BudgetUsage) -> None:
        """用持久化状态覆盖当前内存中的预算用量。"""

        self.budget.usage = usage.model_copy(deep=True)

    def _sleep(self, delay_seconds: float) -> None:
        sleep_fn = self.sleep_fn or time.sleep
        sleep_fn(delay_seconds)

    def _budget_exhausted_outcome(
        self,
        *,
        prompt: str,
        decision: BudgetDecision,
        task_id: str | None,
        node_name: str | None,
        metadata: dict[str, object] | None,
        attempt_count: int,
        log_paths: list[Path],
        retry_delays_seconds: list[float],
        next_attempt: int,
        resume_session_id: str | None,
        previous_log_path: Path | None,
    ) -> BudgetedRunResult:
        result = ClaudeRunResult(
            exit_code=2,
            duration_seconds=0,
            is_error=True,
            terminal_reason="budget_exhausted",
            subtype="error_budget_exhausted",
            errors=decision.reasons,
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
                "api_attempt": next_attempt,
                "api_max_attempts": self.retry_policy.max_attempts,
                "api_retry_count": max(0, next_attempt - 1),
                "api_retry_delay_before_seconds": None,
                "api_retry_resume_session_id": resume_session_id,
                "api_retry_of_log_path": (
                    str(previous_log_path)
                    if previous_log_path is not None
                    else None
                ),
                "api_call_skipped": True,
            },
        )

        return BudgetedRunResult(
            result=result,
            log_path=log_path,
            budget_usage=self.budget.usage.model_copy(deep=True),
            budget_decision=decision,
            attempt_count=attempt_count,
            retry_count=max(0, attempt_count - 1),
            retry_exhausted=False,
            log_paths=list(log_paths),
            retry_delays_seconds=list(retry_delays_seconds),
        )

    def run(
        self,
        prompt: str,
        *,
        json_schema: dict[str, Any] | None = None,
        max_turns: int = 5,
        timeout_seconds: float | None = None,
        resume_session_id: str | None = None,
        effort: ClaudeEffort = DEFAULT_CLAUDE_EFFORT,
        permission_mode: str | None = None,
        allowed_tools: Sequence[str] | None = None,
        available_tools: Sequence[str] | None = None,
        safe_mode: bool = False,
        additional_directories: Sequence[Path] | None = None,
        task_id: str | None = None,
        node_name: str | None = None,
        metadata: dict[str, object] | None = None,
        process_started_callback: Callable[[int], None] | None = None,
        process_monitor_callback: Callable[[int], str | None] | None = None,
        process_monitor_interval_seconds: float = 1.0,
        stream_events: bool = False,
        stream_event_callback: Callable[[dict[str, Any]], None] | None = None,
    ) -> BudgetedRunResult:
        attempt_count = 0
        log_paths: list[Path] = []
        retry_delays_seconds: list[float] = []

        current_resume_session_id = resume_session_id
        previous_log_path: Path | None = None

        for attempt_number in range(
            1,
            self.retry_policy.max_attempts + 1,
        ):
            decision_before = self.budget.check()

            if not decision_before.allowed:
                return self._budget_exhausted_outcome(
                    prompt=prompt,
                    decision=decision_before,
                    task_id=task_id,
                    node_name=node_name,
                    metadata=metadata,
                    attempt_count=attempt_count,
                    log_paths=log_paths,
                    retry_delays_seconds=retry_delays_seconds,
                    next_attempt=attempt_number,
                    resume_session_id=current_resume_session_id,
                    previous_log_path=previous_log_path,
                )

            delay_before = 0.0

            if attempt_number > 1:
                delay_before = self.retry_policy.delays_seconds[
                    attempt_number - 2
                ]
                self._sleep(delay_before)
                retry_delays_seconds.append(delay_before)

            attempt_metadata: dict[str, object] = {
                **(metadata or {}),
                "api_attempt": attempt_number,
                "api_max_attempts": self.retry_policy.max_attempts,
                "api_retry_count": attempt_number - 1,
                "api_retry_delay_before_seconds": delay_before,
                "api_retry_resume_session_id": current_resume_session_id,
                "api_retry_of_log_path": (
                    str(previous_log_path)
                    if previous_log_path is not None
                    else None
                ),
            }

            result, log_path = self.runner.run(
                prompt,
                json_schema=json_schema,
                max_turns=max_turns,
                timeout_seconds=timeout_seconds,
                resume_session_id=current_resume_session_id,
                effort=effort,
                permission_mode=permission_mode,
                allowed_tools=allowed_tools,
                available_tools=available_tools,
                safe_mode=safe_mode,
                additional_directories=(
                    additional_directories
                ),
                task_id=task_id,
                node_name=node_name,
                metadata=attempt_metadata,
                process_started_callback=process_started_callback,
                process_monitor_callback=process_monitor_callback,
                process_monitor_interval_seconds=(
                    process_monitor_interval_seconds
                ),
                stream_events=stream_events,
                stream_event_callback=stream_event_callback,
            )

            attempt_count += 1
            log_paths.append(log_path)
            previous_log_path = log_path

            self.budget.record(result)
            decision_after = self.budget.check()

            if result.success:
                return BudgetedRunResult(
                    result=result,
                    log_path=log_path,
                    budget_usage=self.budget.usage.model_copy(deep=True),
                    budget_decision=decision_after,
                    attempt_count=attempt_count,
                    retry_count=attempt_count - 1,
                    retry_exhausted=False,
                    log_paths=list(log_paths),
                    retry_delays_seconds=list(retry_delays_seconds),
                )

            if not is_transient_api_failure(result):
                return BudgetedRunResult(
                    result=result,
                    log_path=log_path,
                    budget_usage=self.budget.usage.model_copy(deep=True),
                    budget_decision=decision_after,
                    attempt_count=attempt_count,
                    retry_count=attempt_count - 1,
                    retry_exhausted=False,
                    log_paths=list(log_paths),
                    retry_delays_seconds=list(retry_delays_seconds),
                )

            if result.session_id is not None:
                current_resume_session_id = result.session_id

            if attempt_number == self.retry_policy.max_attempts:
                return BudgetedRunResult(
                    result=result,
                    log_path=log_path,
                    budget_usage=self.budget.usage.model_copy(deep=True),
                    budget_decision=decision_after,
                    attempt_count=attempt_count,
                    retry_count=attempt_count - 1,
                    retry_exhausted=True,
                    log_paths=list(log_paths),
                    retry_delays_seconds=list(retry_delays_seconds),
                )

        raise RuntimeError("Transient API retry loop exited unexpectedly")
