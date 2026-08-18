"""Durable Phase B transaction journal tests."""

from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace

import pytest

import long_agent_orchestrator.phase_b_transaction as transaction
from long_agent_orchestrator.evidence_store import (
    persist_evidence,
)
from long_agent_orchestrator.phase_b_ingestion import (
    PhaseBPreflightResult,
    ResolvedPhaseBCheckResultProposal,
    ResolvedPhaseBExecutionRequest,
    ResolvedPhaseBObservation,
)
from long_agent_orchestrator.phase_b_protocol import (
    parse_candidate_phase_b_turn,
)
from long_agent_orchestrator.phase_b_transaction import (
    PhaseBControlledExecutionPendingError,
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


def _execution_turn_and_preflight(
) -> tuple[
    object,
    PhaseBPreflightResult,
]:
    turn = parse_candidate_phase_b_turn(
        {
            "schema_version": 1,
            "execution_requests": [
                {
                    "check_id": (
                        "CHK-000001"
                    ),
                    "requested_method": (
                        "runtime_interaction"
                    ),
                    "executor": "command",
                    "request": (
                        "Read the frozen "
                        "project file."
                    ),
                    "argv": [
                        "cat",
                        "README.md",
                    ],
                }
            ],
            "phase_complete": False,
        }
    )

    preflight = PhaseBPreflightResult(
        project_snapshot_id=(
            "SNAP-000001"
        ),
        add_check_proposals=(),
        observations=(),
        check_result_proposals=(),
        phase_complete_requested=False,
        execution_requests=(
            ResolvedPhaseBExecutionRequest(
                requirement_id=(
                    "REQ-001"
                ),
                candidate=(
                    turn.execution_requests[
                        0
                    ]
                ),
            ),
        ),
    )

    return turn, preflight


def _matching_execution_document(
    intent: object,
    planned_execution: object,
    *,
    candidate_request: str | None = None,
) -> object:
    request = (
        intent.candidate_turn
        .execution_requests[
            planned_execution
            .source_action_index
            - 1
        ]
    )

    return SimpleNamespace(
        execution_id=(
            planned_execution
            .execution_id
        ),
        task_id=(
            intent.task_id
        ),
        audit_cycle=(
            intent.audit_cycle
        ),
        requirement_revision_id=(
            intent
            .requirement_revision_id
        ),
        project_snapshot_id=(
            intent
            .project_snapshot_id
        ),
        requirement_id=(
            planned_execution
            .requirement_id
        ),
        check_id=(
            planned_execution
            .check_id
        ),
        candidate_digest=(
            intent.candidate_digest
        ),
        execution_request_index=(
            planned_execution
            .source_action_index
        ),
        candidate_request=(
            request.request
            if candidate_request is None
            else candidate_request
        ),
        requested_method=(
            request.requested_method
        ),
        requested_argv=(
            request.argv
        ),
    )


def _install_fake_execution_runtime(
    monkeypatch: pytest.MonkeyPatch,
    task: Path,
    intent: object,
) -> tuple[
    dict[
        str,
        object,
    ],
    list[
        str,
    ],
]:
    documents: dict[
        str,
        object,
    ] = {}

    calls: list[
        str
    ] = []

    def provenance_path(
        task_directory: Path,
        *,
        audit_cycle: int,
        execution_id: str,
    ) -> Path:
        assert task_directory == task

        return (
            task
            / "audit"
            / f"cycle-{audit_cycle:03d}"
            / "executions"
            / f"{execution_id}.json"
        )

    monkeypatch.setattr(
        transaction,
        "execution_provenance_path",
        provenance_path,
    )

    def load_execution(
        *,
        task_directory: Path,
        audit_cycle: int,
        execution_id: str,
    ) -> object:
        assert task_directory == task
        assert audit_cycle == (
            intent.audit_cycle
        )

        return documents[
            execution_id
        ]

    monkeypatch.setattr(
        transaction,
        "load_execution_provenance",
        load_execution,
    )

    def execute(
        **kwargs: object,
    ) -> object:
        source_index = int(
            kwargs[
                "execution_request_index"
            ]
        )

        planned_execution = (
            intent
            .planned_executions[
                source_index
                - 1
            ]
        )

        assert (
            kwargs[
                "expected_execution_id"
            ]
            == planned_execution
            .execution_id
        )

        assert (
            kwargs[
                "turn"
            ]
            == intent.candidate_turn
        )

        document = (
            _matching_execution_document(
                intent,
                planned_execution,
            )
        )

        documents[
            planned_execution
            .execution_id
        ] = document

        target = provenance_path(
            task,
            audit_cycle=(
                intent.audit_cycle
            ),
            execution_id=(
                planned_execution
                .execution_id
            ),
        )

        target.parent.mkdir(
            parents=True,
            exist_ok=True,
        )

        target.write_text(
            "{}\n",
            encoding="utf-8",
        )

        calls.append(
            planned_execution
            .execution_id
        )

        return document

    monkeypatch.setattr(
        transaction,
        "execute_candidate_controlled_request",
        execute,
    )

    return (
        documents,
        calls,
    )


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


def test_intent_reserves_execution_identity_before_execution(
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
        _execution_turn_and_preflight()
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
        len(
            intent.planned_executions
        )
        == 1
    )

    planned = (
        intent.planned_executions[
            0
        ]
    )

    assert (
        planned.execution_id
        == "EXEC-000001"
    )

    assert (
        planned.requirement_id
        == "REQ-001"
    )

    assert (
        planned.check_id
        == "CHK-000001"
    )

    assert (
        planned.source_action_index
        == 1
    )

    assert (
        len(
            planned
            .candidate_payload_digest
        )
        == 64
    )

    assert not (
        task
        / "audit"
        / "cycle-001"
        / "executions"
        / "EXEC-000001.json"
    ).exists()


def test_planned_execution_requirement_tamper_fails_closed_on_reload(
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
        _execution_turn_and_preflight()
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
        "planned_executions"
    ][0][
        "requirement_id"
    ] = "REQ-999"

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
        PhaseBTransactionIntegrityError,
        match=(
            "Requirement does not match "
            "authoritative Check"
        ),
    ):
        load_phase_b_transaction(
            task_directory=task,
            audit_cycle=1,
            expected_task_id="task-1",
            transaction_id=(
                intent.transaction_id
            ),
        )


