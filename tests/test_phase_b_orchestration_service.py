"""Phase B multi-turn Controller orchestration tests."""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace
from typing import cast

import pytest

import long_agent_orchestrator.phase_b_orchestration_service as orchestration
from long_agent_orchestrator.audit_protocol_budget import (
    AuditProtocolBudgetExhaustedError,
    load_protocol_correction_record,
)
from long_agent_orchestrator.autonomous_runtime import (
    AutonomousInvocationContext,
)
from long_agent_orchestrator.autonomous_state import (
    AutonomousState,
)
from long_agent_orchestrator.phase_b_auditor_turn_service import (
    PhaseBAuditorTurnProtocolError,
    PhaseBAuditorTurnService,
)
from long_agent_orchestrator.phase_b_orchestration_service import (
    PhaseBInteractionLimitError,
    PhaseBOrchestrationService,
)
from long_agent_orchestrator.phase_b_protocol import (
    CandidatePhaseBTurn,
    parse_candidate_phase_b_turn,
)
from long_agent_orchestrator.repair_budget import (
    current_repair_round,
)


def _state(
    repository: Path,
) -> AutonomousState:
    return cast(
        AutonomousState,
        SimpleNamespace(
            task_id="task-1",
            repository_path=str(
                repository
            ),
        ),
    )


def _nonterminal_turn(
) -> CandidatePhaseBTurn:
    return (
        parse_candidate_phase_b_turn(
            {
                "schema_version": 1,
                "observations": [
                    {
                        "check_id": (
                            "CHK-000001"
                        ),
                        "evidence_type": (
                            "static_inspection"
                        ),
                        "result": "supports",
                        "summary": (
                            "Inspected the "
                            "snapshot-only product."
                        ),
                        "details": {},
                        "artifacts": [],
                    }
                ],
                "phase_complete": False,
            }
        )
    )


def _terminal_turn(
) -> CandidatePhaseBTurn:
    return (
        parse_candidate_phase_b_turn(
            {
                "schema_version": 1,
                "phase_complete": True,
            }
        )
    )


class _FakeAuditorTurnService:
    def __init__(
        self,
        *,
        repository: Path,
        task_directory: Path,
        turns: list[
            CandidatePhaseBTurn | BaseException
        ],
        events: list[str],
    ) -> None:
        self.turns = list(
            turns
        )
        self.events = events
        self.feedback: list[str | None] = []
        self.resume_session_ids: list[str | None] = []
        self.calls: list[
            tuple[
                int,
                int,
            ]
        ] = []

        self.invocation = (
            SimpleNamespace(
                runtime=(
                    AutonomousInvocationContext(
                        task_directory=(
                            task_directory
                        ),
                        repository_path=(
                            repository
                        ),
                        claude_executable=(
                            "fake-claude"
                        ),
                    )
                )
            )
        )

    def run(
        self,
        *,
        state: AutonomousState,
        audit_cycle: int,
        max_turns: int,
        protocol_correction_feedback: str | None = None,
        resume_session_id: str | None = None,
    ) -> object:
        self.events.append(
            "auditor"
        )
        self.feedback.append(
            protocol_correction_feedback
        )
        self.resume_session_ids.append(
            resume_session_id
        )

        self.calls.append(
            (
                audit_cycle,
                max_turns,
            )
        )

        if not self.turns:
            raise AssertionError(
                "unexpected extra Auditor turn"
            )

        item = self.turns.pop(0)

        if isinstance(
            item,
            BaseException,
        ):
            raise item

        return SimpleNamespace(
            state=state,
            candidate_turn=item,
            invocation=SimpleNamespace(
                outcome=SimpleNamespace(
                    result=SimpleNamespace(
                        session_id=(
                            f"session-{len(self.calls)}"
                        ),
                    ),
                ),
            ),
        )


def _service(
    *,
    repository: Path,
    task_directory: Path,
    turns: list[
        CandidatePhaseBTurn | BaseException
    ],
    events: list[str],
) -> tuple[
    PhaseBOrchestrationService,
    _FakeAuditorTurnService,
]:
    fake = (
        _FakeAuditorTurnService(
            repository=repository,
            task_directory=(
                task_directory
            ),
            turns=turns,
            events=events,
        )
    )

    service = (
        PhaseBOrchestrationService(
            auditor_turn_service=cast(
                PhaseBAuditorTurnService,
                fake,
            )
        )
    )

    return service, fake


