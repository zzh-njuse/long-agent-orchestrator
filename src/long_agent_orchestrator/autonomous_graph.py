"""LangGraph structure for the autonomous workflow migration."""

import time
from collections.abc import Callable
from dataclasses import dataclass
from typing import Literal, NotRequired, TypedDict

from langgraph.graph import END, START, StateGraph

from long_agent_orchestrator.autonomous_routing import (
    AutonomousNextAction,
    decide_autonomous_next_action,
)
from long_agent_orchestrator.autonomous_state import AutonomousState

AutonomousLoopDirective = Literal["break", "continue"]


class AutonomousGraphState(TypedDict):
    """State shared between autonomous LangGraph nodes."""

    autonomous_state: AutonomousState
    stages_started: int
    max_stages: int
    next_action: AutonomousNextAction | None
    reached_node: AutonomousNextAction | None
    loop_directive: AutonomousLoopDirective
    # A4 observability: wall-clock seconds of the node that last ran.
    # NotRequired so pre-A4 checkpoints still validate; mechanical
    # telemetry only — never consulted by routing or budgets.
    node_duration_seconds: NotRequired[float | None]


def create_autonomous_graph_state(
    *,
    autonomous_state: AutonomousState,
    stages_started: int,
    max_stages: int,
) -> AutonomousGraphState:
    """Create validated input state for the autonomous graph."""

    if stages_started < 0:
        raise ValueError("stages_started must be >= 0")

    if max_stages < 1:
        raise ValueError("max_stages must be >= 1")

    return AutonomousGraphState(
        autonomous_state=autonomous_state,
        stages_started=stages_started,
        max_stages=max_stages,
        next_action=None,
        reached_node=None,
        loop_directive="break",
    )


def _decide_next_action(
    state: AutonomousGraphState,
) -> dict[str, object]:
    """Evaluate the existing side-effect-free routing policy."""

    action = decide_autonomous_next_action(
        state["autonomous_state"],
        stages_started=state["stages_started"],
        max_stages=state["max_stages"],
    )

    return {
        "next_action": action,
        "loop_directive": "break",
    }


def _route_after_decision(
    state: AutonomousGraphState,
) -> AutonomousNextAction:
    """Route to the node selected by the decision node."""

    action = state["next_action"]

    if action is None:
        raise RuntimeError("next_action was not set by the decision node")

    return action


def _stop_loop(
    state: AutonomousGraphState,
) -> dict[str, object]:
    """Tell the outer continuous loop to stop."""

    action = state["next_action"]

    if action is None:
        raise RuntimeError("stop node reached without next_action")

    return {
        "reached_node": action,
        "loop_directive": "break",
    }


def _pause_max_stages(
    state: AutonomousGraphState,
) -> dict[str, object]:
    """Transition the autonomous task to paused at the stage limit."""

    paused_state = state["autonomous_state"].model_copy(deep=True)
    paused_state.status = "paused"

    return {
        "autonomous_state": paused_state,
        "reached_node": "pause_max_stages",
        "loop_directive": "break",
    }


AutonomousActionNode = Callable[
    [AutonomousGraphState],
    dict[str, object],
]


def _measure_node(
    node: AutonomousActionNode,
    state: AutonomousGraphState,
) -> dict[str, object]:
    """A4 observability: measure one node call's wall-clock time.

    The measurement wraps the bound node function only, so the
    step-level duration recorded by the lifecycle minus this value is
    the infrastructure overhead of one control step (routing,
    checkpointer rebuild, serialization). Mechanical telemetry only —
    never consulted by routing or budgets.
    """

    started = time.monotonic()
    result = node(state)
    elapsed = time.monotonic() - started

    return {
        **result,
        "node_duration_seconds": elapsed,
    }


@dataclass(frozen=True, slots=True)
class AutonomousGraphActionHandlers:
    """Action-node implementations used by the autonomous graph."""

    stop: AutonomousActionNode
    handle_waiting_input: AutonomousActionNode
    run_completion_audit: AutonomousActionNode
    run_development_stage: AutonomousActionNode
    run_recovery: AutonomousActionNode
    stop_unhandled: AutonomousActionNode
    pause_max_stages: AutonomousActionNode = _pause_max_stages


