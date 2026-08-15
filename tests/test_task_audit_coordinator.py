"""Resume-aware vNext Task Auditor coordinator tests."""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace
from typing import Literal, cast

import pytest

import long_agent_orchestrator.task_audit_coordinator as coordinator
from long_agent_orchestrator.audit_cycle_resolution import (
    AuditCycleResolution,
)
from long_agent_orchestrator.audit_result import (
    AuditResultValidationError,
    AuditResultValidationIssue,
)
from long_agent_orchestrator.audit_result_canonicalization import (
    AuditResultCanonicalizationError,
)
from long_agent_orchestrator.autonomous_runtime import (
    AutonomousInvocationContext,
)
from long_agent_orchestrator.autonomous_state import (
    AutonomousState,
)
from long_agent_orchestrator.phase_a_planning_service import (
    PhaseAPlanningService,
)
from long_agent_orchestrator.phase_b_final_verdict_service import (
    PhaseBFinalVerdictProtocolError,
    PhaseBFinalVerdictService,
)
from long_agent_orchestrator.phase_b_orchestration_service import (
    PhaseBOrchestrationService,
)
from long_agent_orchestrator.phase_b_protocol import (
    CandidatePhaseBTurn,
)
from long_agent_orchestrator.phase_b_transaction import (
    PhaseBTransactionState,
)
from long_agent_orchestrator.task_audit_coordinator import (
    TaskAuditCoordinator,
    TaskAuditCoordinatorCheckpointError,
)
from long_agent_orchestrator.verified_gate import (
    VerifiedGateDecision,
)


def _state(
    task_id: str = "task-1",
) -> AutonomousState:
    return cast(
        AutonomousState,
        SimpleNamespace(
            task_id=(
                task_id
            ),
        ),
    )


def _resolution(
    mode: str = "resumed",
) -> AuditCycleResolution:
    if mode == "legacy":
        return AuditCycleResolution(
            mode="legacy",
            audit_cycle=None,
            requirement_revision_id=None,
            project_snapshot_id=None,
            bootstrap=None,
        )

    return AuditCycleResolution(
        mode=cast(
            Literal[
                "legacy",
                "resumed",
                "bootstrapped",
            ],
            mode,
        ),
        audit_cycle=1,
        requirement_revision_id=(
            "REQREV-000001"
        ),
        project_snapshot_id=(
            "SNAP-000001"
        ),
        bootstrap=None,
    )


def _terminal_turn() -> CandidatePhaseBTurn:
    return CandidatePhaseBTurn(
        phase_complete=True,
    )


def _nonterminal_turn() -> CandidatePhaseBTurn:
    return cast(
        CandidatePhaseBTurn,
        SimpleNamespace(
            phase_complete=False,
        ),
    )


def _transaction(
    transaction_id: str,
    *,
    committed: bool,
    terminal: bool,
) -> PhaseBTransactionState:
    return cast(
        PhaseBTransactionState,
        SimpleNamespace(
            committed=(
                committed
            ),
            intent=(
                SimpleNamespace(
                    transaction_id=(
                        transaction_id
                    ),
                    candidate_turn=(
                        _terminal_turn()
                        if terminal
                        else _nonterminal_turn()
                    ),
                )
            ),
        ),
    )


def _gate(
    status: str = "allowed",
) -> VerifiedGateDecision:
    return VerifiedGateDecision(
        status=cast(
            Literal[
                "allowed",
                "blocked",
                "pending",
            ],
            status,
        ),
        task_id="task-1",
        audit_cycle=1,
        requirement_revision_id=(
            "REQREV-000001"
        ),
        project_snapshot_id=(
            "SNAP-000001"
        ),
        blocking_requirement_ids=(),
        pending_requirement_ids=(),
    )


class _FakePhaseA:
    def __init__(
        self,
        events: list[str],
    ) -> None:
        self.events = events

    def run(
        self,
        **kwargs: object,
    ) -> object:
        self.events.append(
            "phase_a"
        )

        return SimpleNamespace(
            state=(
                kwargs[
                    "state"
                ]
            )
        )


