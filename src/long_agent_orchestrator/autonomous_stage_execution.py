import os
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from pathlib import Path

from long_agent_orchestrator.autonomous_environment_capabilities import (
    render_environment_capabilities_prompt,
)
from long_agent_orchestrator.autonomous_runtime import (
    AutonomousInvocationContext,
)
from long_agent_orchestrator.autonomous_state import (
    AutonomousState,
    save_autonomous_state,
)
from long_agent_orchestrator.budgeted_claude_runner import (
    BudgetedRunResult,
)
from long_agent_orchestrator.permissions import (
    AUTONOMOUS_ALLOWED_TOOLS,
    AUTONOMOUS_PERMISSION_MODE,
)
from long_agent_orchestrator.stage_result import (
    StageResultDocument,
    StageResultSnapshot,
    take_stage_result_snapshot,
)
from long_agent_orchestrator.stage_runner import (
    NO_MARKER_RESULT,
    StageResult,
    resolve_stage_result_from_json,
    update_state_after_stage,
)
from long_agent_orchestrator.timeouts import (
    IDLE_ACTIVITY_TIMEOUT_SECONDS,
    WRITE_CLAUDE_TIMEOUT_SECONDS,
)
from long_agent_orchestrator.transient_api_retry import (
    is_transient_api_failure,
)

UtcNowIso = Callable[[], str]
SecondsSince = Callable[[str | None], float | None]
RepositoryLatestMtime = Callable[[Path], float]
DevelopmentCompleted = Callable[[AutonomousState], None]
OutcomeResolver = Callable[
    [BudgetedRunResult],
    tuple[
        StageResult,
        StageResultDocument | None,
        str | None,
        str | None,
    ],
]


def _structured_stage_result_contract(
    repository_path: Path,
    *,
    expected_stage_number: int,
) -> str:
    """构建每次 Claude 调用都必须遵守的结构化结果协议。

    该协议在 _run_single_stage 中统一追加，因此覆盖：
    - autonomous-start 首阶段
    - 正常新阶段
    - max_turns recovery
    - 兼容 resume 路径
    """
    target = repository_path / "docs" / "agent" / "STAGE_RESULT.json"

    return (
        "## Structured Stage Result Protocol (REQUIRED)\n"
        "\n"
        "Before sending your final response for this invocation, you MUST "
        "create or replace the following file:\n"
        f"{target}\n"
        "\n"
        "This JSON file is the authoritative source for stage completion. "
        "A completion marker in your response is not sufficient.\n"
        "\n"
        "Write valid JSON only, without Markdown fences or comments, using "
        "this exact structure:\n"
        "{\n"
        '  "schema_version": 1,\n'
        f'  "stage_number": {expected_stage_number},\n'
        '  "outcome": "stage_complete",\n'
        '  "summary": "Non-empty summary of work completed in this stage",\n'
        '  "verification": {\n'
        '    "passed": true,\n'
        '    "commands": ["actual verification command that was run"]\n'
        "  },\n"
        '  "human_request": null\n'
        "}\n"
        "\n"
        "Rules:\n"
        f"1. stage_number MUST be exactly {expected_stage_number}.\n"
        "2. outcome MUST be either stage_complete or task_complete.\n"
        "3. Use task_complete only when the entire original task is finished "
        "and verified.\n"
        "4. summary MUST be a non-empty string.\n"
        "5. verification.passed MUST reflect the actual verification result.\n"
        "6. verification.commands MUST list the actual commands you ran; "
        "use [] only when no command was applicable.\n"
        "7. human_request MUST be null when no human decision is required.\n"
        "8. When a human decision is required, outcome MUST be "
        "stage_complete and human_request MUST be:\n"
        "{\n"
        '  "question": "Non-empty question",\n'
        '  "recommendation": "Non-empty recommendation",\n'
        '  "fallback": "Non-empty fallback action"\n'
        "}\n"
        "9. task_complete MUST always use human_request: null.\n"
        "10. task_complete MUST use verification.passed: true. A stage with "
        "failing verification may use stage_complete with verification.passed: false.\n"
        "11. You MUST update this file during this invocation even when a "
        "file from an earlier stage already exists.\n"
        "12. Do not add unknown fields.\n"
        "13. Continue updating HANDOFF.md and DECISIONS.md according to the "
        "stage guardrails; those documents remain human-readable handoff "
        "records, but they do not replace this JSON file.\n"
    )