def _install_controller_pipeline(
    *,
    monkeypatch: pytest.MonkeyPatch,
    events: list[str],
    incomplete_turn: (
        CandidatePhaseBTurn | None
    ) = None,
) -> None:
    if incomplete_turn is None:
        incomplete = None
    else:
        incomplete = (
            SimpleNamespace(
                intent=SimpleNamespace(
                    transaction_id=(
                        "PBTXN-000099"
                    ),
                    candidate_turn=(
                        incomplete_turn
                    ),
                ),
                committed=False,
            )
        )

    monkeypatch.setattr(
        orchestration,
        "find_incomplete_phase_b_transaction",
        lambda **_: incomplete,
    )

    transaction_number = 0

    def preflight(
        **kwargs: object,
    ) -> object:
        events.append(
            "preflight"
        )

        turn = cast(
            CandidatePhaseBTurn,
            kwargs[
                "turn"
            ],
        )

        return SimpleNamespace(
            project_snapshot_id=(
                "SNAP-000001"
            ),
            phase_complete_requested=(
                turn.phase_complete
            ),
        )

    def create_intent(
        **kwargs: object,
    ) -> object:
        nonlocal transaction_number

        events.append(
            "intent"
        )

        transaction_number += 1

        return SimpleNamespace(
            transaction_id=(
                "PBTXN-"
                f"{transaction_number:06d}"
            )
        )

    def reconcile(
        **kwargs: object,
    ) -> object:
        transaction_id = str(
            kwargs[
                "transaction_id"
            ]
        )

        events.append(
            "reconcile:"
            + transaction_id
        )

        return SimpleNamespace(
            transaction=(
                SimpleNamespace(
                    committed=True
                )
            )
        )

    monkeypatch.setattr(
        orchestration,
        "preflight_phase_b_turn",
        preflight,
    )

    monkeypatch.setattr(
        orchestration,
        "create_phase_b_transaction_intent",
        create_intent,
    )

    monkeypatch.setattr(
        orchestration,
        "reconcile_phase_b_transaction",
        reconcile,
    )


