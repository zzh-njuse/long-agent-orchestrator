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
from long_agent_orchestrator.stage_attempt_budget import (
    is_same_stage_retry_result,
)
from long_agent_orchestrator.stage_runner import (
    new_stage_prompt,
)

DevelopmentLoopDirective = Literal[
    "break",
    "continue",
]

BuildRetryContext = Callable[
    ...,
    str,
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
    # Same-stage retry context builder (attempt number + previous failure
    # evidence). Optional: absent for runtimes without retry support.
    build_retry_context: BuildRetryContext | None = None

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

        # LOGICAL_STAGE != DEVELOPMENT_ATTEMPT. Captured at entry, before
        # the invocation mutates the state: a same-stage re-development
        # (retryable acceptance/verification failure, or the next attempt
        # authorized after an exhausted recovery epoch) re-runs the
        # current logical stage and must not consume the global
        # max_stages budget.
        entry_is_same_stage_retry = (
            is_same_stage_retry_result(
                state.last_stage_result
            )
            # The Controller's pending stage-attempt commit marker (set
            # by record_retryable_stage_attempt_failure or by the
            # recovery-exhaustion reroute): this commencement commits an
            # attempt for the CURRENT logical stage either way, so it
            # is same-stage re-development and receives the retry
            # context carrying the previous failure evidence.
            or state.stage_attempt_retry_pending
        )

        stage_number = state.stage_count + 1
        plan_stage = self.prepare_next_plan_stage(
            state,
            repository_path,
            task_directory,
        )

        if state.plan_required and plan_stage is None:
            # No dependency-ready stage remains. ``prepare_next_plan_stage``
            # has already persisted the correct durable verdict
            # (``plan_exhausted`` when every stage completed, ``blocked``
            # for an unsatisfiable plan, HUMAN_REQUIRED for an exhausted
            # stage-local budget). The ROUTING policy — not this node —
            # owns the next lifecycle action: returning ``continue``
            # hands control back to ``decide_autonomous_next_action``,
            # which transitions plan exhaustion straight into the
            # Completion Audit instead of pausing for an operator resume
            # (Round 2 lifecycle contract). Terminal verdicts (blocked /
            # human_required) are stopped by routing on the very next
            # step, so this never continues real failure states.
            return (
                state,
                stages_started,
                "continue",
            )

        prompt = new_stage_prompt(
            repository_path,
            stage_number=stage_number,
            plan_stage=plan_stage,
        )

        if (
            entry_is_same_stage_retry
            and plan_stage is not None
            and self.build_retry_context is not None
        ):
            retry_context = self.build_retry_context(
                state=state,
                task_directory=task_directory,
                plan_stage=plan_stage,
            )
            if retry_context:
                prompt += "\n\n" + retry_context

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

        if not entry_is_same_stage_retry:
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