class _FakePhaseB:
    def __init__(
        self,
        events: list[str],
        *,
        state: AutonomousState | None = None,
    ) -> None:
        self.events = events
        self.state = state

    def run(
        self,
        **kwargs: object,
    ) -> object:
        self.events.append(
            "phase_b"
        )

        return SimpleNamespace(
            state=(
                self.state
                if self.state is not None
                else kwargs[
                    "state"
                ]
            ),
            phase_complete_requested=True,
            interaction_count=1,
            recovered_transaction_ids=(),
            committed_transaction_ids=(
                "PBTXN-000001",
            ),
            final_turn=(
                _terminal_turn()
            ),
        )


class _FakeFinalVerdict:
    def __init__(
        self,
        events: list[str],
        *,
        state: AutonomousState | None = None,
    ) -> None:
        self.events = events
        self.state = state
        self.calls: list[
            dict[str, object]
        ] = []

    def run(
        self,
        **kwargs: object,
    ) -> object:
        self.events.append(
            "final_verdict"
        )

        self.calls.append(
            dict(
                kwargs
            )
        )

        orchestration = (
            kwargs[
                "orchestration"
            ]
        )

        return SimpleNamespace(
            state=(
                self.state
                if self.state is not None
                else orchestration
                .state
            )
        )


def _service(
    tmp_path: Path,
    events: list[str],
    *,
    phase_b_state: (
        AutonomousState
        | None
    ) = None,
    final_state: (
        AutonomousState
        | None
    ) = None,
) -> tuple[
    TaskAuditCoordinator,
    _FakePhaseA,
    _FakePhaseB,
    _FakeFinalVerdict,
]:
    runtime = (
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

    phase_a = _FakePhaseA(
        events
    )

    phase_b = _FakePhaseB(
        events,
        state=phase_b_state,
    )

    final = _FakeFinalVerdict(
        events,
        state=final_state,
    )

    service = TaskAuditCoordinator(
        runtime=runtime,
        phase_a=cast(
            PhaseAPlanningService,
            phase_a,
        ),
        phase_b=cast(
            PhaseBOrchestrationService,
            phase_b,
        ),
        final_verdict=cast(
            PhaseBFinalVerdictService,
            final,
        ),
    )

    return (
        service,
        phase_a,
        phase_b,
        final,
    )


def _install_common(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    events: list[str],
    *,
    resolution_mode: str = "resumed",
    plan_exists: bool,
    result_exists: bool,
    transactions: tuple[
        PhaseBTransactionState,
        ...
    ] = (),
    outstanding_check_ids: tuple[str, ...] = (),
    gate_status: str = "allowed",
) -> None:
    task = (
        tmp_path
        / "task"
    )

    task.mkdir(
        parents=True,
        exist_ok=True,
    )

    repo = (
        tmp_path
        / "repo"
    )

    repo.mkdir(
        parents=True,
        exist_ok=True,
    )

    plan = (
        task
        / "audit-plan.json"
    )

    result = (
        task
        / "audit-result.json"
    )

    if plan_exists:
        plan.write_text(
            "{}",
            encoding="utf-8",
        )

    if result_exists:
        result.write_text(
            "{}",
            encoding="utf-8",
        )

    monkeypatch.setattr(
        coordinator,
        "resolve_vnext_audit_cycle",
        lambda **_: (
            _resolution(
                resolution_mode
            )
        ),
    )

    monkeypatch.setattr(
        coordinator,
        "audit_plan_path",
        lambda *_: plan,
    )

    monkeypatch.setattr(
        coordinator,
        "audit_result_path",
        lambda *_args, **_kwargs: (
            result
        ),
    )

    def load_plan(
        **_: object,
    ) -> object:
        events.append(
            "load_plan"
        )

        return SimpleNamespace()

    monkeypatch.setattr(
        coordinator,
        "load_audit_plan",
        load_plan,
    )

    def list_transactions(
        **_: object,
    ) -> tuple[
        PhaseBTransactionState,
        ...
    ]:
        events.append(
            "transactions"
        )

        return transactions

    monkeypatch.setattr(
        coordinator,
        "list_phase_b_transactions",
        list_transactions,
    )

    monkeypatch.setattr(
        coordinator,
        "build_phase_b_audit_context",
        lambda **_: SimpleNamespace(
            outstanding_check_ids=(
                outstanding_check_ids
            ),
        ),
    )

    def evaluate(
        **kwargs: object,
    ) -> VerifiedGateDecision:
        events.append(
            "gate"
        )

        assert (
            kwargs[
                "expected_task_id"
            ]
            == "task-1"
        )

        return _gate(
            gate_status
        )

    monkeypatch.setattr(
        coordinator,
        "evaluate_verified_gate",
        evaluate,
    )


def test_legacy_resolution_returns_without_task_auditor_work(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    events: list[
        str
    ] = []

    service, _, _, _ = (
        _service(
            tmp_path,
            events,
        )
    )

    monkeypatch.setattr(
        coordinator,
        "resolve_vnext_audit_cycle",
        lambda **_: (
            _resolution(
                "legacy"
            )
        ),
    )

    result = service.run(
        state=_state(),
        model_max_turns=7,
        phase_b_max_interactions=9,
    )

    assert (
        result.is_legacy
        is True
    )

    assert (
        result.gate_decision
        is None
    )

    assert (
        result.phase_a_ran
        is False
    )

    assert (
        result.phase_b_ran
        is False
    )

    assert events == []


def test_fresh_cycle_runs_full_pipeline(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    events: list[
        str
    ] = []

    _install_common(
        monkeypatch,
        tmp_path,
        events,
        plan_exists=False,
        result_exists=False,
    )

    service, _, _, _ = (
        _service(
            tmp_path,
            events,
        )
    )

    result = service.run(
        state=_state(),
        model_max_turns=7,
        phase_b_max_interactions=9,
    )

    assert (
        result.phase_a_ran
        is True
    )

    assert (
        result.phase_b_ran
        is True
    )

    assert (
        result.final_verdict_ran
        is True
    )

    assert (
        result.gate_decision
        is not None
    )

    assert events == [
        "transactions",
        "phase_a",
        "transactions",
        "phase_b",
        "final_verdict",
        "gate",
    ]


def test_existing_plan_skips_phase_a(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    events: list[
        str
    ] = []

    _install_common(
        monkeypatch,
        tmp_path,
        events,
        plan_exists=True,
        result_exists=False,
    )

    service, _, _, _ = (
        _service(
            tmp_path,
            events,
        )
    )

    result = service.run(
        state=_state(),
        model_max_turns=5,
        phase_b_max_interactions=8,
    )

    assert (
        result.phase_a_ran
        is False
    )

    assert events == [
        "load_plan",
        "transactions",
        "phase_b",
        "final_verdict",
        "gate",
    ]


def test_existing_audit_result_skips_all_model_phases(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    events: list[
        str
    ] = []

    _install_common(
        monkeypatch,
        tmp_path,
        events,
        plan_exists=True,
        result_exists=True,
    )

    service, _, _, _ = (
        _service(
            tmp_path,
            events,
        )
    )

    result = service.run(
        state=_state(),
        model_max_turns=5,
        phase_b_max_interactions=8,
    )

    assert (
        result.phase_a_ran
        is False
    )

    assert (
        result.phase_b_ran
        is False
    )

    assert (
        result.final_verdict_ran
        is False
    )

    assert events == [
        "gate",
    ]


def test_committed_terminal_transaction_skips_new_phase_b_model_work(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    events: list[
        str
    ] = []

    terminal = (
        _transaction(
            "PBTXN-000002",
            committed=True,
            terminal=True,
        )
    )

    _install_common(
        monkeypatch,
        tmp_path,
        events,
        plan_exists=True,
        result_exists=False,
        transactions=(
            _transaction(
                "PBTXN-000001",
                committed=True,
                terminal=False,
            ),
            terminal,
        ),
    )

    service, _, _, final = (
        _service(
            tmp_path,
            events,
        )
    )

    result = service.run(
        state=_state(),
        model_max_turns=4,
        phase_b_max_interactions=6,
    )

    assert (
        result.phase_b_ran
        is False
    )

    assert (
        result.recovered_terminal_transaction_id
        == "PBTXN-000002"
    )

    assert events == [
        "load_plan",
        "transactions",
        "final_verdict",
        "gate",
    ]

    orchestration = (
        final.calls[
            0
        ][
            "orchestration"
        ]
    )

    assert (
        orchestration
        .phase_complete_requested
        is True
    )

    assert (
        orchestration
        .interaction_count
        == 0
    )

    assert (
        orchestration
        .final_turn
        == terminal
        .intent
        .candidate_turn
    )


def test_incomplete_terminal_transaction_is_left_for_phase_b_reconciliation(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    events: list[
        str
    ] = []

    _install_common(
        monkeypatch,
        tmp_path,
        events,
        plan_exists=True,
        result_exists=False,
        transactions=(
            _transaction(
                "PBTXN-000001",
                committed=False,
                terminal=True,
            ),
        ),
    )

    service, _, _, _ = (
        _service(
            tmp_path,
            events,
        )
    )

    result = service.run(
        state=_state(),
        model_max_turns=4,
        phase_b_max_interactions=6,
    )

    assert (
        result.phase_b_ran
        is True
    )

    assert (
        result.recovered_terminal_transaction_id
        is None
    )

    assert events == [
        "load_plan",
        "transactions",
        "phase_b",
        "final_verdict",
        "gate",
    ]


def test_transactions_before_audit_plan_fail_closed(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    events: list[
        str
    ] = []

    _install_common(
        monkeypatch,
        tmp_path,
        events,
        plan_exists=False,
        result_exists=False,
        transactions=(
            _transaction(
                "PBTXN-000001",
                committed=True,
                terminal=False,
            ),
        ),
    )

    service, _, _, _ = (
        _service(
            tmp_path,
            events,
        )
    )

    with pytest.raises(
        TaskAuditCoordinatorCheckpointError,
        match="before audit-plan",
    ):
        service.run(
            state=_state(),
            model_max_turns=4,
            phase_b_max_interactions=6,
        )

    assert events == [
        "transactions",
    ]


def test_multiple_committed_terminal_transactions_fail_closed(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    events: list[
        str
    ] = []

    _install_common(
        monkeypatch,
        tmp_path,
        events,
        plan_exists=True,
        result_exists=False,
        transactions=(
            _transaction(
                "PBTXN-000001",
                committed=True,
                terminal=True,
            ),
            _transaction(
                "PBTXN-000002",
                committed=True,
                terminal=True,
            ),
        ),
    )

    service, _, _, _ = (
        _service(
            tmp_path,
            events,
        )
    )

    with pytest.raises(
        TaskAuditCoordinatorCheckpointError,
        match="multiple committed terminal",
    ):
        service.run(
            state=_state(),
            model_max_turns=4,
            phase_b_max_interactions=6,
        )


def test_committed_terminal_must_be_final_transaction(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    events: list[
        str
    ] = []

    _install_common(
        monkeypatch,
        tmp_path,
        events,
        plan_exists=True,
        result_exists=False,
        transactions=(
            _transaction(
                "PBTXN-000001",
                committed=True,
                terminal=True,
            ),
            _transaction(
                "PBTXN-000002",
                committed=False,
                terminal=False,
            ),
        ),
    )

    service, _, _, _ = (
        _service(
            tmp_path,
            events,
        )
    )

    with pytest.raises(
        TaskAuditCoordinatorCheckpointError,
        match="not the final",
    ):
        service.run(
            state=_state(),
            model_max_turns=4,
            phase_b_max_interactions=6,
        )


def test_state_is_threaded_from_phase_b_through_final_verdict_to_gate(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    events: list[
        str
    ] = []

    _install_common(
        monkeypatch,
        tmp_path,
        events,
        plan_exists=True,
        result_exists=False,
    )

    phase_b_state = (
        _state(
            "task-1"
        )
    )

    final_state = (
        _state(
            "task-1"
        )
    )

    service, _, _, _ = (
        _service(
            tmp_path,
            events,
            phase_b_state=(
                phase_b_state
            ),
            final_state=(
                final_state
            ),
        )
    )

    result = service.run(
        state=_state(),
        model_max_turns=4,
        phase_b_max_interactions=6,
    )

    assert (
        result.state
        is final_state
    )


@pytest.mark.parametrize(
    (
        "model_max_turns",
        "phase_b_max_interactions",
    ),
    [
        (0, 1),
        (-1, 1),
        (True, 1),
        (1, 0),
        (1, -1),
        (1, True),
    ],
)
def test_positive_limits_required(
    tmp_path: Path,
    model_max_turns: object,
    phase_b_max_interactions: object,
) -> None:
    events: list[
        str
    ] = []

    service, _, _, _ = (
        _service(
            tmp_path,
            events,
        )
    )

    with pytest.raises(
        ValueError,
        match="positive integer",
    ):
        service.run(
            state=_state(),
            model_max_turns=cast(
                int,
                model_max_turns,
            ),
            phase_b_max_interactions=cast(
                int,
                phase_b_max_interactions,
            ),
        )



def test_committed_terminal_checkpoint_with_outstanding_checks_is_rejected(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    events: list[str] = []

    terminal = _transaction(
        "PBTXN-000002",
        committed=True,
        terminal=True,
    )

    _install_common(
        monkeypatch,
        tmp_path,
        events,
        plan_exists=True,
        result_exists=False,
        transactions=(
            _transaction(
                "PBTXN-000001",
                committed=True,
                terminal=False,
            ),
            terminal,
        ),
        outstanding_check_ids=(
            "CHK-000001",
        ),
    )

    service, _, phase_b, final = _service(
        tmp_path,
        events,
    )

    def forbidden_run(
        **_: object,
    ) -> object:
        raise AssertionError(
            "no later Phase B or Final Verdict work "
            "may run from an invalid terminal checkpoint"
        )

    monkeypatch.setattr(
        phase_b,
        "run",
        forbidden_run,
    )
    monkeypatch.setattr(
        final,
        "run",
        forbidden_run,
    )

    with pytest.raises(
        coordinator.TaskAuditCoordinatorCheckpointError,
        match=(
            "terminal completeness.*CHK-000001"
        ),
    ):
        service.run(
            state=_state(),
            model_max_turns=4,
            phase_b_max_interactions=6,
        )


# ---------------------------------------------------------------
# Protocol correction feedback rendering
# ---------------------------------------------------------------


def test_direct_canonicalization_error_feedback_keeps_issue_detail(
) -> None:
    """Directly raised Canonicalizer rejections render structured issues.

    Canonicalizer errors reach the coordinator directly (no wrapper, no
    chained cause), so the exception itself must be inspected for issues.
    """

    error = (
        AuditResultCanonicalizationError(
            (
                AuditResultValidationIssue(
                    type=(
                        "unknown_clause_support"
                    ),
                    requirement_id=(
                        "REQ-FLOW-001"
                    ),
                    artifact_id=(
                        "first_person_3d_scene_entry"
                    ),
                    detail=(
                        "authoritative cover clauses "
                        "are REQ, ACC-1, FAIL-1"
                    ),
                ),
            )
        )
    )

    feedback = (
        coordinator
        ._protocol_correction_feedback(
            error
        )
    )

    assert (
        "- type: unknown_clause_support"
        in feedback
    )
    assert (
        "; requirement: REQ-FLOW-001"
        in feedback
    )
    assert (
        "; artifact_id: "
        "first_person_3d_scene_entry"
        in feedback
    )
    assert (
        "; detail: authoritative cover "
        "clauses are REQ, ACC-1, FAIL-1"
        in feedback
    )


def test_missing_requirements_feedback_lists_requirement_ids(
) -> None:
    """missing_requirements IDs live only in issue detail.

    Both the fallback summary and the structured rendering must surface
    them, or a correction attempt cannot know which Requirements to add.
    """

    error = (
        AuditResultCanonicalizationError(
            (
                AuditResultValidationIssue(
                    type=(
                        "missing_requirements"
                    ),
                    detail=(
                        "REQ-AMMO-003,"
                        "REQ-QUALITY-003"
                    ),
                ),
            )
        )
    )

    feedback = (
        coordinator
        ._protocol_correction_feedback(
            error
        )
    )

    assert (
        "- type: missing_requirements"
        in feedback
    )
    assert (
        "; detail: REQ-AMMO-003,"
        "REQ-QUALITY-003"
        in feedback
    )

    # The bounded str() fallback keeps the IDs too.
    assert (
        "missing_requirements"
        "{REQ-AMMO-003,REQ-QUALITY-003}"
        in str(
            error
        )
    )


def test_validator_error_feedback_direct_and_via_cause(
) -> None:
    """Existing validator rejections keep rendering structured issues.

    The validator error may reach the coordinator directly or chained as
    the cause of a protocol error; both paths must stay actionable.
    """

    validator_error = (
        AuditResultValidationError(
            (
                AuditResultValidationIssue(
                    type=(
                        "coverage_evidence_not_declared"
                    ),
                    requirement_id=(
                        "REQ-AMMO-003"
                    ),
                    artifact_id=(
                        "EVID-000702"
                    ),
                ),
            )
        )
    )

    direct = (
        coordinator
        ._protocol_correction_feedback(
            validator_error
        )
    )

    assert (
        "- type: "
        "coverage_evidence_not_declared"
        in direct
    )
    assert (
        "; requirement: REQ-AMMO-003"
        in direct
    )
    assert (
        "; artifact_id: EVID-000702"
        in direct
    )

    try:
        raise (
            PhaseBFinalVerdictProtocolError(
                "final verdict rejected"
            )
        ) from validator_error
    except (
        PhaseBFinalVerdictProtocolError
    ) as exc:
        chained = (
            coordinator
            ._protocol_correction_feedback(
                exc
            )
        )

    assert (
        "- type: "
        "coverage_evidence_not_declared"
        in chained
    )
    assert (
        "; requirement: REQ-AMMO-003"
        in chained
    )
    assert (
        "; artifact_id: EVID-000702"
        in chained
    )


def test_validation_error_summary_renders_detail_bounded(
) -> None:
    """The model-facing summary preserves detail deterministically."""

    error = (
        AuditResultValidationError(
            (
                AuditResultValidationIssue(
                    type=(
                        "missing_requirements"
                    ),
                    detail=(
                        "REQ-001,REQ-002"
                    ),
                ),
                AuditResultValidationIssue(
                    type=(
                        "unknown_evidence_reference"
                    ),
                    requirement_id=(
                        "REQ-001"
                    ),
                    artifact_id=(
                        "EVID-999999"
                    ),
                ),
            )
        )
    )

    rendered = (
        str(
            error
        )
    )

    assert (
        "missing_requirements"
        "{REQ-001,REQ-002}"
        in rendered
    )
    assert (
        "unknown_evidence_reference"
        "[REQ-001][EVID-999999]"
        in rendered
    )

    huge = (
        AuditResultValidationError(
            (
                AuditResultValidationIssue(
                    type=(
                        "missing_requirements"
                    ),
                    detail=(
                        "x" * 500
                    ),
                ),
            )
        )
    )

    assert (
        str(
            huge
        )
        .endswith(
            "x" * 160
            + "...}"
        )
    )
