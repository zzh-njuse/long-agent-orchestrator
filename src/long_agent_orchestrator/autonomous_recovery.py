from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

from long_agent_orchestrator.autonomous_plan import (
    AutonomousPlanError,
    AutonomousPlanStage,
    bootstrap_plan_contract,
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
    save_autonomous_state,
)
from long_agent_orchestrator.handoff_docs import (
    HandoffValidationResult,
    clear_stage_snapshot,
)
from long_agent_orchestrator.stage_result import (
    StageResultDocument,
)
from long_agent_orchestrator.stage_runner import (
    StageResult,
    recovery_prompt,
)

LoadCurrentPlanStage = Callable[
    [AutonomousState, Path],
    AutonomousPlanStage | None,
]
ValidateStageHandoff = Callable[
    [Path, Path, StageResult],
    tuple[StageResult, HandoffValidationResult | None],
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


def can_attempt_recovery(
    *,
    state: AutonomousState,
    stage_result: StageResult,
    allow_incomplete_result: bool = False,
) -> bool:
    """判断是否可以启动独立 fresh-session finalizer。"""
    if stage_result.is_valid_completion and state.last_stage_result != "handoff_invalid":
        return False

    recoverable = state.last_stage_result in {
        "max_turns",
        "context_limit",
        "idle_timeout",
        "timeout",
        "api_retry_exhausted",
    }

    if allow_incomplete_result and state.last_stage_result in {
        "stage_result_invalid",
        "no_marker",
        "handoff_invalid",
        "plan_invalid",
    }:
        recoverable = True

    if not recoverable:
        return False

    if state.recovery_attempted_stage == state.stage_count and state.recovery_attempt_count >= 2:
        return False

    return True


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

        recovering_handoff_only = state.last_stage_result == "handoff_invalid"

        state.recovery_attempted_stage = state.stage_count
        state.recovery_attempt_count += 1
        state.recovery_required = True
        save_autonomous_state(state, task_directory)

        expected_stage_number = state.stage_count + 1

        if state.plan_required:
            try:
                restore_plan_runtime_snapshot(
                    repository_path,
                    task_directory,
                )
            except AutonomousPlanError as exc:
                state.last_plan_error = str(exc)
                state.last_error = f"Persistent plan snapshot error: {exc}"
                save_autonomous_state(
                    state,
                    task_directory,
                )

        current_plan_stage = self.load_current_plan_stage(
            state,
            repository_path,
        )

        interruption_context = (
            f"Reason: {state.last_stage_result}\n"
            f"Duration: "
            f"{state.last_call_duration_seconds or 0:.1f}s\n"
            f"Previous stage: "
            f"{state.current_plan_stage_id or 'unknown'}"
        )

        prompt = recovery_prompt(
            repository_path,
            expected_stage_number=expected_stage_number,
            plan_stage=current_plan_stage,
            interruption_context=interruption_context,
            recovery_failure=state.last_error,
            verification_result_path=(task_directory / "verification-result.json"),
        )

        if state.plan_required and current_plan_stage is None:
            prompt += (
                "\n\nThe persistent plan is missing or invalid. "
                "Reconstruct a truthful PLAN.json from TASK.md, "
                "the current diff, and completed work before "
                "writing STAGE_RESULT.json.\n\n"
                + bootstrap_plan_contract(
                    repository_path,
                    task_id=state.task_id,
                )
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
            require_stage_result_update=(not recovering_handoff_only),
        )

        if stage_result.is_stage_complete or stage_result.is_task_complete:
            (
                effective_result,
                validation,
            ) = self.validate_stage_handoff(
                repository_path,
                task_directory,
                stage_result,
            )

            if validation is not None and not validation.passed:
                state.stage_count = max(
                    0,
                    state.stage_count - 1,
                )
                state.handoff_ready = False
                state.last_stage_result = "handoff_invalid"
                state.last_error = self.format_validation_errors(validation)
                state.status = "paused"
                state.claude_session_id = None
                state.current_stage_session_id = None
                save_autonomous_state(
                    state,
                    task_directory,
                )
                return state, None

            if effective_result.is_stage_complete or effective_result.is_task_complete:
                effective_result = self.apply_plan_progress(
                    state,
                    repository_path,
                    task_directory,
                    effective_result,
                    stage_document,
                )

                if (
                    effective_result.is_valid_completion
                    and state.last_stage_result != "plan_invalid"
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
            state.claude_session_id = None
            state.current_stage_session_id = None
            save_autonomous_state(
                state,
                task_directory,
            )
            return state, None

        if state.failure_kind is not None:
            state.status = "blocked"
            state.claude_session_id = None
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
            outcome.result.terminal_reason or outcome.result.subtype or "unknown"
        )
        state.claude_session_id = None
        state.current_stage_session_id = None

        save_autonomous_state(
            state,
            task_directory,
        )
        return state, None
