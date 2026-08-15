"""Phase 3A regression tests: Control-Flow Consistency.

Invariant under test:

    SAME DURABLE STATE + SAME AUTHORITATIVE ARTIFACTS
        = SAME SEMANTIC NEXT ACTION

no matter whether the Controller is entered through

A. the continuous LangGraph control loop, or
B. an explicit ``autonomous-resume`` CLI invocation.

Covered scenarios:

- TEST 1   legal requirement_verification waiting + explicit resume stays
           waiting (never blocked / corrupted)
- TEST 2   same legal waiting through the continuous graph: identical
- TEST 3   autonomous-verify response + explicit resume applies Human
           Evidence, updates Requirement State, re-audits
- TEST 4   same scenario through the continuous path: equivalent final state
- TEST 5   vNext complete outcome through the non-continuous completion seam
           persists durably
- TEST 6   same complete outcome through the continuous path: equivalent
- TEST 7   system HUMAN_REQUIRED: continuous stop, explicit resume exit 3,
           state/reason unchanged
- TEST 8   repair_required durable state across explicit resume: no duplicate
           RRQ, existing repair flow continues
- TEST 9   legacy task (no active Requirement Revision): existing resume
           semantics unchanged
- TEST 10  crash/reload: save -> new instance -> resume keeps the semantic
           next action
"""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace
from typing import Any, cast

import pytest

import long_agent_orchestrator.cli as cli
import long_agent_orchestrator.repair_request as repair_request_module
from long_agent_orchestrator.autonomous_graph_handlers import (
    create_autonomous_runtime_action_handlers,
)
from long_agent_orchestrator.autonomous_graph_store import (
    run_autonomous_graph_control_step,
)
from long_agent_orchestrator.autonomous_runtime import (
    AutonomousInvocationContext,
)
from long_agent_orchestrator.autonomous_state import (
    AutonomousState,
    load_autonomous_state,
    save_autonomous_state,
)
from long_agent_orchestrator.cli import (
    _task_directory,
    main,
)
from long_agent_orchestrator.evidence_store import list_evidence
from long_agent_orchestrator.human_verification_application import (
    human_verification_application_path,
)
from long_agent_orchestrator.human_verification_request import (
    HumanVerificationRequestDocument,
    HumanVerificationRequirement,
    human_verification_request_path,
)
from long_agent_orchestrator.human_verification_response import (
    HumanVerificationResponseDocument,
    HumanVerificationResponseEntry,
    persist_human_verification_response,
)
from long_agent_orchestrator.human_verification_runtime import (
    HumanVerificationWaitingResult,
)
from long_agent_orchestrator.repair_request import (
    list_repair_requests,
)
from long_agent_orchestrator.repair_runtime_service import (
    RepairRuntimeRunResult,
    RepairRuntimeService,
)
from long_agent_orchestrator.requirement_state import (
    RequirementStateDocument,
    RequirementStateEntry,
    calculate_final_status,
    load_requirement_state,
    save_requirement_state,
)
from long_agent_orchestrator.runtime_json import atomic_write_json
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

_REQREV = "REQREV-000001"
_SNAP = "SNAP-000001"
_REQ_ID = "REQ-MAN"


# ══════════════════════════════════════════════════════════════════
# Shared builders
# ══════════════════════════════════════════════════════════════════


def _verification_waiting_state(
    *,
    task_id: str = "task-1",
    repository_path: str = "/tmp/repo",
    audit_cycle: int = 1,
) -> AutonomousState:
    return AutonomousState(
        task_id=task_id,
        repository_path=repository_path,
        task_description="resume control flow",
        base_commit="abc123",
        status="waiting_input",
        plan_required=True,
        handoff_ready=False,
        last_stage_result=(
            "human_verification_pending_input"
        ),
        pending_input_type=(
            "requirement_verification"
        ),
        pending_human_verification_cycle=(
            audit_cycle
        ),
    )


def _exhausted_state(
    *,
    task_id: str = "task-1",
    repository_path: str = "/tmp/repo",
) -> AutonomousState:
    return AutonomousState(
        task_id=task_id,
        repository_path=repository_path,
        task_description="completion persistence",
        base_commit="abc123",
        status="paused",
        plan_required=True,
        handoff_ready=False,
        last_stage_result="plan_exhausted",
    )


