"""Tests for runtime-bound autonomous Graph handlers."""

from pathlib import Path
from typing import Any

import pytest

from long_agent_orchestrator.autonomous_graph import (
    AutonomousLoopDirective,
)
from long_agent_orchestrator.autonomous_graph_handlers import (
    create_autonomous_runtime_action_handlers,
)
from long_agent_orchestrator.autonomous_graph_store import (
    run_autonomous_graph_control_step,
)
from long_agent_orchestrator.autonomous_state import (
    AutonomousState,
)
from long_agent_orchestrator.human_input_runtime import (
    HumanResolution,
    WaitingInputResult,
)
from long_agent_orchestrator.plan_revision_resolution import (
    PlanRevisionResolutionResult,
)


def _state(**updates: Any) -> AutonomousState:
    values: dict[str, Any] = {
        "task_id": "waiting-input-graph-task",
        "repository_path": "/tmp/repository",
        "task_description": "Resolve a decision",
        "base_commit": "abc123",
        "status": "waiting_input",
        "handoff_ready": False,
        "last_stage_result": "stage_complete",
    }
    values.update(updates)
    return AutonomousState.model_validate(values)


def _resolution(
    *,
    source: str = "human",
    input_type: str = "stage_decision",
) -> HumanResolution:
    return HumanResolution(
        schema_version=1,
        task_id="waiting-input-graph-task",
        request_id="request-1",
        question="Continue?",
        recommendation="Continue",
        fallback="Stop",
        resolution=("Continue" if source == "human" else "Stop"),
        source=source,
        resolved_at="2026-07-28T10:00:00+00:00",
        input_type=input_type,
    )


def test_corrupted_waiting_input_blocks_task(
    tmp_path: Path,
) -> None:
    saved_states: list[AutonomousState] = []

    def fake_waiting_input_handler(
        **_: object,
    ) -> WaitingInputResult:
        return WaitingInputResult(action="corrupted")

    def fake_save_state(
        state: AutonomousState,
        task_directory: Path,
    ) -> Path:
        saved_states.append(state.model_copy(deep=True))
        return task_directory / "autonomous-state.json"

    handlers = create_autonomous_runtime_action_handlers(
        task_directory=tmp_path,
        repository_path=tmp_path / "repository",
        waiting_input_handler=fake_waiting_input_handler,
        save_state_handler=fake_save_state,
    )

    input_state = _state()

    result = run_autonomous_graph_control_step(
        autonomous_state=input_state,
        stages_started=0,
        max_stages=3,
        task_directory=tmp_path,
        action_handlers=handlers,
    )

    assert result.next_action == "handle_waiting_input"
    assert result.loop_directive == "break"
    assert result.autonomous_state.status == "blocked"
    assert result.autonomous_state.last_error == (
        "waiting_input state corrupted: no pending and no resolution found"
    )
    assert len(saved_states) == 1
    assert input_state.status == "waiting_input"


def test_resolved_input_continues_to_next_stage(
    tmp_path: Path,
) -> None:
    saved_states: list[AutonomousState] = []
    resolution = _resolution(source="human")

    def fake_waiting_input_handler(
        **_: object,
    ) -> WaitingInputResult:
        return WaitingInputResult(
            action="resolved",
            resolution=resolution,
        )

    def fake_save_state(
        state: AutonomousState,
        task_directory: Path,
    ) -> Path:
        saved_states.append(state.model_copy(deep=True))
        return task_directory / "autonomous-state.json"

    handlers = create_autonomous_runtime_action_handlers(
        task_directory=tmp_path,
        repository_path=tmp_path / "repository",
        waiting_input_handler=fake_waiting_input_handler,
        save_state_handler=fake_save_state,
    )

    result = run_autonomous_graph_control_step(
        autonomous_state=_state(),
        stages_started=1,
        max_stages=3,
        task_directory=tmp_path,
        action_handlers=handlers,
    )

    assert result.loop_directive == "continue"
    assert result.autonomous_state.status == "paused"
    assert result.autonomous_state.handoff_ready is True
    assert result.autonomous_state.last_stage_result == "stage_complete"
    assert result.autonomous_state.last_decision_source == "human"
    assert len(saved_states) == 1