def test_execution_reservation_is_task_global_across_audit_cycles(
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
        _execution_turn_and_preflight()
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

    second = (
        create_phase_b_transaction_intent(
            repository_path=repository,
            task_directory=task,
            audit_cycle=2,
            expected_task_id="task-1",
            turn=turn,
            preflight=preflight,
        )
    )

    assert (
        first.planned_executions[
            0
        ].execution_id
        == "EXEC-000001"
    )

    assert (
        second.planned_executions[
            0
        ].execution_id
        == "EXEC-000002"
    )


def test_direct_commit_requires_reserved_execution_provenance(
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
        _execution_turn_and_preflight()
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

    with pytest.raises(
        PhaseBControlledExecutionPendingError,
        match=(
            "missing reserved controlled "
            "execution provenance"
        ),
    ):
        commit_phase_b_transaction(
            task_directory=task,
            audit_cycle=1,
            expected_task_id="task-1",
            transaction_id=(
                intent.transaction_id
            ),
        )


def test_reconcile_executes_reserved_execution_then_reuses_it(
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
        _execution_turn_and_preflight()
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

    (
        _documents,
        calls,
    ) = _install_fake_execution_runtime(
        monkeypatch,
        task,
        intent,
    )

    first = (
        transaction
        .reconcile_phase_b_transaction(
            repository_path=repository,
            task_directory=task,
            audit_cycle=1,
            expected_task_id="task-1",
            transaction_id=(
                intent.transaction_id
            ),
        )
    )

    assert calls == [
        "EXEC-000001",
    ]

    assert (
        first.created_execution_ids
        == (
            "EXEC-000001",
        )
    )

    assert (
        first.reused_execution_ids
        == ()
    )

    assert (
        first.created_artifact_ids
        == ()
    )

    assert (
        first.transaction.committed
        is True
    )

    calls.clear()

    second = (
        transaction
        .reconcile_phase_b_transaction(
            repository_path=repository,
            task_directory=task,
            audit_cycle=1,
            expected_task_id="task-1",
            transaction_id=(
                intent.transaction_id
            ),
        )
    )

    assert calls == []

    assert (
        second.created_execution_ids
        == ()
    )

    assert (
        second.reused_execution_ids
        == (
            "EXEC-000001",
        )
    )

    assert (
        second.commit_created
        is False
    )


def test_reconcile_rejects_conflicting_existing_execution_without_rerun(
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
        _execution_turn_and_preflight()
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

    (
        documents,
        calls,
    ) = _install_fake_execution_runtime(
        monkeypatch,
        task,
        intent,
    )

    planned_execution = (
        intent.planned_executions[
            0
        ]
    )

    documents[
        planned_execution
        .execution_id
    ] = (
        _matching_execution_document(
            intent,
            planned_execution,
            candidate_request=(
                "conflicting request"
            ),
        )
    )

    path = (
        transaction
        .execution_provenance_path(
            task,
            audit_cycle=1,
            execution_id=(
                planned_execution
                .execution_id
            ),
        )
    )

    path.parent.mkdir(
        parents=True,
        exist_ok=True,
    )

    path.write_text(
        "{}\n",
        encoding="utf-8",
    )

    with pytest.raises(
        PhaseBTransactionIntegrityError,
        match=(
            "does not match transaction intent"
        ),
    ):
        transaction.reconcile_phase_b_transaction(
            repository_path=repository,
            task_directory=task,
            audit_cycle=1,
            expected_task_id="task-1",
            transaction_id=(
                intent.transaction_id
            ),
        )

    assert calls == []


def test_reconcile_reuses_matching_execution_despite_residual_workspace(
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
        _execution_turn_and_preflight()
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

    (
        documents,
        calls,
    ) = _install_fake_execution_runtime(
        monkeypatch,
        task,
        intent,
    )

    planned_execution = (
        intent.planned_executions[
            0
        ]
    )

    documents[
        planned_execution
        .execution_id
    ] = (
        _matching_execution_document(
            intent,
            planned_execution,
        )
    )

    provenance_path = (
        transaction
        .execution_provenance_path(
            task,
            audit_cycle=1,
            execution_id=(
                planned_execution
                .execution_id
            ),
        )
    )

    provenance_path.parent.mkdir(
        parents=True,
        exist_ok=True,
    )

    provenance_path.write_text(
        "{}\n",
        encoding="utf-8",
    )

    workspace = (
        task
        / "audit"
        / "cycle-001"
        / "phase-b-execution-workspace"
    )

    workspace.mkdir(
        parents=True,
        exist_ok=True,
    )

    (
        workspace
        / "residual-after-durable-provenance"
    ).write_text(
        "cleanup did not complete\n",
        encoding="utf-8",
    )

    result = (
        transaction
        .reconcile_phase_b_transaction(
            repository_path=repository,
            task_directory=task,
            audit_cycle=1,
            expected_task_id="task-1",
            transaction_id=(
                intent.transaction_id
            ),
        )
    )

    assert calls == []

    assert (
        result.created_execution_ids
        == ()
    )

    assert (
        result.reused_execution_ids
        == (
            "EXEC-000001",
        )
    )

    assert (
        result.transaction.committed
        is True
    )


def test_reconcile_residual_execution_workspace_fails_closed_before_rerun(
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
        _execution_turn_and_preflight()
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

    workspace = (
        task
        / "audit"
        / "cycle-001"
        / "phase-b-execution-workspace"
    )

    workspace.mkdir(
        parents=True,
        exist_ok=True,
    )

    (
        workspace
        / "ambiguous-execution-state"
    ).write_text(
        "execution may already have occurred\n",
        encoding="utf-8",
    )

    with pytest.raises(
        PhaseBTransactionIntegrityError,
        match=(
            "unresolved controlled execution "
            "workspace"
        ),
    ):
        transaction.reconcile_phase_b_transaction(
            repository_path=repository,
            task_directory=task,
            audit_cycle=1,
            expected_task_id="task-1",
            transaction_id=(
                intent.transaction_id
            ),
        )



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
                source_execution_id=(
                    observation
                    .source_execution_id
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
            source_execution_id=(
                evidence.source_execution_id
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


def _artifact_paths_for_intent(
    task: Path,
    intent: object,
) -> dict[str, Path]:
    result: dict[
        str,
        Path,
    ] = {}

    for write in (
        intent.planned_writes
    ):
        if (
            write.kind
            == "phase_b_added_check"
        ):
            path = (
                task
                / "audit"
                / "cycle-001"
                / "phase-b-added-checks"
                / f"{write.artifact_id}.json"
            )

        elif (
            write.kind
            == "task_auditor_evidence"
        ):
            path = (
                task
                / "audit"
                / "cycle-001"
                / "evidence"
                / f"{write.artifact_id}.json"
            )

        else:
            path = (
                task
                / "audit"
                / "cycle-001"
                / "checks"
                / f"{write.artifact_id}.json"
            )

        result[
            write.artifact_id
        ] = path

    return result


def _install_fake_authoritative_persistence(
    monkeypatch: pytest.MonkeyPatch,
    task: Path,
    turn: object,
    intent: object,
    calls: list[
        tuple[
            str,
            str,
        ]
    ],
) -> None:
    paths = (
        _artifact_paths_for_intent(
            task,
            intent,
        )
    )

    def persist_added(
        **kwargs: object,
    ) -> object:
        check_id = str(
            kwargs[
                "check_id"
            ]
        )

        calls.append(
            (
                "check",
                check_id,
            )
        )

        path = paths[
            check_id
        ]

        path.parent.mkdir(
            parents=True,
            exist_ok=True,
        )

        path.write_text(
            "{}\n",
            encoding="utf-8",
        )

        return object()

    def persist_evidence(
        **kwargs: object,
    ) -> object:
        evidence_id = str(
            kwargs[
                "evidence_id"
            ]
        )

        calls.append(
            (
                "evidence",
                evidence_id,
            )
        )

        path = paths[
            evidence_id
        ]

        path.parent.mkdir(
            parents=True,
            exist_ok=True,
        )

        path.write_text(
            "{}\n",
            encoding="utf-8",
        )

        return object()

    def persist_result(
        **kwargs: object,
    ) -> object:
        check_id = str(
            kwargs[
                "check_id"
            ]
        )

        calls.append(
            (
                "result",
                check_id,
            )
        )

        path = paths[
            check_id
        ]

        path.parent.mkdir(
            parents=True,
            exist_ok=True,
        )

        path.write_text(
            "{}\n",
            encoding="utf-8",
        )

        return object()

    monkeypatch.setattr(
        transaction,
        "persist_reserved_phase_b_added_check",
        persist_added,
    )

    monkeypatch.setattr(
        transaction,
        "persist_reserved_evidence",
        persist_evidence,
    )

    monkeypatch.setattr(
        transaction,
        "persist_check_result",
        persist_result,
    )

    _install_matching_artifact_loaders(
        monkeypatch,
        turn,
    )


def test_reconcile_creates_reserved_artifacts_in_intent_order_and_commits(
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
                "2026-08-04T13:00:00+00:00"
            ),
        )
    )

    calls: list[
        tuple[
            str,
            str,
        ]
    ] = []

    _install_fake_authoritative_persistence(
        monkeypatch,
        task,
        turn,
        intent,
        calls,
    )

    result = (
        transaction
        .reconcile_phase_b_transaction(
            repository_path=repository,
            task_directory=task,
            audit_cycle=1,
            expected_task_id="task-1",
            transaction_id=(
                intent.transaction_id
            ),
            committed_at=(
                "2026-08-04T13:01:00+00:00"
            ),
        )
    )

    assert calls == [
        (
            "check",
            "CHK-000003",
        ),
        (
            "evidence",
            "EVID-000010",
        ),
        (
            "result",
            "CHK-000002",
        ),
    ]

    assert (
        result.created_artifact_ids
        == (
            "CHK-000003",
            "EVID-000010",
            "CHK-000002",
        )
    )

    assert (
        result.reused_artifact_ids
        == ()
    )

    assert (
        result.commit_created
        is True
    )

    assert (
        result.transaction.committed
        is True
    )


def test_reconcile_resumes_after_partial_persistence(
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

    paths = (
        _artifact_paths_for_intent(
            task,
            intent,
        )
    )

    for artifact_id in (
        "CHK-000003",
        "EVID-000010",
    ):
        path = paths[
            artifact_id
        ]

        path.parent.mkdir(
            parents=True,
            exist_ok=True,
        )

        path.write_text(
            "{}\n",
            encoding="utf-8",
        )

    calls: list[
        tuple[
            str,
            str,
        ]
    ] = []

    _install_fake_authoritative_persistence(
        monkeypatch,
        task,
        turn,
        intent,
        calls,
    )

    result = (
        transaction
        .reconcile_phase_b_transaction(
            repository_path=repository,
            task_directory=task,
            audit_cycle=1,
            expected_task_id="task-1",
            transaction_id=(
                intent.transaction_id
            ),
        )
    )

    assert calls == [
        (
            "result",
            "CHK-000002",
        ),
    ]

    assert (
        result.reused_artifact_ids
        == (
            "CHK-000003",
            "EVID-000010",
        )
    )

    assert (
        result.created_artifact_ids
        == (
            "CHK-000002",
        )
    )

    assert (
        result.transaction.committed
        is True
    )


def test_reconcile_is_idempotent_after_commit(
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

    calls: list[
        tuple[
            str,
            str,
        ]
    ] = []

    _install_fake_authoritative_persistence(
        monkeypatch,
        task,
        turn,
        intent,
        calls,
    )

    transaction.reconcile_phase_b_transaction(
        repository_path=repository,
        task_directory=task,
        audit_cycle=1,
        expected_task_id="task-1",
        transaction_id=(
            intent.transaction_id
        ),
    )

    calls.clear()

    second = (
        transaction
        .reconcile_phase_b_transaction(
            repository_path=repository,
            task_directory=task,
            audit_cycle=1,
            expected_task_id="task-1",
            transaction_id=(
                intent.transaction_id
            ),
        )
    )

    assert calls == []

    assert (
        second.created_artifact_ids
        == ()
    )

    assert (
        second.reused_artifact_ids
        == (
            "CHK-000003",
            "EVID-000010",
            "CHK-000002",
        )
    )

    assert (
        second.commit_created
        is False
    )


def test_reconcile_rejects_conflicting_existing_artifact_without_new_writes(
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

    paths = (
        _artifact_paths_for_intent(
            task,
            intent,
        )
    )

    first_path = paths[
        "CHK-000003"
    ]

    first_path.parent.mkdir(
        parents=True,
        exist_ok=True,
    )

    first_path.write_text(
        "{}\n",
        encoding="utf-8",
    )

    calls: list[
        tuple[
            str,
            str,
        ]
    ] = []

    _install_fake_authoritative_persistence(
        monkeypatch,
        task,
        turn,
        intent,
        calls,
    )

    monkeypatch.setattr(
        transaction,
        "load_phase_b_added_check",
        lambda **kwargs: (
            SimpleNamespace(
                requirement_id=(
                    "REQ-WRONG"
                ),
                check_spec=(
                    turn
                    .add_check_proposals[
                        0
                    ]
                    .check_spec
                ),
            )
        ),
    )

    with pytest.raises(
        PhaseBTransactionIntegrityError,
        match=(
            "Requirement does not match intent"
        ),
    ):
        transaction.reconcile_phase_b_transaction(
            repository_path=repository,
            task_directory=task,
            audit_cycle=1,
            expected_task_id="task-1",
            transaction_id=(
                intent.transaction_id
            ),
        )

    assert calls == []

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


def test_reconcile_validates_complete_write_plan_before_persistence(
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
        "planned_writes"
    ][
        2
    ][
        "candidate_payload_digest"
    ] = (
        "0" * 64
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

    calls: list[
        tuple[
            str,
            str,
        ]
    ] = []

    _install_fake_authoritative_persistence(
        monkeypatch,
        task,
        turn,
        intent,
        calls,
    )

    with pytest.raises(
        PhaseBTransactionIntegrityError,
        match=(
            "candidate payload digest"
        ),
    ):
        transaction.reconcile_phase_b_transaction(
            repository_path=repository,
            task_directory=task,
            audit_cycle=1,
            expected_task_id="task-1",
            transaction_id=(
                intent.transaction_id
            ),
        )

    assert calls == []


def test_reconcile_snapshot_drift_writes_nothing(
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

    calls: list[
        tuple[
            str,
            str,
        ]
    ] = []

    _install_fake_authoritative_persistence(
        monkeypatch,
        task,
        turn,
        intent,
        calls,
    )

    def drift(
        **kwargs: object,
    ) -> object:
        raise RuntimeError(
            "simulated snapshot drift"
        )

    monkeypatch.setattr(
        transaction,
        "assert_audit_cycle_snapshot_current",
        drift,
    )

    with pytest.raises(
        RuntimeError,
        match="snapshot drift",
    ):
        transaction.reconcile_phase_b_transaction(
            repository_path=repository,
            task_directory=task,
            audit_cycle=1,
            expected_task_id="task-1",
            transaction_id=(
                intent.transaction_id
            ),
        )

    assert calls == []

def test_execution_backed_observation_persists_exec_provenance_to_evidence(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    repository, task = (
        _install_runtime(
            monkeypatch,
            tmp_path,
        )
    )

    turn = parse_candidate_phase_b_turn(
        {
            "schema_version": 1,
            "observations": [
                {
                    "check_id": (
                        "CHK-000001"
                    ),
                    "evidence_type": (
                        "runtime_interaction"
                    ),
                    "result": "supports",
                    "source_execution_id": (
                        "EXEC-000001"
                    ),
                    "summary": (
                        "Observed controlled "
                        "runtime behavior."
                    ),
                    "details": {
                        "observation": (
                            "matched"
                        )
                    },
                    "artifacts": [],
                }
            ],
            "phase_complete": False,
        }
    )

    preflight = PhaseBPreflightResult(
        project_snapshot_id=(
            "SNAP-000001"
        ),
        add_check_proposals=(),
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
        check_result_proposals=(),
        phase_complete_requested=False,
        execution_requests=(),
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
                "2026-08-04T12:30:00+00:00"
            ),
        )
    )

    write = (
        intent.planned_writes[
            0
        ]
    )

    captured: dict[
        str,
        object,
    ] = {}

    def capture_evidence(
        **kwargs: object,
    ) -> object:
        captured.update(
            kwargs
        )

        return SimpleNamespace(
            evidence_id=(
                kwargs[
                    "evidence_id"
                ]
            )
        )

    monkeypatch.setattr(
        transaction,
        "persist_reserved_evidence",
        capture_evidence,
    )

    transaction._persist_missing_planned_write(
        task_directory=task,
        audit_cycle=1,
        expected_task_id="task-1",
        intent=intent,
        write=write,
    )

    assert (
        captured[
            "source_execution_id"
        ]
        == "EXEC-000001"
    )

def test_executed_result_persistence_derives_check_execution_from_exec(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    repository, task = (
        _install_runtime(
            monkeypatch,
            tmp_path,
        )
    )

    # Controller-committed current-cycle Evidence bound to the EXEC:
    # the authoritative Result identities are resolved from this store,
    # not from the model's echo.
    persist_evidence(
        task_directory=task,
        audit_cycle=1,
        requirement_id="REQ-001",
        requirement_revision_id=(
            "REQREV-000001"
        ),
        project_snapshot_id=(
            "SNAP-000001"
        ),
        producer="task_auditor",
        evidence_type=(
            "runtime_interaction"
        ),
        result="supports",
        created_at=(
            "2026-08-04T10:00:00+00:00"
        ),
        summary=(
            "Observed controlled behavior."
        ),
        source_execution_id=(
            "EXEC-000001"
        ),
    )

    turn = parse_candidate_phase_b_turn(
        {
            "schema_version": 1,
            "check_result_proposals": [
                {
                    "check_id": (
                        "CHK-000001"
                    ),
                    "disposition": (
                        "executed"
                    ),
                    "disposition_reason": None,
                    "related_check_ids": [],
                    "execution_id": (
                        "EXEC-000001"
                    ),
                    "outcome": "supports",
                }
            ],
            "phase_complete": False,
        }
    )

    preflight = PhaseBPreflightResult(
        project_snapshot_id=(
            "SNAP-000001"
        ),
        add_check_proposals=(),
        observations=(),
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
        execution_requests=(),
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

    monkeypatch.setattr(
        transaction,
        "load_execution_provenance",
        lambda **kwargs: (
            SimpleNamespace(
                execution_id=(
                    kwargs[
                        "execution_id"
                    ]
                ),
                requested_method=(
                    "runtime_interaction"
                ),
                executable_path=(
                    "/usr/bin/python3"
                ),
                started_at=(
                    "2026-08-04T10:00:00+00:00"
                ),
                completed_at=(
                    "2026-08-04T10:01:00+00:00"
                ),
            )
        ),
    )

    captured: dict[
        str,
        object,
    ] = {}

    def capture_result(
        **kwargs: object,
    ) -> object:
        captured.update(
            kwargs
        )

        return SimpleNamespace()

    monkeypatch.setattr(
        transaction,
        "persist_check_result",
        capture_result,
    )

    transaction._persist_missing_planned_write(
        task_directory=task,
        audit_cycle=1,
        expected_task_id="task-1",
        intent=intent,
        write=(
            intent.planned_writes[
                0
            ]
        ),
    )

    execution = captured[
        "execution"
    ]

    assert execution is not None

    assert (
        execution.execution_id
        == "EXEC-000001"
    )

    assert (
        execution.actual_method
        == "runtime_interaction"
    )

    assert execution.tools == (
        "/usr/bin/python3",
    )

    assert (
        execution.started_at
        == "2026-08-04T10:00:00+00:00"
    )

    assert (
        execution.completed_at
        == "2026-08-04T10:01:00+00:00"
    )

    assert (
        captured[
            "evidence_ids"
        ]
        == (
            "EVID-000001",
        )
    )


def test_executed_result_semantic_recovery_requires_same_exec_identity(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    repository, task = (
        _install_runtime(
            monkeypatch,
            tmp_path,
        )
    )

    persist_evidence(
        task_directory=task,
        audit_cycle=1,
        requirement_id="REQ-001",
        requirement_revision_id=(
            "REQREV-000001"
        ),
        project_snapshot_id=(
            "SNAP-000001"
        ),
        producer="task_auditor",
        evidence_type=(
            "runtime_interaction"
        ),
        result="supports",
        created_at=(
            "2026-08-04T10:00:00+00:00"
        ),
        summary=(
            "Observed controlled behavior."
        ),
        source_execution_id=(
            "EXEC-000001"
        ),
    )

    turn = parse_candidate_phase_b_turn(
        {
            "schema_version": 1,
            "check_result_proposals": [
                {
                    "check_id": (
                        "CHK-000001"
                    ),
                    "disposition": (
                        "executed"
                    ),
                    "disposition_reason": None,
                    "related_check_ids": [],
                    "execution_id": (
                        "EXEC-000001"
                    ),
                    "outcome": "supports",
                }
            ],
            "phase_complete": False,
        }
    )

    preflight = PhaseBPreflightResult(
        project_snapshot_id=(
            "SNAP-000001"
        ),
        add_check_proposals=(),
        observations=(),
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
        execution_requests=(),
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

    monkeypatch.setattr(
        transaction,
        "load_check_result",
        lambda **kwargs: (
            SimpleNamespace(
                requirement_id=(
                    "REQ-001"
                ),
                check_id=(
                    "CHK-000001"
                ),
                disposition="executed",
                disposition_reason=None,
                related_check_ids=(),
                execution=(
                    SimpleNamespace(
                        execution_id=(
                            "EXEC-000001"
                        )
                    )
                ),
                outcome="supports",
                evidence_ids=(
                    "EVID-000001",
                ),
            )
        ),
    )

    transaction._validate_planned_artifact(
        task_directory=task,
        audit_cycle=1,
        expected_task_id="task-1",
        intent=intent,
        write=(
            intent.planned_writes[
                0
            ]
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
                    "CHK-000001"
                ),
                disposition="executed",
                disposition_reason=None,
                related_check_ids=(),
                execution=(
                    SimpleNamespace(
                        execution_id=(
                            "EXEC-000002"
                        )
                    )
                ),
                outcome="supports",
                evidence_ids=(
                    "EVID-000001",
                ),
            )
        ),
    )

    with pytest.raises(
        PhaseBTransactionIntegrityError,
        match="controlled execution",
    ):
        transaction._validate_planned_artifact(
            task_directory=task,
            audit_cycle=1,
            expected_task_id="task-1",
            intent=intent,
            write=(
                intent.planned_writes[
                    0
                ]
            ),
        )


def test_static_executed_result_persistence_derives_static_check_execution(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    repository, task = _install_runtime(
        monkeypatch,
        tmp_path,
    )

    turn = parse_candidate_phase_b_turn(
        {
            "schema_version": 1,
            "check_result_proposals": [
                {
                    "check_id": "CHK-000001",
                    "disposition": "executed",
                    "disposition_reason": None,
                    "related_check_ids": [],
                    "outcome": "supports",
                    "evidence_ids": [
                        "EVID-000001",
                    ],
                }
            ],
            "phase_complete": False,
        }
    )

    preflight = PhaseBPreflightResult(
        project_snapshot_id=(
            "SNAP-000001"
        ),
        add_check_proposals=(),
        observations=(),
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
        execution_requests=(),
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
                "2026-08-04T12:30:00+00:00"
            ),
        )
    )

    write = intent.planned_writes[0]

    monkeypatch.setattr(
        transaction,
        "load_evidence",
        lambda **kwargs: (
            SimpleNamespace(
                evidence_id=(
                    kwargs["evidence_id"]
                ),
                type="static_inspection",
                source_execution_id=None,
            )
        ),
    )

    captured: dict[
        str,
        object,
    ] = {}

    def capture_result(
        **kwargs: object,
    ) -> object:
        captured.update(kwargs)
        return SimpleNamespace(
            check_id=kwargs["check_id"],
        )

    monkeypatch.setattr(
        transaction,
        "persist_check_result",
        capture_result,
    )

    transaction._persist_missing_planned_write(
        task_directory=task,
        audit_cycle=1,
        expected_task_id="task-1",
        intent=intent,
        write=write,
    )

    execution = captured["execution"]

    assert isinstance(
        execution,
        transaction.CheckExecution,
    )
    assert execution.execution_id is None
    assert (
        execution.actual_method
        == "static_inspection"
    )
    assert execution.tools == ()
    assert (
        execution.started_at
        == "2026-08-04T12:30:00+00:00"
    )
    assert (
        execution.completed_at
        == "2026-08-04T12:30:00+00:00"
    )
    assert captured["outcome"] == "supports"
    assert captured["evidence_ids"] == (
        "EVID-000001",
    )


def test_static_result_transaction_rejects_execution_backed_evidence(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    repository, task = _install_runtime(
        monkeypatch,
        tmp_path,
    )

    turn = parse_candidate_phase_b_turn(
        {
            "schema_version": 1,
            "check_result_proposals": [
                {
                    "check_id": "CHK-000001",
                    "disposition": "executed",
                    "disposition_reason": None,
                    "related_check_ids": [],
                    "outcome": "supports",
                    "evidence_ids": [
                        "EVID-000001",
                    ],
                }
            ],
            "phase_complete": False,
        }
    )

    preflight = PhaseBPreflightResult(
        project_snapshot_id=(
            "SNAP-000001"
        ),
        add_check_proposals=(),
        observations=(),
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
        execution_requests=(),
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

    write = intent.planned_writes[0]

    monkeypatch.setattr(
        transaction,
        "load_evidence",
        lambda **kwargs: (
            SimpleNamespace(
                evidence_id=(
                    kwargs["evidence_id"]
                ),
                type="test_execution",
                source_execution_id=(
                    "EXEC-000001"
                ),
            )
        ),
    )

    with pytest.raises(
        PhaseBTransactionIntegrityError,
        match=(
            "static Check Result references "
            "non-static or execution-backed Evidence"
        ),
    ):
        transaction._persist_missing_planned_write(
            task_directory=task,
            audit_cycle=1,
            expected_task_id="task-1",
            intent=intent,
            write=write,
        )