def _manual_requirement_state(
    *,
    audit_cycle: int = 1,
    human_status: str = "pending",
) -> RequirementStateDocument:
    final_status = calculate_final_status(
        verification="manual",
        automated_status="not_required",
        human_status=cast(Any, human_status),
    )
    return RequirementStateDocument(
        schema_version=1,
        requirement_revision_id=_REQREV,
        project_snapshot_id=_SNAP,
        audit_cycle=audit_cycle,
        requirements={
            _REQ_ID: RequirementStateEntry(
                requirement_id=_REQ_ID,
                required=True,
                verification="manual",
                automated_status="not_required",
                human_status=cast(Any, human_status),
                final_status=final_status,
            )
        },
    )


def _write_hvrq_artifacts(
    task_directory: Path,
    *,
    task_id: str = "task-1",
    audit_cycle: int = 1,
    response_status: str | None = "verified",
) -> None:
    """Persist Requirement State + HVRQ request (+ optional response)."""

    save_requirement_state(
        task_directory=task_directory,
        state=_manual_requirement_state(
            audit_cycle=audit_cycle
        ),
    )

    request = HumanVerificationRequestDocument(
        schema_version=1,
        request_id=f"HVRQ-{audit_cycle:06d}",
        task_id=task_id,
        audit_cycle=audit_cycle,
        requirement_revision_id=_REQREV,
        project_snapshot_id=_SNAP,
        requirements=(
            HumanVerificationRequirement(
                requirement_id=_REQ_ID,
                verification="manual",
            ),
        ),
        created_at="2026-08-06T00:00:00+00:00",
    )

    atomic_write_json(
        human_verification_request_path(
            task_directory,
            audit_cycle=audit_cycle,
        ),
        request.model_dump(mode="json"),
    )

    if response_status is not None:
        response = HumanVerificationResponseDocument(
            schema_version=1,
            request_id=f"HVRQ-{audit_cycle:06d}",
            task_id=task_id,
            audit_cycle=audit_cycle,
            requirement_revision_id=_REQREV,
            project_snapshot_id=_SNAP,
            responses=(
                HumanVerificationResponseEntry(
                    requirement_id=_REQ_ID,
                    status=cast(Any, response_status),
                    summary="Checked by a human",
                ),
            ),
            created_at="2026-08-06T00:05:00+00:00",
        )
        persist_human_verification_response(
            task_directory=task_directory,
            document=response,
        )