def test_completion_audit_decision_resumes_audit(
    tmp_path: Path,
) -> None:
    resolution = _resolution(source="fallback")

    def fake_waiting_input_handler(
        **_: object,
    ) -> WaitingInputResult:
        return WaitingInputResult(
            action="resolved",
            resolution=resolution,
        )

    handlers = create_autonomous_runtime_action_handlers(
        task_directory=tmp_path,
        repository_path=tmp_path / "repository",
        waiting_input_handler=fake_waiting_input_handler,
    )

    result = run_autonomous_graph_control_step(
        autonomous_state=_state(
            last_stage_result=("completion_audit_pending_input"),
        ),
        stages_started=1,
        max_stages=3,
        task_directory=tmp_path,
        action_handlers=handlers,
    )

    assert result.loop_directive == "continue"
    assert result.autonomous_state.handoff_ready is False
    assert result.autonomous_state.last_stage_result == "plan_exhausted"
    assert result.autonomous_state.last_decision_source == "fallback"


def test_resolved_input_breaks_at_stage_limit(
    tmp_path: Path,
) -> None:
    saved_states: list[AutonomousState] = []
    resolution = _resolution()

    def fake_waiting_input_handler(
        **_: object,
    ) -> WaitingInputResult:
        return WaitingInputResult(
            action="resolved",
            resolution=resolution,
        )

    def fake_save_state(
        state: AutonomousState,
        task_directory: Path,
    ) -> Path:
        saved_states.append(state.model_copy(deep=True))
        return task_directory / "autonomous-state.json"

    handlers = create_autonomous_runtime_action_handlers(
        task_directory=tmp_path,
        repository_path=tmp_path / "repository",
        waiting_input_handler=fake_waiting_input_handler,
        save_state_handler=fake_save_state,
    )

    result = run_autonomous_graph_control_step(
        autonomous_state=_state(),
        stages_started=3,
        max_stages=3,
        task_directory=tmp_path,
        action_handlers=handlers,
    )

    assert result.loop_directive == "break"
    assert result.autonomous_state.status == "paused"
    assert result.autonomous_state.handoff_ready is True
    assert len(saved_states) == 2


def test_completion_audit_handler_controls_loop_directive(
    tmp_path: Path,
) -> None:
    cases = [
        ("completed", "break"),
        ("waiting_input", "continue"),
        ("paused", "break"),
        ("blocked", "break"),
    ]

    for result_status, expected_directive in cases:
        calls: list[dict[str, object]] = []

        def fake_completion_audit_handler(
            *,
            _calls: list[dict[str, object]] = calls,
            _result_status: str = result_status,
            **kwargs: object,
        ) -> tuple[AutonomousState, object]:
            _calls.append(kwargs)

            input_state = kwargs["state"]
            assert isinstance(
                input_state,
                AutonomousState,
            )

            updated_state = input_state.model_copy(deep=True)
            updated_state.status = _result_status

            return updated_state, None

        task_id = f"completion-audit-{result_status}"

        handlers = create_autonomous_runtime_action_handlers(
            task_directory=tmp_path,
            repository_path=(tmp_path / "repository"),
            completion_audit_handler=(fake_completion_audit_handler),
            claude_executable="fake-claude",
            max_turns=7,
            human_wait_minutes=11,
        )

        input_state = _state(
            task_id=task_id,
            status="paused",
            plan_required=True,
            last_stage_result="plan_exhausted",
        )

        result = run_autonomous_graph_control_step(
            autonomous_state=input_state,
            stages_started=2,
            max_stages=5,
            task_directory=tmp_path,
            action_handlers=handlers,
        )

        assert result.next_action == ("run_completion_audit")
        assert result.loop_directive == (expected_directive)
        assert result.autonomous_state.status == (result_status)
        assert input_state.status == "paused"

        assert len(calls) == 1
        call = calls[0]

        assert call["task_directory"] == tmp_path
        assert call["repository_path"] == (tmp_path / "repository")
        assert call["claude_executable"] == ("fake-claude")
        assert call["max_turns"] == 7
        assert call["human_wait_minutes"] == 11


