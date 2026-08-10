from types import SimpleNamespace
from typing import cast

from long_agent_orchestrator.autonomous_recovery import (
    can_attempt_recovery,
)
from long_agent_orchestrator.autonomous_state import (
    AutonomousState,
)
from long_agent_orchestrator.stage_runner import (
    NO_MARKER_RESULT,
    STAGE_COMPLETE_RESULT,
)


def make_state(
    *,
    last_stage_result: str,
    stage_count: int = 1,
    recovery_attempted_stage: int | None = None,
    recovery_attempt_count: int = 0,
) -> AutonomousState:
    return cast(
        AutonomousState,
        SimpleNamespace(
            last_stage_result=last_stage_result,
            stage_count=stage_count,
            recovery_attempted_stage=(recovery_attempted_stage),
            recovery_attempt_count=(recovery_attempt_count),
        ),
    )


def test_valid_completion_does_not_recover() -> None:
    state = make_state(last_stage_result="stage_complete")

    assert not can_attempt_recovery(
        state=state,
        stage_result=STAGE_COMPLETE_RESULT,
    )


def test_max_turns_can_recover() -> None:
    state = make_state(last_stage_result="max_turns")

    assert can_attempt_recovery(
        state=state,
        stage_result=NO_MARKER_RESULT,
    )


def test_incomplete_result_requires_explicit_permission() -> None:
    state = make_state(last_stage_result="no_marker")

    assert not can_attempt_recovery(
        state=state,
        stage_result=NO_MARKER_RESULT,
    )
    assert can_attempt_recovery(
        state=state,
        stage_result=NO_MARKER_RESULT,
        allow_incomplete_result=True,
    )


def test_recovery_attempt_limit_is_enforced() -> None:
    state = make_state(
        last_stage_result="max_turns",
        stage_count=3,
        recovery_attempted_stage=3,
        recovery_attempt_count=2,
    )

    assert not can_attempt_recovery(
        state=state,
        stage_result=NO_MARKER_RESULT,
    )


def test_structured_finalizer_invalid_is_recoverable_protocol_failure() -> None:
    # A rejected structured-finalizer output is a finalizer-protocol
    # failure. With one recovery attempt already recorded and remaining
    # bounded budget, exactly one protocol-correction attempt is
    # eligible — without requiring allow_incomplete_result.
    state = make_state(
        last_stage_result="structured_finalizer_invalid",
        stage_count=2,
        recovery_attempted_stage=2,
        recovery_attempt_count=1,
    )

    assert can_attempt_recovery(
        state=state,
        stage_result=NO_MARKER_RESULT,
    )


def test_structured_finalizer_invalid_respects_recovery_budget() -> None:
    # After the bounded budget (two recovery/finalizer attempts for the
    # same stage) is exhausted, a second rejected structured-finalizer
    # result cannot start another attempt: no unbounded loop.
    state = make_state(
        last_stage_result="structured_finalizer_invalid",
        stage_count=2,
        recovery_attempted_stage=2,
        recovery_attempt_count=2,
    )

    assert not can_attempt_recovery(
        state=state,
        stage_result=NO_MARKER_RESULT,
    )


def test_epoch_reauthorization_can_override_exhausted_local_recovery(
    tmp_path,
    monkeypatch,
) -> None:
    import long_agent_orchestrator.autonomous_recovery as recovery_module

    state = make_state(
        last_stage_result="max_turns",
        stage_count=3,
        recovery_attempted_stage=3,
        recovery_attempt_count=2,
    )

    monkeypatch.setattr(
        recovery_module,
        "recovery_usage_in_epoch",
        lambda **kwargs: 0,
    )

    assert can_attempt_recovery(
        state=state,
        stage_result=NO_MARKER_RESULT,
        task_directory=tmp_path,
    )
