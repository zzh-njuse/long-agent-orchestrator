"""Phase 2 cross-module tests: bounded autonomy + structured human escalation.

Covers the mandated scenarios:

- TEST 1  repair hard limit (max_audit_repair_rounds)
- TEST 2  resume cannot reset / raise the repair budget
- TEST 3  budget isolation (stage retry / API retry / protocol retry /
          environment recovery do not consume repair_round)
- TEST 4  protocol retry succeeds without consuming repair_round
- TEST 5  protocol retry exhausts -> HUMAN_REQUIRED(audit_protocol_failed)
- TEST 6  PhaseBInteractionLimitError -> HUMAN_REQUIRED(audit_protocol_failed)
- TEST 7  Requirement Verification stays waiting_input, never HUMAN_REQUIRED
- TEST 8  HUMAN_REQUIRED persistence + graph control step stop
- TEST 9  status rendering (text + JSON) shows the structured reason
- TEST 10 legacy compatibility
"""

from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace
from typing import Any, cast

import pytest

import long_agent_orchestrator.repair_request as repair_request_module
import long_agent_orchestrator.task_audit_coordinator as coordinator_module
from long_agent_orchestrator import (
    task_audit_completion_runtime as completion_runtime_module,
)
from long_agent_orchestrator.audit_protocol_budget import (
    AuditProtocolBudgetExhaustedError,
    load_protocol_correction_record,
)
from long_agent_orchestrator.autonomous_graph_store import (
    run_autonomous_graph_control_step,
)
from long_agent_orchestrator.autonomous_runtime import (
    AutonomousInvocationContext,
)
from long_agent_orchestrator.autonomous_state import (
    DEFAULT_MAX_AUDIT_REPAIR_ROUNDS,
    AutonomousState,
    load_autonomous_state,
    save_autonomous_state,
)
from long_agent_orchestrator.budget import BudgetUsage
from long_agent_orchestrator.cli import (
    _print_autonomous_outcome,
    _task_directory,
    build_parser,
    main,
)
from long_agent_orchestrator.human_required_escalation import (
    HumanRequiredEscalationError,
    enter_human_required,
    escalate_verification_environment_unavailable,
)
from long_agent_orchestrator.phase_a_planning_service import (
    PhaseAPlanningProtocolError,
    PhaseAPlanningService,
    phase_a_workspace_path,
)
from long_agent_orchestrator.phase_b_final_verdict_service import (
    PhaseBFinalVerdictProtocolError,
    PhaseBFinalVerdictService,
)
from long_agent_orchestrator.phase_b_orchestration_service import (
    PhaseBInteractionLimitError,
    PhaseBOrchestrationService,
)
from long_agent_orchestrator.repair_budget import (
    current_repair_round,
    repair_budget_exhausted,
)
from long_agent_orchestrator.repair_request import (
    create_repair_request,
    list_repair_requests,
)
from long_agent_orchestrator.repair_runtime_service import (
    RepairRuntimeRunResult,
    RepairRuntimeService,
)
from long_agent_orchestrator.stage_runner import (
    StageResult,
    update_state_after_stage,
)
from long_agent_orchestrator.task_audit_completion_runtime import (
    TaskAuditCompletionRuntimeService,
)
from long_agent_orchestrator.task_audit_coordinator import (
    TaskAuditCoordinator,
    TaskAuditCoordinatorRunResult,
)
from long_agent_orchestrator.verified_gate import (
    VerifiedGateDecision,
)

# ──────────────────────────────────────────────────────────────────
# Shared factories / fakes
# ──────────────────────────────────────────────────────────────────


def _state(
    tmp_path: Path,
    *,
    max_rounds: int = 2,
    status: str = "paused",
) -> AutonomousState:
    return AutonomousState(
        task_id="task-1",
        repository_path=str(tmp_path / "repo"),
        task_description="bounded autonomy test",
        base_commit="deadbeef",
        status=cast(Any, status),
        plan_required=True,
        handoff_ready=False,
        last_stage_result="plan_exhausted",
        max_audit_repair_rounds=max_rounds,
    )


def _gate(
    *,
    status: str,
    audit_cycle: int,
    blockers: tuple[str, ...] = (),
    pending: tuple[str, ...] = (),
) -> VerifiedGateDecision:
    return VerifiedGateDecision(
        status=cast(Any, status),
        task_id="task-1",
        audit_cycle=audit_cycle,
        requirement_revision_id="REQREV-000001",
        project_snapshot_id="SNAP-000001",
        blocking_requirement_ids=blockers,
        pending_requirement_ids=pending,
    )


class _FakeCoordinator:
    """Returns scripted Verified Gates or raises scripted failures."""

    def __init__(
        self,
        *,
        runtime_context: AutonomousInvocationContext,
        gates: list[VerifiedGateDecision] | None = None,
        exc: Exception | None = None,
        legacy: bool = False,
    ) -> None:
        self.runtime = runtime_context
        self.gates = list(gates or [])
        self.exc = exc
        self.legacy = legacy
        self.calls = 0

    def run(
        self,
        *,
        state: AutonomousState,
        model_max_turns: int,
        phase_b_max_interactions: int,
    ) -> TaskAuditCoordinatorRunResult:
        self.calls += 1

        if self.exc is not None:
            raise self.exc

        result_state = state

        if self.legacy:
            return cast(
                TaskAuditCoordinatorRunResult,
                SimpleNamespace(
                    state=result_state,
                    is_legacy=True,
                    gate_decision=None,
                ),
            )

        gate = self.gates.pop(0)

        return cast(
            TaskAuditCoordinatorRunResult,
            SimpleNamespace(
                state=result_state,
                is_legacy=False,
                gate_decision=gate,
            ),
        )