def test_completion_audit_handler_requires_runtime_config(
    tmp_path: Path,
) -> None:
    def fake_completion_audit_handler(
        **_: object,
    ) -> tuple[AutonomousState, object]:
        raise AssertionError("should not be called")

    try:
        create_autonomous_runtime_action_handlers(
            task_directory=tmp_path,
            repository_path=tmp_path / "repository",
            completion_audit_handler=(fake_completion_audit_handler),
        )
    except ValueError as exc:
        assert "claude_executable is required" in str(exc)
    else:
        raise AssertionError("Expected missing Claude executable error")


def test_development_stage_handler_updates_graph_state(
    tmp_path: Path,
) -> None:
    calls: list[dict[str, object]] = []

    def fake_development_stage_handler(
        **kwargs: object,
    ) -> tuple[AutonomousState, int, AutonomousLoopDirective]:
        calls.append(kwargs)

        input_state = kwargs["state"]
        assert isinstance(input_state, AutonomousState)

        updated_state = input_state.model_copy(deep=True)
        updated_state.status = "running"
        updated_state.stage_count += 1

        stages_started = kwargs["stages_started"]
        assert isinstance(stages_started, int)

        return (
            updated_state,
            stages_started + 1,
            "continue",
        )

    handlers = create_autonomous_runtime_action_handlers(
        task_directory=tmp_path,
        repository_path=tmp_path / "repository",
        development_stage_handler=(fake_development_stage_handler),
        claude_executable="fake-claude",
        max_turns=9,
        human_wait_minutes=13,
    )

    input_state = _state(
        status="paused",
        handoff_ready=True,
        last_stage_result="stage_complete",
    )

    result = run_autonomous_graph_control_step(
        autonomous_state=input_state,
        stages_started=2,
        max_stages=5,
        task_directory=tmp_path,
        action_handlers=handlers,
    )

    assert result.next_action == "run_development_stage"
    assert result.loop_directive == "continue"
    assert result.stages_started == 3
    assert result.autonomous_state.status == "running"
    assert result.autonomous_state.stage_count == (input_state.stage_count + 1)

    assert input_state.status == "paused"
    assert len(calls) == 1

    call = calls[0]
    assert call["stages_started"] == 2
    assert call["task_directory"] == tmp_path
    assert call["repository_path"] == (tmp_path / "repository")
    assert call["claude_executable"] == "fake-claude"
    assert call["max_turns"] == 9
    assert call["human_wait_minutes"] == 13


def test_recovery_handler_updates_graph_state(
    tmp_path: Path,
) -> None:
    calls: list[dict[str, object]] = []

    def fake_recovery_handler(
        **kwargs: object,
    ) -> tuple[
        AutonomousState,
        AutonomousLoopDirective,
    ]:
        calls.append(kwargs)

        input_state = kwargs["state"]
        assert isinstance(input_state, AutonomousState)

        updated_state = input_state.model_copy(deep=True)
        updated_state.status = "paused"
        updated_state.handoff_ready = True
        updated_state.last_stage_result = "stage_complete"

        return updated_state, "continue"

    handlers = create_autonomous_runtime_action_handlers(
        task_directory=tmp_path,
        repository_path=tmp_path / "repository",
        recovery_handler=fake_recovery_handler,
        claude_executable="fake-claude",
        max_turns=8,
        human_wait_minutes=12,
    )

    input_state = _state(
        status="paused",
        handoff_ready=False,
        last_stage_result="max_turns",
    )

    result = run_autonomous_graph_control_step(
        autonomous_state=input_state,
        stages_started=2,
        max_stages=5,
        task_directory=tmp_path,
        action_handlers=handlers,
    )

    assert result.next_action == "run_recovery"
    assert result.loop_directive == "continue"
    assert result.stages_started == 2
    assert result.autonomous_state.status == "paused"
    assert result.autonomous_state.handoff_ready is True
    assert result.autonomous_state.last_stage_result == "stage_complete"

    assert input_state.handoff_ready is False
    assert len(calls) == 1

    call = calls[0]
    assert call["task_directory"] == tmp_path
    assert call["repository_path"] == (tmp_path / "repository")
    assert call["claude_executable"] == "fake-claude"
    assert call["max_turns"] == 8
    assert call["human_wait_minutes"] == 12


