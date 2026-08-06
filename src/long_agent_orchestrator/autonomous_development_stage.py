from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Literal

from long_agent_orchestrator.autonomous_plan import (
    AutonomousPlanStage,
)
from long_agent_orchestrator.autonomous_runtime import (
    AutonomousInvocationContext,
)
from long_agent_orchestrator.autonomous_stage_execution import (
    StageExecutionService,
)
from long_agent_orchestrator.autonomous_stage_outcome import (
    StageOutcomeProcessor,
)
from long_agent_orchestrator.autonomous_state import (
    AutonomousState,
)
from long_agent_orchestrator.requirement_source_authority import (
    enforce_requirement_source_authority,
)
from long_agent_orchestrator.stage_runner import (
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


@dataclass(frozen=True)
class DevelopmentStageService:
    """编排一次正常自主开发阶段。"""

    runtime: AutonomousInvocationContext
    stage_execution: StageExecutionService
    outcome_processor: StageOutcomeProcessor
    prepare_next_plan_stage: PrepareNextPlanStage
    prepare_stage: PrepareStage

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
        task_directory = self.runtime.task_directory
        repository_path = self.runtime.repository_path

        # vNext Development-stage entry boundary: no Development invocation
        # may start while the authoritative Requirement sources drifted
        # from the explicitly active revision.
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
            return (
                fail_closed,
                stages_started,
                "break",
            )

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

        processed = self.outcome_processor.process(
            state=state,
            stage_result=stage_result,
            stage_document=stage_document,
            max_turns=max_turns,
            human_wait_minutes=human_wait_minutes,
            allow_incomplete_result=True,
        )

        if processed.action in {
            "blocked",
            "task_complete",
            "human_required",
        }:
            return (
                processed.state,
                stages_started,
                "break",
            )

        return (
            processed.state,
            stages_started,
            "continue",
        )