class _FakeRepairRuntime:
    """Consumes the latest durable Repair Request like the real runtime."""

    def __init__(
        self,
        *,
        task_directory: Path,
        events: list[str],
    ) -> None:
        self.task_directory = task_directory
        self.events = events
        self.calls = 0

    def run(
        self,
        *,
        state: AutonomousState,
        model_max_turns: int,
    ) -> RepairRuntimeRunResult:
        self.calls += 1
        self.events.append("repair_runtime")

        requests = list_repair_requests(
            task_directory=self.task_directory,
            expected_task_id=state.task_id,
        )

        assert requests, "repair runtime called without a repair request"

        return cast(
            RepairRuntimeRunResult,
            SimpleNamespace(
                state=state,
                orchestration=SimpleNamespace(
                    repair_request=requests[-1],
                ),
            ),
        )


def _runtime_context(tmp_path: Path) -> AutonomousInvocationContext:
    return AutonomousInvocationContext(
        task_directory=tmp_path / "task",
        repository_path=tmp_path / "repo",
        claude_executable="fake-claude",
    )


def _service(
    tmp_path: Path,
    *,
    coordinator: _FakeCoordinator,
    events: list[str],
) -> TaskAuditCompletionRuntimeService:
    return TaskAuditCompletionRuntimeService(
        coordinator=cast(
            TaskAuditCoordinator,
            coordinator,
        ),
        repair_runtime=cast(
            RepairRuntimeService,
            _FakeRepairRuntime(
                task_directory=tmp_path / "task",
                events=events,
            ),
        ),
    )


def _install_repair_request_context(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    *,
    context: dict[str, int],
) -> None:
    """Make create_repair_request valid against a scripted audit cycle.

    ``context["audit_cycle"]`` is read live so each scripted audit round
    sees matching Requirement State / Audit Result identities.
    """

    task = tmp_path / "task"
    task.mkdir(parents=True, exist_ok=True)

    result_entry = SimpleNamespace(
        automated_verdict="confirmed_gap",
        check_ids=("CHK-000001",),
        evidence_ids=("EVID-000001",),
    )

    def fake_load_audit_result(**_: object) -> object:
        return SimpleNamespace(
            requirement_revision_id="REQREV-000001",
            project_snapshot_id="SNAP-000001",
            requirements={"REQ-001": result_entry},
        )

    def fake_load_requirement_state(**_: object) -> object:
        return SimpleNamespace(
            requirement_revision_id="REQREV-000001",
            project_snapshot_id="SNAP-000001",
            audit_cycle=context["audit_cycle"],
            requirements={
                "REQ-001": SimpleNamespace(
                    automated_status="confirmed_gap",
                    human_status="not_required",
                ),
            },
        )

    monkeypatch.setattr(
        repair_request_module,
        "load_audit_result",
        fake_load_audit_result,
    )
    monkeypatch.setattr(
        repair_request_module,
        "load_requirement_state",
        fake_load_requirement_state,
    )
    monkeypatch.setattr(
        repair_request_module,
        "required_blocking_requirement_ids",
        lambda _requirement_state: ("REQ-001",),
    )
    monkeypatch.setattr(
        repair_request_module,
        "audit_result_path",
        lambda *_args, **kwargs: (
            task
            / "audit"
            / f"cycle-{kwargs['audit_cycle']:03d}"
            / "audit-result.json"
        ),
    )


# ──────────────────────────────────────────────────────────────────
# TEST 1 — repair hard limit
# ──────────────────────────────────────────────────────────────────


