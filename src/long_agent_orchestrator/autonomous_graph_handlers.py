"""Runtime-bound action handlers for the autonomous LangGraph."""

from collections.abc import Callable
from dataclasses import replace
from pathlib import Path

from long_agent_orchestrator.autonomous_graph import (
    AutonomousActionNode,
    AutonomousGraphActionHandlers,
    AutonomousGraphState,
    AutonomousLoopDirective,
    default_autonomous_graph_action_handlers,
)
from long_agent_orchestrator.autonomous_state import (
    AutonomousState,
    save_autonomous_state,
)
from long_agent_orchestrator.human_input_runtime import (
    WaitingInputResult,
    handle_waiting_input,
)
from long_agent_orchestrator.human_verification_runtime import (
    HumanVerificationWaitingInputError,
    HumanVerificationWaitingResult,
    handle_human_verification_waiting_input,
)
from long_agent_orchestrator.plan_revision_resolution import (
    PlanRevisionResolutionResult,
    apply_plan_revision_resolution,
)

WaitingInputHandler = Callable[..., WaitingInputResult]
HumanVerificationWaitingHandler = Callable[
    ...,
    HumanVerificationWaitingResult,
]
PlanRevisionResolutionHandler = Callable[
    ...,
    PlanRevisionResolutionResult,
]
CompletionAuditHandler = Callable[
    ...,
    tuple[AutonomousState, object],
]
DevelopmentStageHandler = Callable[
    ...,
    tuple[
        AutonomousState,
        int,
        AutonomousLoopDirective,
    ],
]
RecoveryHandler = Callable[
    ...,
    tuple[
        AutonomousState,
        AutonomousLoopDirective,
    ],
]
SaveAutonomousStateHandler = Callable[
    [AutonomousState, Path],
    Path,
]

_CORRUPTED_WAITING_INPUT_ERROR = "waiting_input state corrupted: no pending and no resolution found"


