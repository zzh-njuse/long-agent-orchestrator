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
    clear_durable_session_identity,
    save_autonomous_state,
)
from long_agent_orchestrator.failure_provenance import (
    UnhandledStopProvenance,
)
from long_agent_orchestrator.human_input_runtime import (
    WaitingInputResult,
    handle_waiting_input,
)
from long_agent_orchestrator.human_verification_runtime import (
    HumanVerificationWaitingResult,
    handle_human_verification_waiting_input,
)
from long_agent_orchestrator.plan_revision_resolution import (
    PlanRevisionResolutionResult,
    apply_plan_revision_resolution,
)
from long_agent_orchestrator.requirement_source_authority import (
    enforce_requirement_source_authority,
)
from long_agent_orchestrator.terminal_producer import (
    declare_terminal_producer,
)
from long_agent_orchestrator.vnext_control_flow import (
    completion_audit_permits_continuation,
    persist_authoritative_completion_state,
    resolve_requirement_verification_waiting,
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
    # Unified PLAN-level Development fuse. When supplied, ONLY the
    # Development stage handler uses it; Completion Audit, recovery and
    # every other role keep their own ``max_turns`` budget. When None,
    # the Development handler falls back to ``max_turns`` (legacy
    # single-budget semantics).
    development_max_turns: int | None = None,
    human_wait_minutes: int = 15,
    # Round 2 lifecycle contract: an unresolved human input is a TRUE
    # operator boundary for invocations that do not opt into inline
    # deadline waiting. When False, an unresolved pending breaks the
    # lifecycle loop (the operator answers, then resumes); when True the
    # loop waits up to human_wait_minutes and applies the fallback
    # decision, matching the historical --continuous behavior.
    wait_for_human_input: bool = True,
    save_state_handler: SaveAutonomousStateHandler = (save_autonomous_state),
) -> AutonomousGraphActionHandlers:
    """Create handlers bound to one autonomous task runtime."""

    defaults = default_autonomous_graph_action_handlers()

    def handle_waiting_input_node(
        state: AutonomousGraphState,
    ) -> dict[str, object]:
        # vNext Requirement source drift boundary: waiting-input resolution
        # (Requirement Verification response application, PLAN revision
        # resolution, stage decisions) is a semantic continuation. If the
        # authoritative Requirement sources drifted while the task waited,
        # fail closed before applying anything.
        drift_fail_closed = (
            enforce_requirement_source_authority(
                state["autonomous_state"],
                task_directory,
                repository_path=(
                    repository_path
                ),
            )
        )

        if drift_fail_closed is not None:
            return {
                "autonomous_state": (
                    drift_fail_closed
                ),
                "reached_node": (
                    "handle_waiting_input"
                ),
                "loop_directive": "break",
            }

        # Requirement Verification waiting uses the shared Controller
        # transition so the continuous loop and explicit autonomous-resume
        # stay semantically identical. The generic Development waiting-input
        # handler below must never see this input type.
        if (
            state["autonomous_state"].pending_input_type
            == "requirement_verification"
        ):
            verification_resolution = (
                resolve_requirement_verification_waiting(
                    state["autonomous_state"],
                    task_directory=task_directory,
                    waiting_handler=(
                        human_verification_waiting_handler
                    ),
                    save_state=save_state_handler,
                )
            )

            loop_directive = (
                "continue"
                if verification_resolution.action == "resolved"
                else "break"
            )

            return {
                "autonomous_state": (
                    verification_resolution.state
                ),
                "reached_node": (
                    "handle_waiting_input"
                ),
                "loop_directive": loop_directive,
            }

        autonomous_state = state["autonomous_state"].model_copy(deep=True)

        result = waiting_input_handler(
            task_directory=task_directory,
            repository_path=repository_path,
            continuous=wait_for_human_input,
        )

        if result.is_corrupted:
            declare_terminal_producer(
                "autonomous_graph_handlers"
                ".handle_waiting_input"
                "#waiting_input_corrupted"
            )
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

                clear_durable_session_identity(autonomous_state)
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

    def stop_unhandled_node(
        state: AutonomousGraphState,
    ) -> dict[str, object]:
        autonomous_state = state["autonomous_state"].model_copy(deep=True)
        autonomous_state.last_unhandled_stop = UnhandledStopProvenance(
            action="stop_unhandled",
            status=autonomous_state.status,
            last_stage_result=autonomous_state.last_stage_result,
            failure_kind=autonomous_state.failure_kind,
            handoff_ready=autonomous_state.handoff_ready,
            plan_required=autonomous_state.plan_required,
            stage_attempt_retry_pending=(autonomous_state.stage_attempt_retry_pending),
            stages_started=state["stages_started"],
            max_stages=state["max_stages"],
        )

        save_state_handler(
            autonomous_state,
            task_directory,
        )

        return {
            "autonomous_state": autonomous_state,
            "reached_node": "stop_unhandled",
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
            # Whether such a result may continue the lifecycle loop is the
            # SINGLE shared Controller predicate (Round 2): legacy /
            # inconclusive completion audits intentionally return
            # plan_exhausted without installing a next deterministic
            # action and must stop this loop.
            #
            # Authoritative completion-audit outcomes (complete /
            # Requirement Verification waiting / HUMAN_REQUIRED) are
            # persisted through the shared Controller transition so the
            # continuous graph and explicit autonomous-resume persist
            # exactly the same shapes. HUMAN_REQUIRED 是 fail-closed
            # 宏状态：升级路径本身已持久化，这里再次持久化以保持图节点的
            # 可观察性一致；之后必须 break，不允许自动继续
            # Development / Audit / Repair。
            persist_authoritative_completion_state(
                updated_state,
                task_directory,
                save_state=save_state_handler,
            )

            loop_directive = (
                "continue"
                if completion_audit_permits_continuation(
                    updated_state
                )
                else "break"
            )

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
        resolved_development_max_turns = (
            development_max_turns
            if development_max_turns is not None
            else max_turns
        )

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
        stop_unhandled=stop_unhandled_node,
    )