def test_repair_hard_limit_escalates_to_human_required(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    task = tmp_path / "task"
    task.mkdir(parents=True, exist_ok=True)

    context = {"audit_cycle": 1}
    _install_repair_request_context(
        monkeypatch,
        tmp_path,
        context=context,
    )

    gates = [
        _gate(status="blocked", audit_cycle=1, blockers=("REQ-001",)),
        _gate(status="blocked", audit_cycle=2, blockers=("REQ-001",)),
        _gate(status="blocked", audit_cycle=3, blockers=("REQ-001",)),
    ]

    coordinator = _FakeCoordinator(
        runtime_context=_runtime_context(tmp_path),
        gates=gates,
    )

    events: list[str] = []
    service = _service(
        tmp_path,
        coordinator=coordinator,
        events=events,
    )

    state = _state(tmp_path, max_rounds=2)

    # Audit 1 blocked -> Repair 1
    context["audit_cycle"] = 1
    result_1 = service.run(
        state=state,
        model_max_turns=5,
        phase_b_max_interactions=2,
    )
    assert result_1.mode == "repair"
    assert result_1.repair_request is not None
    assert result_1.repair_request.repair_round == 1

    # Audit 2 blocked -> Repair 2
    context["audit_cycle"] = 2
    result_2 = service.run(
        state=state,
        model_max_turns=5,
        phase_b_max_interactions=2,
    )
    assert result_2.mode == "repair"
    assert result_2.repair_request is not None
    assert result_2.repair_request.repair_round == 2

    # Audit 3 still blocked -> HUMAN_REQUIRED, no Repair 3.
    context["audit_cycle"] = 3
    result_3 = service.run(
        state=state,
        model_max_turns=5,
        phase_b_max_interactions=2,
    )

    assert result_3.mode == "human_required"
    assert result_3.is_human_required
    assert result_3.repair_request is None
    assert result_3.repair_runtime is None

    escalated = result_3.state
    assert escalated.status == "human_required"
    assert escalated.human_required_reason == "repair_limit_reached"
    assert escalated.human_required_detail is not None
    assert "repair" in escalated.human_required_detail
    assert escalated.handoff_ready is False
    assert escalated is not state

    # Repair 3 was never created: exactly two durable repair requests.
    requests = list_repair_requests(
        task_directory=task,
        expected_task_id="task-1",
    )
    assert [request.repair_round for request in requests] == [1, 2]
    assert not (task / "audit" / "repair-requests" / "RRQ-000003").exists()

    # The repair runtime was never invoked for audit cycle 3.
    assert events.count("repair_runtime") == 2

    # Durable state: the escalation persisted autonomously.
    reloaded = load_autonomous_state(task)
    assert reloaded is not None
    assert reloaded.status == "human_required"
    assert reloaded.human_required_reason == "repair_limit_reached"
    assert reloaded.max_audit_repair_rounds == 2

    # Budget view is consistent after reload.
    assert repair_budget_exhausted(
        task_directory=task,
        expected_task_id="task-1",
        max_audit_repair_rounds=(
            reloaded.max_audit_repair_rounds
        ),
    )


# ──────────────────────────────────────────────────────────────────
# TEST 2 — resume cannot reset or raise the repair budget
# ──────────────────────────────────────────────────────────────────


def test_resume_cannot_raise_persisted_repair_budget(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    task = tmp_path / "task"
    task.mkdir(parents=True, exist_ok=True)

    context = {"audit_cycle": 1}
    _install_repair_request_context(
        monkeypatch,
        tmp_path,
        context=context,
    )

    state = _state(tmp_path, max_rounds=2)
    save_autonomous_state(state, task)

    coordinator = _FakeCoordinator(
        runtime_context=_runtime_context(tmp_path),
        gates=[
            _gate(
                status="blocked",
                audit_cycle=1,
                blockers=("REQ-001",),
            ),
            _gate(
                status="blocked",
                audit_cycle=2,
                blockers=("REQ-001",),
            ),
            _gate(
                status="blocked",
                audit_cycle=3,
                blockers=("REQ-001",),
            ),
        ],
    )

    events: list[str] = []
    service = _service(
        tmp_path,
        coordinator=coordinator,
        events=events,
    )

    # Round 1 consumed, then the process exits.
    context["audit_cycle"] = 1
    service.run(
        state=state,
        model_max_turns=5,
        phase_b_max_interactions=2,
    )

    assert current_repair_round(
        task_directory=task,
        expected_task_id="task-1",
    ) == 1

    # Simulate a new CLI invocation: the durable state is reloaded from
    # disk. The persisted budget must remain exactly what autonomous-start
    # recorded; there is no resume surface that could raise it.
    reloaded = load_autonomous_state(task)
    assert reloaded is not None
    assert reloaded.max_audit_repair_rounds == 2

    # Continue the loop with the reloaded state: round 2 allowed, audit 3
    # escalates. A hypothetical larger CLI value cannot change this.
    context["audit_cycle"] = 2
    service.run(
        state=reloaded,
        model_max_turns=5,
        phase_b_max_interactions=2,
    )

    context["audit_cycle"] = 3
    result = service.run(
        state=reloaded,
        model_max_turns=5,
        phase_b_max_interactions=2,
    )

    assert result.mode == "human_required"
    assert result.state.human_required_reason == "repair_limit_reached"

    final = load_autonomous_state(task)
    assert final is not None
    assert final.max_audit_repair_rounds == 2
    assert final.status == "human_required"


def test_autonomous_resume_rejects_human_required(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    state_root = tmp_path / "state"
    task = _task_directory(state_root, "task-1")
    task.mkdir(parents=True, exist_ok=True)

    state = _state(tmp_path, max_rounds=2)
    state = enter_human_required(
        state,
        reason="repair_limit_reached",
        detail="budget exhausted",
    )
    save_autonomous_state(state, task)

    exit_code = main(
        [
            "autonomous-resume",
            "--task-id",
            "task-1",
            "--state-root",
            str(state_root),
        ]
    )

    captured = capsys.readouterr()

    # HUMAN_REQUIRED fail-closed exit code is 3 (distinct from blocked=2
    # and waiting_input=1), identical to _autonomous_exit_code and to the
    # continuous graph stop semantics.
    assert exit_code == 3
    assert "human_required" in captured.err
    assert "repair_limit_reached" in captured.err

    # The escalation state must be untouched.
    reloaded = load_autonomous_state(task)
    assert reloaded is not None
    assert reloaded.status == "human_required"
    assert reloaded.human_required_reason == "repair_limit_reached"


def test_resume_parser_has_no_repair_budget_flag() -> None:
    parser = build_parser()

    arguments = parser.parse_args(
        [
            "autonomous-resume",
            "--task-id",
            "task-1",
            "--state-root",
            "/tmp/state",
        ]
    )

    assert not hasattr(arguments, "max_audit_repair_rounds")


# ──────────────────────────────────────────────────────────────────
# TEST 3 — budget isolation
# ──────────────────────────────────────────────────────────────────


def test_non_repair_events_do_not_consume_repair_round(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    task = tmp_path / "task"
    task.mkdir(parents=True, exist_ok=True)

    context = {"audit_cycle": 1}
    _install_repair_request_context(
        monkeypatch,
        tmp_path,
        context=context,
    )

    create_repair_request(
        task_directory=task,
        decision=cast(
            Any,
            SimpleNamespace(
                action="repair_required",
                task_id="task-1",
                audit_cycle=1,
                requirement_revision_id="REQREV-000001",
                project_snapshot_id="SNAP-000001",
                blocking_requirement_ids=("REQ-001",),
                pending_requirement_ids=(),
            ),
        ),
    )

    def consumed() -> int:
        return current_repair_round(
            task_directory=task,
            expected_task_id="task-1",
        )

    assert consumed() == 1

    state = _state(tmp_path)

    # Stage-local retry (failed stage attempts) does not consume a round.
    for _ in range(2):
        update_state_after_stage(
            state,
            stage_result=StageResult("stage_result_invalid"),
            session_id=None,
            is_new_session=False,
            budget_usage=BudgetUsage(),
            log_path=None,
            result_text="",
            failure_kind=None,
            last_error=None,
        )
    assert consumed() == 1

    # API retry bookkeeping does not consume a round.
    state.last_call_retry_count = 3
    state.last_call_retry_exhausted = True
    assert consumed() == 1

    # Auditor protocol correction retries do not consume a round.
    from long_agent_orchestrator.audit_protocol_budget import (
        record_audit_result_protocol_correction,
        record_phase_a_protocol_correction,
    )

    cycle_directory = task / "audit" / "cycle-001"
    cycle_directory.mkdir(parents=True, exist_ok=True)

    record_phase_a_protocol_correction(
        task,
        audit_cycle=1,
        expected_task_id="task-1",
    )
    record_audit_result_protocol_correction(
        task,
        audit_cycle=1,
        expected_task_id="task-1",
    )
    assert consumed() == 1

    # Environment / execution recovery does not consume a round.
    state.recovery_required = True
    state.recovery_attempt_count += 2
    assert consumed() == 1

    # Human verification waiting does not consume a round.
    state.status = "waiting_input"
    state.pending_input_type = "requirement_verification"
    state.pending_human_verification_cycle = 1
    assert consumed() == 1


# ──────────────────────────────────────────────────────────────────
# Coordinator harness for protocol-budget tests (TEST 4 / TEST 5)
# ──────────────────────────────────────────────────────────────────


class _SequencedPhaseA:
    def __init__(self, outcomes: list[Exception | str]) -> None:
        self.outcomes = list(outcomes)
        self.feedback: list[str | None] = []

    def run(
        self,
        *,
        state: AutonomousState,
        audit_cycle: int,
        max_turns: int,
        protocol_correction_feedback: str | None = None,
    ) -> object:
        self.feedback.append(protocol_correction_feedback)

        outcome = self.outcomes.pop(0)

        if isinstance(outcome, Exception):
            raise outcome

        return SimpleNamespace(state=state)


class _SequencedFinalVerdict:
    def __init__(self, outcomes: list[Exception | str]) -> None:
        self.outcomes = list(outcomes)
        self.feedback: list[str | None] = []

    def run(
        self,
        *,
        orchestration: object,
        audit_cycle: int,
        max_turns: int,
        protocol_correction_feedback: str | None = None,
    ) -> object:
        self.feedback.append(protocol_correction_feedback)

        outcome = self.outcomes.pop(0)

        if isinstance(outcome, Exception):
            raise outcome

        state = orchestration.state

        return SimpleNamespace(state=state)


class _FakePhaseB:
    def __init__(self) -> None:
        self.protocol_budgets: list[int] = []

    def run(
        self,
        *,
        state: AutonomousState,
        audit_cycle: int,
        model_max_turns: int,
        max_interactions: int,
        max_protocol_repairs: int,
    ) -> object:
        self.protocol_budgets.append(
            max_protocol_repairs
        )

        return SimpleNamespace(
            state=state,
            phase_complete_requested=True,
            interaction_count=1,
            recovered_transaction_ids=(),
            committed_transaction_ids=(),
            final_turn=SimpleNamespace(phase_complete=True),
        )


def _make_coordinator(
    tmp_path: Path,
    *,
    phase_a: object,
    final_verdict: object,
    phase_b: object | None = None,
    max_phase_a: int = 2,
    max_phase_b: int = 2,
    max_result: int = 2,
) -> TaskAuditCoordinator:
    return TaskAuditCoordinator(
        runtime=_runtime_context(tmp_path),
        phase_a=cast(PhaseAPlanningService, phase_a),
        phase_b=cast(
            PhaseBOrchestrationService,
            phase_b if phase_b is not None else _FakePhaseB(),
        ),
        final_verdict=cast(
            PhaseBFinalVerdictService,
            final_verdict,
        ),
        max_phase_a_protocol_repairs=max_phase_a,
        max_phase_b_protocol_repairs=max_phase_b,
        max_audit_result_protocol_repairs=max_result,
    )


def _patch_coordinator_environment(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    (tmp_path / "task").mkdir(parents=True, exist_ok=True)
    (tmp_path / "repo").mkdir(parents=True, exist_ok=True)

    # Real bootstrap creates the Audit Cycle directory before Phase A.
    (
        tmp_path / "task" / "audit" / "cycle-001"
    ).mkdir(parents=True, exist_ok=True)

    monkeypatch.setattr(
        coordinator_module,
        "resolve_vnext_audit_cycle",
        lambda **_kwargs: SimpleNamespace(
            is_vnext=True,
            audit_cycle=1,
            mode="resumed",
        ),
    )

    monkeypatch.setattr(
        coordinator_module,
        "list_phase_b_transactions",
        lambda **_kwargs: (),
    )

    monkeypatch.setattr(
        coordinator_module,
        "evaluate_verified_gate",
        lambda **_kwargs: _gate(
            status="blocked",
            audit_cycle=1,
            blockers=("REQ-001",),
        ),
    )


# ──────────────────────────────────────────────────────────────────
# TEST 4 — protocol retry succeeds, repair_round untouched
# ──────────────────────────────────────────────────────────────────


def test_phase_a_protocol_retry_succeeds_within_budget(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    _patch_coordinator_environment(monkeypatch, tmp_path)

    task = tmp_path / "task"

    # Leftover scratch from the failed first attempt.
    workspace = phase_a_workspace_path(task, 1)
    workspace.mkdir(parents=True, exist_ok=True)
    (workspace / "scratch.txt").write_text("x", encoding="utf-8")

    phase_a = _SequencedPhaseA(
        [
            PhaseAPlanningProtocolError(
                "candidate failed coverage validation"
            ),
            "ok",
        ]
    )

    final_verdict = _SequencedFinalVerdict(["ok"])

    coordinator = _make_coordinator(
        tmp_path,
        phase_a=phase_a,
        final_verdict=final_verdict,
    )

    state = _state(tmp_path)

    result = coordinator.run(
        state=state,
        model_max_turns=5,
        phase_b_max_interactions=2,
    )

    assert result.phase_a_ran
    assert result.final_verdict_ran
    assert result.gate_decision is not None
    assert result.gate_decision.status == "blocked"

    # The correction attempt received structured protocol feedback.
    assert phase_a.feedback[0] is None
    assert phase_a.feedback[1] == (
        "candidate failed coverage validation"
    )

    # The workspace was reset between attempts.
    assert not workspace.exists()

    # Exactly one durable correction recorded; audit continues.
    record = load_protocol_correction_record(
        task,
        audit_cycle=1,
        expected_task_id="task-1",
    )
    assert record is not None
    assert record.phase_a_protocol_corrections == 1
    assert record.audit_result_protocol_corrections == 0

    # No repair round consumed by protocol retry.
    assert current_repair_round(
        task_directory=task,
        expected_task_id="task-1",
    ) == 0


def test_audit_result_protocol_retry_succeeds_within_budget(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    _patch_coordinator_environment(monkeypatch, tmp_path)

    task = tmp_path / "task"

    phase_a = _SequencedPhaseA(["ok"])

    final_verdict = _SequencedFinalVerdict(
        [
            PhaseBFinalVerdictProtocolError(
                "final verdict missing structured_output"
            ),
            "ok",
        ]
    )

    coordinator = _make_coordinator(
        tmp_path,
        phase_a=phase_a,
        final_verdict=final_verdict,
    )

    result = coordinator.run(
        state=_state(tmp_path),
        model_max_turns=5,
        phase_b_max_interactions=2,
    )

    assert result.final_verdict_ran
    assert final_verdict.feedback[0] is None
    assert final_verdict.feedback[1] == (
        "final verdict missing structured_output"
    )

    record = load_protocol_correction_record(
        task,
        audit_cycle=1,
        expected_task_id="task-1",
    )
    assert record is not None
    assert record.audit_result_protocol_corrections == 1

    assert current_repair_round(
        task_directory=task,
        expected_task_id="task-1",
    ) == 0


def test_protocol_correction_record_survives_reload(
    tmp_path: Path,
) -> None:
    task = tmp_path / "task"
    (task / "audit" / "cycle-001").mkdir(parents=True)

    from long_agent_orchestrator.audit_protocol_budget import (
        record_phase_a_protocol_correction,
    )

    record = record_phase_a_protocol_correction(
        task,
        audit_cycle=1,
        expected_task_id="task-1",
    )
    assert record.phase_a_protocol_corrections == 1

    reloaded = load_protocol_correction_record(
        task,
        audit_cycle=1,
        expected_task_id="task-1",
    )
    assert reloaded == record


# ──────────────────────────────────────────────────────────────────
# TEST 5 — protocol retry exhausts -> HUMAN_REQUIRED
# ──────────────────────────────────────────────────────────────────


def test_phase_a_protocol_budget_exhaustion_raises_structured_error(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    _patch_coordinator_environment(monkeypatch, tmp_path)

    phase_a = _SequencedPhaseA(
        [
            PhaseAPlanningProtocolError("invalid candidate 1"),
            PhaseAPlanningProtocolError("invalid candidate 2"),
            PhaseAPlanningProtocolError("invalid candidate 3"),
        ]
    )

    final_verdict = _SequencedFinalVerdict(["ok"])

    coordinator = _make_coordinator(
        tmp_path,
        phase_a=phase_a,
        final_verdict=final_verdict,
        max_phase_a=2,
    )

    with pytest.raises(
        AuditProtocolBudgetExhaustedError
    ) as excinfo:
        coordinator.run(
            state=_state(tmp_path),
            model_max_turns=5,
            phase_b_max_interactions=2,
        )

    error = excinfo.value
    assert error.phase == "phase_a"
    assert error.max_corrections == 2
    assert error.corrections_used == 2
    assert len(phase_a.feedback) == 3

    record = load_protocol_correction_record(
        tmp_path / "task",
        audit_cycle=1,
        expected_task_id="task-1",
    )
    assert record is not None
    assert record.phase_a_protocol_corrections == 3


def test_audit_result_protocol_budget_exhaustion_escalates(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    _patch_coordinator_environment(monkeypatch, tmp_path)

    phase_a = _SequencedPhaseA(["ok"])

    final_verdict = _SequencedFinalVerdict(
        [
            PhaseBFinalVerdictProtocolError("invalid verdict 1"),
            PhaseBFinalVerdictProtocolError("invalid verdict 2"),
            PhaseBFinalVerdictProtocolError("invalid verdict 3"),
        ]
    )

    coordinator = _make_coordinator(
        tmp_path,
        phase_a=phase_a,
        final_verdict=final_verdict,
        max_result=2,
    )

    with pytest.raises(
        AuditProtocolBudgetExhaustedError
    ) as excinfo:
        coordinator.run(
            state=_state(tmp_path),
            model_max_turns=5,
            phase_b_max_interactions=2,
        )

    assert excinfo.value.phase == "audit_result"
    assert excinfo.value.corrections_used == 2


def test_protocol_budget_exhaustion_becomes_human_required(
    tmp_path: Path,
) -> None:
    task = tmp_path / "task"
    task.mkdir(parents=True, exist_ok=True)

    coordinator = _FakeCoordinator(
        runtime_context=_runtime_context(tmp_path),
        exc=AuditProtocolBudgetExhaustedError(
            phase="phase_a",
            corrections_used=2,
            max_corrections=2,
            last_error="invalid candidate 3",
        ),
    )

    events: list[str] = []
    service = _service(
        tmp_path,
        coordinator=coordinator,
        events=events,
    )

    state = _state(tmp_path)

    # Must not raise, must not become repair_required.
    result = service.run(
        state=state,
        model_max_turns=5,
        phase_b_max_interactions=2,
    )

    assert result.mode == "human_required"
    assert result.state.status == "human_required"
    assert result.state.human_required_reason == "audit_protocol_failed"
    assert result.state.human_required_detail is not None
    assert "phase_a" in result.state.human_required_detail

    # No repair activity happened.
    assert events == []

    reloaded = load_autonomous_state(task)
    assert reloaded is not None
    assert reloaded.status == "human_required"
    assert reloaded.human_required_reason == "audit_protocol_failed"


# ──────────────────────────────────────────────────────────────────
# TEST 6 — PhaseBInteractionLimitError -> HUMAN_REQUIRED
# ──────────────────────────────────────────────────────────────────


def test_phase_b_interaction_limit_becomes_human_required(
    tmp_path: Path,
) -> None:
    task = tmp_path / "task"
    task.mkdir(parents=True, exist_ok=True)

    coordinator = _FakeCoordinator(
        runtime_context=_runtime_context(tmp_path),
        exc=PhaseBInteractionLimitError(
            "Phase B interaction limit exhausted "
            "without a terminal Phase B turn"
        ),
    )

    events: list[str] = []
    service = _service(
        tmp_path,
        coordinator=coordinator,
        events=events,
    )

    state = _state(tmp_path)

    result = service.run(
        state=state,
        model_max_turns=5,
        phase_b_max_interactions=2,
    )

    assert result.mode == "human_required"
    assert result.state.status == "human_required"
    assert result.state.human_required_reason == "audit_protocol_failed"
    assert result.state.human_required_detail is not None
    assert "interaction" in result.state.human_required_detail

    # No Development repair was attempted for an Auditor failure.
    assert events == []

    reloaded = load_autonomous_state(task)
    assert reloaded is not None
    assert reloaded.status == "human_required"
    assert reloaded.human_required_reason == "audit_protocol_failed"


# ──────────────────────────────────────────────────────────────────
# TEST 7 — Requirement Verification remains separate
# ──────────────────────────────────────────────────────────────────


def test_pending_manual_requirement_stays_awaiting_human_verification(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    task = tmp_path / "task"
    task.mkdir(parents=True, exist_ok=True)

    monkeypatch.setattr(
        completion_runtime_module,
        "create_human_verification_request",
        lambda **_kwargs: SimpleNamespace(
            request_id="HVRQ-000001"
        ),
    )

    coordinator = _FakeCoordinator(
        runtime_context=_runtime_context(tmp_path),
        gates=[
            _gate(
                status="pending",
                audit_cycle=1,
                pending=("REQ-002",),
            ),
        ],
    )

    events: list[str] = []
    service = _service(
        tmp_path,
        coordinator=coordinator,
        events=events,
    )

    state = _state(tmp_path)

    result = service.run(
        state=state,
        model_max_turns=5,
        phase_b_max_interactions=2,
    )

    # AWAITING_HUMAN_VERIFICATION, not HUMAN_REQUIRED.
    assert result.mode == "human"
    assert result.state.status == "waiting_input"
    assert result.state.pending_input_type == "requirement_verification"
    assert result.state.pending_human_verification_cycle == 1
    assert result.state.human_required_reason is None
    assert result.state.human_required_detail is None
    assert result.state.status != "human_required"
    assert result.state.status != "blocked"
    assert result.human_verification_request is not None

    # The service-level HVRQ transition does not persist a
    # human_required state (there is none to persist).
    assert not (task / "autonomous-state.json").exists()


# ──────────────────────────────────────────────────────────────────
# TEST 8 — HUMAN_REQUIRED persistence and graph stop
# ──────────────────────────────────────────────────────────────────


def test_human_required_state_persists_and_graph_stops(
    tmp_path: Path,
) -> None:
    task = tmp_path / "task"
    task.mkdir(parents=True, exist_ok=True)

    state = _state(tmp_path)

    escalated = enter_human_required(
        state,
        reason="audit_protocol_failed",
        detail="Phase A protocol budget exhausted",
    )

    save_autonomous_state(escalated, task)

    reloaded = load_autonomous_state(task)
    assert reloaded is not None
    assert reloaded.status == "human_required"
    assert reloaded.human_required_reason == "audit_protocol_failed"
    assert reloaded.human_required_detail == (
        "Phase A protocol budget exhausted"
    )
    assert reloaded.human_required_at is not None
    assert reloaded.handoff_ready is False

    # Graph control step must stop; no Development/Audit/Repair route.
    step = run_autonomous_graph_control_step(
        autonomous_state=reloaded,
        stages_started=0,
        max_stages=5,
        task_directory=task,
    )

    assert step.next_action == "stop"
    assert step.loop_directive == "break"


def test_enter_human_required_rejects_invalid_input(
    tmp_path: Path,
) -> None:
    state = _state(tmp_path)

    with pytest.raises(HumanRequiredEscalationError):
        enter_human_required(
            state,
            reason=cast(Any, "not_a_real_reason"),
        )

    with pytest.raises(HumanRequiredEscalationError):
        enter_human_required(
            state,
            reason="repair_limit_reached",
            detail="   ",
        )


def test_verification_environment_unavailable_seam(
    tmp_path: Path,
) -> None:
    task = tmp_path / "task"
    task.mkdir(parents=True, exist_ok=True)

    state = _state(tmp_path)

    with pytest.raises(HumanRequiredEscalationError):
        escalate_verification_environment_unavailable(
            state,
            task,
            detail=None,
        )

    escalated = (
        escalate_verification_environment_unavailable(
            state,
            task,
            detail=(
                "linux_namespace_v1 sandbox provider "
                "capability probe failed: unshare "
                "unavailable"
            ),
        )
    )

    assert escalated.status == "human_required"
    assert (
        escalated.human_required_reason
        == "verification_environment_unavailable"
    )
    assert escalated.human_required_detail is not None

    reloaded = load_autonomous_state(task)
    assert reloaded is not None
    assert reloaded.status == "human_required"
    assert (
        reloaded.human_required_reason
        == "verification_environment_unavailable"
    )


# ──────────────────────────────────────────────────────────────────
# TEST 9 — status rendering shows the structured reason
# ──────────────────────────────────────────────────────────────────


def test_status_rendering_text_and_json_show_reason(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    task = tmp_path / "task"
    task.mkdir(parents=True, exist_ok=True)

    state = enter_human_required(
        _state(tmp_path),
        reason="repair_limit_reached",
        detail="2/2 repair rounds consumed",
    )
    save_autonomous_state(state, task)

    monkeypatch.setattr(
        "long_agent_orchestrator.cli.current_repair_round",
        lambda **_kwargs: 2,
    )

    _print_autonomous_outcome(
        state,
        json_output=False,
        task_directory=task,
    )

    text = capsys.readouterr().out

    assert "Status: human_required" in text
    assert (
        "Human required reason: repair_limit_reached"
        in text
    )
    assert (
        "Human required detail: 2/2 repair rounds consumed"
        in text
    )
    assert "Audit repair rounds: 2/2" in text

    _print_autonomous_outcome(
        state,
        json_output=True,
        task_directory=task,
    )

    payload = json.loads(capsys.readouterr().out)

    assert payload["status"] == "human_required"
    assert payload["human_required_reason"] == "repair_limit_reached"
    assert payload["human_required_detail"] == (
        "2/2 repair rounds consumed"
    )
    assert payload["current_repair_round"] == 2
    assert payload["max_audit_repair_rounds"] == 2

    # AWAITING_HUMAN_VERIFICATION rendering must remain distinct.
    waiting = _state(tmp_path)
    waiting.status = cast(Any, "waiting_input")
    waiting.pending_input_type = "requirement_verification"
    waiting.pending_human_verification_cycle = 1

    _print_autonomous_outcome(
        waiting,
        json_output=False,
        task_directory=task,
    )

    waiting_text = capsys.readouterr().out

    assert "Status: waiting_input" in waiting_text
    assert "Human required reason" not in waiting_text


# ──────────────────────────────────────────────────────────────────
# TEST 10 — legacy compatibility
# ──────────────────────────────────────────────────────────────────


def test_legacy_task_is_unaffected_by_repair_budget(
    tmp_path: Path,
) -> None:
    coordinator = _FakeCoordinator(
        runtime_context=_runtime_context(tmp_path),
        legacy=True,
    )

    events: list[str] = []
    service = _service(
        tmp_path,
        coordinator=coordinator,
        events=events,
    )

    state = _state(tmp_path)
    state.plan_required = False

    result = service.run(
        state=state,
        model_max_turns=5,
        phase_b_max_interactions=2,
    )

    assert result.is_legacy
    assert result.mode == "legacy"
    assert result.decision is None
    assert result.state.status == "paused"
    assert result.state.human_required_reason is None
    assert events == []


def test_old_state_files_load_with_default_budget(
    tmp_path: Path,
) -> None:
    task = tmp_path / "task"
    task.mkdir(parents=True, exist_ok=True)

    payload = {
        "schema_version": 1,
        "task_id": "task-1",
        "repository_path": str(tmp_path / "repo"),
        "task_description": "legacy task",
        "base_commit": "deadbeef",
        "status": "paused",
    }

    (task / "autonomous-state.json").write_text(
        json.dumps(payload),
        encoding="utf-8",
    )

    loaded = load_autonomous_state(task)

    assert loaded is not None
    assert (
        loaded.max_audit_repair_rounds
        == DEFAULT_MAX_AUDIT_REPAIR_ROUNDS
    )
    assert loaded.human_required_reason is None
    assert loaded.human_required_detail is None


def test_coordinator_passes_phase_b_protocol_budget(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    _patch_coordinator_environment(
        monkeypatch,
        tmp_path,
    )

    phase_a = _SequencedPhaseA(["ok"])
    final_verdict = _SequencedFinalVerdict(["ok"])
    phase_b = _FakePhaseB()

    coordinator = _make_coordinator(
        tmp_path,
        phase_a=phase_a,
        phase_b=phase_b,
        final_verdict=final_verdict,
        max_phase_b=7,
    )

    coordinator.run(
        state=_state(tmp_path),
        model_max_turns=5,
        phase_b_max_interactions=3,
    )

    assert phase_b.protocol_budgets == [7]


def test_phase_a_budget_enforcement_uses_epoch_effective_usage(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    import long_agent_orchestrator.task_audit_coordinator as coordinator_module
    from long_agent_orchestrator.audit_protocol_budget import (
        load_protocol_correction_record,
        record_phase_a_protocol_correction,
    )

    _patch_coordinator_environment(
        monkeypatch,
        tmp_path,
    )

    task = tmp_path / "task"
    (task / "audit" / "cycle-001").mkdir(
        parents=True,
        exist_ok=True,
    )

    for _ in range(3):
        record_phase_a_protocol_correction(
            task,
            audit_cycle=1,
            expected_task_id="task-1",
        )

    observed: list[int] = []

    def effective_usage(
        **kwargs: object,
    ) -> int:
        assert kwargs["phase"] == "phase_a"
        total = kwargs["cumulative_total"]
        assert isinstance(total, int)
        observed.append(total)
        return total - 3

    monkeypatch.setattr(
        coordinator_module,
        "protocol_correction_usage_in_epoch",
        effective_usage,
    )

    phase_a = _SequencedPhaseA(
        [
            PhaseAPlanningProtocolError("epoch invalid 1"),
            PhaseAPlanningProtocolError("epoch invalid 2"),
            "ok",
        ]
    )

    coordinator = _make_coordinator(
        tmp_path,
        phase_a=phase_a,
        final_verdict=_SequencedFinalVerdict(["ok"]),
        max_phase_a=2,
    )

    result = coordinator.run(
        state=_state(tmp_path),
        model_max_turns=5,
        phase_b_max_interactions=2,
    )

    assert result.phase_a_ran
    assert observed == [4, 5]

    record = load_protocol_correction_record(
        task,
        audit_cycle=1,
        expected_task_id="task-1",
    )

    assert record is not None
    assert record.phase_a_protocol_corrections == 5


def test_final_verdict_budget_enforcement_uses_epoch_effective_usage(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    import long_agent_orchestrator.task_audit_coordinator as coordinator_module
    from long_agent_orchestrator.audit_protocol_budget import (
        load_protocol_correction_record,
        record_audit_result_protocol_correction,
    )

    _patch_coordinator_environment(
        monkeypatch,
        tmp_path,
    )

    task = tmp_path / "task"
    (task / "audit" / "cycle-001").mkdir(
        parents=True,
        exist_ok=True,
    )

    for _ in range(3):
        record_audit_result_protocol_correction(
            task,
            audit_cycle=1,
            expected_task_id="task-1",
        )

    observed: list[int] = []

    def effective_usage(
        **kwargs: object,
    ) -> int:
        assert kwargs["phase"] == "audit_result"
        total = kwargs["cumulative_total"]
        assert isinstance(total, int)
        observed.append(total)
        return total - 3

    monkeypatch.setattr(
        coordinator_module,
        "protocol_correction_usage_in_epoch",
        effective_usage,
    )

    final_verdict = _SequencedFinalVerdict(
        [
            PhaseBFinalVerdictProtocolError("epoch verdict 1"),
            PhaseBFinalVerdictProtocolError("epoch verdict 2"),
            "ok",
        ]
    )

    coordinator = _make_coordinator(
        tmp_path,
        phase_a=_SequencedPhaseA(["ok"]),
        final_verdict=final_verdict,
        max_result=2,
    )

    result = coordinator.run(
        state=_state(tmp_path),
        model_max_turns=5,
        phase_b_max_interactions=2,
    )

    assert result.final_verdict_ran
    assert observed == [4, 5]

    record = load_protocol_correction_record(
        task,
        audit_cycle=1,
        expected_task_id="task-1",
    )

    assert record is not None
    assert record.audit_result_protocol_corrections == 5