def default_autonomous_graph_action_handlers() -> AutonomousGraphActionHandlers:
    """Return placeholder handlers used during incremental migration."""

    return AutonomousGraphActionHandlers(
        stop=_stop_loop,
        handle_waiting_input=_stop_loop,
        run_completion_audit=_stop_loop,
        run_development_stage=_stop_loop,
        run_recovery=_stop_loop,
        stop_unhandled=_stop_loop,
        pause_max_stages=_pause_max_stages,
    )


def build_autonomous_graph(
    *,
    action_handlers: AutonomousGraphActionHandlers | None = None,
) -> StateGraph[
    AutonomousGraphState,
    None,
    AutonomousGraphState,
    AutonomousGraphState,
]:
    """Build the non-production autonomous LangGraph skeleton.

    The action nodes are placeholders. They only record the selected route and
    finish without performing side effects.
    """

    handlers = (
        action_handlers
        if action_handlers is not None
        else default_autonomous_graph_action_handlers()
    )

    def decide_next_action_node(
        state: AutonomousGraphState,
    ) -> dict[str, object]:
        return _measure_node(_decide_next_action, state)

    def stop_node(
        state: AutonomousGraphState,
    ) -> dict[str, object]:
        return _measure_node(handlers.stop, state)

    def handle_waiting_input_node(
        state: AutonomousGraphState,
    ) -> dict[str, object]:
        return _measure_node(handlers.handle_waiting_input, state)

    def run_completion_audit_node(
        state: AutonomousGraphState,
    ) -> dict[str, object]:
        return _measure_node(handlers.run_completion_audit, state)

    def run_development_stage_node(
        state: AutonomousGraphState,
    ) -> dict[str, object]:
        return _measure_node(
            handlers.run_development_stage,
            state,
        )

    def run_recovery_node(
        state: AutonomousGraphState,
    ) -> dict[str, object]:
        return _measure_node(handlers.run_recovery, state)

    def stop_unhandled_node(
        state: AutonomousGraphState,
    ) -> dict[str, object]:
        return _measure_node(handlers.stop_unhandled, state)

    def pause_max_stages_node(
        state: AutonomousGraphState,
    ) -> dict[str, object]:
        return _measure_node(handlers.pause_max_stages, state)

    builder = StateGraph(AutonomousGraphState)

    builder.add_node(
        "decide_next_action",
        decide_next_action_node,
    )

    builder.add_node("stop", stop_node)
    builder.add_node(
        "handle_waiting_input",
        handle_waiting_input_node,
    )
    builder.add_node(
        "run_completion_audit",
        run_completion_audit_node,
    )
    builder.add_node(
        "pause_max_stages",
        pause_max_stages_node,
    )
    builder.add_node(
        "run_development_stage",
        run_development_stage_node,
    )
    builder.add_node("run_recovery", run_recovery_node)
    builder.add_node(
        "stop_unhandled",
        stop_unhandled_node,
    )

    builder.add_edge(START, "decide_next_action")

    builder.add_conditional_edges(
        "decide_next_action",
        _route_after_decision,
        {
            "stop": "stop",
            "handle_waiting_input": "handle_waiting_input",
            "run_completion_audit": "run_completion_audit",
            "pause_max_stages": "pause_max_stages",
            "run_development_stage": "run_development_stage",
            "run_recovery": "run_recovery",
            "stop_unhandled": "stop_unhandled",
        },
    )

    builder.add_edge("stop", END)
    builder.add_edge("handle_waiting_input", END)
    builder.add_edge("run_completion_audit", END)
    builder.add_edge("pause_max_stages", END)
    builder.add_edge("run_development_stage", END)
    builder.add_edge("run_recovery", END)
    builder.add_edge("stop_unhandled", END)

    return builder


def autonomous_graph_mermaid() -> str:
    """Authoritative topology diagram (A2 observability).

    Renders the compiled production graph itself, so the diagram and
    the executed graph always come from one source: any topology drift
    is caught by the pin test instead of silently diverging from the
    hand-written documentation. Checkpointers are irrelevant to
    topology, so the graph is compiled without one.
    """

    return (
        build_autonomous_graph()
        .compile()
        .get_graph()
        .draw_mermaid()
    )