def test_pause_handler_persists_graph_transition(
    tmp_path: Path,
) -> None:
    saved_states: list[AutonomousState] = []

    def fake_save_state(
        state: AutonomousState,
        task_directory: Path,
    ) -> Path:
        saved_states.append(state.model_copy(deep=True))
        return task_directory / "autonomous-state.json"

    handlers = create_autonomous_runtime_action_handlers(
        task_directory=tmp_path,
        repository_path=tmp_path / "repository",
        save_state_handler=fake_save_state,
    )

    input_state = _state(
        status="running",
        handoff_ready=True,
        last_stage_result="stage_complete",
    )

    result = run_autonomous_graph_control_step(
        autonomous_state=input_state,
        stages_started=3,
        max_stages=3,
        task_directory=tmp_path,
        action_handlers=handlers,
    )

    assert result.next_action == "pause_max_stages"
    assert result.loop_directive == "break"
    assert result.stages_started == 3
    assert result.autonomous_state.status == "paused"

    assert input_state.status == "running"

    assert len(saved_states) == 1
    assert saved_states[0].status == "paused"



def test_plan_revision_resolution_uses_specialized_handler(
    tmp_path: Path,
) -> None:
    saved_states: list[AutonomousState] = []
    calls: list[str] = []
    resolution = _resolution(input_type="plan_revision")

    def fake_waiting_input_handler(
        **_: object,
    ) -> WaitingInputResult:
        return WaitingInputResult(
            action="resolved",
            resolution=resolution,
        )

    def fake_plan_revision_handler(
        *,
        state: AutonomousState,
        **_: object,
    ) -> PlanRevisionResolutionResult:
        calls.append("plan_revision")
        state.status = "paused"
        state.handoff_ready = True
        state.last_stage_result = "stage_complete"
        state.pending_input_type = "stage_decision"
        state.plan_revision = 2
        return PlanRevisionResolutionResult(
            action="applied",
            decision="approve",
        )

    def fake_save_state(
        state: AutonomousState,
        task_directory: Path,
    ) -> Path:
        saved_states.append(state.model_copy(deep=True))
        return task_directory / "autonomous-state.json"

    handlers = create_autonomous_runtime_action_handlers(
        task_directory=tmp_path,
        repository_path=tmp_path / "repository",
        waiting_input_handler=fake_waiting_input_handler,
        plan_revision_resolution_handler=fake_plan_revision_handler,
        save_state_handler=fake_save_state,
    )

    result = run_autonomous_graph_control_step(
        autonomous_state=_state(
            pending_input_type="plan_revision",
            last_stage_result="plan_revision_pending_input",
        ),
        stages_started=1,
        max_stages=3,
        task_directory=tmp_path,
        action_handlers=handlers,
    )

    assert calls == ["plan_revision"]
    assert result.loop_directive == "continue"
    assert result.autonomous_state.status == "paused"
    assert result.autonomous_state.handoff_ready is True
    assert result.autonomous_state.last_stage_result == "stage_complete"
    assert result.autonomous_state.plan_revision == 2
    assert result.autonomous_state.last_decision_source == "human"
    assert len(saved_states) == 1


