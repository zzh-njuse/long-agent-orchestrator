from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

from long_agent_orchestrator.autonomous_plan import (
    AutonomousPlanError,
    all_plan_stages_completed,
    clear_plan_runtime_snapshot,
    load_autonomous_plan,
    restore_plan_runtime_snapshot,
    save_plan_runtime_snapshot,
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
from long_agent_orchestrator.handoff_docs import (
    HandoffValidationResult,
    clear_stage_snapshot,
    save_stage_snapshot,
    take_dev_docs_snapshot,
)
from long_agent_orchestrator.stage_result import (
    StageResultDocument,
)
from long_agent_orchestrator.stage_runner import (
    StageResult,
    completion_audit_prompt,
)
from long_agent_orchestrator.terminal_producer import (
    declare_terminal_producer,
)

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
class CompletionAuditService:
    """运行计划耗尽后的独立完成审计。"""

    runtime: AutonomousInvocationContext
    stage_execution: StageExecutionService
    validate_stage_handoff: ValidateStageHandoff
    format_validation_errors: FormatValidationErrors
    create_pending: CreatePending
    finalizer_max_turns: int

    def run_once(
        self,
        *,
        state: AutonomousState,
        max_turns: int,
        human_wait_minutes: int,
    ) -> tuple[
        AutonomousState,
        StageResultDocument | None,
    ]:
        """使用 fresh session 审计已耗尽计划的任务完成状态。"""
        runtime = self.runtime
        task_directory = runtime.task_directory
        repository_path = runtime.repository_path

        try:
            plan = load_autonomous_plan(
                repository_path,
                expected_task_id=state.task_id,
            )
        except (
            FileNotFoundError,
            AutonomousPlanError,
        ) as exc:
            declare_terminal_producer(
                "autonomous_completion_audit"
                ".run_completion_audit#plan_invalid"
            )
            state.status = "blocked"
            state.failure_kind = "plan_invalid"
            state.last_stage_result = "plan_invalid"
            state.last_plan_error = str(exc)
            state.last_error = f"Persistent plan error: {exc}"
            save_autonomous_state(
                state,
                task_directory,
            )
            return state, None

        if not all_plan_stages_completed(plan):
            declare_terminal_producer(
                "autonomous_completion_audit"
                ".run_completion_audit#plan_incomplete"
            )
            state.status = "blocked"
            state.failure_kind = "plan_incomplete"
            state.last_stage_result = "plan_incomplete"
            state.last_plan_error = (
                "Completion audit requested while PLAN.json still has incomplete stages"
            )
            state.last_error = state.last_plan_error
            save_autonomous_state(
                state,
                task_directory,
            )
            return state, None

        state.current_plan_stage_id = None
        state.current_plan_stage_title = None
        state.handoff_ready = False
        state.status = "running"

        save_plan_runtime_snapshot(
            task_directory,
            plan,
        )

        snapshot = take_dev_docs_snapshot(repository_path)
        save_stage_snapshot(
            snapshot,
            task_directory,
        )
        save_autonomous_state(
            state,
            task_directory,
        )

        expected_stage_number = state.stage_count + 1
        prompt = completion_audit_prompt(
            repository_path,
            expected_stage_number=(expected_stage_number),
        )

        try:
            (
                state,
                stage_result,
                stage_document,
                _outcome,
            ) = self.stage_execution.run(
                state=state,
                max_turns=min(
                    max_turns,
                    self.finalizer_max_turns,
                ),
                prompt=prompt,
                resume_session_id=None,
                is_new_session=True,
                call_kind="completion_audit",
            )
        except BaseException:
            try:
                restore_plan_runtime_snapshot(
                    repository_path,
                    task_directory,
                )
            finally:
                clear_plan_runtime_snapshot(task_directory)

            if state.last_stage_result == "interrupted":
                state.last_stage_result = "plan_exhausted"
                state.last_plan_error = (
                    "Completion audit was interrupted; resume to run a fresh audit"
                )
                state.last_error = state.last_plan_error
                save_autonomous_state(
                    state,
                    task_directory,
                )

            raise

        try:
            restore_plan_runtime_snapshot(
                repository_path,
                task_directory,
            )
        except (
            AutonomousPlanError,
            OSError,
        ) as exc:
            declare_terminal_producer(
                "autonomous_completion_audit"
                ".run_completion_audit"
                "#snapshot_restore_failed"
            )
            state.status = "blocked"
            state.handoff_ready = False
            state.failure_kind = "plan_invalid"
            state.last_stage_result = "plan_invalid"
            state.last_plan_error = str(exc)
            state.last_error = f"Persistent plan snapshot error: {exc}"
            clear_durable_session_identity(state)
            state.current_stage_session_id = None
            save_autonomous_state(
                state,
                task_directory,
            )
            return state, None
        finally:
            clear_plan_runtime_snapshot(task_directory)

        if not stage_result.is_valid_completion:
            declare_terminal_producer(
                "autonomous_completion_audit"
                ".run_completion_audit"
                "#invalid_completion_result"
            )
            state.status = "blocked" if state.failure_kind else "paused"
            state.handoff_ready = False
            state.last_stage_result = "plan_exhausted"
            state.last_plan_error = state.last_error or (
                "Completion audit did not produce a valid structured result"
            )
            state.last_error = state.last_plan_error
            clear_durable_session_identity(state)
            state.current_stage_session_id = None
            save_autonomous_state(
                state,
                task_directory,
            )
            return state, None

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
            state.status = "paused"
            state.handoff_ready = False
            state.last_stage_result = "plan_exhausted"
            state.last_plan_error = self.format_validation_errors(validation)
            state.last_error = state.last_plan_error
            clear_durable_session_identity(state)
            state.current_stage_session_id = None
            save_autonomous_state(
                state,
                task_directory,
            )
            return state, None

        clear_stage_snapshot(task_directory)

        if effective_result.is_task_complete:
            state.last_plan_error = None
            state.last_error = None
            save_autonomous_state(
                state,
                task_directory,
            )
            return state, stage_document

        if self.create_pending(
            state,
            task_directory,
            human_wait_minutes,
            stage_document,
        ):
            state.last_stage_result = "completion_audit_pending_input"
            save_autonomous_state(
                state,
                task_directory,
            )
            return state, stage_document

        state.stage_count = max(
            0,
            state.stage_count - 1,
        )
        state.status = "paused"
        state.handoff_ready = False
        state.last_stage_result = "plan_exhausted"
        state.last_plan_error = (
            "Completion audit did not verify task "
            "completion; inspect HANDOFF.md and resume "
            "after correcting the reported issue"
        )
        state.last_error = state.last_plan_error
        clear_durable_session_identity(state)
        state.current_stage_session_id = None

        save_autonomous_state(
            state,
            task_directory,
        )
        return state, stage_document
