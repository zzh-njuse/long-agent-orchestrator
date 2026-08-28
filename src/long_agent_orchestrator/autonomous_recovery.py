from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

from long_agent_orchestrator.autonomous_plan import (
    AutonomousPlanError,
    AutonomousPlanStage,
    restore_plan_runtime_snapshot,
)
from long_agent_orchestrator.autonomous_runtime import (
    AutonomousInvocationContext,
)
from long_agent_orchestrator.autonomous_stage_execution import (
    StageExecutionService,
)
from long_agent_orchestrator.autonomous_state import (
    AutonomousState,
    clear_durable_session_identity,
    save_autonomous_state,
)
from long_agent_orchestrator.finalizer_result import (
    FinalizerResultDocument,
)
from long_agent_orchestrator.handoff_docs import (
    HandoffValidationResult,
    clear_stage_snapshot,
)
from long_agent_orchestrator.operator_intervention_epoch_budget import (
    recovery_cumulative_total,
    recovery_local_chain_usage,
    recovery_usage_in_epoch,
)
from long_agent_orchestrator.stage_attempt_budget import (
    record_retryable_stage_attempt_failure,
)
from long_agent_orchestrator.stage_result import (
    StageResultDocument,
)
from long_agent_orchestrator.stage_runner import (
    StageResult,
    recovery_prompt,
)
from long_agent_orchestrator.structured_finalizer import (
    StructuredFinalizerService,
    protocol_correction_error,
)
from long_agent_orchestrator.terminal_producer import (
    declare_terminal_producer,
)
from long_agent_orchestrator.verification import (
    VerificationResultJsonError,
    VerificationResultSchemaError,
    VerificationRunResult,
    load_verification_result,
)

LoadCurrentPlanStage = Callable[
    [AutonomousState, Path],
    AutonomousPlanStage | None,
]
ValidateStageHandoff = Callable[
    [Path, Path, StageResult],
    tuple[
        StageResult,
        HandoffValidationResult | None,
    ],
]
FormatValidationErrors = Callable[
    [HandoffValidationResult],
    str,
]
ApplyPlanProgress = Callable[
    [
        AutonomousState,
        Path,
        Path,
        StageResult,
        StageResultDocument | None,
    ],
    StageResult,
]
UtcNowIso = Callable[[], str]


def can_attempt_recovery(
    *,
    state: AutonomousState,
    stage_result: StageResult,
    allow_incomplete_result: bool = False,
    task_directory: Path | None = None,
) -> bool:
    """判断是否可以启动独立 fresh-session finalizer。

    Finalizer eligibility is the FINALIZATION authority of the
    already-run Development attempt, never a Development-commencement
    authority. Two bounded windows compose:

    - the CURRENT Development attempt's own local Recovery chain
      (``recovery_local_chain_usage``): every accepted finalization
      retires it and every commencement reopens it fresh, so the
      finalizers that closed EARLIER attempts of the same stage never
      consume it;
    - under an active Operator Intervention, the epoch window over
      the monotonic per-stage history (``recovery_usage_in_epoch``):
      an intervention may RENEW finalization past a locally exhausted
      chain, but never deny an already-run attempt its ordinary
      per-attempt window (live R2 stage-033: Development attempt 3/3
      terminated with ``max_turns`` and lost its finalizer because
      attempts 1 and 2 had already spent two epoch finalizers).

    Recovery is unavailable only when BOTH windows are spent; the
    caller's own exhaustion boundary (a Development-commencement
    authority) then applies.
    """

    if (
        stage_result.is_valid_completion
        and state.last_stage_result != "handoff_invalid"
    ):
        return False

    recoverable = state.last_stage_result in {
        "max_turns",
        "context_limit",
        "idle_timeout",
        "model_progress_timeout",
        "tool_execution_timeout",
        "timeout",
        "api_retry_exhausted",
        # A rejected structured-finalizer output is a finalizer-protocol
        # failure, not Development: the remaining bounded recovery budget
        # may spend one fresh read-only finalizer protocol-correction
        # attempt carrying the exact prior validation error.
        "structured_finalizer_invalid",
    }

    if (
        allow_incomplete_result
        and state.last_stage_result
        in {
            "stage_result_invalid",
            "no_marker",
            "handoff_invalid",
        }
    ):
        recoverable = True

    # PLAN 是控制平面文件。PLAN 无效时，只读 finalizer 既不能也不应
    # 修复它；必须暂停并由外层控制流程或人工处理。
    if state.last_stage_result == "plan_invalid":
        return False

    if not recoverable:
        return False

    local_attempts_used = recovery_local_chain_usage(
        state=state,
    )

    if task_directory is None:
        recovery_attempts_used = local_attempts_used
    else:
        # Effective bounded-window usage: the current attempt's own
        # chain unless the active epoch window is even further from
        # its boundary (renewal). Denial requires both windows spent.
        recovery_attempts_used = min(
            local_attempts_used,
            recovery_usage_in_epoch(
                task_directory=task_directory,
                state=state,
            ),
        )

    if recovery_attempts_used >= 2:
        return False

    return True


