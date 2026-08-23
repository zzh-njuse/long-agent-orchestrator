"""Tests for Task Audit completion-runtime decision adaptation."""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace
from typing import cast

import pytest

import long_agent_orchestrator.task_audit_completion_runtime as runtime
from long_agent_orchestrator.autonomous_runtime import (
    AutonomousInvocationContext,
)
from long_agent_orchestrator.autonomous_state import (
    AutonomousState,
    load_autonomous_state,
)
from long_agent_orchestrator.repair_request import (
    RepairRequestDocument,
)
from long_agent_orchestrator.repair_runtime_service import (
    RepairRuntimeRunResult,
    RepairRuntimeService,
)
from long_agent_orchestrator.task_audit_completion_runtime import (
    TaskAuditCompletionRuntimeContextError,
    TaskAuditCompletionRuntimeService,
)
from long_agent_orchestrator.task_audit_coordinator import (
    TaskAuditCoordinator,
    TaskAuditCoordinatorRunResult,
)
from long_agent_orchestrator.task_audit_runtime_decision import (
    TaskAuditRuntimeAction,
    TaskAuditRuntimeDecision,
)


def _state(
    repository_path: Path,
) -> AutonomousState:
    return AutonomousState(
        task_id="task-1",
        repository_path=str(
            repository_path
        ),
        task_description=(
            "task audit completion runtime test"
        ),
        base_commit="deadbeef",
        status="paused",
        plan_required=True,
        handoff_ready=False,
        last_stage_result=(
            "plan_exhausted"
        ),
    )


def _decision(
    action: str,
) -> TaskAuditRuntimeDecision:
    blocking = (
        ("REQ-001",)
        if action
        == "repair_required"
        else ()
    )

    pending = (
        ("REQ-002",)
        if action
        == "human_required"
        else ()
    )

    return TaskAuditRuntimeDecision(
        action=cast(
            TaskAuditRuntimeAction,
            action,
        ),
        task_id="task-1",
        audit_cycle=1,
        requirement_revision_id=(
            "REQREV-000001"
        ),
        project_snapshot_id=(
            "SNAP-000001"
        ),
        blocking_requirement_ids=(
            blocking
        ),
        pending_requirement_ids=(
            pending
        ),
    )


class _FakeCoordinator:
    def __init__(
        self,
        *,
        runtime_context: (
            AutonomousInvocationContext
        ),
        result: (
            TaskAuditCoordinatorRunResult
        ),
        events: list[str],
    ) -> None:
        self.runtime = (
            runtime_context
        )
        self.result = result
        self.events = events
        self.calls: list[
            tuple[int, int]
        ] = []

    def run(
        self,
        *,
        state: AutonomousState,
        model_max_turns: int,
        phase_b_max_interactions: int,
    ) -> TaskAuditCoordinatorRunResult:
        self.events.append(
            "coordinator"
        )

        self.calls.append(
            (
                model_max_turns,
                phase_b_max_interactions,
            )
        )

        assert (
            self.result.state
            is state
        )

        return self.result


class _FakeRepairRuntime:
    def __init__(
        self,
        *,
        result: RepairRuntimeRunResult,
        events: list[str],
    ) -> None:
        self.result = result
        self.events = events
        self.calls: list[int] = []

    def run(
        self,
        *,
        state: AutonomousState,
        model_max_turns: int,
    ) -> RepairRuntimeRunResult:
        self.events.append(
            "repair_runtime"
        )

        self.calls.append(
            model_max_turns
        )

        assert (
            self.result.state
            is state
        )

        return self.result


def _coordinator_result(
    *,
    state: AutonomousState,
    legacy: bool,
    gate: object | None,
) -> TaskAuditCoordinatorRunResult:
    return cast(
        TaskAuditCoordinatorRunResult,
        SimpleNamespace(
            state=state,
            is_legacy=legacy,
            gate_decision=gate,
        ),
    )


def _repair_request() -> RepairRequestDocument:
    return cast(
        RepairRequestDocument,
        SimpleNamespace(
            repair_request_id=(
                "RRQ-000001"
            ),
            task_id="task-1",
        ),
    )


def _repair_result(
    *,
    state: AutonomousState,
    request: RepairRequestDocument,
    development_ready: bool = True,
) -> RepairRuntimeRunResult:
    return cast(
        RepairRuntimeRunResult,
        SimpleNamespace(
            state=state,
            development_ready=(
                development_ready
            ),
            orchestration=(
                SimpleNamespace(
                    repair_request=request
                )
            ),
        ),
    )


