"""Durable Phase B transaction journal tests."""

from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace

import pytest

import long_agent_orchestrator.phase_b_transaction as transaction
from long_agent_orchestrator.phase_b_ingestion import (
    PhaseBPreflightResult,
    ResolvedPhaseBCheckResultProposal,
    ResolvedPhaseBObservation,
)
from long_agent_orchestrator.phase_b_protocol import (
    parse_candidate_phase_b_turn,
)
from long_agent_orchestrator.phase_b_transaction import (
    PhaseBIncompleteTransactionError,
    PhaseBTransactionIntegrityError,
    candidate_phase_b_turn_digest,
    commit_phase_b_transaction,
    create_phase_b_transaction_intent,
    find_incomplete_phase_b_transaction,
    load_phase_b_transaction,
    phase_b_transaction_commit_path,
    phase_b_transaction_intent_path,
)


def _install_runtime(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> tuple[
    Path,
    Path,
]:
    repository = (
        tmp_path
        / "repository"
    )
    task = (
        tmp_path
        / "task"
    )

    repository.mkdir()
    task.mkdir()

    plan = SimpleNamespace(
        task_id="task-1",
        requirements={
            "REQ-001": (
                SimpleNamespace(
                    checks=(
                        SimpleNamespace(
                            check_id=(
                                "CHK-000001"
                            )
                        ),
                        SimpleNamespace(
                            check_id=(
                                "CHK-000002"
                            )
                        ),
                    )
                )
            )
        },
    )

    context = SimpleNamespace(
        requirement_revision_id=(
            "REQREV-000001"
        ),
        project_snapshot_id=(
            "SNAP-000001"
        ),
    )

    monkeypatch.setattr(
        transaction,
        "load_audit_plan",
        lambda **kwargs: plan,
    )

    monkeypatch.setattr(
        transaction,
        "load_audit_context",
        lambda **kwargs: context,
    )

    monkeypatch.setattr(
        transaction,
        "list_phase_b_added_checks",
        lambda **kwargs: (),
    )

    monkeypatch.setattr(
        transaction,
        "next_evidence_id",
        lambda task_directory: (
            "EVID-000010"
        ),
    )

    monkeypatch.setattr(
        transaction,
        "assert_audit_cycle_snapshot_current",
        lambda **kwargs: (
            SimpleNamespace(
                project_snapshot_id=(
                    "SNAP-000001"
                )
            )
        ),
    )

    return repository, task


def _turn_and_preflight(
) -> tuple[
    object,
    PhaseBPreflightResult,
]:
    turn = parse_candidate_phase_b_turn(
        {
            "schema_version": 1,
            "add_check_proposals": [
                {
                    "requirement_id": (
                        "REQ-001"
                    ),
                    "check_spec": {
                        "covers": [
                            "REQ",
                        ],
                        "applies_preconditions": [],
                        "verification_constraints": [],
                        "role": "normal",
                        "preferred_method": (
                            "static_inspection"
                        ),
                        "intent": (
                            "Inspect discovered path."
                        ),
                    },
                }
            ],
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
                        "The integration path "
                        "is connected."
                    ),
                    "details": {
                        "source": (
                            "src/example.py"
                        )
                    },
                    "artifacts": [
                        "src/example.py",
                    ],
                }
            ],
            "check_result_proposals": [
                {
                    "check_id": (
                        "CHK-000002"
                    ),
                    "disposition": (
                        "not_applicable"
                    ),
                    "disposition_reason": (
                        "The planned scenario "
                        "does not apply."
                    ),
                    "related_check_ids": [],
                    "outcome": None,
                    "evidence_ids": [],
                }
            ],
            "phase_complete": False,
        }
    )

    preflight = (
        PhaseBPreflightResult(
            project_snapshot_id=(
                "SNAP-000001"
            ),
            add_check_proposals=(
                turn.add_check_proposals
            ),
            observations=(
                ResolvedPhaseBObservation(
                    requirement_id=(
                        "REQ-001"
                    ),
                    candidate=(
                        turn.observations[
                            0
                        ]
                    ),
                ),
            ),
            check_result_proposals=(
                ResolvedPhaseBCheckResultProposal(
                    requirement_id=(
                        "REQ-001"
                    ),
                    candidate=(
                        turn
                        .check_result_proposals[
                            0
                        ]
                    ),
                ),
            ),
            phase_complete_requested=False,
        )
    )

    return turn, preflight