def test_blocked_plan_revision_resolution_stops_graph(
    tmp_path: Path,
) -> None:
    resolution = _resolution(input_type="plan_revision")

    def fake_waiting_input_handler(
        **_: object,
    ) -> WaitingInputResult:
        return WaitingInputResult(
            action="resolved",
            resolution=resolution,
        )

    def fake_plan_revision_handler(
        *,
        state: AutonomousState,
        **_: object,
    ) -> PlanRevisionResolutionResult:
        state.status = "blocked"
        state.handoff_ready = False
        state.last_stage_result = "plan_revision_resolution_invalid"
        return PlanRevisionResolutionResult(
            action="blocked",
            message="Invalid revision resolution.",
        )

    handlers = create_autonomous_runtime_action_handlers(
        task_directory=tmp_path,
        repository_path=tmp_path / "repository",
        waiting_input_handler=fake_waiting_input_handler,
        plan_revision_resolution_handler=fake_plan_revision_handler,
    )

    result = run_autonomous_graph_control_step(
        autonomous_state=_state(
            pending_input_type="plan_revision",
            last_stage_result="plan_revision_pending_input",
        ),
        stages_started=1,
        max_stages=3,
        task_directory=tmp_path,
        action_handlers=handlers,
    )

    assert result.loop_directive == "break"
    assert result.autonomous_state.status == "blocked"
    assert (
        result.autonomous_state.last_stage_result
        == "plan_revision_resolution_invalid"
    )


def test_completion_handler_can_continue_to_repair_development(
    tmp_path: Path,
) -> None:
    """A repaired PLAN may hand control directly back to Development."""

    def fake_completion_audit_handler(
        **kwargs: object,
    ) -> tuple[
        AutonomousState,
        object,
    ]:
        input_state = (
            kwargs["state"]
        )

        assert isinstance(
            input_state,
            AutonomousState,
        )

        updated_state = (
            input_state.model_copy(
                deep=True
            )
        )

        updated_state.status = "paused"
        updated_state.handoff_ready = True
        updated_state.last_stage_result = (
            "stage_complete"
        )
        updated_state.current_plan_stage_id = (
            None
        )
        updated_state.current_plan_stage_title = (
            None
        )

        return updated_state, None

    handlers = (
        create_autonomous_runtime_action_handlers(
            task_directory=tmp_path,
            repository_path=(
                tmp_path
                / "repository"
            ),
            completion_audit_handler=(
                fake_completion_audit_handler
            ),
            claude_executable="fake-claude",
            max_turns=7,
            human_wait_minutes=11,
        )
    )

    input_state = _state(
        task_id="repair-development",
        status="paused",
        plan_required=True,
        handoff_ready=False,
        last_stage_result=(
            "plan_exhausted"
        ),
    )

    result = (
        run_autonomous_graph_control_step(
            autonomous_state=input_state,
            stages_started=2,
            max_stages=5,
            task_directory=tmp_path,
            action_handlers=handlers,
        )
    )

    assert (
        result.next_action
        == "run_completion_audit"
    )

    assert (
        result.loop_directive
        == "continue"
    )

    assert (
        result.autonomous_state
        .status
        == "paused"
    )

    assert (
        result.autonomous_state
        .handoff_ready
        is True
    )

    assert (
        result.autonomous_state
        .last_stage_result
        == "stage_complete"
    )