def _resolve_stage_result_after_run(
    *,
    repository_path: Path,
    expected_stage_number: int,
    snapshot: StageResultSnapshot,
    outcome_success: bool,
    failure_kind: str | None,
    error_text: str,
    require_stage_result_update: bool = True,
) -> tuple[
    StageResult,
    StageResultDocument | None,
    str | None,
    str | None,
]:
    """解释一次 Claude 调用后的结构化阶段结果。

    返回：
        (stage_result, stage_document, last_error, effective_failure_kind)

    max_turns / context_limit 的特殊规则：
    - 若本次调用已经创建或更新了合法 STAGE_RESULT.json，接受该结果；
    - 否则保留原失败类型，交给 fresh-session finalizer 处理。

    这样可避免 Claude 已完成并写入结构化结果，却因为在最终回复前
    达到 turn 上限而被迫进行一次无意义 recovery。
    """
    if failure_kind in {"max_turns", "context_limit", "idle_timeout", "timeout"}:
        (
            candidate_result,
            _resolve_error,
            candidate_document,
        ) = resolve_stage_result_from_json(
            repository_path,
            expected_stage_number=expected_stage_number,
            snapshot=snapshot,
            require_update=require_stage_result_update,
        )

        if candidate_result.is_stage_complete or candidate_result.is_task_complete:
            return candidate_result, candidate_document, None, None

        return NO_MARKER_RESULT, None, None, failure_kind

    if not outcome_success:
        last_error = error_text[:500] if error_text else None
        return NO_MARKER_RESULT, None, last_error, failure_kind

    stage_result, resolve_error, stage_document = resolve_stage_result_from_json(
        repository_path,
        expected_stage_number=expected_stage_number,
        snapshot=snapshot,
        require_update=require_stage_result_update,
    )

    if stage_result.is_stage_result_invalid:
        return stage_result, None, resolve_error, failure_kind

    return stage_result, stage_document, None, failure_kind