def test_candidate_digest_is_deterministic(
) -> None:
    turn, _ = (
        _turn_and_preflight()
    )

    first = (
        candidate_phase_b_turn_digest(
            turn
        )
    )

    second = (
        candidate_phase_b_turn_digest(
            turn
        )
    )

    assert first == second
    assert len(first) == 64


def test_intent_reserves_exact_write_identities_before_authoritative_writes(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    repository, task = (
        _install_runtime(
            monkeypatch,
            tmp_path,
        )
    )

    turn, preflight = (
        _turn_and_preflight()
    )

    intent = (
        create_phase_b_transaction_intent(
            repository_path=repository,
            task_directory=task,
            audit_cycle=1,
            expected_task_id="task-1",
            turn=turn,
            preflight=preflight,
            created_at=(
                "2026-08-04T10:00:00+00:00"
            ),
        )
    )

    assert (
        intent.transaction_id
        == "PBTXN-000001"
    )

    assert [
        (
            write.kind,
            write.artifact_id,
            write.check_id,
        )
        for write in (
            intent.planned_writes
        )
    ] == [
        (
            "phase_b_added_check",
            "CHK-000003",
            "CHK-000003",
        ),
        (
            "task_auditor_evidence",
            "EVID-000010",
            "CHK-000001",
        ),
        (
            "check_result",
            "CHK-000002",
            "CHK-000002",
        ),
    ]

    path = (
        phase_b_transaction_intent_path(
            task,
            audit_cycle=1,
            transaction_id=(
                "PBTXN-000001"
            ),
        )
    )

    assert path.is_file()

    payload = json.loads(
        path.read_text(
            encoding="utf-8"
        )
    )

    assert (
        payload[
            "candidate_digest"
        ]
        == (
            candidate_phase_b_turn_digest(
                turn
            )
        )
    )

    assert not (
        task
        / "audit"
        / "cycle-001"
        / "evidence"
    ).exists()

    assert not (
        task
        / "audit"
        / "cycle-001"
        / "phase-b-added-checks"
    ).exists()

    assert not (
        task
        / "audit"
        / "cycle-001"
        / "checks"
    ).exists()


def test_incomplete_transaction_blocks_next_intent(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    repository, task = (
        _install_runtime(
            monkeypatch,
            tmp_path,
        )
    )

    turn, preflight = (
        _turn_and_preflight()
    )

    first = (
        create_phase_b_transaction_intent(
            repository_path=repository,
            task_directory=task,
            audit_cycle=1,
            expected_task_id="task-1",
            turn=turn,
            preflight=preflight,
        )
    )

    with pytest.raises(
        PhaseBIncompleteTransactionError,
        match="PBTXN-000001",
    ):
        create_phase_b_transaction_intent(
            repository_path=repository,
            task_directory=task,
            audit_cycle=1,
            expected_task_id="task-1",
            turn=turn,
            preflight=preflight,
        )

    incomplete = (
        find_incomplete_phase_b_transaction(
            task_directory=task,
            audit_cycle=1,
            expected_task_id="task-1",
        )
    )

    assert incomplete is not None
    assert (
        incomplete.intent.transaction_id
        == first.transaction_id
    )


def _install_matching_artifact_loaders(
    monkeypatch: pytest.MonkeyPatch,
    turn: object,
) -> None:
    added = (
        turn.add_check_proposals[
            0
        ]
    )

    observation = (
        turn.observations[
            0
        ]
    )

    result = (
        turn.check_result_proposals[
            0
        ]
    )

    monkeypatch.setattr(
        transaction,
        "load_phase_b_added_check",
        lambda **kwargs: (
            SimpleNamespace(
                requirement_id=(
                    "REQ-001"
                ),
                check_spec=(
                    added.check_spec
                ),
            )
        ),
    )

    monkeypatch.setattr(
        transaction,
        "load_evidence",
        lambda **kwargs: (
            SimpleNamespace(
                requirement_id=(
                    "REQ-001"
                ),
                requirement_revision_id=(
                    "REQREV-000001"
                ),
                project_snapshot_id=(
                    "SNAP-000001"
                ),
                producer=(
                    "task_auditor"
                ),
                type=(
                    observation
                    .evidence_type
                ),
                result=(
                    observation.result
                ),
                summary=(
                    observation.summary
                ),
                details=(
                    observation.details
                ),
                artifacts=(
                    observation.artifacts
                ),
            )
        ),
    )

    monkeypatch.setattr(
        transaction,
        "load_check_result",
        lambda **kwargs: (
            SimpleNamespace(
                requirement_id=(
                    "REQ-001"
                ),
                check_id=(
                    result.check_id
                ),
                disposition=(
                    result.disposition
                ),
                disposition_reason=(
                    result
                    .disposition_reason
                ),
                related_check_ids=(
                    result
                    .related_check_ids
                ),
                outcome=(
                    result.outcome
                ),
                evidence_ids=(
                    result.evidence_ids
                ),
            )
        ),
    )


def test_commit_marker_requires_exact_reconciled_artifact_semantics(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    repository, task = (
        _install_runtime(
            monkeypatch,
            tmp_path,
        )
    )

    turn, preflight = (
        _turn_and_preflight()
    )

    intent = (
        create_phase_b_transaction_intent(
            repository_path=repository,
            task_directory=task,
            audit_cycle=1,
            expected_task_id="task-1",
            turn=turn,
            preflight=preflight,
        )
    )

    _install_matching_artifact_loaders(
        monkeypatch,
        turn,
    )

    commit = (
        commit_phase_b_transaction(
            task_directory=task,
            audit_cycle=1,
            expected_task_id="task-1",
            transaction_id=(
                intent.transaction_id
            ),
            committed_at=(
                "2026-08-04T10:05:00+00:00"
            ),
        )
    )

    assert (
        commit.transaction_id
        == intent.transaction_id
    )

    assert (
        phase_b_transaction_commit_path(
            task,
            audit_cycle=1,
            transaction_id=(
                intent.transaction_id
            ),
        )
        .is_file()
    )

    loaded = load_phase_b_transaction(
        task_directory=task,
        audit_cycle=1,
        expected_task_id="task-1",
        transaction_id=(
            intent.transaction_id
        ),
    )

    assert loaded.committed is True


def test_commit_marker_rejects_semantically_wrong_evidence(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    repository, task = (
        _install_runtime(
            monkeypatch,
            tmp_path,
        )
    )

    turn, preflight = (
        _turn_and_preflight()
    )

    intent = (
        create_phase_b_transaction_intent(
            repository_path=repository,
            task_directory=task,
            audit_cycle=1,
            expected_task_id="task-1",
            turn=turn,
            preflight=preflight,
        )
    )

    _install_matching_artifact_loaders(
        monkeypatch,
        turn,
    )

    original = (
        transaction.load_evidence
    )

    def wrong_evidence(
        **kwargs: object,
    ) -> object:
        evidence = original(
            **kwargs
        )

        return SimpleNamespace(
            requirement_id=(
                evidence.requirement_id
            ),
            requirement_revision_id=(
                evidence
                .requirement_revision_id
            ),
            project_snapshot_id=(
                evidence.project_snapshot_id
            ),
            producer=(
                evidence.producer
            ),
            type=evidence.type,
            result=evidence.result,
            summary=(
                "Different semantic observation."
            ),
            details=evidence.details,
            artifacts=evidence.artifacts,
        )

    monkeypatch.setattr(
        transaction,
        "load_evidence",
        wrong_evidence,
    )

    with pytest.raises(
        PhaseBTransactionIntegrityError,
        match="semantic payload",
    ):
        commit_phase_b_transaction(
            task_directory=task,
            audit_cycle=1,
            expected_task_id="task-1",
            transaction_id=(
                intent.transaction_id
            ),
        )

    assert not (
        phase_b_transaction_commit_path(
            task,
            audit_cycle=1,
            transaction_id=(
                intent.transaction_id
            ),
        )
        .exists()
    )


def test_committed_transaction_allows_next_transaction_id(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    repository, task = (
        _install_runtime(
            monkeypatch,
            tmp_path,
        )
    )

    turn, preflight = (
        _turn_and_preflight()
    )

    first = (
        create_phase_b_transaction_intent(
            repository_path=repository,
            task_directory=task,
            audit_cycle=1,
            expected_task_id="task-1",
            turn=turn,
            preflight=preflight,
        )
    )

    _install_matching_artifact_loaders(
        monkeypatch,
        turn,
    )

    commit_phase_b_transaction(
        task_directory=task,
        audit_cycle=1,
        expected_task_id="task-1",
        transaction_id=(
            first.transaction_id
        ),
    )

    terminal_turn = (
        parse_candidate_phase_b_turn(
            {
                "schema_version": 1,
                "phase_complete": True,
            }
        )
    )

    terminal_preflight = (
        PhaseBPreflightResult(
            project_snapshot_id=(
                "SNAP-000001"
            ),
            add_check_proposals=(),
            observations=(),
            check_result_proposals=(),
            phase_complete_requested=True,
        )
    )

    second = (
        create_phase_b_transaction_intent(
            repository_path=repository,
            task_directory=task,
            audit_cycle=1,
            expected_task_id="task-1",
            turn=terminal_turn,
            preflight=(
                terminal_preflight
            ),
        )
    )

    assert (
        second.transaction_id
        == "PBTXN-000002"
    )

    assert (
        second.planned_writes
        == ()
    )


def test_intent_persists_exact_candidate_turn_for_crash_recovery(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    repository, task = (
        _install_runtime(
            monkeypatch,
            tmp_path,
        )
    )

    turn, preflight = (
        _turn_and_preflight()
    )

    intent = (
        create_phase_b_transaction_intent(
            repository_path=repository,
            task_directory=task,
            audit_cycle=1,
            expected_task_id="task-1",
            turn=turn,
            preflight=preflight,
            created_at=(
                "2026-08-04T11:00:00+00:00"
            ),
        )
    )

    assert (
        intent.candidate_turn
        == turn
    )

    loaded = (
        load_phase_b_transaction(
            task_directory=task,
            audit_cycle=1,
            expected_task_id="task-1",
            transaction_id=(
                intent.transaction_id
            ),
        )
    )

    assert (
        loaded.intent.candidate_turn
        == turn
    )

    assert (
        candidate_phase_b_turn_digest(
            loaded.intent.candidate_turn
        )
        == loaded.intent.candidate_digest
    )


def test_tampered_candidate_turn_is_rejected_by_digest_binding(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    repository, task = (
        _install_runtime(
            monkeypatch,
            tmp_path,
        )
    )

    turn, preflight = (
        _turn_and_preflight()
    )

    intent = (
        create_phase_b_transaction_intent(
            repository_path=repository,
            task_directory=task,
            audit_cycle=1,
            expected_task_id="task-1",
            turn=turn,
            preflight=preflight,
        )
    )

    path = (
        phase_b_transaction_intent_path(
            task,
            audit_cycle=1,
            transaction_id=(
                intent.transaction_id
            ),
        )
    )

    payload = json.loads(
        path.read_text(
            encoding="utf-8"
        )
    )

    payload[
        "candidate_turn"
    ][
        "observations"
    ][
        0
    ][
        "summary"
    ] = (
        "Tampered observation."
    )

    path.write_text(
        json.dumps(
            payload,
            ensure_ascii=False,
            indent=2,
        )
        + "\n",
        encoding="utf-8",
    )

    with pytest.raises(
        transaction.PhaseBTransactionSchemaError,
        match="candidate_turn does not match candidate_digest",
    ):
        load_phase_b_transaction(
            task_directory=task,
            audit_cycle=1,
            expected_task_id="task-1",
            transaction_id=(
                intent.transaction_id
            ),
        )