def retire_exhausted_recovery_epoch(
    state: AutonomousState,
) -> None:
    """关闭当前阶段已耗尽的本地 Recovery 链（epoch）。

    Recovery 耗尽只表示“该失败 Development attempt 的恢复策略已用
    尽”，不表示逻辑 Stage 的 Development 预算耗尽。本 helper 与
    ``_finish_recovery`` 中每次被接受的收尾一样重置本地链
    （``recovery_attempted_stage`` / ``recovery_attempt_count`` /
    ``recovery_required`` / ``recovery_last_failure``），同时保留
    ``recovery_attempt_totals_by_stage`` 的单调历史：同阶段后续再次
    进入 Recovery 时 ``recover_stage_once`` 只把该历史用于
    ``recovery_cumulative_total``（Operator Intervention epoch 基线），
    而新的 Development attempt 拥有自己的有界 recovery 链 —— 其首次
    Recovery 重新从 ``recovery_attempt_count = 1`` 开始（见
    ``recover_stage_once`` 的写入口与 ``recovery_usage_in_epoch``）。
    """

    state.recovery_required = False
    state.recovery_attempt_count = 0
    state.recovery_attempted_stage = None
    state.recovery_last_failure = None


@dataclass(frozen=True)
class RecoveryService:
    """执行一次独立 finalizer 恢复并维护恢复状态。"""

    runtime: AutonomousInvocationContext
    stage_execution: StageExecutionService
    load_current_plan_stage: LoadCurrentPlanStage
    validate_stage_handoff: ValidateStageHandoff
    format_validation_errors: FormatValidationErrors
    apply_plan_progress: ApplyPlanProgress
    finalizer_max_turns: int
    structured_finalizer: StructuredFinalizerService | None = None
    utc_now_iso: UtcNowIso | None = None

    def _pause_invalid_plan(
        self,
        state: AutonomousState,
        message: str,
    ) -> tuple[
        AutonomousState,
        StageResultDocument | None,
    ]:
        state.status = "paused"
        state.handoff_ready = False
        state.failure_kind = None
        state.last_stage_result = "plan_invalid"
        state.last_plan_error = message
        state.last_error = f"Persistent plan error: {message}"
        clear_durable_session_identity(state)
        state.current_stage_session_id = None

        save_autonomous_state(
            state,
            self.runtime.task_directory,
        )
        return state, None

    def _load_verification(
        self,
        *,
        state: AutonomousState,
        plan_stage: AutonomousPlanStage,
    ) -> VerificationRunResult | None:
        try:
            verification = load_verification_result(
                self.runtime.task_directory
            )
        except FileNotFoundError:
            message = (
                "External verification result error: "
                "verification-result.json is missing"
            )
        except (
            VerificationResultJsonError,
            VerificationResultSchemaError,
        ) as exc:
            message = (
                "External verification result error: "
                f"{exc}"
            )
        else:
            if verification.stage_id == plan_stage.stage_id:
                return verification

            message = (
                "External verification result error: "
                "verification-result.json stage_id mismatch: "
                f"expected {plan_stage.stage_id}, "
                f"got {verification.stage_id}"
            )

        state.status = "paused"
        state.handoff_ready = False
        state.failure_kind = "verification_invalid"
        state.last_stage_result = "verification_invalid"
        state.last_error = message
        clear_durable_session_identity(state)
        state.current_stage_session_id = None

        save_autonomous_state(
            state,
            self.runtime.task_directory,
        )
        return None

    def _finish_recovery(
        self,
        *,
        state: AutonomousState,
        stage_result: StageResult,
        stage_document: StageResultDocument | None,
        finalizer_document: FinalizerResultDocument | None,
        outcome_terminal_reason: str | None,
        outcome_subtype: str | None,
    ) -> tuple[
        AutonomousState,
        StageResultDocument | None,
    ]:
        repository_path = self.runtime.repository_path
        task_directory = self.runtime.task_directory

        if (
            state.plan_required
            and finalizer_document is not None
            and finalizer_document.current_stage_acceptance_incomplete
        ):
            state.status = "paused"
            state.handoff_ready = False
            state.failure_kind = None
            state.last_stage_result = (
                "finalizer_stage_acceptance_incomplete"
            )
            state.last_error = (
                finalizer_document.acceptance_gap_reason
                or (
                    "Structured finalizer found an incomplete "
                    "current-stage acceptance criterion"
                )
            )
            state.last_plan_error = None
            state.recovery_required = False
            state.recovery_attempt_count = 0
            state.recovery_attempted_stage = None
            state.recovery_last_failure = None
            clear_durable_session_identity(state)
            state.current_stage_session_id = None

            # Stage-local attempt budget seam: this durable failure
            # recording authorizes exactly one same-stage redevelopment
            # attempt (or escalates HUMAN_REQUIRED when the budget is
            # exhausted). The attempt itself is committed at the next
            # development commencement, never here.
            state = record_retryable_stage_attempt_failure(
                state,
                repository_path,
                task_directory,
            )

            clear_stage_snapshot(
                task_directory
            )

            if state.status == "human_required":
                return state, stage_document

            save_autonomous_state(
                state,
                task_directory,
            )
            return state, stage_document

        if (
            stage_result.is_stage_complete
            or stage_result.is_task_complete
        ):
            (
                effective_result,
                validation,
            ) = self.validate_stage_handoff(
                repository_path,
                task_directory,
                stage_result,
            )

            if (
                validation is not None
                and not validation.passed
            ):
                state.stage_count = max(
                    0,
                    state.stage_count - 1,
                )
                state.handoff_ready = False
                state.last_stage_result = "handoff_invalid"
                state.last_error = (
                    self.format_validation_errors(
                        validation
                    )
                )
                state.status = "paused"
                clear_durable_session_identity(state)
                state.current_stage_session_id = None

                save_autonomous_state(
                    state,
                    task_directory,
                )
                return state, None

            if (
                effective_result.is_stage_complete
                or effective_result.is_task_complete
            ):
                effective_result = (
                    self.apply_plan_progress(
                        state,
                        repository_path,
                        task_directory,
                        effective_result,
                        stage_document,
                    )
                )

                if (
                    effective_result.is_valid_completion
                    and state.last_stage_result
                    != "plan_invalid"
                ):
                    clear_stage_snapshot(task_directory)

                    state.recovery_required = False
                    state.recovery_attempt_count = 0
                    state.recovery_last_failure = None

                    save_autonomous_state(
                        state,
                        task_directory,
                    )
                    return state, stage_document

        if state.last_stage_result == "plan_invalid":
            state.status = "paused"
            clear_durable_session_identity(state)
            state.current_stage_session_id = None

            save_autonomous_state(
                state,
                task_directory,
            )
            return state, None

        if (
            state.plan_required
            and state.last_stage_result
            == "stage_result_invalid"
        ):
            state.status = "paused"
            state.handoff_ready = False
            state.last_stage_result = (
                "structured_finalizer_invalid"
            )
            state.recovery_last_failure = (
                state.last_error
                or "invalid structured finalizer output"
            )
            clear_durable_session_identity(state)
            state.current_stage_session_id = None

            save_autonomous_state(
                state,
                task_directory,
            )
            return state, None

        if state.failure_kind is not None:
            declare_terminal_producer(
                "autonomous_recovery.run_recovery"
                "#failure_kind"
            )
            state.status = "blocked"
            clear_durable_session_identity(state)
            state.current_stage_session_id = None

            save_autonomous_state(
                state,
                task_directory,
            )
            return state, None

        state.status = "paused"
        state.handoff_ready = False
        state.last_stage_result = "recovery_incomplete"
        state.recovery_last_failure = (
            outcome_terminal_reason
            or outcome_subtype
            or "unknown"
        )
        clear_durable_session_identity(state)
        state.current_stage_session_id = None

        save_autonomous_state(
            state,
            task_directory,
        )
        return state, None

    def _recover_persistent_plan(
        self,
        *,
        state: AutonomousState,
        plan_stage: AutonomousPlanStage,
        max_turns: int,
        interruption_context: str,
        recovery_failure: str | None,
    ) -> tuple[
        AutonomousState,
        StageResultDocument | None,
    ]:
        if self.structured_finalizer is None:
            return self._pause_invalid_plan(
                state,
                (
                    "StructuredFinalizerService is not "
                    "configured for persistent-plan recovery"
                ),
            )

        verification = self._load_verification(
            state=state,
            plan_stage=plan_stage,
        )
        if verification is None:
            return state, None

        # PLAN 仍处于调用前状态；这里计算的是“若当前外部验证被接受，
        # 当前阶段完成后是否会耗尽 PLAN”。
        all_stages_complete_after_current = (
            verification.passed
            and state.plan_stage_count > 0
            and (
                state.completed_plan_stages + 1
                >= state.plan_stage_count
            )
        )

        finalizer_turns = min(
            max_turns,
            self.finalizer_max_turns,
        )
        updated_at = (
            self.utc_now_iso()
            if self.utc_now_iso is not None
            else verification.completed_at
        )

        # When the previous structured-finalizer output was rejected, this
        # bounded attempt is a read-only protocol correction: the prompt
        # carries the exact prior validation error so the model fixes the
        # structured representation instead of re-deriving evidence.
        correction_error: str | None = None
        if (
            state.last_stage_result
            == "structured_finalizer_invalid"
        ):
            correction_error = protocol_correction_error(
                state.recovery_last_failure
                or recovery_failure
            )

        result = self.structured_finalizer.run(
            state=state,
            plan_stage=plan_stage,
            verification=verification,
            all_plan_stages_completed=(
                all_stages_complete_after_current
            ),
            max_turns=finalizer_turns,
            interruption_context=interruption_context,
            recovery_failure=recovery_failure,
            updated_at=updated_at,
            protocol_correction_error=correction_error,
        )

        return self._finish_recovery(
            state=result.state,
            stage_result=result.stage_result,
            stage_document=result.stage_document,
            finalizer_document=(
                result.finalizer_document
            ),
            outcome_terminal_reason=(
                result.outcome.result.terminal_reason
            ),
            outcome_subtype=result.outcome.result.subtype,
        )

    def finalize_current_plan_stage_once(
        self,
        *,
        state: AutonomousState,
        max_turns: int,
        interruption_context: str,
    ) -> tuple[
        AutonomousState,
        StageResultDocument | None,
    ]:
        """Finalize an already-edited PLAN stage without development.

        This path is intended for explicit human-triggered re-verification.
        It reuses the authoritative structured-finalizer pipeline without
        consuming or mutating recovery-attempt accounting.
        """

        if not state.plan_required:
            return self._pause_invalid_plan(
                state,
                (
                    "Current-stage re-verification requires "
                    "a persistent PLAN"
                ),
            )

        current_plan_stage = self.load_current_plan_stage(
            state,
            self.runtime.repository_path,
        )

        if current_plan_stage is None:
            return self._pause_invalid_plan(
                state,
                (
                    "Current persistent-plan stage is "
                    "missing or invalid"
                ),
            )

        return self._recover_persistent_plan(
            state=state,
            plan_stage=current_plan_stage,
            max_turns=max_turns,
            interruption_context=interruption_context,
            recovery_failure=None,
        )

    def recover_stage_once(
        self,
        *,
        state: AutonomousState,
        max_turns: int,
    ) -> tuple[
        AutonomousState,
        StageResultDocument | None,
    ]:
        """使用全新 Claude session 对当前阶段做独立收尾。"""

        runtime = self.runtime
        task_directory = runtime.task_directory
        repository_path = runtime.repository_path

        recovering_handoff_only = (
            state.last_stage_result == "handoff_invalid"
        )

        stage_key = str(state.stage_count)

        # Pre-mutation quantities, kept deliberately INDEPENDENT.
        #
        # cumulative_before — monotonic historical Recovery total for
        # this logical stage slot (recovery_cumulative_total floors it
        # with a live legacy local chain, so old states migrate at
        # exactly +1). It feeds only the durable
        # recovery_attempt_totals_by_stage history used by Operator
        # Intervention epoch baselines; it is NEVER the local budget.
        #
        # local_before — usage of the ACTIVE local Recovery chain only.
        # A chain is live exactly while recovery_attempted_stage still
        # points at the current stage; retirement
        # (retire_exhausted_recovery_epoch / accepted finalization) and
        # every development commencement rebase that marker, so the
        # next Development attempt in the SAME logical stage opens a
        # NEW bounded chain at 0. Copying cumulative_before here would
        # make can_attempt_recovery deny Recovery #2 of a fresh chain
        # immediately after Recovery #1 (live R2: local 9/2).
        cumulative_before = recovery_cumulative_total(
            state=state,
        )

        if (
            state.recovery_attempted_stage
            == state.stage_count
        ):
            local_before = state.recovery_attempt_count
        else:
            local_before = 0

        state.recovery_attempt_totals_by_stage[
            stage_key
        ] = cumulative_before + 1

        state.recovery_attempted_stage = state.stage_count
        state.recovery_attempt_count = local_before + 1
        state.recovery_required = True

        save_autonomous_state(
            state,
            task_directory,
        )

        expected_stage_number = state.stage_count + 1

        if state.plan_required:
            try:
                restore_plan_runtime_snapshot(
                    repository_path,
                    task_directory,
                )
            except AutonomousPlanError as exc:
                return self._pause_invalid_plan(
                    state,
                    (
                        "Persistent plan snapshot "
                        f"error: {exc}"
                    ),
                )

        current_plan_stage = (
            self.load_current_plan_stage(
                state,
                repository_path,
            )
        )

        interruption_context = (
            f"Reason: {state.last_stage_result}\n"
            f"Duration: "
            f"{state.last_call_duration_seconds or 0:.1f}s\n"
            f"Previous stage: "
            f"{state.current_plan_stage_id or 'unknown'}"
        )

        if state.plan_required:
            if current_plan_stage is None:
                return self._pause_invalid_plan(
                    state,
                    (
                        "Current persistent-plan stage is "
                        "missing or invalid"
                    ),
                )

            return self._recover_persistent_plan(
                state=state,
                plan_stage=current_plan_stage,
                max_turns=max_turns,
                interruption_context=(
                    interruption_context
                ),
                recovery_failure=state.last_error,
            )

        # Legacy non-persistent recovery remains unchanged.
        prompt = recovery_prompt(
            repository_path,
            expected_stage_number=expected_stage_number,
            plan_stage=current_plan_stage,
            interruption_context=interruption_context,
            recovery_failure=state.last_error,
            verification_result_path=(
                task_directory
                / "verification-result.json"
            ),
        )

        finalizer_turns = min(
            max_turns,
            self.finalizer_max_turns,
        )

        (
            state,
            stage_result,
            stage_document,
            outcome,
        ) = self.stage_execution.run(
            state=state,
            max_turns=finalizer_turns,
            prompt=prompt,
            resume_session_id=None,
            is_new_session=True,
            call_kind="finalizer",
            require_stage_result_update=(
                not recovering_handoff_only
            ),
        )

        return self._finish_recovery(
            state=state,
            stage_result=stage_result,
            stage_document=stage_document,
            finalizer_document=None,
            outcome_terminal_reason=(
                outcome.result.terminal_reason
            ),
            outcome_subtype=outcome.result.subtype,
        )
