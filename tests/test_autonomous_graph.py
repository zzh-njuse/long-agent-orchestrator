"""Tests for the autonomous LangGraph migration skeleton."""

from typing import Any

import pytest

from long_agent_orchestrator.autonomous_graph import (
    AutonomousGraphState,
    build_autonomous_graph,
    create_autonomous_graph_state,
)
from long_agent_orchestrator.autonomous_routing import AutonomousNextAction
from long_agent_orchestrator.autonomous_state import AutonomousState


def _state(**updates: Any) -> AutonomousState:
    values: dict[str, Any] = {
        "task_id": "task-graph-1",
        "repository_path": "/tmp/repository",
        "task_description": "Implement the requested change",
        "base_commit": "abc123",
        "status": "paused",
        "handoff_ready": True,
        "last_stage_result": "stage_complete",
    }
    values.update(updates)
    return AutonomousState.model_validate(values)


@pytest.mark.parametrize(
    (
        "state_updates",
        "stages_started",
        "max_stages",
        "expected_action",
    ),
    [
        (
            {"status": "completed"},
            0,
            3,
            "stop",
        ),
        (
            {"status": "waiting_input"},
            3,
            3,
            "handle_waiting_input",
        ),
        (
            {
                "plan_required": True,
                "last_stage_result": "plan_exhausted",
            },
            3,
            3,
            "run_completion_audit",
        ),
        (
            {},
            3,
            3,
            "pause_max_stages",
        ),
        (
            {
                "handoff_ready": True,
                "last_stage_result": "stage_complete",
            },
            0,
            3,
            "run_development_stage",
        ),
        (
            {
                "handoff_ready": False,
                "last_stage_result": "max_turns",
            },
            0,
            3,
            "run_recovery",
        ),
        (
            {
                "handoff_ready": False,
                "last_stage_result": "api_retry_exhausted",
            },
            0,
            3,
            "run_recovery",
        ),
        (
            {
                "handoff_ready": False,
                "last_stage_result": "handoff_invalid",
            },
            0,
            3,
            "stop_unhandled",
        ),
    ],
)
def test_graph_reaches_expected_action_node(
    state_updates: dict[str, Any],
    stages_started: int,
    max_stages: int,
    expected_action: AutonomousNextAction,
) -> None:
    autonomous_state = _state(**state_updates)

    graph_input = create_autonomous_graph_state(
        autonomous_state=autonomous_state,
        stages_started=stages_started,
        max_stages=max_stages,
    )

    graph = build_autonomous_graph().compile()
    result = graph.invoke(graph_input)

    assert result["next_action"] == expected_action
    assert result["reached_node"] == expected_action
    assert result["autonomous_state"].task_id == autonomous_state.task_id
    assert result["stages_started"] == stages_started
    assert result["max_stages"] == max_stages


def test_pause_node_transitions_autonomous_state() -> None:
    autonomous_state = _state(
        status="running",
        handoff_ready=True,
        last_stage_result="stage_complete",
    )

    graph_input = create_autonomous_graph_state(
        autonomous_state=autonomous_state,
        stages_started=3,
        max_stages=3,
    )

    result = build_autonomous_graph().compile().invoke(graph_input)

    assert result["next_action"] == "pause_max_stages"
    assert result["reached_node"] == "pause_max_stages"
    assert result["loop_directive"] == "break"
    assert result["autonomous_state"].status == "paused"

    # Graph 节点应复制状态，不能原地修改调用方对象。
    assert autonomous_state.status == "running"


def test_nodes_report_wall_clock_duration() -> None:
    """A4: every node wrapper measures its wall-clock execution."""

    graph_input = create_autonomous_graph_state(
        autonomous_state=_state(status="completed"),
        stages_started=0,
        max_stages=3,
    )

    result = build_autonomous_graph().compile().invoke(graph_input)

    assert result["next_action"] == "stop"
    # The field reflects the node that ran last (the action node).
    node_seconds = result["node_duration_seconds"]
    assert isinstance(node_seconds, float)
    assert node_seconds >= 0.0


def test_graph_accepts_injected_action_handler() -> None:
    from long_agent_orchestrator.autonomous_graph import (
        AutonomousGraphActionHandlers,
        default_autonomous_graph_action_handlers,
    )

    def custom_recovery_handler(
        state: AutonomousGraphState,
    ) -> dict[str, object]:
        assert state["next_action"] == "run_recovery"

        return {
            "reached_node": "run_recovery",
            "max_stages": 99,
        }

    defaults = default_autonomous_graph_action_handlers()

    handlers = AutonomousGraphActionHandlers(
        stop=defaults.stop,
        handle_waiting_input=defaults.handle_waiting_input,
        run_completion_audit=defaults.run_completion_audit,
        run_development_stage=defaults.run_development_stage,
        run_recovery=custom_recovery_handler,
        stop_unhandled=defaults.stop_unhandled,
    )

    autonomous_state = _state(
        handoff_ready=False,
        last_stage_result="max_turns",
    )

    graph_input = create_autonomous_graph_state(
        autonomous_state=autonomous_state,
        stages_started=1,
        max_stages=3,
    )

    result = (
        build_autonomous_graph(
            action_handlers=handlers,
        )
        .compile()
        .invoke(graph_input)
    )

    assert result["next_action"] == "run_recovery"
    assert result["reached_node"] == "run_recovery"
    assert result["max_stages"] == 99


@pytest.mark.parametrize(
    "state_updates",
    [
        {"status": "completed"},
        {
            "handoff_ready": False,
            "last_stage_result": "handoff_invalid",
        },
    ],
)
def test_stop_nodes_request_outer_loop_break(
    state_updates: dict[str, Any],
) -> None:
    autonomous_state = _state(**state_updates)

    graph_input = create_autonomous_graph_state(
        autonomous_state=autonomous_state,
        stages_started=0,
        max_stages=3,
    )

    result = build_autonomous_graph().compile().invoke(graph_input)

    assert result["loop_directive"] == "break"


def test_default_development_handler_fails_closed() -> None:
    autonomous_state = _state(
        handoff_ready=True,
        last_stage_result="stage_complete",
    )

    graph_input = create_autonomous_graph_state(
        autonomous_state=autonomous_state,
        stages_started=0,
        max_stages=3,
    )

    result = build_autonomous_graph().compile().invoke(graph_input)

    assert result["next_action"] == "run_development_stage"
    assert result["loop_directive"] == "break"


def test_loop_directive_excludes_legacy_value() -> None:
    from typing import get_args

    from long_agent_orchestrator.autonomous_graph import (
        AutonomousLoopDirective,
    )

    assert get_args(AutonomousLoopDirective) == (
        "break",
        "continue",
    )
