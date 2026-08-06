from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Literal

from long_agent_orchestrator.autonomous_runtime import (
    AutonomousInvocationContext,
)
from long_agent_orchestrator.autonomous_state import (
    AutonomousState,
    save_autonomous_state,
)
from long_agent_orchestrator.handoff_docs import (
    HandoffValidationResult,
    clear_stage_snapshot,
)
from long_agent_orchestrator.requirement_source_authority import (
    enforce_requirement_source_authority,
)
from long_agent_orchestrator.stage_result import (
    StageResultDocument,
)
from long_agent_orchestrator.stage_runner import (
    StageResult,
)

StageOutcomeAction = Literal[
    "continue",
    "waiting_input",
    "blocked",
    "task_complete",
    "human_required",
]

ValidateStageHandoff = Callable[
    [
        Path,
        Path,
        StageResult,
    ],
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
ProcessPostStageHumanRequests = Callable[
    [
        AutonomousState,
        Path,
        Path,
        int,
        StageResultDocument | None,
    ],
    str,
]
CanAttemptRecovery = Callable[
    [
        AutonomousState,
        StageResult,
        bool,
    ],
    bool,
]
RecoverStageOnce = Callable[
    [
        AutonomousState,
        int,
    ],
    tuple[
        AutonomousState,
        StageResultDocument | None,
    ],
]
CreatePending = Callable[
    [
        AutonomousState,
        Path,
        int,
        StageResultDocument | None,
    ],
    bool,
]


@dataclass(frozen=True)
class StageOutcome:
    """一次开发调用完成后的统一处理结果。"""

    state: AutonomousState
    effective_result: StageResult
    action: StageOutcomeAction


@dataclass(frozen=True)
class StageOutcomeProcessor:
    """处理开发调用后的 handoff、计划、人工请求与恢复。"""

    runtime: AutonomousInvocationContext
    validate_stage_handoff: ValidateStageHandoff
    format_validation_errors: FormatValidationErrors
    apply_plan_progress: ApplyPlanProgress
    process_post_stage_human_requests: ProcessPostStageHumanRequests
    can_attempt_recovery: CanAttemptRecovery
    recover_stage_once: RecoverStageOnce
    create_pending: CreatePending

    def process(
        self,
        *,
        state: AutonomousState,
        stage_result: StageResult,
        stage_document: StageResultDocument | None,
        max_turns: int,
        human_wait_minutes: int,
        allow_incomplete_result: bool,
    ) -> StageOutcome:
        """收敛一次 development 调用产生的状态。"""
        task_directory = self.runtime.task_directory
        repository_path = self.runtime.repository_path

        # vNext Requirement source drift boundary: this is the first
        # Controller seam after every Development invocation. If the stage
        # (or anything else) changed the authoritative Requirement source
        # bytes, the task escalates to HUMAN_REQUIRED(requirement_revision_
        # required) before handoff validation, PLAN progress, recovery, or
        # any Audit/Completion continuation.
        fail_closed = (
            enforce_requirement_source_authority(
                state,
                task_directory,
                repository_path=(
                    repository_path
                ),
            )
        )

        if fail_closed is not None:
            return StageOutcome(
                state=fail_closed,
                effective_result=stage_result,
                action="human_required",
            )

        (
            effective_result,
            validation,
        ) = self.validate_stage_handoff(
            repository_path,
            task_directory,
            stage_result,
        )

        if validation is not None and not validation.passed:
            state.handoff_ready = False
            state.last_stage_result = "handoff_invalid"
            state.last_error = self.format_validation_errors(validation)
            state.status = "paused"
            state.stage_count -= 1

            save_autonomous_state(
                state,
                task_directory,
            )

        if validation is not None and validation.passed:
            effective_result = self.apply_plan_progress(
                state,
                repository_path,
                task_directory,
                effective_result,
                stage_document,
            )

            # Stage-local attempt budget exhaustion escalates
            # HUMAN_REQUIRED inside apply_plan_progress; stop before
            # handoff bookkeeping or any continuation.
            if state.status == "human_required":
                return StageOutcome(
                    state=state,
                    effective_result=effective_result,
                    action="human_required",
                )

            if state.last_stage_result != "plan_invalid":
                clear_stage_snapshot(task_directory)

            post_stage_action = self.process_post_stage_human_requests(
                state,
                task_directory,
                repository_path,
                human_wait_minutes,
                stage_document,
            )

            if post_stage_action == "waiting_input":
                return StageOutcome(
                    state=state,
                    effective_result=effective_result,
                    action="waiting_input",
                )

            if post_stage_action == "blocked":
                return StageOutcome(
                    state=state,
                    effective_result=effective_result,
                    action="blocked",
                )

        if effective_result.is_task_complete and state.handoff_ready:
            return StageOutcome(
                state=state,
                effective_result=effective_result,
                action="task_complete",
            )

        if self.can_attempt_recovery(
            state,
            effective_result,
            allow_incomplete_result,
        ):
            (
                state,
                recovery_document,
            ) = self.recover_stage_once(
                state,
                max_turns,
            )

            # Exhausted stage-local attempt budgets escalate
            # HUMAN_REQUIRED during failure recording; do not route any
            # further continuation from the recovery seam.
            if state.status == "human_required":
                return StageOutcome(
                    state=state,
                    effective_result=effective_result,
                    action="human_required",
                )

            if (
                state.handoff_ready
                and state.last_stage_result
                in {
                    "stage_complete",
                    "task_complete",
                }
                and self.create_pending(
                    state,
                    task_directory,
                    human_wait_minutes,
                    recovery_document,
                )
            ):
                return StageOutcome(
                    state=state,
                    effective_result=effective_result,
                    action="waiting_input",
                )

        return StageOutcome(
            state=state,
            effective_result=effective_result,
            action="continue",
        )