@pytest.mark.parametrize(
    "last_stage_result",
    [
        None,
        "task_complete_pending_input",
    ],
)
def test_completion_handler_does_not_continue_non_repair_handoff(
    tmp_path: Path,
    last_stage_result: str | None,
) -> None:
    """Only the standard repair stage_complete handoff continues here."""

    def fake_completion_audit_handler(
        **kwargs: object,
    ) -> tuple[
        AutonomousState,
        object,
    ]:
        input_state = (
            kwargs["state"]
        )

        assert isinstance(
            input_state,
            AutonomousState,
        )

        updated_state = (
            input_state.model_copy(
                deep=True
            )
        )

        updated_state.status = "paused"
        updated_state.handoff_ready = True
        updated_state.last_stage_result = (
            last_stage_result
        )

        return updated_state, None

    handlers = (
        create_autonomous_runtime_action_handlers(
            task_directory=tmp_path,
            repository_path=(
                tmp_path
                / "repository"
            ),
            completion_audit_handler=(
                fake_completion_audit_handler
            ),
            claude_executable="fake-claude",
            max_turns=7,
            human_wait_minutes=11,
        )
    )

    input_state = _state(
        task_id="non-repair-handoff",
        status="paused",
        plan_required=True,
        handoff_ready=False,
        last_stage_result=(
            "plan_exhausted"
        ),
    )

    result = (
        run_autonomous_graph_control_step(
            autonomous_state=input_state,
            stages_started=2,
            max_stages=5,
            task_directory=tmp_path,
            action_handlers=handlers,
        )
    )

    assert (
        result.next_action
        == "run_completion_audit"
    )

    assert (
        result.loop_directive
        == "break"
    )


def test_requirement_verification_waiting_is_dedicated(
    tmp_path: Path,
) -> None:
    from long_agent_orchestrator.human_verification_runtime import (
        HumanVerificationWaitingResult,
    )

    def forbidden_stage_handler(
        **_: object,
    ) -> WaitingInputResult:
        raise AssertionError(
            "Development human-input runtime "
            "must not receive requirement verification"
        )

    calls: list[
        dict[str, object]
    ] = []

    def human_handler(
        **kwargs: object,
    ) -> HumanVerificationWaitingResult:
        calls.append(
            kwargs
        )
        return (
            HumanVerificationWaitingResult(
                action="waiting"
            )
        )

    handlers = (
        create_autonomous_runtime_action_handlers(
            task_directory=tmp_path,
            repository_path=(
                tmp_path / "repository"
            ),
            waiting_input_handler=(
                forbidden_stage_handler
            ),
            human_verification_waiting_handler=(
                human_handler
            ),
        )
    )

    result = (
        run_autonomous_graph_control_step(
            autonomous_state=_state(
                pending_input_type=(
                    "requirement_verification"
                ),
                pending_human_verification_cycle=7,
                last_stage_result=(
                    "human_verification_pending_input"
                ),
            ),
            stages_started=1,
            max_stages=3,
            task_directory=tmp_path,
            action_handlers=handlers,
        )
    )

    assert result.loop_directive == "break"
    assert (
        result.autonomous_state.status
        == "waiting_input"
    )

    assert calls == [
        {
            "task_directory": tmp_path,
            "task_id": (
                "waiting-input-graph-task"
            ),
            "audit_cycle": 7,
        }
    ]


def test_requirement_verification_without_cycle_blocks(
    tmp_path: Path,
) -> None:
    saved_states: list[
        AutonomousState
    ] = []

    def fake_save_state(
        state: AutonomousState,
        task_directory: Path,
    ) -> Path:
        saved_states.append(
            state.model_copy(
                deep=True
            )
        )
        return (
            task_directory
            / "autonomous-state.json"
        )

    handlers = (
        create_autonomous_runtime_action_handlers(
            task_directory=tmp_path,
            repository_path=(
                tmp_path / "repository"
            ),
            save_state_handler=(
                fake_save_state
            ),
        )
    )

    result = (
        run_autonomous_graph_control_step(
            autonomous_state=_state(
                pending_input_type=(
                    "requirement_verification"
                ),
                pending_human_verification_cycle=None,
                last_stage_result=(
                    "human_verification_pending_input"
                ),
            ),
            stages_started=1,
            max_stages=3,
            task_directory=tmp_path,
            action_handlers=handlers,
        )
    )

    assert result.loop_directive == "break"
    assert (
        result.autonomous_state.status
        == "blocked"
    )
    assert (
        "no exact audit cycle"
        in (
            result.autonomous_state
            .last_error
            or ""
        )
    )
    assert len(saved_states) == 1


