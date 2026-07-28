"""Tests for the autonomous LangGraph migration skeleton."""

from typing import Any

import pytest

from long_agent_orchestrator.autonomous_graph import (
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
    assert result["autonomous_state"].status == "paused"

    # Graph 节点应复制状态，不能原地修改调用方对象。
    assert autonomous_state.status == "running"
