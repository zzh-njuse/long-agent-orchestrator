from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Literal

from long_agent_orchestrator.autonomous_plan import AutonomousPlanStage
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
    save_autonomous_state,
)
from long_agent_orchestrator.human_required_escalation import (
    enter_human_required,
)
from long_agent_orchestrator.requirement_source_authority import (
    enforce_requirement_source_authority,
)
from long_agent_orchestrator.stage_attempt_budget import (
    is_same_stage_retry_result,
)
from long_agent_orchestrator.stage_result import (
    StageResultDocument,
    StageResultJsonError,
    StageResultSchemaError,
    load_stage_result,
)
from long_agent_orchestrator.stage_runner import (
    STAGE_COMPLETE_RESULT,
    TASK_COMPLETE_RESULT,
    StageResult,
    new_stage_prompt,
)
from long_agent_orchestrator.verification_recovery import (
    VerificationRecoveryError,
    load_verification_recovery_episode,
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

    def _stop_invalid_verification_replay(
        self,
        *,
        state: AutonomousState,
        detail: str,
    ) -> None:
        """Fail closed when a pending verification replay is inconsistent."""

        state.status = "paused"
        state.handoff_ready = False
        state.failure_kind = "verification_invalid"
        state.failure_signal_provenance = None
        state.last_stage_result = "verification_recovery_state_invalid"
        state.last_error = detail
        state.last_plan_error = detail
        state.verification_recovery_required = True

        escalated = enter_human_required(
            state,
            reason="verification_recovery_state_invalid",
            detail=detail,
        )
        for field_name in AutonomousState.model_fields:
            setattr(
                state,
                field_name,
                getattr(escalated, field_name),
            )
        save_autonomous_state(
            state,
            self.runtime.task_directory,
        )

    def _load_unapplied_plan_completion(
        self,
        *,
        state: AutonomousState,
    ) -> tuple[StageResult, StageResultDocument] | None:
        """Load a durable completion before any new Development invocation."""

        if not state.plan_required:
            return None

        if not state.verification_recovery_required:
            return None

        if state.current_plan_stage_id is None or state.stage_count < 1:
            self._stop_invalid_verification_replay(
                state=state,
                detail=(
                    "Unapplied PLAN completion has no current stage "
                    "or stage number"
                ),
            )
            return None

        try:
            document = load_stage_result(
                self.runtime.repository_path,
                expected_stage_number=state.stage_count,
            )
        except (
            FileNotFoundError,
            StageResultJsonError,
            StageResultSchemaError,
        ) as exc:
            self._stop_invalid_verification_replay(
                state=state,
                detail=(
                    "Cannot safely replay pending verification without "
                    f"a valid STAGE_RESULT.json: {exc}"
                ),
            )
            return None

        if state.verification_recovery_episode_id is not None:
            try:
                episode = load_verification_recovery_episode(
                    self.runtime.task_directory,
                    state.verification_recovery_episode_id,
                )
            except VerificationRecoveryError as exc:
                self._stop_invalid_verification_replay(
                    state=state,
                    detail=(
                        "Cannot load pending verification recovery "
                        f"episode: {exc}"
                    ),
                )
                return None
            stage_result = (
                TASK_COMPLETE_RESULT
                if episode.stage_result_kind == "task_complete"
                else STAGE_COMPLETE_RESULT
            )
        elif state.last_stage_result == "task_complete":
            stage_result = TASK_COMPLETE_RESULT
        else:
            stage_result = STAGE_COMPLETE_RESULT

        return stage_result, document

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

        replay = self._load_unapplied_plan_completion(state=state)
        if replay is not None:
            replay_result, replay_document = replay
            processed = self.outcome_processor.process(
                state=state,
                stage_result=replay_result,
                stage_document=replay_document,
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
        if state.status in {"blocked", "human_required"}:
            return (
                state,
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