def _service(
    *,
    tmp_path: Path,
    state: AutonomousState,
    coordinator_result: (
        TaskAuditCoordinatorRunResult
    ),
    repair_result: RepairRuntimeRunResult,
    events: list[str],
) -> tuple[
    TaskAuditCompletionRuntimeService,
    _FakeCoordinator,
    _FakeRepairRuntime,
]:
    runtime_context = (
        AutonomousInvocationContext(
            task_directory=(
                tmp_path
                / "task"
            ),
            repository_path=(
                tmp_path
                / "repo"
            ),
            claude_executable=(
                "fake-claude"
            ),
        )
    )

    fake_coordinator = (
        _FakeCoordinator(
            runtime_context=(
                runtime_context
            ),
            result=(
                coordinator_result
            ),
            events=events,
        )
    )

    fake_repair = (
        _FakeRepairRuntime(
            result=repair_result,
            events=events,
        )
    )

    service = (
        TaskAuditCompletionRuntimeService(
            coordinator=cast(
                TaskAuditCoordinator,
                fake_coordinator,
            ),
            repair_runtime=cast(
                RepairRuntimeService,
                fake_repair,
            ),
        )
    )

    return (
        service,
        fake_coordinator,
        fake_repair,
    )


def test_legacy_returns_without_runtime_decision_or_repair(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    repository = (
        tmp_path
        / "repo"
    )

    state = _state(
        repository
    )

    events: list[str] = []

    coordinator_result = (
        _coordinator_result(
            state=state,
            legacy=True,
            gate=None,
        )
    )

    request = _repair_request()

    service, coordinator, repair = (
        _service(
            tmp_path=tmp_path,
            state=state,
            coordinator_result=(
                coordinator_result
            ),
            repair_result=(
                _repair_result(
                    state=state,
                    request=request,
                )
            ),
            events=events,
        )
    )

    def fail_decision(
        _gate: object,
    ) -> TaskAuditRuntimeDecision:
        raise AssertionError(
            "legacy path must not "
            "translate a gate"
        )

    def fail_request(
        **_kwargs: object,
    ) -> RepairRequestDocument:
        raise AssertionError(
            "legacy path must not "
            "create repair request"
        )

    monkeypatch.setattr(
        runtime,
        "decide_task_audit_runtime",
        fail_decision,
    )

    monkeypatch.setattr(
        runtime,
        "create_repair_request",
        fail_request,
    )

    result = service.run(
        state=state,
        model_max_turns=7,
        phase_b_max_interactions=6,
    )

    assert result.is_legacy is True
    assert result.repair_routed is False
    assert result.state is state
    assert result.decision is None
    assert result.repair_request is None
    assert result.repair_runtime is None

    assert coordinator.calls == [
        (
            7,
            6,
        )
    ]

    assert repair.calls == []

    assert events == [
        "coordinator",
    ]


def test_repair_decision_creates_request_before_repair_runtime(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    repository = (
        tmp_path
        / "repo"
    )

    state = _state(
        repository
    )

    events: list[str] = []

    gate = object()

    coordinator_result = (
        _coordinator_result(
            state=state,
            legacy=False,
            gate=gate,
        )
    )

    decision = _decision(
        "repair_required"
    )

    request = _repair_request()

    repair_result = (
        _repair_result(
            state=state,
            request=request,
        )
    )

    service, coordinator, repair = (
        _service(
            tmp_path=tmp_path,
            state=state,
            coordinator_result=(
                coordinator_result
            ),
            repair_result=(
                repair_result
            ),
            events=events,
        )
    )

    def decide(
        observed_gate: object,
    ) -> TaskAuditRuntimeDecision:
        events.append(
            "decision"
        )

        assert observed_gate is gate

        return decision

    def create_request(
        **kwargs: object,
    ) -> RepairRequestDocument:
        events.append(
            "repair_request"
        )

        assert (
            kwargs["decision"]
            is decision
        )

        assert (
            kwargs["task_directory"]
            == tmp_path
            / "task"
        )

        return request

    monkeypatch.setattr(
        runtime,
        "decide_task_audit_runtime",
        decide,
    )

    monkeypatch.setattr(
        runtime,
        "create_repair_request",
        create_request,
    )

    result = service.run(
        state=state,
        model_max_turns=9,
        phase_b_max_interactions=5,
    )

    assert result.is_legacy is False
    assert result.repair_routed is True
    assert result.state is state
    assert result.decision is decision
    assert (
        result.repair_request
        is request
    )
    assert (
        result.repair_runtime
        is repair_result
    )

    assert coordinator.calls == [
        (
            9,
            5,
        )
    ]

    assert repair.calls == [
        9,
    ]

    assert events == [
        "coordinator",
        "decision",
        "repair_request",
        "repair_runtime",
    ]




def test_vnext_without_gate_fails_closed(
    tmp_path: Path,
) -> None:
    repository = (
        tmp_path
        / "repo"
    )

    state = _state(
        repository
    )

    request = _repair_request()

    service, _, repair = (
        _service(
            tmp_path=tmp_path,
            state=state,
            coordinator_result=(
                _coordinator_result(
                    state=state,
                    legacy=False,
                    gate=None,
                )
            ),
            repair_result=(
                _repair_result(
                    state=state,
                    request=request,
                )
            ),
            events=[],
        )
    )

    with pytest.raises(
        TaskAuditCompletionRuntimeContextError,
        match=(
            "without a Verified Gate"
        ),
    ):
        service.run(
            state=state,
            model_max_turns=7,
            phase_b_max_interactions=6,
        )

    assert repair.calls == []


def test_repair_runtime_must_consume_exact_created_request(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    repository = (
        tmp_path
        / "repo"
    )

    state = _state(
        repository
    )

    gate = object()

    created_request = (
        _repair_request()
    )

    different_request = cast(
        RepairRequestDocument,
        SimpleNamespace(
            repair_request_id=(
                "RRQ-000002"
            ),
            task_id="task-1",
        ),
    )

    service, _, _ = (
        _service(
            tmp_path=tmp_path,
            state=state,
            coordinator_result=(
                _coordinator_result(
                    state=state,
                    legacy=False,
                    gate=gate,
                )
            ),
            repair_result=(
                _repair_result(
                    state=state,
                    request=(
                        different_request
                    ),
                )
            ),
            events=[],
        )
    )

    monkeypatch.setattr(
        runtime,
        "decide_task_audit_runtime",
        lambda _gate: (
            _decision(
                "repair_required"
            )
        ),
    )

    monkeypatch.setattr(
        runtime,
        "create_repair_request",
        lambda **_: (
            created_request
        ),
    )

    with pytest.raises(
        TaskAuditCompletionRuntimeContextError,
        match=(
            "did not consume the "
            "Repair Request"
        ),
    ):
        service.run(
            state=state,
            model_max_turns=7,
            phase_b_max_interactions=6,
        )


def test_development_progressed_replay_remains_valid_repair_result(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    repository = (
        tmp_path
        / "repo"
    )

    state = _state(
        repository
    )

    gate = object()

    request = _repair_request()

    repair_result = (
        _repair_result(
            state=state,
            request=request,
            development_ready=False,
        )
    )

    service, _, _ = (
        _service(
            tmp_path=tmp_path,
            state=state,
            coordinator_result=(
                _coordinator_result(
                    state=state,
                    legacy=False,
                    gate=gate,
                )
            ),
            repair_result=(
                repair_result
            ),
            events=[],
        )
    )

    monkeypatch.setattr(
        runtime,
        "decide_task_audit_runtime",
        lambda _gate: (
            _decision(
                "repair_required"
            )
        ),
    )

    monkeypatch.setattr(
        runtime,
        "create_repair_request",
        lambda **_: request,
    )

    result = service.run(
        state=state,
        model_max_turns=7,
        phase_b_max_interactions=6,
    )

    assert result.repair_routed is True
    assert (
        result.repair_runtime
        is repair_result
    )
    assert (
        result.repair_runtime
        .development_ready
        is False
    )


def test_human_required_creates_hvrq_and_enters_dedicated_waiting_state(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    repository = (
        tmp_path
        / "repo"
    )

    state = _state(
        repository
    )

    events: list[str] = []

    gate = object()

    request = _repair_request()

    service, _, repair = (
        _service(
            tmp_path=tmp_path,
            state=state,
            coordinator_result=(
                _coordinator_result(
                    state=state,
                    legacy=False,
                    gate=gate,
                )
            ),
            repair_result=(
                _repair_result(
                    state=state,
                    request=request,
                )
            ),
            events=events,
        )
    )

    decision = _decision(
        "human_required"
    )

    monkeypatch.setattr(
        runtime,
        "decide_task_audit_runtime",
        lambda observed_gate: (
            decision
            if observed_gate is gate
            else pytest.fail(
                "wrong gate"
            )
        ),
    )

    created_request = object()

    create_calls: list[
        dict[str, object]
    ] = []

    def create_hvrq(
        **kwargs: object,
    ) -> object:
        create_calls.append(
            kwargs
        )
        return created_request

    monkeypatch.setattr(
        runtime,
        "create_human_verification_request",
        create_hvrq,
    )

    result = service.run(
        state=state,
        model_max_turns=7,
        phase_b_max_interactions=6,
    )

    assert result.mode == "human"

    assert (
        result.human_verification_request
        is created_request
    )

    assert result.repair_request is None
    assert result.repair_runtime is None

    assert (
        result.state.status
        == "waiting_input"
    )

    assert (
        result.state.pending_input_type
        == "requirement_verification"
    )

    assert (
        result.state.pending_human_verification_cycle
        == decision.audit_cycle
    )

    assert (
        result.state.last_stage_result
        == "human_verification_pending_input"
    )

    assert (
        result.state.handoff_ready
        is False
    )

    assert result.state.failure_kind is None
    assert result.state.last_error is None

    assert create_calls == [
        {
            "task_directory": (
                tmp_path
                / "task"
            ),
            "decision": decision,
        }
    ]

    assert repair.calls == []


def test_complete_routes_through_controller_completion_authority(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    repository = (
        tmp_path
        / "repo"
    )

    state = _state(
        repository
    )

    events: list[str] = []

    gate = object()
    request = _repair_request()

    service, _, repair = (
        _service(
            tmp_path=tmp_path,
            state=state,
            coordinator_result=(
                _coordinator_result(
                    state=state,
                    legacy=False,
                    gate=gate,
                )
            ),
            repair_result=(
                _repair_result(
                    state=state,
                    request=request,
                )
            ),
            events=events,
        )
    )

    decision = _decision(
        "complete"
    )

    monkeypatch.setattr(
        runtime,
        "decide_task_audit_runtime",
        lambda observed_gate: (
            decision
            if observed_gate is gate
            else pytest.fail(
                "wrong gate"
            )
        ),
    )

    completed_state = (
        state.model_copy(
            deep=True
        )
    )
    completed_state.status = "completed"
    completed_state.handoff_ready = True
    completed_state.last_stage_result = (
        "task_complete"
    )

    calls: list[
        dict[str, object]
    ] = []

    def fake_complete(
        **kwargs: object,
    ) -> AutonomousState:
        calls.append(
            kwargs
        )
        return completed_state

    monkeypatch.setattr(
        runtime,
        "apply_task_completion_authority",
        fake_complete,
    )

    result = service.run(
        state=state,
        model_max_turns=7,
        phase_b_max_interactions=6,
    )

    assert result.mode == "complete"

    assert (
        result.state
        is completed_state
    )

    assert result.decision is decision
    assert result.repair_request is None
    assert result.repair_runtime is None

    assert (
        result.human_verification_request
        is None
    )

    assert calls == [
        {
            "task_directory": (
                tmp_path
                / "task"
            ),
            "state": state,
            "decision": decision,
        }
    ]

    assert repair.calls == []


def test_repair_planning_protocol_failure_records_typed_provenance(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    repository = tmp_path / "repo"
    task_directory = tmp_path / "task"
    repository.mkdir()
    task_directory.mkdir()

    state = _state(repository)
    gate = object()
    events: list[str] = []

    runtime_context = AutonomousInvocationContext(
        task_directory=task_directory,
        repository_path=repository,
        claude_executable="fake-claude",
    )
    coordinator = _FakeCoordinator(
        runtime_context=runtime_context,
        result=_coordinator_result(
            state=state,
            legacy=False,
            gate=gate,
        ),
        events=events,
    )

    class ProtocolInvalidRepairRuntime:
        def __init__(self) -> None:
            self.calls: list[int] = []

        def run(
            self,
            *,
            state: AutonomousState,
            model_max_turns: int,
        ) -> RepairRuntimeRunResult:
            assert state is not None
            events.append("repair_runtime")
            self.calls.append(model_max_turns)
            raise runtime.RepairPlanningProtocolError(
                "candidate schema mismatch"
            )

    repair = ProtocolInvalidRepairRuntime()
    service = TaskAuditCompletionRuntimeService(
        coordinator=cast(
            TaskAuditCoordinator,
            coordinator,
        ),
        repair_runtime=cast(
            RepairRuntimeService,
            repair,
        ),
    )

    decision = _decision("repair_required")
    monkeypatch.setattr(
        runtime,
        "decide_task_audit_runtime",
        lambda observed_gate: (
            decision
            if observed_gate is gate
            else pytest.fail("wrong gate")
        ),
    )

    request = _repair_request()
    monkeypatch.setattr(
        runtime,
        "create_repair_request",
        lambda **_kwargs: request,
    )

    result = service.run(
        state=state,
        model_max_turns=7,
        phase_b_max_interactions=6,
    )

    assert result.mode == "human_required"
    assert result.state.status == "human_required"
    assert result.state.human_required_reason == "development_blocked"
    assert "protocol-invalid" in (
        result.state.human_required_detail or ""
    )
    assert "candidate schema mismatch" in (
        result.state.human_required_detail or ""
    )
    assert repair.calls == [7]
    assert events == ["coordinator", "repair_runtime"]

    provenance = result.state.failure_signal_provenance
    assert provenance is not None
    assert provenance.signal == "development_blocked"
    assert provenance.producer_domain == "repair_planning"
    assert provenance.cause == "repair_planning_protocol_invalid"
    assert provenance.stage_id is None

    reloaded = load_autonomous_state(task_directory)
    assert reloaded is not None
    assert reloaded.failure_signal_provenance == provenance