def test_multiturn_loop_commits_each_turn_before_next_auditor(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    repository = (
        tmp_path / "repository"
    )
    repository.mkdir()

    task = (
        tmp_path / "task"
    )
    task.mkdir()

    events: list[str] = []

    _install_controller_pipeline(
        monkeypatch=monkeypatch,
        events=events,
    )

    service, fake = _service(
        repository=repository,
        task_directory=task,
        turns=[
            _nonterminal_turn(),
            _terminal_turn(),
        ],
        events=events,
    )

    result = service.run(
        state=_state(
            repository
        ),
        audit_cycle=1,
        model_max_turns=7,
        max_interactions=5,
    )

    assert (
        result.phase_complete_requested
        is True
    )

    assert (
        result.interaction_count
        == 2
    )

    assert (
        result.committed_transaction_ids
        == (
            "PBTXN-000001",
            "PBTXN-000002",
        )
    )

    assert (
        result.recovered_transaction_ids
        == ()
    )

    assert (
        result.final_turn.phase_complete
        is True
    )

    assert fake.calls == [
        (
            1,
            7,
        ),
        (
            1,
            7,
        ),
    ]

    assert events == [
        "auditor",
        "preflight",
        "intent",
        "reconcile:PBTXN-000001",
        "auditor",
        "preflight",
        "intent",
        "reconcile:PBTXN-000002",
    ]


def test_incomplete_nonterminal_transaction_recovers_before_new_auditor(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    repository = (
        tmp_path / "repository"
    )
    repository.mkdir()

    task = (
        tmp_path / "task"
    )
    task.mkdir()

    events: list[str] = []

    _install_controller_pipeline(
        monkeypatch=monkeypatch,
        events=events,
        incomplete_turn=(
            _nonterminal_turn()
        ),
    )

    service, fake = _service(
        repository=repository,
        task_directory=task,
        turns=[
            _terminal_turn(),
        ],
        events=events,
    )

    result = service.run(
        state=_state(
            repository
        ),
        audit_cycle=1,
        model_max_turns=4,
        max_interactions=3,
    )

    assert (
        result.recovered_transaction_ids
        == (
            "PBTXN-000099",
        )
    )

    assert (
        result.committed_transaction_ids
        == (
            "PBTXN-000001",
        )
    )

    assert fake.calls == [
        (
            1,
            4,
        )
    ]

    assert events == [
        "reconcile:PBTXN-000099",
        "auditor",
        "preflight",
        "intent",
        "reconcile:PBTXN-000001",
    ]


def test_incomplete_terminal_transaction_recovers_without_new_model_call(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    repository = (
        tmp_path / "repository"
    )
    repository.mkdir()

    task = (
        tmp_path / "task"
    )
    task.mkdir()

    events: list[str] = []

    terminal = (
        _terminal_turn()
    )

    _install_controller_pipeline(
        monkeypatch=monkeypatch,
        events=events,
        incomplete_turn=terminal,
    )

    service, fake = _service(
        repository=repository,
        task_directory=task,
        turns=[],
        events=events,
    )

    result = service.run(
        state=_state(
            repository
        ),
        audit_cycle=1,
        model_max_turns=4,
        max_interactions=3,
    )

    assert (
        result.phase_complete_requested
        is True
    )

    assert (
        result.interaction_count
        == 0
    )

    assert (
        result.final_turn
        == terminal
    )

    assert fake.calls == []

    assert events == [
        "preflight",
        "reconcile:PBTXN-000099",
    ]


def test_terminal_turn_is_transactionally_committed_before_return(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    repository = (
        tmp_path / "repository"
    )
    repository.mkdir()

    task = (
        tmp_path / "task"
    )
    task.mkdir()

    events: list[str] = []

    _install_controller_pipeline(
        monkeypatch=monkeypatch,
        events=events,
    )

    service, _ = _service(
        repository=repository,
        task_directory=task,
        turns=[
            _terminal_turn(),
        ],
        events=events,
    )

    result = service.run(
        state=_state(
            repository
        ),
        audit_cycle=1,
        model_max_turns=2,
        max_interactions=1,
    )

    assert (
        result.phase_complete_requested
        is True
    )

    assert events == [
        "auditor",
        "preflight",
        "intent",
        "reconcile:PBTXN-000001",
    ]


def test_interaction_limit_fails_closed_after_committed_nonterminal_turns(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    repository = (
        tmp_path / "repository"
    )
    repository.mkdir()

    task = (
        tmp_path / "task"
    )
    task.mkdir()

    events: list[str] = []

    _install_controller_pipeline(
        monkeypatch=monkeypatch,
        events=events,
    )

    service, fake = _service(
        repository=repository,
        task_directory=task,
        turns=[
            _nonterminal_turn(),
            _nonterminal_turn(),
            _nonterminal_turn(),
        ],
        events=events,
    )

    with pytest.raises(
        PhaseBInteractionLimitError,
        match="interaction limit",
    ):
        service.run(
            state=_state(
                repository
            ),
            audit_cycle=1,
            model_max_turns=11,
            max_interactions=2,
        )

    assert fake.calls == [
        (
            1,
            11,
        ),
        (
            1,
            11,
        ),
        (
            1,
            11,
        ),
    ]

    assert events == [
        "auditor",
        "preflight",
        "intent",
        "reconcile:PBTXN-000001",
        "auditor",
        "preflight",
        "intent",
        "reconcile:PBTXN-000002",
        "auditor",
        "preflight",
    ]


@pytest.mark.parametrize(
    (
        "model_max_turns",
        "max_interactions",
        "message",
    ),
    [
        (
            0,
            1,
            "model_max_turns",
        ),
        (
            1,
            0,
            "max_interactions",
        ),
        (
            True,
            1,
            "model_max_turns",
        ),
        (
            1,
            False,
            "max_interactions",
        ),
    ],
)
def test_limits_require_positive_integers(
    tmp_path: Path,
    model_max_turns: object,
    max_interactions: object,
    message: str,
) -> None:
    repository = (
        tmp_path / "repository"
    )
    repository.mkdir()

    task = (
        tmp_path / "task"
    )
    task.mkdir()

    service, _ = _service(
        repository=repository,
        task_directory=task,
        turns=[],
        events=[],
    )

    with pytest.raises(
        ValueError,
        match=message,
    ):
        service.run(
            state=_state(
                repository
            ),
            audit_cycle=1,
            model_max_turns=cast(
                int,
                model_max_turns,
            ),
            max_interactions=cast(
                int,
                max_interactions,
            ),
        )



def test_incomplete_terminal_transaction_rejects_invalid_legacy_checkpoint(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    from long_agent_orchestrator.phase_b_ingestion import (
        PhaseBPreflightIssue,
        PhaseBPreflightValidationError,
    )

    repository = tmp_path / "repository"
    repository.mkdir()

    task = tmp_path / "task"
    task.mkdir()

    events: list[str] = []
    terminal = _terminal_turn()

    _install_controller_pipeline(
        monkeypatch=monkeypatch,
        events=events,
        incomplete_turn=terminal,
    )

    def reject_terminal(
        **_: object,
    ) -> object:
        events.append("preflight:reject")
        raise PhaseBPreflightValidationError(
            (
                PhaseBPreflightIssue(
                    action_kind="phase_complete",
                    action_index=1,
                    type="premature_phase_complete",
                    check_id="CHK-000001",
                    requirement_id="REQ-001",
                    detail=(
                        "legacy terminal still has "
                        "an outstanding Check"
                    ),
                ),
            )
        )

    monkeypatch.setattr(
        orchestration,
        "preflight_phase_b_turn",
        reject_terminal,
    )

    service, fake = _service(
        repository=repository,
        task_directory=task,
        turns=[],
        events=events,
    )

    with pytest.raises(
        orchestration.PhaseBOrchestrationError,
        match="refusing to reconcile",
    ):
        service.run(
            state=_state(repository),
            audit_cycle=1,
            model_max_turns=4,
            max_interactions=3,
        )

    assert fake.calls == []
    assert events == [
        "preflight:reject",
    ]


def test_schema_invalid_turn_uses_durable_protocol_correction(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    repository = tmp_path / "repository"
    repository.mkdir()

    task = tmp_path / "task"
    (task / "audit" / "cycle-001").mkdir(
        parents=True
    )

    events: list[str] = []

    _install_controller_pipeline(
        monkeypatch=monkeypatch,
        events=events,
    )

    service, fake = _service(
        repository=repository,
        task_directory=task,
        turns=[
            PhaseBAuditorTurnProtocolError(
                "invalid candidate turn schema"
            ),
            _terminal_turn(),
        ],
        events=events,
    )

    result = service.run(
        state=_state(repository),
        audit_cycle=1,
        model_max_turns=4,
        max_interactions=2,
        max_protocol_repairs=2,
    )

    assert result.phase_complete_requested

    assert fake.feedback == [
        None,
        "invalid candidate turn schema",
    ]

    assert events == [
        "auditor",
        "auditor",
        "preflight",
        "intent",
        "reconcile:PBTXN-000001",
    ]

    record = load_protocol_correction_record(
        task,
        audit_cycle=1,
        expected_task_id="task-1",
    )

    assert record is not None
    assert record.phase_b_protocol_corrections == 1
    assert result.committed_transaction_ids == (
        "PBTXN-000001",
    )

    assert current_repair_round(
        task_directory=task,
        expected_task_id="task-1",
    ) == 0


def test_preflight_invalid_turn_uses_structured_protocol_correction(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    from long_agent_orchestrator.phase_b_ingestion import (
        PhaseBPreflightIssue,
        PhaseBPreflightValidationError,
    )

    repository = tmp_path / "repository"
    repository.mkdir()

    task = tmp_path / "task"
    (task / "audit" / "cycle-001").mkdir(
        parents=True
    )

    events: list[str] = []

    _install_controller_pipeline(
        monkeypatch=monkeypatch,
        events=events,
    )

    preflight_calls = 0

    def reject_once(
        **kwargs: object,
    ) -> object:
        nonlocal preflight_calls
        preflight_calls += 1

        if preflight_calls == 1:
            events.append(
                "preflight:reject"
            )
            raise PhaseBPreflightValidationError(
                (
                    PhaseBPreflightIssue(
                        action_kind="phase_complete",
                        action_index=1,
                        type="premature_phase_complete",
                        check_id="CHK-000001",
                        requirement_id="REQ-001",
                        detail=(
                            "outstanding Check remains"
                        ),
                    ),
                )
            )

        events.append(
            "preflight"
        )

        return SimpleNamespace(
            project_snapshot_id="SNAP-000001",
            phase_complete_requested=True,
        )

    monkeypatch.setattr(
        orchestration,
        "preflight_phase_b_turn",
        reject_once,
    )

    service, fake = _service(
        repository=repository,
        task_directory=task,
        turns=[
            _terminal_turn(),
            _terminal_turn(),
        ],
        events=events,
    )

    result = service.run(
        state=_state(repository),
        audit_cycle=1,
        model_max_turns=4,
        max_interactions=2,
        max_protocol_repairs=2,
    )

    assert result.phase_complete_requested

    assert fake.feedback[0] is None
    assert fake.feedback[1] is not None
    assert fake.resume_session_ids == [
        None,
        "session-1",
    ]
    assert (
        "premature_phase_complete"
        in fake.feedback[1]
    )
    assert "CHK-000001" in fake.feedback[1]
    assert (
        "Rejected candidate turn "
        "(non-authoritative)"
        in fake.feedback[1]
    )
    assert '"phase_complete":true' in fake.feedback[1]
    assert (
        "Controller rejected the candidate "
        "atomically"
        in fake.feedback[1]
    )
    assert (
        "Controller has chosen a semantic "
        "repair for you"
        in fake.feedback[1]
    )

    assert events == [
        "auditor",
        "preflight:reject",
        "auditor",
        "preflight",
        "intent",
        "reconcile:PBTXN-000001",
    ]

    record = load_protocol_correction_record(
        task,
        audit_cycle=1,
        expected_task_id="task-1",
    )

    assert record is not None
    assert record.phase_b_protocol_corrections == 1

    # Rejected turn created no transaction.
    assert result.committed_transaction_ids == (
        "PBTXN-000001",
    )


def test_phase_b_protocol_budget_exhaustion_is_structured(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    repository = tmp_path / "repository"
    repository.mkdir()

    task = tmp_path / "task"
    (task / "audit" / "cycle-001").mkdir(
        parents=True
    )

    events: list[str] = []

    _install_controller_pipeline(
        monkeypatch=monkeypatch,
        events=events,
    )

    service, fake = _service(
        repository=repository,
        task_directory=task,
        turns=[
            PhaseBAuditorTurnProtocolError(
                "invalid candidate 1"
            ),
            PhaseBAuditorTurnProtocolError(
                "invalid candidate 2"
            ),
            PhaseBAuditorTurnProtocolError(
                "invalid candidate 3"
            ),
        ],
        events=events,
    )

    with pytest.raises(
        AuditProtocolBudgetExhaustedError
    ) as excinfo:
        service.run(
            state=_state(repository),
            audit_cycle=1,
            model_max_turns=4,
            max_interactions=3,
            max_protocol_repairs=2,
        )

    error = excinfo.value

    assert error.phase == "phase_b"
    assert error.corrections_used == 2
    assert error.max_corrections == 2

    assert fake.feedback == [
        None,
        "invalid candidate 1",
        "invalid candidate 2",
    ]
    assert fake.resume_session_ids == [
        None,
        None,
        None,
    ]

    # No candidate reached preflight or transaction persistence.
    assert events == [
        "auditor",
        "auditor",
        "auditor",
    ]

    record = load_protocol_correction_record(
        task,
        audit_cycle=1,
        expected_task_id="task-1",
    )

    assert record is not None
    assert record.phase_b_protocol_corrections == 3


def test_protocol_corrections_do_not_consume_committed_interaction_limit(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    repository = tmp_path / "repository"
    repository.mkdir()

    task = tmp_path / "task"
    (task / "audit" / "cycle-001").mkdir(
        parents=True
    )

    events: list[str] = []

    _install_controller_pipeline(
        monkeypatch=monkeypatch,
        events=events,
    )

    service, fake = _service(
        repository=repository,
        task_directory=task,
        turns=[
            PhaseBAuditorTurnProtocolError(
                "invalid candidate 1"
            ),
            PhaseBAuditorTurnProtocolError(
                "invalid candidate 2"
            ),
            _nonterminal_turn(),
            _nonterminal_turn(),
            _nonterminal_turn(),
        ],
        events=events,
    )

    with pytest.raises(
        PhaseBInteractionLimitError,
        match="interaction",
    ):
        service.run(
            state=_state(repository),
            audit_cycle=1,
            model_max_turns=4,
            max_interactions=2,
            max_protocol_repairs=5,
        )

    assert fake.feedback == [
        None,
        "invalid candidate 1",
        "invalid candidate 2",
        None,
        None,
    ]

    assert events == [
        "auditor",
        "auditor",
        "auditor",
        "preflight",
        "intent",
        "reconcile:PBTXN-000001",
        "auditor",
        "preflight",
        "intent",
        "reconcile:PBTXN-000002",
        "auditor",
        "preflight",
    ]

    record = load_protocol_correction_record(
        task,
        audit_cycle=1,
        expected_task_id="task-1",
    )

    assert record is not None
    assert (
        record.phase_b_protocol_corrections
        == 2
    )
