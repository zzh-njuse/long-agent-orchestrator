from collections.abc import Callable, Sequence
from dataclasses import dataclass
from pathlib import Path

from long_agent_orchestrator.audit_runtime import (
    VNextCompletionBarrierError,
    vnext_completion_barrier_active,
)
from long_agent_orchestrator.autonomous_invocation import (
    AutonomousInvocationService,
)
from long_agent_orchestrator.autonomous_runtime import (
    AutonomousInvocationContext,
)
from long_agent_orchestrator.autonomous_state import (
    AutonomousState,
    save_autonomous_state,
)
from long_agent_orchestrator.backend_invoker import (
    BudgetedRunResult,
)
from long_agent_orchestrator.failure_provenance import (
    FailureSignalProvenance,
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
    STAGE_COMPLETE_RESULT,
    StageResult,
    resolve_stage_result_from_json,
    update_state_after_stage,
)
from long_agent_orchestrator.terminal_producer import (
    declare_terminal_producer,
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


def _vnext_completion_authority_contract() -> str:
    """vNext 任务共享的完成权限约束文本。

    仅当任务存在显式激活的 authoritative Requirement Revision 时追加。
    它与机械屏障配套：STAGE_RESULT.json 中的 task_complete 在 vNext
    任务中只是开发完成候选，绝不授予 TASK_COMPLETE。
    """

    return (
        "## vNext Completion Authority (REQUIRED)\n"
        "\n"
        "This task runs under an explicitly activated authoritative "
        "Requirement Revision.\n"
        "\n"
        "STAGE_RESULT.json outcome task_complete is a development-completion "
        "claim only: it marks the current persistent PLAN stage complete and "
        "requests the Controller completion audit. It never grants "
        "TASK_COMPLETE.\n"
        "\n"
        "Final TASK_COMPLETE is granted exclusively by the Controller chain: "
        "Task Audit -> Requirement State -> Verified Gate -> Controller "
        "Completion Authority.\n"
        "\n"
        "Do not claim final task completion authority in HANDOFF.md, "
        "DECISIONS.md, STAGE_RESULT.json summaries, or response text.\n"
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
    if failure_kind in {
        "max_turns",
        "context_limit",
        "idle_timeout",
        "model_progress_timeout",
        "tool_execution_timeout",
        "timeout",
    }:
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

        # vNext completion barrier: with an explicitly activated Requirement
        # Revision, legacy task_complete authority is disabled for every call
        # kind. A malformed pointer or broken revision stops the task here,
        # before any Claude invocation, instead of falling back to legacy.
        try:
            vnext_completion_barrier = (
                vnext_completion_barrier_active(
                    task_directory=task_directory,
                )
            )
        except VNextCompletionBarrierError as exc:
            declare_terminal_producer(
                "autonomous_stage_execution.run"
                "#vnext_completion_barrier"
            )
            state.status = "blocked"
            state.handoff_ready = False
            state.failure_kind = (
                "requirement_revision_invalid"
            )
            state.last_stage_result = (
                "requirement_revision_invalid"
            )
            state.last_error = (
                f"vNext completion barrier failure: {exc}"
            )[:500]
            save_autonomous_state(
                state,
                task_directory,
            )
            raise

        expected_stage_number = state.stage_count + 1
        stage_result_snapshot = take_stage_result_snapshot(
            repository_path
        )
        stage_document: StageResultDocument | None = None

        stage_prompt_parts: list[str] = []

        if append_stage_result_contract:
            stage_prompt_parts.append(
                _structured_stage_result_contract(
                    repository_path,
                    expected_stage_number=(
                        expected_stage_number
                    ),
                )
            )

            if vnext_completion_barrier:
                stage_prompt_parts.append(
                    _vnext_completion_authority_contract()
                )

        if (
            append_stage_result_contract
            and state.plan_required
            and state.current_plan_stage_id is not None
        ):
            stage_prompt_parts.append(
                "Persistent plan stage for this invocation: "
                f"{state.current_plan_stage_id}. The STAGE_RESULT "
                "summary and verification must describe this stage "
                "only. Do not edit runtime status fields in "
                "PLAN.json; the orchestrator owns them.\n"
            )

        post_capability_prompt = (
            "\n\n".join(stage_prompt_parts)
            if stage_prompt_parts
            else None
        )

        invocation = AutonomousInvocationService(
            runtime=runtime,
            utc_now_iso=self.utc_now_iso,
            seconds_since=self.seconds_since,
            repository_latest_mtime=(
                self.repository_latest_mtime
            ),
        )

        stage_invocation_started = False

        def _mark_stage_invocation_started() -> None:
            nonlocal stage_invocation_started

            # Preserve the historical Stage lifecycle boundary: environment
            # and runner setup happen before the Stage becomes running.
            state.status = "running"
            state.failure_kind = None
            state.failure_signal_provenance = None
            state.last_error = None

            save_autonomous_state(
                state,
                task_directory,
            )

            stage_invocation_started = True

        try:
            invocation_result = invocation.run(
                state=state,
                max_turns=max_turns,
                prompt=prompt,
                call_kind=call_kind,
                resume_session_id=resume_session_id,
                json_schema=json_schema,
                permission_mode=permission_mode,
                allowed_tools=allowed_tools,
                node_name=node_name,
                post_capability_prompt=(
                    post_capability_prompt
                ),
                metadata={
                    "expected_stage_number": (
                        expected_stage_number
                    ),
                    "stage_result_contract_enabled": (
                        append_stage_result_contract
                    ),
                },
                before_active_call=(
                    _mark_stage_invocation_started
                ),
            )
        except BaseException as exc:
            # Setup failures occurred outside the historical runner.run
            # exception boundary and therefore remain untouched.
            if not stage_invocation_started:
                raise

            # Invocation-level cleanup has already happened. Preserve the
            # historical Stage failure semantics for an invocation that
            # actually started.
            if isinstance(
                exc,
                KeyboardInterrupt,
            ):
                state.status = "paused"
                state.last_stage_result = "interrupted"
                state.last_error = (
                    "Claude call interrupted by user"
                )
            else:
                declare_terminal_producer(
                    "autonomous_stage_execution.run"
                    "#invocation_exception"
                )
                state.status = "blocked"
                state.failure_kind = "process_error"
                state.failure_signal_provenance = FailureSignalProvenance(
                    signal="process_error",
                    producer_domain="autonomous_invocation",
                    cause="invocation_exception",
                    call_kind=call_kind,
                )
                state.last_stage_result = (
                    "error:process_error"
                )
                state.last_error = (
                    f"orchestrator call failed: {exc}"
                )[:500]

            save_autonomous_state(
                state,
                task_directory,
            )
            raise

        outcome = invocation_result.outcome
        context_guard_error = (
            invocation_result.context_guard_error
        )

        result_text = outcome.result.result or ""
        failure_kind = outcome.result.failure_kind

        def _record_stage_session_attribution() -> None:
            if outcome.result.session_id is None:
                return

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

            state.failure_signal_provenance = (
                None
                if interrupted
                else FailureSignalProvenance(
                    signal="process_error",
                    producer_domain="stage_outcome_resolver",
                    cause="outcome_resolution_exception",
                    call_kind=call_kind,
                )
            )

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
                    invocation_already_accounted=True,
                )

                if interrupted:
                    state.status = "paused"
                    state.failure_kind = None
                    state.last_stage_result = "interrupted"
                    state.last_error = resolver_error
            finally:
                _record_stage_session_attribution()
                save_autonomous_state(
                    state,
                    task_directory,
                )

            raise

        if (
            effective_failure_kind == "context_limit"
            and context_guard_error is not None
        ):
            last_error = (
                context_guard_error
                + " A fresh-session finalizer will inspect "
                "and close the stage."
            )

        # vNext barrier: Development / finalizer task_complete is a PLAN
        # completion candidate only. Downgrade it before any state write so
        # AutonomousState.status can never become "completed" from a model
        # claim; the persistent-plan runtime then routes an exhausted PLAN to
        # the Controller completion audit seam.
        if (
            vnext_completion_barrier
            and stage_result.is_task_complete
        ):
            stage_result = STAGE_COMPLETE_RESULT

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
            invocation_already_accounted=True,
        )

        if (
            state.failure_kind == "process_error"
            and effective_failure_kind == "process_error"
            and failure_kind == "process_error"
        ):
            state.failure_signal_provenance = FailureSignalProvenance(
                signal="process_error",
                producer_domain="model_subprocess",
                cause="runner_reported_process_error",
                call_kind=call_kind,
                runner_subtype=getattr(
                    outcome.result,
                    "subtype",
                    None,
                ),
            )

        _record_stage_session_attribution()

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
