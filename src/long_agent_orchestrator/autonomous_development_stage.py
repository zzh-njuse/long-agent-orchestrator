from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Literal

from long_agent_orchestrator.autonomous_plan import (
    AutonomousPlanStage,
)
from long_agent_orchestrator.autonomous_recovery import (
    RecoveryService,
    can_attempt_recovery,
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
    new_stage_prompt,
)

DevelopmentLoopDirective = Literal[
    "break",
    "continue",
]

PrepareNextPlanStage = Callable[
    [
        AutonomousState,
        Path,
        Path,
    ],
    AutonomousPlanStage | None,
]
PrepareStage = Callable[
    [
        Path,
        Path,
        AutonomousState,
    ],
    None,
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
class DevelopmentStageService:
    """编排一次正常自主开发阶段。"""

    runtime: AutonomousInvocationContext
    stage_execution: StageExecutionService
    recovery: RecoveryService
    prepare_next_plan_stage: PrepareNextPlanStage
    prepare_stage: PrepareStage
    validate_stage_handoff: ValidateStageHandoff
    format_validation_errors: FormatValidationErrors
    apply_plan_progress: ApplyPlanProgress
    process_post_stage_human_requests: ProcessPostStageHumanRequests
    create_pending: CreatePending

    def run_once(
        self,
        *,
        state: AutonomousState,
        stages_started: int,
        max_turns: int,
        human_wait_minutes: int,
    ) -> tuple[
        AutonomousState,
        int,
        DevelopmentLoopDirective,
    ]:
        """运行一个开发阶段并决定控制循环下一步。"""
        runtime = self.runtime
        task_directory = runtime.task_directory
        repository_path = runtime.repository_path

        stage_number = state.stage_count + 1
        plan_stage = self.prepare_next_plan_stage(
            state,
            repository_path,
            task_directory,
        )

        if state.plan_required and plan_stage is None:
            return state, stages_started, "break"

        prompt = new_stage_prompt(
            repository_path,
            stage_number=stage_number,
            plan_stage=plan_stage,
        )

        self.prepare_stage(
            repository_path,
            task_directory,
            state,
        )

        state.recovery_attempted_stage = None

        (
            state,
            stage_result,
            stage_document,
            _outcome,
        ) = self.stage_execution.run(
            state=state,
            max_turns=max_turns,
            prompt=prompt,
            resume_session_id=None,
            is_new_session=True,
        )

        stages_started += 1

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

            if state.last_stage_result != "plan_invalid":
                clear_stage_snapshot(task_directory)

            post_stage_human_action = self.process_post_stage_human_requests(
                state,
                task_directory,
                repository_path,
                human_wait_minutes,
                stage_document,
            )

            if post_stage_human_action == "waiting_input":
                return (
                    state,
                    stages_started,
                    "continue",
                )

            if post_stage_human_action == "blocked":
                return (
                    state,
                    stages_started,
                    "break",
                )

        if effective_result.is_task_complete and state.handoff_ready:
            return (
                state,
                stages_started,
                "break",
            )

        if can_attempt_recovery(
            state=state,
            stage_result=effective_result,
            allow_incomplete_result=True,
        ):
            (
                state,
                recovery_document,
            ) = self.recovery.recover_stage_once(
                state=state,
                max_turns=max_turns,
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
                return (
                    state,
                    stages_started,
                    "continue",
                )

        return (
            state,
            stages_started,
            "continue",
        )