def _patch_resume_preconditions(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Let resume reach the waiting/completion seams without a real repo."""

    monkeypatch.setattr(
        cli,
        "_validate_repository",
        lambda *_args, **_kwargs: "abc123",
    )
    monkeypatch.setattr(
        cli,
        "_validate_plan_state_progress_consistency",
        lambda **_kwargs: None,
    )
    monkeypatch.setattr(
        cli,
        "_resolve_claude_executable",
        lambda *_args: "fake-claude",
    )


def _completed_from(state: AutonomousState) -> AutonomousState:
    completed = state.model_copy(deep=True)
    completed.status = "completed"
    completed.handoff_ready = True
    completed.last_stage_result = "task_complete"
    return completed


class _ScriptedCompletionAudit:
    """Fake _run_completion_audit_once returning a scripted state."""

    def __init__(
        self,
        *,
        result_state_factory: Any,
    ) -> None:
        self.result_state_factory = result_state_factory
        self.calls: list[AutonomousState] = []

    def __call__(
        self,
        *,
        state: AutonomousState,
        task_directory: Path,
        repository_path: Path,
        claude_executable: str,
        max_turns: int,
        human_wait_minutes: int,
    ) -> tuple[AutonomousState, None]:
        self.calls.append(state.model_copy(deep=True))
        return self.result_state_factory(state), None


def _setup_task(
    tmp_path: Path,
    *,
    task_id: str = "task-1",
    state: AutonomousState,
) -> tuple[Path, Path]:
    state_root = tmp_path / "state"
    task_directory = _task_directory(state_root, task_id)
    task_directory.mkdir(parents=True, exist_ok=True)
    save_autonomous_state(state, task_directory)
    return state_root, task_directory


def _resume_argv(
    state_root: Path,
    task_id: str = "task-1",
) -> list[str]:
    return [
        "autonomous-resume",
        "--task-id",
        task_id,
        "--state-root",
        str(state_root),
    ]


# ══════════════════════════════════════════════════════════════════
# TEST 1 — legal waiting + explicit resume stays waiting
# ══════════════════════════════════════════════════════════════════


def test_explicit_resume_keeps_legal_requirement_verification_waiting(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    state = _verification_waiting_state()
    state_root, task_directory = _setup_task(
        tmp_path,
        state=state,
    )

    _patch_resume_preconditions(monkeypatch)

    # No Human Verification Response exists yet, so the real dedicated
    # handler reports waiting without touching any Development pending file.

    # The generic Development waiting-input handler must never receive a
    # requirement_verification state.
    def forbidden_generic_handler(**_kwargs: object) -> object:
        raise AssertionError(
            "generic handle_waiting_input must not receive "
            "requirement_verification"
        )

    monkeypatch.setattr(
        cli,
        "handle_waiting_input",
        forbidden_generic_handler,
    )

    exit_code = main(_resume_argv(state_root))

    # waiting_input exit code: non-zero but not blocked(2)/human_required(3).
    assert exit_code == 1

    reloaded = load_autonomous_state(task_directory)
    assert reloaded is not None
    assert reloaded.status == "waiting_input"
    assert (
        reloaded.pending_input_type
        == "requirement_verification"
    )
    assert reloaded.pending_human_verification_cycle == 1
    # Not corrupted, not blocked, not escalated.
    assert reloaded.last_error is None
    assert reloaded.human_required_reason is None


# ══════════════════════════════════════════════════════════════════
# TEST 2 — same legal waiting through the continuous graph
# ══════════════════════════════════════════════════════════════════


def test_continuous_graph_keeps_legal_requirement_verification_waiting(
    tmp_path: Path,
) -> None:
    state = _verification_waiting_state()

    def forbidden_generic_handler(**_kwargs: object) -> object:
        raise AssertionError(
            "generic handle_waiting_input must not receive "
            "requirement_verification"
        )

    def human_handler(
        **_kwargs: object,
    ) -> HumanVerificationWaitingResult:
        return HumanVerificationWaitingResult(
            action="waiting"
        )

    handlers = (
        create_autonomous_runtime_action_handlers(
            task_directory=tmp_path,
            repository_path=tmp_path / "repo",
            waiting_input_handler=(
                forbidden_generic_handler
            ),
            human_verification_waiting_handler=(
                human_handler
            ),
        )
    )

    result = run_autonomous_graph_control_step(
        autonomous_state=state,
        stages_started=0,
        max_stages=3,
        task_directory=tmp_path,
        action_handlers=handlers,
    )

    # Semantically identical to TEST 1: still waiting, not blocked.
    assert result.loop_directive == "break"
    assert (
        result.autonomous_state.status
        == "waiting_input"
    )
    assert (
        result.autonomous_state.pending_input_type
        == "requirement_verification"
    )
    assert (
        result.autonomous_state
        .pending_human_verification_cycle
        == 1
    )
    assert result.autonomous_state.last_error is None


# ══════════════════════════════════════════════════════════════════
# TEST 3 — explicit resume applies the HVRQ response and re-audits
# ══════════════════════════════════════════════════════════════════


def test_explicit_resume_applies_response_and_reaudits(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    state = _verification_waiting_state()
    state_root, task_directory = _setup_task(
        tmp_path,
        state=state,
    )

    # Durable artifacts: Requirement State + HVRQ + human response.
    _write_hvrq_artifacts(
        task_directory,
        response_status="verified",
    )

    _patch_resume_preconditions(monkeypatch)

    # The re-audit seam returns a Controller-authorized completion.
    audit = _ScriptedCompletionAudit(
        result_state_factory=_completed_from,
    )
    monkeypatch.setattr(
        cli,
        "_run_completion_audit_once",
        audit,
    )

    exit_code = main(_resume_argv(state_root))

    # 1) Human Evidence was really applied by the production runtime.
    evidence = list_evidence(
        task_directory=task_directory,
        audit_cycle=1,
    )
    human_evidence = tuple(
        item
        for item in evidence
        if item.producer == "human"
        and item.requirement_id == _REQ_ID
    )
    assert len(human_evidence) == 1
    assert human_evidence[0].result == "supports"

    # 2) Requirement State was updated to verified.
    requirement_state = load_requirement_state(
        task_directory=task_directory
    )
    entry = requirement_state.requirements[_REQ_ID]
    assert entry.human_status == "verified"
    assert entry.final_status == "verified"

    # 3) The immutable application commit exists.
    assert (
        human_verification_application_path(
            task_directory,
            audit_cycle=1,
        ).is_file()
    )

    # 4) The re-audit ran exactly once with the resolved seam state.
    assert len(audit.calls) == 1
    reaudit_input = audit.calls[0]
    assert reaudit_input.status == "paused"
    assert reaudit_input.last_stage_result == "plan_exhausted"
    assert (
        reaudit_input.pending_input_type
        == "stage_decision"
    )
    assert (
        reaudit_input.pending_human_verification_cycle
        is None
    )

    # 5) The authoritative completion result is durable.
    assert exit_code == 0
    reloaded = load_autonomous_state(task_directory)
    assert reloaded is not None
    assert reloaded.status == "completed"
    assert reloaded.last_stage_result == "task_complete"


# ══════════════════════════════════════════════════════════════════
# TEST 4 — continuous path reaches the equivalent final state
# ══════════════════════════════════════════════════════════════════


def test_continuous_path_equivalent_to_explicit_resume(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    task_directory = tmp_path / "task"
    task_directory.mkdir()

    state = _verification_waiting_state(
        repository_path=str(tmp_path / "repo"),
    )

    _write_hvrq_artifacts(
        task_directory,
        response_status="verified",
    )

    audit = _ScriptedCompletionAudit(
        result_state_factory=_completed_from,
    )
    monkeypatch.setattr(
        cli,
        "_run_completion_audit_once",
        audit,
    )

    final_state = cli._continuous_loop(
        state=state,
        task_directory=task_directory,
        repository_path=tmp_path / "repo",
        claude_executable="fake-claude",
        max_turns=7,
        max_stages=3,
        lock_fd=999,
        stages_started=0,
        human_wait_minutes=11,
    )

    # Equivalent authoritative final state to TEST 3.
    assert final_state.status == "completed"
    assert final_state.last_stage_result == "task_complete"

    # Same durable side effects: exactly one Human Evidence, verified
    # Requirement State, one re-audit.
    evidence = list_evidence(
        task_directory=task_directory,
        audit_cycle=1,
    )
    human_evidence = tuple(
        item
        for item in evidence
        if item.producer == "human"
        and item.requirement_id == _REQ_ID
    )
    assert len(human_evidence) == 1

    requirement_state = load_requirement_state(
        task_directory=task_directory
    )
    assert (
        requirement_state
        .requirements[_REQ_ID]
        .human_status
        == "verified"
    )
    assert len(audit.calls) == 1

    reloaded = load_autonomous_state(task_directory)
    assert reloaded is not None
    assert reloaded.status == "completed"
    assert reloaded.last_stage_result == "task_complete"


# ══════════════════════════════════════════════════════════════════
# TEST 5 — complete outcome persists through the non-continuous seam
# ══════════════════════════════════════════════════════════════════


def test_noncontinuous_completion_seam_persists_complete(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    state = _exhausted_state()
    state_root, task_directory = _setup_task(
        tmp_path,
        state=state,
    )

    _patch_resume_preconditions(monkeypatch)

    audit = _ScriptedCompletionAudit(
        result_state_factory=_completed_from,
    )
    monkeypatch.setattr(
        cli,
        "_run_completion_audit_once",
        audit,
    )

    exit_code = main(_resume_argv(state_root))

    assert exit_code == 0
    assert len(audit.calls) == 1

    # The completed state must be durable, not only returned.
    reloaded = load_autonomous_state(task_directory)
    assert reloaded is not None
    assert reloaded.status == "completed"
    assert reloaded.last_stage_result == "task_complete"
    assert reloaded.handoff_ready is True

    # A second resume must not re-run the completion audit: the task is
    # terminally completed and no longer resumable (fail-closed rejection,
    # generic error exit code 2). The durable completed state prevents any
    # repeat audit bootstrap.
    second_exit = main(_resume_argv(state_root))
    assert second_exit == 2
    assert len(audit.calls) == 1


# ══════════════════════════════════════════════════════════════════
# TEST 6 — continuous complete outcome is equivalent
# ══════════════════════════════════════════════════════════════════


def test_continuous_complete_equivalent_to_noncontinuous(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    task_directory = tmp_path / "task"
    task_directory.mkdir()

    state = _exhausted_state(
        repository_path=str(tmp_path / "repo"),
    )

    audit = _ScriptedCompletionAudit(
        result_state_factory=_completed_from,
    )
    monkeypatch.setattr(
        cli,
        "_run_completion_audit_once",
        audit,
    )

    final_state = cli._continuous_loop(
        state=state,
        task_directory=task_directory,
        repository_path=tmp_path / "repo",
        claude_executable="fake-claude",
        max_turns=7,
        max_stages=3,
        lock_fd=999,
        stages_started=0,
        human_wait_minutes=11,
    )

    assert final_state.status == "completed"
    assert final_state.last_stage_result == "task_complete"
    assert len(audit.calls) == 1

    reloaded = load_autonomous_state(task_directory)
    assert reloaded is not None
    assert reloaded.status == "completed"
    assert reloaded.last_stage_result == "task_complete"
    assert reloaded.handoff_ready is True


# ══════════════════════════════════════════════════════════════════
# TEST 7 — HUMAN_REQUIRED: continuous stop + resume exit 3
# ══════════════════════════════════════════════════════════════════


def test_human_required_stop_and_resume_exit_code_consistency(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    from long_agent_orchestrator.human_required_escalation import (
        enter_human_required,
    )

    state = _exhausted_state()
    escalated = enter_human_required(
        state,
        reason="audit_protocol_failed",
        detail="Phase A protocol budget exhausted",
    )

    state_root, task_directory = _setup_task(
        tmp_path,
        state=escalated,
    )

    # Continuous graph stops exactly like completed/blocked.
    step = run_autonomous_graph_control_step(
        autonomous_state=escalated,
        stages_started=0,
        max_stages=5,
        task_directory=task_directory,
    )
    assert step.next_action == "stop"
    assert step.loop_directive == "break"

    # Explicit resume fails closed with the dedicated exit code 3.
    exit_code = main(_resume_argv(state_root))
    captured = capsys.readouterr()

    assert exit_code == 3
    assert "human_required" in captured.err
    assert "audit_protocol_failed" in captured.err

    # State and reason are untouched.
    reloaded = load_autonomous_state(task_directory)
    assert reloaded is not None
    assert reloaded.status == "human_required"
    assert (
        reloaded.human_required_reason
        == "audit_protocol_failed"
    )
    assert reloaded.human_required_detail == (
        "Phase A protocol budget exhausted"
    )


# ══════════════════════════════════════════════════════════════════
# TEST 8 — repair replay across explicit resume: no duplicate RRQ
# ══════════════════════════════════════════════════════════════════


class _ReplayCoordinator:
    def __init__(
        self,
        *,
        runtime_context: AutonomousInvocationContext,
        gate: VerifiedGateDecision,
    ) -> None:
        self.runtime = runtime_context
        self.gate = gate
        self.calls = 0

    def run(
        self,
        *,
        state: AutonomousState,
        model_max_turns: int,
        phase_b_max_interactions: int,
    ) -> TaskAuditCoordinatorRunResult:
        self.calls += 1
        return cast(
            TaskAuditCoordinatorRunResult,
            SimpleNamespace(
                state=state,
                is_legacy=False,
                gate_decision=self.gate,
            ),
        )


class _ReplayRepairRuntime:
    def __init__(
        self,
        *,
        task_directory: Path,
    ) -> None:
        self.task_directory = task_directory
        self.calls = 0

    def run(
        self,
        *,
        state: AutonomousState,
        model_max_turns: int,
    ) -> RepairRuntimeRunResult:
        self.calls += 1
        requests = list_repair_requests(
            task_directory=self.task_directory,
            expected_task_id=state.task_id,
        )
        assert requests, "repair runtime needs a repair request"
        return cast(
            RepairRuntimeRunResult,
            SimpleNamespace(
                state=state,
                orchestration=SimpleNamespace(
                    repair_request=requests[-1],
                ),
            ),
        )


def _install_replay_repair_context(
    monkeypatch: pytest.MonkeyPatch,
    task_directory: Path,
) -> None:
    result_entry = SimpleNamespace(
        automated_verdict="confirmed_gap",
        check_ids=("CHK-000001",),
        evidence_ids=("EVID-000001",),
    )

    monkeypatch.setattr(
        repair_request_module,
        "load_audit_result",
        lambda **_kwargs: SimpleNamespace(
            requirement_revision_id=_REQREV,
            project_snapshot_id=_SNAP,
            requirements={"REQ-001": result_entry},
        ),
    )
    monkeypatch.setattr(
        repair_request_module,
        "load_requirement_state",
        lambda **_kwargs: SimpleNamespace(
            requirement_revision_id=_REQREV,
            project_snapshot_id=_SNAP,
            audit_cycle=1,
            requirements={
                "REQ-001": SimpleNamespace(
                    automated_status="confirmed_gap",
                    human_status="not_required",
                ),
            },
        ),
    )
    monkeypatch.setattr(
        repair_request_module,
        "required_blocking_requirement_ids",
        lambda _state: ("REQ-001",),
    )
    monkeypatch.setattr(
        repair_request_module,
        "audit_result_path",
        lambda *_args, **kwargs: (
            task_directory
            / "audit"
            / f"cycle-{kwargs['audit_cycle']:03d}"
            / "audit-result.json"
        ),
    )


def test_repair_required_replay_does_not_duplicate_rrq(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    task_directory = tmp_path / "task"
    task_directory.mkdir()

    _install_replay_repair_context(
        monkeypatch,
        task_directory,
    )

    gate = VerifiedGateDecision(
        status="blocked",
        task_id="task-1",
        audit_cycle=1,
        requirement_revision_id=_REQREV,
        project_snapshot_id=_SNAP,
        blocking_requirement_ids=("REQ-001",),
        pending_requirement_ids=(),
    )

    def make_service() -> tuple[
        TaskAuditCompletionRuntimeService,
        _ReplayRepairRuntime,
    ]:
        coordinator = _ReplayCoordinator(
            runtime_context=AutonomousInvocationContext(
                task_directory=task_directory,
                repository_path=tmp_path / "repo",
                claude_executable="fake-claude",
            ),
            gate=gate,
        )
        repair_runtime = _ReplayRepairRuntime(
            task_directory=task_directory,
        )
        return (
            TaskAuditCompletionRuntimeService(
                coordinator=cast(
                    TaskAuditCoordinator,
                    coordinator,
                ),
                repair_runtime=cast(
                    RepairRuntimeService,
                    repair_runtime,
                ),
            ),
            repair_runtime,
        )

    state = _exhausted_state(
        repository_path=str(tmp_path / "repo"),
    )

    # First entry: audit blocked -> repair round 1.
    service_1, _ = make_service()
    result_1 = service_1.run(
        state=state,
        model_max_turns=5,
        phase_b_max_interactions=2,
    )
    assert result_1.mode == "repair"
    assert result_1.repair_request is not None
    assert result_1.repair_request.repair_round == 1

    # Simulate an explicit-resume re-entry against the SAME durable repair
    # state (crash before Development consumed the repair PLAN). A fresh
    # service instance must reuse, never duplicate.
    reloaded = _exhausted_state(
        repository_path=str(tmp_path / "repo"),
    )
    service_2, repair_runtime_2 = make_service()
    result_2 = service_2.run(
        state=reloaded,
        model_max_turns=5,
        phase_b_max_interactions=2,
    )

    assert result_2.mode == "repair"
    assert result_2.repair_request is not None

    requests = list_repair_requests(
        task_directory=task_directory,
        expected_task_id="task-1",
    )
    # Exactly one durable Repair Request; the replay reused it.
    assert len(requests) == 1
    assert requests[0].repair_round == 1
    assert (
        result_2.repair_request.repair_request_id
        == requests[0].repair_request_id
    )
    assert repair_runtime_2.calls == 1


# ══════════════════════════════════════════════════════════════════
# TEST 9 — legacy task keeps existing resume semantics
# ══════════════════════════════════════════════════════════════════


def test_legacy_stage_decision_resume_semantics_unchanged(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    from long_agent_orchestrator.human_input_runtime import (
        HumanResolution,
        WaitingInputResult,
    )

    # Legacy task: no active Requirement Revision, stage_decision waiting.
    state = AutonomousState(
        task_id="legacy-1",
        repository_path="/tmp/repo",
        task_description="legacy semantics",
        base_commit="abc123",
        status="waiting_input",
        plan_required=False,
        handoff_ready=False,
        last_stage_result="stage_complete",
        pending_input_type="stage_decision",
    )
    state_root, task_directory = _setup_task(
        tmp_path,
        task_id="legacy-1",
        state=state,
    )

    _patch_resume_preconditions(monkeypatch)

    resolution = HumanResolution(
        schema_version=1,
        task_id="legacy-1",
        request_id="request-legacy",
        question="Continue?",
        recommendation="Continue",
        fallback="Stop",
        resolution="Continue",
        source="human",
        resolved_at="2026-08-06T00:00:00+00:00",
        input_type="stage_decision",
    )

    generic_calls: list[bool] = []

    def generic_handler(**_kwargs: object) -> WaitingInputResult:
        generic_calls.append(True)
        return WaitingInputResult(
            action="resolved",
            resolution=resolution,
        )

    monkeypatch.setattr(
        cli,
        "handle_waiting_input",
        generic_handler,
    )

    # The requirement-verification transition must never run for legacy.
    def forbidden_verification(*_args: object, **_kwargs: object) -> object:
        raise AssertionError(
            "requirement verification transition reached a "
            "legacy stage_decision task"
        )

    monkeypatch.setattr(
        cli,
        "resolve_requirement_verification_waiting",
        forbidden_verification,
    )

    lifecycle_calls: list[bool] = []

    def fake_lifecycle(**kwargs: object) -> Any:
        lifecycle_calls.append(True)
        return cast(
            AutonomousState,
            kwargs["state"],
        )

    monkeypatch.setattr(
        cli,
        "_continuous_loop",
        fake_lifecycle,
    )

    exit_code = main(
        _resume_argv(state_root, task_id="legacy-1")
    )

    # Legacy resolution still routes through the generic handler and
    # prepares the next stage (paused + stage_complete handoff).
    assert generic_calls == [True]
    # Round 2: the resolved decision continues into the deterministic
    # lifecycle loop in the SAME invocation instead of returning.
    assert lifecycle_calls == [True]
    assert exit_code == 1

    reloaded = load_autonomous_state(task_directory)
    assert reloaded is not None
    assert reloaded.status == "paused"
    assert reloaded.last_stage_result == "stage_complete"
    assert reloaded.handoff_ready is True
    assert reloaded.last_decision_source == "human"


# ══════════════════════════════════════════════════════════════════
# TEST 10 — crash/reload keeps the semantic next action
# ══════════════════════════════════════════════════════════════════


def test_crash_reload_keeps_semantic_next_action(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    state = _verification_waiting_state()
    state_root, task_directory = _setup_task(
        tmp_path,
        state=state,
    )

    _patch_resume_preconditions(monkeypatch)

    # First process instance: no response exists yet, so the real dedicated
    # handler keeps the legal waiting state.
    first_exit = main(_resume_argv(state_root))
    assert first_exit == 1

    # Simulate crash + new process instance: reload durable state fresh.
    reloaded = load_autonomous_state(task_directory)
    assert reloaded is not None
    assert reloaded.status == "waiting_input"
    assert (
        reloaded.pending_input_type
        == "requirement_verification"
    )

    # The human now submits the verification response out of band.
    _write_hvrq_artifacts(
        task_directory,
        response_status="verified",
    )

    audit = _ScriptedCompletionAudit(
        result_state_factory=_completed_from,
    )
    monkeypatch.setattr(
        cli,
        "_run_completion_audit_once",
        audit,
    )

    # Second process instance (after reload): the real runtime must apply
    # the response and re-audit.
    second_exit = main(_resume_argv(state_root))

    # Same semantic next action as a non-crashed run: apply evidence,
    # update Requirement State, re-audit, complete.
    assert second_exit == 0
    assert len(audit.calls) == 1

    requirement_state = load_requirement_state(
        task_directory=task_directory
    )
    assert (
        requirement_state
        .requirements[_REQ_ID]
        .human_status
        == "verified"
    )

    final_state = load_autonomous_state(task_directory)
    assert final_state is not None
    assert final_state.status == "completed"
    assert final_state.last_stage_result == "task_complete"

    # Idempotence: evidence and commit were created exactly once.
    evidence = list_evidence(
        task_directory=task_directory,
        audit_cycle=1,
    )
    human_evidence = tuple(
        item
        for item in evidence
        if item.producer == "human"
        and item.requirement_id == _REQ_ID
    )
    assert len(human_evidence) == 1