@dataclass(frozen=True)
class StageExecutionService:
    """执行单次自主 Claude 调用并维护调用级状态。"""

    runtime: AutonomousInvocationContext
    utc_now_iso: UtcNowIso
    seconds_since: SecondsSince
    repository_latest_mtime: RepositoryLatestMtime
    development_completed: DevelopmentCompleted | None = None

    def run(
        self,
        *,
        state: AutonomousState,
        max_turns: int,
        prompt: str,
        resume_session_id: str | None = None,
        is_new_session: bool = False,
        call_kind: str = "development",
        require_stage_result_update: bool = True,
        json_schema: dict[str, object] | None = None,
        permission_mode: str | None = (
            AUTONOMOUS_PERMISSION_MODE
        ),
        allowed_tools: Sequence[str] = (
            AUTONOMOUS_ALLOWED_TOOLS
        ),
        append_stage_result_contract: bool = True,
        node_name: str = "autonomous",
        outcome_resolver: OutcomeResolver | None = None,
    ) -> tuple[
        AutonomousState,
        StageResult,
        StageResultDocument | None,
        BudgetedRunResult,
    ]:
        """执行单个 Claude 调用并更新持久化状态。

        ``call_kind`` 用于区分正常开发调用与独立 finalizer。
        调用开始、Claude 子进程 PID、调用结束结果都会立即写入
        autonomous-state.json，因此 ``autonomous-status`` 在长调用期间
        也能显示真实运行状态。

        阶段完成和人工请求的事实来源均为 STAGE_RESULT.json。
        Claude 回复中的 Marker 不参与状态转换。
        """
        runtime = self.runtime
        task_directory = runtime.task_directory
        repository_path = runtime.repository_path
        claude_executable = runtime.claude_executable

        current_capabilities = (
            runtime.probe_environment_capabilities()
        )
        previous_capabilities = (
            state.environment_capabilities.model_copy(
                deep=True
            )
            if state.environment_capabilities is not None
            else None
        )

        state.previous_environment_capabilities = (
            previous_capabilities
        )
        state.environment_capabilities = (
            current_capabilities
        )
        state.environment_capabilities_updated_at = (
            self.utc_now_iso()
        )

        # 即使后续 Runner 创建或 Claude 启动失败，也保留本次
        # 调用前探测到的环境事实。
        save_autonomous_state(
            state,
            task_directory,
        )

        runner = runtime.create_runner(state)

        expected_stage_number = state.stage_count + 1
        stage_result_snapshot = take_stage_result_snapshot(repository_path)
        stage_document: StageResultDocument | None = None

        last_repository_mtime = self.repository_latest_mtime(repository_path)

        context_monitor = runtime.create_context_monitor(state)
        context_guard_error: str | None = None

        # 先持久化“调用已开始”，不要等 Claude 返回后才更新 Calls/Session。
        state.status = "running"
        state.failure_kind = None
        state.last_error = None
        state.active_call_sequence += 1
        state.active_call = True
        state.active_call_kind = call_kind
        state.active_call_started_at = self.utc_now_iso()
        state.last_activity_at = self.utc_now_iso()
        state.active_call_pid = None
        state.active_resume_session_id = resume_session_id
        state.active_claude_executable = claude_executable
        state.orchestrator_pid = os.getpid()
        state.active_context_guard_level = None
        save_autonomous_state(state, task_directory)

        def _process_started(pid: int) -> None:
            state.active_call_pid = pid
            save_autonomous_state(state, task_directory)

        def _process_monitor(_pid: int) -> str | None:
            nonlocal context_guard_error, last_repository_mtime

            observation = context_monitor.poll() if context_monitor is not None else None

            current_repository_mtime = self.repository_latest_mtime(repository_path)
            repository_changed = current_repository_mtime > last_repository_mtime

            if observation is None and not repository_changed:
                idle_seconds = self.seconds_since(state.last_activity_at)

                if idle_seconds is not None and idle_seconds > IDLE_ACTIVITY_TIMEOUT_SECONDS:
                    state.last_error = (
                        f"Claude session idle timeout: no activity for {idle_seconds:.0f}s"
                    )
                    save_autonomous_state(state, task_directory)
                    return "idle_timeout"

                return None

            if repository_changed:
                last_repository_mtime = current_repository_mtime

            state.last_activity_at = self.utc_now_iso()

            if observation is not None:
                state.latest_request_metric_at = observation.timestamp
                state.latest_request_model = observation.model
                state.latest_request_body_bytes = observation.raw_body_bytes
                state.latest_request_messages_bytes = observation.messages_bytes
                state.latest_request_tools_bytes = observation.tools_bytes
                state.context_guard_level = observation.level
                state.active_context_guard_level = observation.level

                if observation.level == "hard_limit":
                    state.context_guard_triggered_at = self.utc_now_iso()
                    state.context_rotation_count += 1
                    context_guard_error = (
                        "Context guard stopped the current Claude session at "
                        f"{observation.raw_body_bytes:,} request bytes "
                        f"(hard limit {state.context_hard_limit_bytes:,}). "
                        "A fresh-session finalizer will inspect and close the stage."
                    )
                    state.last_error = context_guard_error
                    save_autonomous_state(state, task_directory)
                    return "context_guard"

            save_autonomous_state(state, task_directory)
            return None

        # 所有调用路径统一注入当前环境能力和结构化结果协议。
        capability_prompt = (
            render_environment_capabilities_prompt(
                current_capabilities,
                previous_capabilities,
            )
        )
        effective_prompt = (
            prompt.rstrip()
            + "\n\n"
            + capability_prompt
        )

        if append_stage_result_contract:
            effective_prompt += (
                "\n\n"
                + _structured_stage_result_contract(
                    repository_path,
                    expected_stage_number=(
                        expected_stage_number
                    ),
                )
            )

        if (
            append_stage_result_contract
            and state.plan_required
            and state.current_plan_stage_id is not None
        ):
            effective_prompt += (
                "\n\nPersistent plan stage for this invocation: "
                f"{state.current_plan_stage_id}. The STAGE_RESULT "
                "summary and verification must describe this stage "
                "only. Do not edit runtime status fields in "
                "PLAN.json; the orchestrator owns them.\n"
            )

        try:
            outcome = runner.run(
                effective_prompt,
                json_schema=json_schema,
                max_turns=max_turns,
                resume_session_id=resume_session_id,
                effort=state.effort,
                permission_mode=permission_mode,
                allowed_tools=allowed_tools,
                task_id=state.task_id,
                node_name=node_name,
                timeout_seconds=WRITE_CLAUDE_TIMEOUT_SECONDS,
                metadata={
                    "call_kind": call_kind,
                    "active_call_sequence": (
                        state.active_call_sequence
                    ),
                    "expected_stage_number": (
                        expected_stage_number
                    ),
                    "resume_session_id": resume_session_id,
                    "stage_result_contract_enabled": (
                        append_stage_result_contract
                    ),
                    "structured_output_enabled": (
                        json_schema is not None
                    ),
                },
                process_started_callback=_process_started,
                process_monitor_callback=(
                    _process_monitor if context_monitor is not None else None
                ),
                process_monitor_interval_seconds=state.context_poll_seconds,
            )
        except BaseException as exc:
            # Ctrl+C / 进程级异常也要清理 running 标志，避免留下假运行状态。
            state.active_call = False
            state.active_call_pid = None
            state.active_call_kind = None
            state.active_context_guard_level = None
            state.active_resume_session_id = None
            state.active_claude_executable = None
            state.orchestrator_pid = None
            state.last_call_completed_at = self.utc_now_iso()
            state.last_call_kind = call_kind
            if isinstance(exc, KeyboardInterrupt):
                state.status = "paused"
                state.last_stage_result = "interrupted"
                state.last_error = "Claude call interrupted by user"
            else:
                state.status = "blocked"
                state.failure_kind = "process_error"
                state.last_stage_result = "error:process_error"
                state.last_error = f"orchestrator call failed: {exc}"[:500]
            save_autonomous_state(state, task_directory)
            raise

        result_text = outcome.result.result or ""
        failure_kind = outcome.result.failure_kind

        def _record_call_completion_metadata() -> None:
            if outcome.result.session_id is not None:
                if call_kind == "finalizer":
                    state.last_finalizer_session_id = (
                        outcome.result.session_id
                    )
                elif call_kind == "completion_audit":
                    state.last_completion_audit_session_id = (
                        outcome.result.session_id
                    )
                else:
                    state.last_development_session_id = (
                        outcome.result.session_id
                    )

            state.active_call = False
            state.active_call_pid = None
            state.active_call_kind = None
            state.active_context_guard_level = None
            state.active_resume_session_id = None
            state.active_claude_executable = None
            state.orchestrator_pid = None
            state.last_call_completed_at = self.utc_now_iso()
            state.last_call_kind = call_kind
            state.last_call_duration_seconds = (
                outcome.result.duration_seconds
            )
            state.last_call_terminal_reason = (
                outcome.result.terminal_reason
            )
            state.last_call_num_turns = (
                outcome.result.num_turns
            )
            state.last_call_exit_code = (
                outcome.result.exit_code
            )
            state.last_call_attempt_count = (
                outcome.attempt_count
            )
            state.last_call_retry_count = (
                outcome.retry_count
            )
            state.last_call_retry_exhausted = (
                outcome.retry_exhausted
            )
            state.last_call_retry_delays_seconds = list(
                outcome.retry_delays_seconds
            )

        try:
            if outcome_resolver is None:
                (
                    stage_result,
                    stage_document,
                    last_error,
                    effective_failure_kind,
                ) = _resolve_stage_result_after_run(
                    repository_path=repository_path,
                    expected_stage_number=(
                        expected_stage_number
                    ),
                    snapshot=stage_result_snapshot,
                    outcome_success=outcome.success,
                    failure_kind=failure_kind,
                    error_text=(
                        outcome.result.error_text or ""
                    ),
                    require_stage_result_update=(
                        require_stage_result_update
                    ),
                )
            else:
                (
                    stage_result,
                    stage_document,
                    last_error,
                    effective_failure_kind,
                ) = outcome_resolver(outcome)
        except BaseException as exc:
            interrupted = isinstance(
                exc,
                KeyboardInterrupt,
            )
            resolver_failure_kind = (
                None
                if interrupted
                else "process_error"
            )
            resolver_error = (
                "Outcome resolver interrupted by user"
                if interrupted
                else f"outcome resolver failed: {exc}"
            )[:500]

            try:
                update_state_after_stage(
                    state,
                    stage_result=NO_MARKER_RESULT,
                    session_id=outcome.result.session_id,
                    is_new_session=is_new_session,
                    budget_usage=outcome.budget_usage,
                    log_path=str(outcome.log_path),
                    result_text=result_text,
                    failure_kind=resolver_failure_kind,
                    last_error=resolver_error,
                )

                if interrupted:
                    state.status = "paused"
                    state.failure_kind = None
                    state.last_stage_result = "interrupted"
                    state.last_error = resolver_error
            finally:
                _record_call_completion_metadata()
                save_autonomous_state(
                    state,
                    task_directory,
                )

            raise

        if effective_failure_kind == "context_limit" and context_guard_error is not None:
            last_error = context_guard_error

        update_state_after_stage(
            state,
            stage_result=stage_result,
            session_id=outcome.result.session_id,
            is_new_session=is_new_session,
            budget_usage=outcome.budget_usage,
            log_path=str(outcome.log_path),
            result_text=result_text,
            failure_kind=effective_failure_kind,
            last_error=last_error,
        )

        _record_call_completion_metadata()

        # 仅开发调用在瞬时 API 故障重试耗尽且已有 turns 时进入 recovery。
        # finalizer 自己失败时不得再次触发 recovery，避免无限恢复循环。
        if (
            call_kind == "development"
            and outcome.retry_exhausted
            and is_transient_api_failure(outcome.result)
            and (outcome.result.num_turns or 0) > 0
        ):
            state.status = "paused"
            state.handoff_ready = False
            state.last_stage_result = "api_retry_exhausted"
            state.recovery_required = True

        save_autonomous_state(state, task_directory)

        if call_kind == "development" and self.development_completed is not None:
            self.development_completed(state)

        return state, stage_result, stage_document, outcome
