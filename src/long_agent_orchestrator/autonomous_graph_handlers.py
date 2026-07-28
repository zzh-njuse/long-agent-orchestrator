"""Runtime-bound action handlers for the autonomous LangGraph."""

from collections.abc import Callable
from dataclasses import replace
from pathlib import Path

from long_agent_orchestrator.autonomous_graph import (
    AutonomousGraphActionHandlers,
    AutonomousGraphState,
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

WaitingInputHandler = Callable[..., WaitingInputResult]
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
    save_state_handler: SaveAutonomousStateHandler = (save_autonomous_state),
) -> AutonomousGraphActionHandlers:
    """Create handlers bound to one autonomous task runtime."""

    defaults = default_autonomous_graph_action_handlers()

    def handle_waiting_input_node(
        state: AutonomousGraphState,
    ) -> dict[str, object]:
        autonomous_state = state["autonomous_state"].model_copy(deep=True)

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
        # 保留旧循环的兜底行为：不猜测状态，直接退出。
        return {
            "autonomous_state": autonomous_state,
            "reached_node": "handle_waiting_input",
            "loop_directive": "break",
        }

    return replace(
        defaults,
        handle_waiting_input=handle_waiting_input_node,
    )