def create_autonomous_runtime_action_handlers(
    *,
    task_directory: Path,
    repository_path: Path,
    waiting_input_handler: WaitingInputHandler = handle_waiting_input,
    human_verification_waiting_handler: (
        HumanVerificationWaitingHandler
    ) = handle_human_verification_waiting_input,
    plan_revision_resolution_handler: PlanRevisionResolutionHandler = (
        apply_plan_revision_resolution
    ),
    completion_audit_handler: CompletionAuditHandler | None = None,
    development_stage_handler: DevelopmentStageHandler | None = None,
    recovery_handler: RecoveryHandler | None = None,
    claude_executable: str | None = None,
    max_turns: int | None = None,
    human_wait_minutes: int = 15,
    save_state_handler: SaveAutonomousStateHandler = (save_autonomous_state),
) -> AutonomousGraphActionHandlers:
    """Create handlers bound to one autonomous task runtime."""

    defaults = default_autonomous_graph_action_handlers()

    def handle_waiting_input_node(
        state: AutonomousGraphState,
    ) -> dict[str, object]:
        autonomous_state = state["autonomous_state"].model_copy(deep=True)

        if (
            autonomous_state.pending_input_type
            == "requirement_verification"
        ):
            audit_cycle = (
                autonomous_state
                .pending_human_verification_cycle
            )

            if audit_cycle is None:
                autonomous_state.status = (
                    "blocked"
                )
                autonomous_state.last_error = (
                    "requirement_verification "
                    "waiting state has no exact "
                    "audit cycle"
                )

                save_state_handler(
                    autonomous_state,
                    task_directory,
                )

                return {
                    "autonomous_state": (
                        autonomous_state
                    ),
                    "reached_node": (
                        "handle_waiting_input"
                    ),
                    "loop_directive": "break",
                }

            try:
                human_result = (
                    human_verification_waiting_handler(
                        task_directory=(
                            task_directory
                        ),
                        task_id=(
                            autonomous_state.task_id
                        ),
                        audit_cycle=(
                            audit_cycle
                        ),
                    )
                )
            except HumanVerificationWaitingInputError as exc:
                autonomous_state.status = (
                    "blocked"
                )
                autonomous_state.last_error = (
                    "requirement_verification "
                    f"failed: {exc}"
                )

                save_state_handler(
                    autonomous_state,
                    task_directory,
                )

                return {
                    "autonomous_state": (
                        autonomous_state
                    ),
                    "reached_node": (
                        "handle_waiting_input"
                    ),
                    "loop_directive": "break",
                }

            if not human_result.should_continue:
                return {
                    "autonomous_state": (
                        autonomous_state
                    ),
                    "reached_node": (
                        "handle_waiting_input"
                    ),
                    "loop_directive": "break",
                }

            autonomous_state.last_decision_source = (
                "human"
            )
            autonomous_state.status = "paused"
            autonomous_state.handoff_ready = False
            autonomous_state.last_stage_result = (
                "plan_exhausted"
            )
            autonomous_state.pending_input_type = (
                "stage_decision"
            )
            autonomous_state.pending_human_verification_cycle = (
                None
            )
            autonomous_state.failure_kind = None
            autonomous_state.last_error = None

            save_state_handler(
                autonomous_state,
                task_directory,
            )

            return {
                "autonomous_state": (
                    autonomous_state
                ),
                "reached_node": (
                    "handle_waiting_input"
                ),
                "loop_directive": "continue",
            }

        result = waiting_input_handler(
            task_directory=task_directory,
            repository_path=repository_path,
            continuous=True,
        )

        if result.is_corrupted:
            autonomous_state.status = "blocked"
            autonomous_state.last_error = _CORRUPTED_WAITING_INPUT_ERROR
            save_state_handler(
                autonomous_state,
                task_directory,
            )

            return {
                "autonomous_state": autonomous_state,
                "reached_node": "handle_waiting_input",
                "loop_directive": "break",
            }

        if result.should_continue:
            resolution = result.resolution

            if resolution is None:
                raise RuntimeError("resolved waiting_input result did not contain a resolution")

            if resolution.input_type == "plan_revision":
                autonomous_state.last_decision_source = resolution.source

                revision_result = plan_revision_resolution_handler(
                    state=autonomous_state,
                    task_directory=task_directory,
                    repository_path=repository_path,
                    resolution=resolution,
                )

                autonomous_state.claude_session_id = None
                autonomous_state.current_stage_session_id = None
                save_state_handler(
                    autonomous_state,
                    task_directory,
                )

                if revision_result.action == "blocked":
                    loop_directive = "break"
                elif state["stages_started"] >= state["max_stages"]:
                    loop_directive = "break"
                else:
                    loop_directive = "continue"

                return {
                    "autonomous_state": autonomous_state,
                    "reached_node": "handle_waiting_input",
                    "loop_directive": loop_directive,
                }

            resume_completion_audit = (
                autonomous_state.last_stage_result == "completion_audit_pending_input"
            )

            autonomous_state.last_decision_source = resolution.source
            autonomous_state.status = "paused"

            if resume_completion_audit:
                autonomous_state.handoff_ready = False
                autonomous_state.last_stage_result = "plan_exhausted"
            else:
                autonomous_state.handoff_ready = True
                autonomous_state.last_stage_result = "stage_complete"

            save_state_handler(
                autonomous_state,
                task_directory,
            )

            if state["stages_started"] >= state["max_stages"]:
                autonomous_state.status = "paused"
                autonomous_state.handoff_ready = True

                save_state_handler(
                    autonomous_state,
                    task_directory,
                )

                loop_directive = "break"
            else:
                loop_directive = "continue"

            return {
                "autonomous_state": autonomous_state,
                "reached_node": "handle_waiting_input",
                "loop_directive": loop_directive,
            }

        # continuous=True 正常应只返回 resolved 或 corrupted。
        # 不猜测未知状态，保持旧循环的退出行为。
        return {
            "autonomous_state": autonomous_state,
            "reached_node": "handle_waiting_input",
            "loop_directive": "break",
        }

    def pause_max_stages_node(
        state: AutonomousGraphState,
    ) -> dict[str, object]:
        paused_state = state["autonomous_state"].model_copy(deep=True)
        paused_state.status = "paused"

        save_state_handler(
            paused_state,
            task_directory,
        )

        return {
            "autonomous_state": paused_state,
            "reached_node": "pause_max_stages",
            "loop_directive": "break",
        }

    completion_audit_action: AutonomousActionNode

    if completion_audit_handler is None:
        completion_audit_action = defaults.run_completion_audit
    else:
        if claude_executable is None:
            raise ValueError(
                "claude_executable is required when completion_audit_handler is provided"
            )

        if max_turns is None:
            raise ValueError("max_turns is required when completion_audit_handler is provided")

        resolved_claude_executable = claude_executable
        resolved_max_turns = max_turns

        def run_completion_audit_node(
            state: AutonomousGraphState,
        ) -> dict[str, object]:
            autonomous_state = state["autonomous_state"].model_copy(deep=True)

            updated_state, _document = completion_audit_handler(
                state=autonomous_state,
                task_directory=task_directory,
                repository_path=repository_path,
                claude_executable=(resolved_claude_executable),
                max_turns=resolved_max_turns,
                human_wait_minutes=(human_wait_minutes),
            )

            # Completion handling may now either:
            #
            # - enter human-input handling; or
            # - install a repair PLAN and return the ordinary
            #   Development-ready handoff shape.
            #
            # Do not continue merely because the state is paused:
            # legacy/inconclusive completion audits intentionally return
            # plan_exhausted and must stop this loop.
            development_ready = (
                updated_state.status
                == "paused"
                and updated_state.handoff_ready
                and updated_state.last_stage_result
                == "stage_complete"
            )

            should_persist_completion_state = (
                updated_state.status
                == "completed"
                and updated_state.last_stage_result
                == "task_complete"
            )

            should_persist_human_waiting_state = (
                updated_state.status
                == "waiting_input"
                and updated_state.pending_input_type
                == "requirement_verification"
            )

            # HUMAN_REQUIRED 是 fail-closed 宏状态。虽然升级路径本身已
            # 持久化，这里再次持久化以保持图节点的可观察性一致；之后
            # 必须 break，不允许自动继续 Development / Audit / Repair。
            should_persist_human_required_state = (
                updated_state.status
                == "human_required"
            )

            if (
                should_persist_completion_state
                or should_persist_human_waiting_state
                or should_persist_human_required_state
            ):
                save_state_handler(
                    updated_state,
                    task_directory,
                )

            if (
                updated_state.status
                == "waiting_input"
                or development_ready
            ):
                loop_directive = "continue"
            else:
                loop_directive = "break"

            return {
                "autonomous_state": updated_state,
                "reached_node": "run_completion_audit",
                "loop_directive": loop_directive,
            }

        completion_audit_action = run_completion_audit_node

    development_stage_action: AutonomousActionNode

    if development_stage_handler is None:
        development_stage_action = defaults.run_development_stage
    else:
        if claude_executable is None:
            raise ValueError(
                "claude_executable is required when development_stage_handler is provided"
            )

        if max_turns is None:
            raise ValueError("max_turns is required when development_stage_handler is provided")

        resolved_development_claude = claude_executable
        resolved_development_max_turns = max_turns

        def run_development_stage_node(
            state: AutonomousGraphState,
        ) -> dict[str, object]:
            autonomous_state = state["autonomous_state"].model_copy(deep=True)

            (
                updated_state,
                updated_stages_started,
                loop_directive,
            ) = development_stage_handler(
                state=autonomous_state,
                stages_started=state["stages_started"],
                task_directory=task_directory,
                repository_path=repository_path,
                claude_executable=(resolved_development_claude),
                max_turns=(resolved_development_max_turns),
                human_wait_minutes=human_wait_minutes,
            )

            return {
                "autonomous_state": updated_state,
                "stages_started": (updated_stages_started),
                "reached_node": "run_development_stage",
                "loop_directive": loop_directive,
            }

        development_stage_action = run_development_stage_node

    recovery_action: AutonomousActionNode

    if recovery_handler is None:
        recovery_action = defaults.run_recovery
    else:
        if claude_executable is None:
            raise ValueError("claude_executable is required when recovery_handler is provided")

        if max_turns is None:
            raise ValueError("max_turns is required when recovery_handler is provided")

        resolved_recovery_claude = claude_executable
        resolved_recovery_max_turns = max_turns

        def run_recovery_node(
            state: AutonomousGraphState,
        ) -> dict[str, object]:
            autonomous_state = state["autonomous_state"].model_copy(deep=True)

            updated_state, loop_directive = recovery_handler(
                state=autonomous_state,
                task_directory=task_directory,
                repository_path=repository_path,
                claude_executable=(resolved_recovery_claude),
                max_turns=resolved_recovery_max_turns,
                human_wait_minutes=(human_wait_minutes),
            )

            return {
                "autonomous_state": updated_state,
                "reached_node": "run_recovery",
                "loop_directive": loop_directive,
            }

        recovery_action = run_recovery_node

    return replace(
        defaults,
        handle_waiting_input=handle_waiting_input_node,
        pause_max_stages=pause_max_stages_node,
        run_completion_audit=completion_audit_action,
        run_development_stage=development_stage_action,
        run_recovery=recovery_action,
    )