def test_resolved_requirement_verification_returns_to_gate(
    tmp_path: Path,
) -> None:
    from long_agent_orchestrator.human_verification_runtime import (
        HumanVerificationWaitingResult,
    )

    saved_states: list[
        AutonomousState
    ] = []

    def human_handler(
        **_: object,
    ) -> HumanVerificationWaitingResult:
        return (
            HumanVerificationWaitingResult(
                action="resolved"
            )
        )

    def fake_save_state(
        state: AutonomousState,
        task_directory: Path,
    ) -> Path:
        saved_states.append(
            state.model_copy(
                deep=True
            )
        )
        return (
            task_directory
            / "autonomous-state.json"
        )

    handlers = (
        create_autonomous_runtime_action_handlers(
            task_directory=tmp_path,
            repository_path=(
                tmp_path / "repository"
            ),
            human_verification_waiting_handler=(
                human_handler
            ),
            save_state_handler=(
                fake_save_state
            ),
        )
    )

    result = (
        run_autonomous_graph_control_step(
            autonomous_state=_state(
                pending_input_type=(
                    "requirement_verification"
                ),
                pending_human_verification_cycle=4,
                last_stage_result=(
                    "human_verification_pending_input"
                ),
            ),
            stages_started=3,
            max_stages=3,
            task_directory=tmp_path,
            action_handlers=handlers,
        )
    )

    assert result.loop_directive == "continue"

    state = result.autonomous_state

    assert state.status == "paused"
    assert state.handoff_ready is False

    assert (
        state.last_stage_result
        == "plan_exhausted"
    )

    assert (
        state.pending_input_type
        == "stage_decision"
    )

    assert (
        state.pending_human_verification_cycle
        is None
    )

    assert (
        state.last_decision_source
        == "human"
    )

    assert len(saved_states) == 1


def test_controller_completed_state_is_persisted_at_graph_boundary(
    tmp_path: Path,
) -> None:
    saved_states: list[
        AutonomousState
    ] = []

    def completion_handler(
        **kwargs: object,
    ) -> tuple[
        AutonomousState,
        object,
    ]:
        input_state = kwargs[
            "state"
        ]

        assert isinstance(
            input_state,
            AutonomousState,
        )

        completed = (
            input_state.model_copy(
                deep=True
            )
        )

        completed.status = "completed"
        completed.handoff_ready = True
        completed.last_stage_result = (
            "task_complete"
        )

        return completed, None

    def fake_save_state(
        state: AutonomousState,
        task_directory: Path,
    ) -> Path:
        saved_states.append(
            state.model_copy(
                deep=True
            )
        )

        return (
            task_directory
            / "autonomous-state.json"
        )

    handlers = (
        create_autonomous_runtime_action_handlers(
            task_directory=tmp_path,
            repository_path=(
                tmp_path / "repository"
            ),
            completion_audit_handler=(
                completion_handler
            ),
            claude_executable=(
                "fake-claude"
            ),
            max_turns=7,
            save_state_handler=(
                fake_save_state
            ),
        )
    )

    result = (
        run_autonomous_graph_control_step(
            autonomous_state=_state(
                status="paused",
                plan_required=True,
                last_stage_result=(
                    "plan_exhausted"
                ),
            ),
            stages_started=1,
            max_stages=3,
            task_directory=tmp_path,
            action_handlers=handlers,
        )
    )

    assert result.loop_directive == "break"

    assert (
        result.autonomous_state.status
        == "completed"
    )

    assert (
        result.autonomous_state.last_stage_result
        == "task_complete"
    )

    assert len(saved_states) == 1

    assert (
        saved_states[0].status
        == "completed"
    )
