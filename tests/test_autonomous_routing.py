"""Tests for autonomous workflow routing decisions."""

import pytest

from long_agent_orchestrator.autonomous_routing import (
    AutonomousNextAction,
    decide_autonomous_next_action,
)
from long_agent_orchestrator.autonomous_state import AutonomousState


def _state(**updates: object) -> AutonomousState:
    values: dict[str, object] = {
        "task_id": "task-1",
        "repository_path": "/tmp/repository",
        "task_description": "Implement the requested change",
        "base_commit": "abc123",
        "status": "paused",
        "handoff_ready": True,
        "last_stage_result": "stage_complete",
    }
    values.update(updates)
    return AutonomousState.model_validate(values)


@pytest.mark.parametrize("status", ["completed", "blocked"])
def test_terminal_states_stop(status: str) -> None:
    state = _state(status=status)

    assert (
        decide_autonomous_next_action(
            state,
            stages_started=0,
            max_stages=3,
        )
        == "stop"
    )


def test_waiting_input_precedes_stage_limit() -> None:
    state = _state(status="waiting_input")

    assert (
        decide_autonomous_next_action(
            state,
            stages_started=3,
            max_stages=3,
        )
        == "handle_waiting_input"
    )


def test_completion_audit_precedes_stage_limit() -> None:
    state = _state(
        plan_required=True,
        last_stage_result="plan_exhausted",
    )

    assert (
        decide_autonomous_next_action(
            state,
            stages_started=3,
            max_stages=3,
        )
        == "run_completion_audit"
    )


def test_stage_limit_pauses_before_new_stage() -> None:
    state = _state()

    assert (
        decide_autonomous_next_action(
            state,
            stages_started=3,
            max_stages=3,
        )
        == "pause_max_stages"
    )


@pytest.mark.parametrize(
    "last_stage_result",
    ["stage_complete", "task_complete_pending_input", None],
)
def test_ready_handoff_starts_development_stage(
    last_stage_result: str | None,
) -> None:
    state = _state(last_stage_result=last_stage_result)

    assert (
        decide_autonomous_next_action(
            state,
            stages_started=0,
            max_stages=3,
        )
        == "run_development_stage"
    )


@pytest.mark.parametrize(
    "last_stage_result",
    [
        "max_turns",
        "no_marker",
        "api_retry_exhausted",
        # A rejected structured-finalizer output routes to the bounded
        # recovery seam for one read-only protocol-correction attempt.
        "structured_finalizer_invalid",
    ],
)
def test_incomplete_handoff_routes_to_recovery(
    last_stage_result: str,
) -> None:
    state = _state(
        handoff_ready=False,
        last_stage_result=last_stage_result,
    )

    assert (
        decide_autonomous_next_action(
            state,
            stages_started=0,
            max_stages=3,
        )
        == "run_recovery"
    )


def test_structured_finalizer_invalid_never_routes_to_development() -> None:
    state = _state(
        handoff_ready=False,
        last_stage_result="structured_finalizer_invalid",
    )

    action = decide_autonomous_next_action(
        state,
        stages_started=1,
        max_stages=3,
    )

    assert action != "run_development_stage"


def test_unknown_state_stops_without_guessing() -> None:
    state = _state(
        handoff_ready=False,
        last_stage_result="handoff_invalid",
    )

    action: AutonomousNextAction = decide_autonomous_next_action(
        state,
        stages_started=0,
        max_stages=3,
    )

    assert action == "stop_unhandled"



def test_ordinary_verification_failure_retries_development() -> None:
    state = _state(
        handoff_ready=False,
        last_stage_result="verification_failed",
    )

    assert (
        decide_autonomous_next_action(
            state,
            stages_started=1,
            max_stages=3,
        )
        == "run_development_stage"
    )


@pytest.mark.parametrize(
    "last_stage_result",
    [
        "verification_timeout",
        "verification_setup_error",
        "verification_rejected",
    ],
)
def test_verification_infrastructure_failures_do_not_auto_retry(
    last_stage_result: str,
) -> None:
    state = _state(
        handoff_ready=False,
        last_stage_result=last_stage_result,
    )

    assert (
        decide_autonomous_next_action(
            state,
            stages_started=1,
            max_stages=3,
        )
        == "stop_unhandled"
    )



def test_finalizer_stage_acceptance_incomplete_retries_development() -> None:
    state = _state(
        handoff_ready=False,
        last_stage_result=(
            "finalizer_stage_acceptance_incomplete"
        ),
    )

    assert (
        decide_autonomous_next_action(
            state,
            stages_started=1,
            max_stages=3,
        )
        == "run_development_stage"
    )


def test_legacy_finalizer_development_required_retries_development() -> None:
    state = _state(
        handoff_ready=False,
        last_stage_result=(
            "finalizer_development_required"
        ),
    )

    assert (
        decide_autonomous_next_action(
            state,
            stages_started=1,
            max_stages=3,
        )
        == "run_development_stage"
    )
