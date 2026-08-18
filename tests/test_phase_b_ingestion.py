"""Controller-side Phase B candidate-turn preflight tests."""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace

import pytest

import long_agent_orchestrator.phase_b_ingestion as ingestion
from long_agent_orchestrator.evidence_store import (
    persist_evidence,
)
from long_agent_orchestrator.phase_b_ingestion import (
    PhaseBPreflightValidationError,
    preflight_phase_b_turn,
)
from long_agent_orchestrator.phase_b_protocol import (
    CandidatePhaseBTurn,
    parse_candidate_phase_b_turn,
)


def _install_runtime(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> tuple[
    Path,
    Path,
    list[str],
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

    snapshot_calls: list[str] = []

    def snapshot_guard(
        *,
        repository_path: object,
        task_directory: object,
        audit_cycle: int,
    ) -> object:
        assert repository_path == repository
        assert task_directory == task
        assert audit_cycle == 1

        snapshot_calls.append(
            "checked"
        )

        return SimpleNamespace(
            project_snapshot_id=(
                "SNAP-000001"
            )
        )

    monkeypatch.setattr(
        ingestion,
        "assert_audit_cycle_snapshot_current",
        snapshot_guard,
    )

    monkeypatch.setattr(
        ingestion,
        "load_audit_context",
        lambda **kwargs: SimpleNamespace(
            requirement_revision_id=(
                "REQREV-000001"
            ),
            project_snapshot_id=(
                "SNAP-000001"
            ),
        ),
    )

    phase_a_check = (
        SimpleNamespace(
            check_id="CHK-000001"
        )
    )

    plan = SimpleNamespace(
        requirements={
            "REQ-001": (
                SimpleNamespace(
                    checks=(
                        phase_a_check,
                    )
                )
            )
        }
    )

    monkeypatch.setattr(
        ingestion,
        "load_audit_plan",
        lambda **kwargs: plan,
    )

    monkeypatch.setattr(
        ingestion,
        "list_phase_b_added_checks",
        lambda **kwargs: (),
    )

    monkeypatch.setattr(
        ingestion,
        "parse_frozen_requirement_revision",
        lambda **kwargs: {
            "REQ-001": object(),
        },
    )

    monkeypatch.setattr(
        ingestion,
        "validate_check_spec_against_requirement",
        lambda **kwargs: (),
    )

    def result_path(
        task_directory: object,
        *,
        audit_cycle: int,
        check_id: str,
    ) -> Path:
        assert task_directory == task
        assert audit_cycle == 1

        return (
            task
            / "checks"
            / f"{check_id}.json"
        )

    monkeypatch.setattr(
        ingestion,
        "check_result_path",
        result_path,
    )

    def missing_evidence(
        **kwargs: object,
    ) -> object:
        raise FileNotFoundError(
            "missing evidence"
        )

    monkeypatch.setattr(
        ingestion,
        "load_evidence",
        missing_evidence,
    )

    return (
        repository,
        task,
        snapshot_calls,
    )


def _static_observation_turn(
) -> CandidatePhaseBTurn:
    return parse_candidate_phase_b_turn(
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
                        "The public integration "
                        "path is connected."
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
            "phase_complete": False,
        }
    )


def test_static_observation_preflight_resolves_requirement_without_writes(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    (
        repository,
        task,
        snapshot_calls,
    ) = _install_runtime(
        monkeypatch,
        tmp_path,
    )

    result = preflight_phase_b_turn(
        repository_path=repository,
        task_directory=task,
        audit_cycle=1,
        expected_task_id="task-1",
        turn=_static_observation_turn(),
    )

    assert (
        result.project_snapshot_id
        == "SNAP-000001"
    )

    assert (
        result.observations[0]
        .requirement_id
        == "REQ-001"
    )

    assert (
        result.observations[0]
        .candidate
        .check_id
        == "CHK-000001"
    )

    assert snapshot_calls == [
        "checked",
        "checked",
    ]

    assert not (
        task
        / "checks"
    ).exists()

    assert not (
        task
        / "evidence"
    ).exists()


def test_unknown_check_rejects_whole_turn_and_still_postchecks_snapshot(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    (
        repository,
        task,
        snapshot_calls,
    ) = _install_runtime(
        monkeypatch,
        tmp_path,
    )

    turn = parse_candidate_phase_b_turn(
        {
            "schema_version": 1,
            "observations": [
                {
                    "check_id": (
                        "CHK-000999"
                    ),
                    "evidence_type": (
                        "static_inspection"
                    ),
                    "result": "supports",
                    "summary": "Observation.",
                    "details": {},
                    "artifacts": [],
                }
            ],
            "phase_complete": False,
        }
    )

    with pytest.raises(
        PhaseBPreflightValidationError,
    ) as exc_info:
        preflight_phase_b_turn(
            repository_path=repository,
            task_directory=task,
            audit_cycle=1,
            expected_task_id="task-1",
            turn=turn,
        )

    assert [
        issue.type
        for issue in (
            exc_info.value.issues
        )
    ] == [
        "unknown_check",
    ]

    assert snapshot_calls == [
        "checked",
        "checked",
    ]


def test_added_check_requires_known_requirement(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    repository, task, _ = (
        _install_runtime(
            monkeypatch,
            tmp_path,
        )
    )

    turn = parse_candidate_phase_b_turn(
        {
            "schema_version": 1,
            "add_check_proposals": [
                {
                    "requirement_id": (
                        "REQ-404"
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
                            "Inspect the path."
                        ),
                    },
                }
            ],
            "phase_complete": False,
        }
    )

    with pytest.raises(
        PhaseBPreflightValidationError,
    ) as exc_info:
        preflight_phase_b_turn(
            repository_path=repository,
            task_directory=task,
            audit_cycle=1,
            expected_task_id="task-1",
            turn=turn,
        )

    assert (
        exc_info.value.issues[0].type
        == "unknown_requirement"
    )


def test_added_check_clause_validator_failure_is_reported(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    repository, task, _ = (
        _install_runtime(
            monkeypatch,
            tmp_path,
        )
    )

    monkeypatch.setattr(
        ingestion,
        "validate_check_spec_against_requirement",
        lambda **kwargs: (
            SimpleNamespace(
                type=(
                    "invalid_clause_reference"
                ),
                clauses=(
                    "ACC-99",
                ),
                field_name="covers",
            ),
        ),
    )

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
                            "ACC-99",
                        ],
                        "applies_preconditions": [],
                        "verification_constraints": [],
                        "role": "normal",
                        "preferred_method": (
                            "static_inspection"
                        ),
                        "intent": (
                            "Inspect the path."
                        ),
                    },
                }
            ],
            "phase_complete": False,
        }
    )

    with pytest.raises(
        PhaseBPreflightValidationError,
    ) as exc_info:
        preflight_phase_b_turn(
            repository_path=repository,
            task_directory=task,
            audit_cycle=1,
            expected_task_id="task-1",
            turn=turn,
        )

    issue = (
        exc_info.value.issues[0]
    )

    assert (
        issue.type
        == "invalid_added_check_spec"
    )
    assert (
        "ACC-99"
        in (
            issue.detail
            or ""
        )
    )



def test_controlled_observation_missing_execution_is_rejected_by_preflight(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    repository, task, _ = _install_runtime(
        monkeypatch,
        tmp_path,
    )

    turn = parse_candidate_phase_b_turn(
        {
            "schema_version": 1,
            "observations": [
                {
                    "check_id": "CHK-000001",
                    "evidence_type": (
                        "runtime_interaction"
                    ),
                    "result": "supports",
                    "summary": (
                        "Observed runtime behavior."
                    ),
                    "details": {},
                    "artifacts": [],
                }
            ],
            "phase_complete": False,
        }
    )

    with pytest.raises(
        PhaseBPreflightValidationError,
    ) as exc_info:
        preflight_phase_b_turn(
            repository_path=repository,
            task_directory=task,
            audit_cycle=1,
            expected_task_id="task-1",
            turn=turn,
        )

    assert (
        "controlled_observation_missing_execution"
        in {
            issue.type
            for issue in exc_info.value.issues
        }
    )

def test_execution_observation_rejects_missing_execution_provenance(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    repository, task, _ = (
        _install_runtime(
            monkeypatch,
            tmp_path,
        )
    )

    def missing_execution(
        **kwargs: object,
    ) -> object:
        raise FileNotFoundError(
            str(
                kwargs[
                    "execution_id"
                ]
            )
        )

    monkeypatch.setattr(
        ingestion,
        "load_execution_provenance",
        missing_execution,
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
                        "Observed runtime "
                        "behavior."
                    ),
                    "details": {},
                    "artifacts": [],
                }
            ],
            "phase_complete": False,
        }
    )

    with pytest.raises(
        PhaseBPreflightValidationError,
    ) as exc_info:
        preflight_phase_b_turn(
            repository_path=repository,
            task_directory=task,
            audit_cycle=1,
            expected_task_id="task-1",
            turn=turn,
        )

    assert [
        issue.type
        for issue in (
            exc_info.value.issues
        )
    ] == [
        "invalid_execution",
    ]


def test_execution_observation_accepts_exact_matching_execution(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    repository, task, _ = (
        _install_runtime(
            monkeypatch,
            tmp_path,
        )
    )

    monkeypatch.setattr(
        ingestion,
        "load_execution_provenance",
        lambda **kwargs: (
            SimpleNamespace(
                execution_id=(
                    kwargs[
                        "execution_id"
                    ]
                ),
                task_id="task-1",
                audit_cycle=1,
                requirement_revision_id=(
                    "REQREV-000001"
                ),
                project_snapshot_id=(
                    "SNAP-000001"
                ),
                requirement_id=(
                    "REQ-001"
                ),
                check_id=(
                    "CHK-000001"
                ),
                requested_method=(
                    "runtime_interaction"
                ),
            )
        ),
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
                        "Observed runtime "
                        "behavior."
                    ),
                    "details": {},
                    "artifacts": [],
                }
            ],
            "phase_complete": False,
        }
    )

    result = preflight_phase_b_turn(
        repository_path=repository,
        task_directory=task,
        audit_cycle=1,
        expected_task_id="task-1",
        turn=turn,
    )

    assert (
        result.observations[
            0
        ]
        .candidate
        .source_execution_id
        == "EXEC-000001"
    )


@pytest.mark.parametrize(
    (
        "field",
        "value",
        "expected_issue",
    ),
    [
        (
            "task_id",
            "other-task",
            "execution_task_mismatch",
        ),
        (
            "audit_cycle",
            2,
            "execution_cycle_mismatch",
        ),
        (
            "requirement_id",
            "REQ-999",
            "execution_requirement_mismatch",
        ),
        (
            "requirement_revision_id",
            "REQREV-000999",
            "execution_revision_mismatch",
        ),
        (
            "project_snapshot_id",
            "SNAP-000999",
            "execution_snapshot_mismatch",
        ),
        (
            "check_id",
            "CHK-000002",
            "execution_check_mismatch",
        ),
        (
            "requested_method",
            "test_execution",
            "execution_method_mismatch",
        ),
    ],
)
def test_execution_observation_rejects_wrong_execution_binding(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    field: str,
    value: object,
    expected_issue: str,
) -> None:
    repository, task, _ = (
        _install_runtime(
            monkeypatch,
            tmp_path,
        )
    )

    values: dict[
        str,
        object,
    ] = {
        "execution_id": (
            "EXEC-000001"
        ),
        "task_id": "task-1",
        "audit_cycle": 1,
        "requirement_revision_id": (
            "REQREV-000001"
        ),
        "project_snapshot_id": (
            "SNAP-000001"
        ),
        "requirement_id": "REQ-001",
        "check_id": "CHK-000001",
        "requested_method": (
            "runtime_interaction"
        ),
    }

    values[field] = value

    monkeypatch.setattr(
        ingestion,
        "load_execution_provenance",
        lambda **kwargs: (
            SimpleNamespace(
                **values
            )
        ),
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
                        "Observed runtime "
                        "behavior."
                    ),
                    "details": {},
                    "artifacts": [],
                }
            ],
            "phase_complete": False,
        }
    )

    with pytest.raises(
        PhaseBPreflightValidationError,
    ) as exc_info:
        preflight_phase_b_turn(
            repository_path=repository,
            task_directory=task,
            audit_cycle=1,
            expected_task_id="task-1",
            turn=turn,
        )

    assert expected_issue in {
        issue.type
        for issue in (
            exc_info.value.issues
        )
    }


def test_static_observation_serialization_keeps_legacy_payload_shape(
) -> None:
    turn = parse_candidate_phase_b_turn(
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
                        "Static evidence."
                    ),
                    "details": {},
                    "artifacts": [],
                }
            ],
            "phase_complete": False,
        }
    )

    payload = turn.model_dump(
        mode="json"
    )[
        "observations"
    ][0]

    assert (
        "source_execution_id"
        not in payload
    )


def test_execution_request_preflight_resolves_requirement_without_execution(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    (
        repository,
        task,
        snapshot_calls,
    ) = _install_runtime(
        monkeypatch,
        tmp_path,
    )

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

    result = preflight_phase_b_turn(
        repository_path=repository,
        task_directory=task,
        audit_cycle=1,
        expected_task_id="task-1",
        turn=turn,
    )

    assert (
        len(
            result.execution_requests
        )
        == 1
    )

    resolved = (
        result.execution_requests[
            0
        ]
    )

    assert (
        resolved.requirement_id
        == "REQ-001"
    )

    assert (
        resolved.candidate
        == turn.execution_requests[
            0
        ]
    )

    assert snapshot_calls == [
        "checked",
        "checked",
    ]


def test_executed_result_accepts_matching_execution_backed_evidence(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    repository, task, _ = (
        _install_runtime(
            monkeypatch,
            tmp_path,
        )
    )

    monkeypatch.setattr(
        ingestion,
        "load_execution_provenance",
        lambda **kwargs: (
            SimpleNamespace(
                execution_id=(
                    kwargs[
                        "execution_id"
                    ]
                ),
                task_id="task-1",
                audit_cycle=1,
                requirement_revision_id=(
                    "REQREV-000001"
                ),
                project_snapshot_id=(
                    "SNAP-000001"
                ),
                requirement_id=(
                    "REQ-001"
                ),
                check_id=(
                    "CHK-000001"
                ),
            )
        ),
    )

    # The Controller, not the model, accounts the Evidence for an
    # execution-bound Result: a real current-cycle Evidence record bound
    # to the EXEC is committed before the turn is proposed.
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
            "2026-08-03T10:31:00+00:00"
        ),
        summary=(
            "Observed controlled "
            "runtime behavior."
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

    result = preflight_phase_b_turn(
        repository_path=repository,
        task_directory=task,
        audit_cycle=1,
        expected_task_id="task-1",
        turn=turn,
    )

    assert (
        result
        .check_result_proposals[
            0
        ]
        .candidate
        .execution_id
        == "EXEC-000001"
    )


def test_executed_result_fails_closed_when_current_evidence_belongs_to_other_execution(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    repository, task, _ = (
        _install_runtime(
            monkeypatch,
            tmp_path,
        )
    )

    monkeypatch.setattr(
        ingestion,
        "load_execution_provenance",
        lambda **kwargs: (
            SimpleNamespace(
                execution_id=(
                    kwargs[
                        "execution_id"
                    ]
                ),
                task_id="task-1",
                audit_cycle=1,
                requirement_revision_id=(
                    "REQREV-000001"
                ),
                project_snapshot_id=(
                    "SNAP-000001"
                ),
                requirement_id=(
                    "REQ-001"
                ),
                check_id=(
                    "CHK-000001"
                ),
            )
        ),
    )

    # Current-cycle Evidence exists, but it is bound to a different
    # EXEC. Evidence from another execution can never support this
    # Result, and the Controller never falls back to model-echoed
    # evidence_ids to bypass that binding.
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
            "2026-08-03T10:31:00+00:00"
        ),
        summary=(
            "Observed controlled "
            "runtime behavior."
        ),
        source_execution_id=(
            "EXEC-000002"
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

    with pytest.raises(
        PhaseBPreflightValidationError,
    ) as exc_info:
        preflight_phase_b_turn(
            repository_path=repository,
            task_directory=task,
            audit_cycle=1,
            expected_task_id="task-1",
            turn=turn,
        )

    assert (
        "executed_result_no_bound_evidence"
        in {
            issue.type
            for issue in (
                exc_info.value.issues
            )
        }
    )


def test_executed_result_rejects_wrong_execution_check_binding(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    repository, task, _ = (
        _install_runtime(
            monkeypatch,
            tmp_path,
        )
    )

    monkeypatch.setattr(
        ingestion,
        "load_execution_provenance",
        lambda **kwargs: (
            SimpleNamespace(
                execution_id=(
                    kwargs[
                        "execution_id"
                    ]
                ),
                task_id="task-1",
                audit_cycle=1,
                requirement_revision_id=(
                    "REQREV-000001"
                ),
                project_snapshot_id=(
                    "SNAP-000001"
                ),
                requirement_id=(
                    "REQ-001"
                ),
                check_id=(
                    "CHK-000002"
                ),
            )
        ),
    )

    monkeypatch.setattr(
        ingestion,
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
                source_execution_id=(
                    "EXEC-000001"
                ),
            )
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
                    "evidence_ids": [
                        "EVID-000001"
                    ],
                }
            ],
            "phase_complete": False,
        }
    )

    with pytest.raises(
        PhaseBPreflightValidationError,
    ) as exc_info:
        preflight_phase_b_turn(
            repository_path=repository,
            task_directory=task,
            audit_cycle=1,
            expected_task_id="task-1",
            turn=turn,
        )

    assert (
        "execution_check_mismatch"
        in {
            issue.type
            for issue in (
                exc_info.value.issues
            )
        }
    )


def test_nonexecuted_result_validates_related_check_ids(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    repository, task, _ = (
        _install_runtime(
            monkeypatch,
            tmp_path,
        )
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
                        "superseded"
                    ),
                    "disposition_reason": (
                        "A stronger Check exists."
                    ),
                    "related_check_ids": [
                        "CHK-000999"
                    ],
                    "outcome": None,
                    "evidence_ids": [],
                }
            ],
            "phase_complete": False,
        }
    )

    with pytest.raises(
        PhaseBPreflightValidationError,
    ) as exc_info:
        preflight_phase_b_turn(
            repository_path=repository,
            task_directory=task,
            audit_cycle=1,
            expected_task_id="task-1",
            turn=turn,
        )

    assert (
        exc_info.value.issues[0].type
        == "unknown_related_check"
    )


@pytest.mark.parametrize(
    "field,value,expected_issue",
    [
        (
            "requirement_id",
            "REQ-999",
            (
                "evidence_requirement_mismatch"
            ),
        ),
        (
            "requirement_revision_id",
            "REQREV-000999",
            (
                "evidence_revision_mismatch"
            ),
        ),
        (
            "project_snapshot_id",
            "SNAP-000999",
            (
                "evidence_snapshot_mismatch"
            ),
        ),
    ],
)
def test_nonexecuted_result_validates_existing_evidence_binding(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    field: str,
    value: str,
    expected_issue: str,
) -> None:
    repository, task, _ = (
        _install_runtime(
            monkeypatch,
            tmp_path,
        )
    )

    evidence_values = {
        "requirement_id": (
            "REQ-001"
        ),
        "requirement_revision_id": (
            "REQREV-000001"
        ),
        "project_snapshot_id": (
            "SNAP-000001"
        ),
    }

    evidence_values[field] = value

    monkeypatch.setattr(
        ingestion,
        "load_evidence",
        lambda **kwargs: (
            SimpleNamespace(
                **evidence_values
            )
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
                        "not_applicable"
                    ),
                    "disposition_reason": (
                        "The authoritative "
                        "precondition does not apply."
                    ),
                    "related_check_ids": [],
                    "outcome": None,
                    "evidence_ids": [
                        "EVID-000001"
                    ],
                }
            ],
            "phase_complete": False,
        }
    )

    with pytest.raises(
        PhaseBPreflightValidationError,
    ) as exc_info:
        preflight_phase_b_turn(
            repository_path=repository,
            task_directory=task,
            audit_cycle=1,
            expected_task_id="task-1",
            turn=turn,
        )

    assert expected_issue in {
        issue.type
        for issue in (
            exc_info.value.issues
        )
    }


def test_finalized_check_rejects_new_observation(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    repository, task, _ = (
        _install_runtime(
            monkeypatch,
            tmp_path,
        )
    )

    result_file = (
        task
        / "checks"
        / "CHK-000001.json"
    )
    result_file.parent.mkdir()
    result_file.write_text(
        "{}\n",
        encoding="utf-8",
    )

    with pytest.raises(
        PhaseBPreflightValidationError,
    ) as exc_info:
        preflight_phase_b_turn(
            repository_path=repository,
            task_directory=task,
            audit_cycle=1,
            expected_task_id="task-1",
            turn=_static_observation_turn(),
        )

    assert (
        exc_info.value.issues[0].type
        == "check_already_finalized"
    )


def test_terminal_claim_with_outstanding_check_is_rejected(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    repository, task, snapshot_calls = _install_runtime(
        monkeypatch,
        tmp_path,
    )

    turn = parse_candidate_phase_b_turn(
        {
            "schema_version": 1,
            "phase_complete": True,
        }
    )

    with pytest.raises(
        PhaseBPreflightValidationError,
    ) as exc_info:
        preflight_phase_b_turn(
            repository_path=repository,
            task_directory=task,
            audit_cycle=1,
            expected_task_id="task-1",
            turn=turn,
        )

    assert {
        issue.type
        for issue in exc_info.value.issues
    } == {"premature_phase_complete"}

    assert snapshot_calls == [
        "checked",
        "checked",
    ]


def test_execution_request_and_result_for_same_check_are_rejected(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    repository, task, _ = _install_runtime(
        monkeypatch,
        tmp_path,
    )

    turn = parse_candidate_phase_b_turn(
        {
            "schema_version": 1,
            "execution_requests": [
                {
                    "check_id": "CHK-000001",
                    "requested_method": "runtime_interaction",
                    "executor": "command",
                    "request": "Read the frozen project file.",
                    "argv": [
                        "cat",
                        "README.md",
                    ],
                }
            ],
            "check_result_proposals": [
                {
                    "check_id": "CHK-000001",
                    "disposition": "not_applicable",
                    "disposition_reason": "Final disposition.",
                    "related_check_ids": [],
                    "outcome": None,
                    "evidence_ids": [],
                }
            ],
            "phase_complete": False,
        }
    )

    with pytest.raises(
        PhaseBPreflightValidationError,
    ) as exc_info:
        preflight_phase_b_turn(
            repository_path=repository,
            task_directory=task,
            audit_cycle=1,
            expected_task_id="task-1",
            turn=turn,
        )

    assert (
        "execution_result_same_turn"
        in {
            issue.type
            for issue in exc_info.value.issues
        }
    )


def test_duplicate_check_result_targets_are_rejected_as_one_batch(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    repository, task, _ = (
        _install_runtime(
            monkeypatch,
            tmp_path,
        )
    )

    turn = parse_candidate_phase_b_turn(
        {
            "schema_version": 1,
            "check_result_proposals": [
                {
                    "check_id": "CHK-000001",
                    "disposition": (
                        "not_applicable"
                    ),
                    "disposition_reason": (
                        "First disposition."
                    ),
                    "related_check_ids": [],
                    "outcome": None,
                    "evidence_ids": [],
                },
                {
                    "check_id": "CHK-000001",
                    "disposition": (
                        "not_applicable"
                    ),
                    "disposition_reason": (
                        "Second disposition."
                    ),
                    "related_check_ids": [],
                    "outcome": None,
                    "evidence_ids": [],
                },
            ],
            "phase_complete": False,
        }
    )

    with pytest.raises(
        PhaseBPreflightValidationError,
    ) as exc_info:
        preflight_phase_b_turn(
            repository_path=repository,
            task_directory=task,
            audit_cycle=1,
            expected_task_id="task-1",
            turn=turn,
        )

    duplicate_issues = [
        issue
        for issue in (
            exc_info.value.issues
        )
        if issue.type
        == "duplicate_check_result_proposal"
    ]

    assert len(
        duplicate_issues
    ) == 2


def test_observation_and_result_for_same_check_cannot_share_turn(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    repository, task, _ = (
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
                    "check_id": "CHK-000001",
                    "evidence_type": (
                        "static_inspection"
                    ),
                    "result": "supports",
                    "summary": (
                        "Inspected implementation."
                    ),
                    "details": {},
                    "artifacts": [],
                }
            ],
            "check_result_proposals": [
                {
                    "check_id": "CHK-000001",
                    "disposition": (
                        "not_applicable"
                    ),
                    "disposition_reason": (
                        "Final disposition."
                    ),
                    "related_check_ids": [],
                    "outcome": None,
                    "evidence_ids": [],
                }
            ],
            "phase_complete": False,
        }
    )

    with pytest.raises(
        PhaseBPreflightValidationError,
    ) as exc_info:
        preflight_phase_b_turn(
            repository_path=repository,
            task_directory=task,
            audit_cycle=1,
            expected_task_id="task-1",
            turn=turn,
        )

    assert (
        "observation_result_same_turn"
        in {
            issue.type
            for issue in (
                exc_info.value.issues
            )
        }
    )


def test_static_inspection_cannot_claim_execution_error(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    repository, task, _ = (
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
                    "check_id": "CHK-000001",
                    "evidence_type": (
                        "static_inspection"
                    ),
                    "result": (
                        "execution_error"
                    ),
                    "summary": (
                        "Invalid result kind."
                    ),
                    "details": {},
                    "artifacts": [],
                }
            ],
            "phase_complete": False,
        }
    )

    with pytest.raises(
        PhaseBPreflightValidationError,
    ) as exc_info:
        preflight_phase_b_turn(
            repository_path=repository,
            task_directory=task,
            audit_cycle=1,
            expected_task_id="task-1",
            turn=turn,
        )

    assert [
        issue.type
        for issue in (
            exc_info.value.issues
        )
    ] == [
        "invalid_static_inspection_result",
    ]


def test_static_executed_result_accepts_static_evidence_without_execution(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    repository, task, _ = _install_runtime(
        monkeypatch,
        tmp_path,
    )

    monkeypatch.setattr(
        ingestion,
        "load_evidence",
        lambda **kwargs: (
            SimpleNamespace(
                requirement_id="REQ-001",
                requirement_revision_id=(
                    "REQREV-000001"
                ),
                project_snapshot_id=(
                    "SNAP-000001"
                ),
                type="static_inspection",
                source_execution_id=None,
            )
        ),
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

    result = preflight_phase_b_turn(
        repository_path=repository,
        task_directory=task,
        audit_cycle=1,
        expected_task_id="task-1",
        turn=turn,
    )

    proposal = (
        result.check_result_proposals[
            0
        ].candidate
    )

    assert proposal.execution_id is None
    assert proposal.outcome == "supports"


def test_static_executed_result_rejects_execution_backed_evidence(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    repository, task, _ = _install_runtime(
        monkeypatch,
        tmp_path,
    )

    monkeypatch.setattr(
        ingestion,
        "load_evidence",
        lambda **kwargs: (
            SimpleNamespace(
                requirement_id="REQ-001",
                requirement_revision_id=(
                    "REQREV-000001"
                ),
                project_snapshot_id=(
                    "SNAP-000001"
                ),
                type="test_execution",
                source_execution_id=(
                    "EXEC-000001"
                ),
            )
        ),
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

    with pytest.raises(
        PhaseBPreflightValidationError,
    ) as exc_info:
        preflight_phase_b_turn(
            repository_path=repository,
            task_directory=task,
            audit_cycle=1,
            expected_task_id="task-1",
            turn=turn,
        )

    assert (
        "evidence_execution_mismatch"
        in {
            issue.type
            for issue in (
                exc_info.value.issues
            )
        }
    )



@pytest.mark.parametrize(
    ("payload", "expected_issue"),
    [
        (
            {
                "schema_version": 1,
                "phase_complete": False,
            },
            "empty_nonterminal_turn",
        ),
        (
            {
                "schema_version": 1,
                "execution_requests": [
                    {
                        "check_id": "CHK-000001",
                        "requested_method": (
                            "runtime_interaction"
                        ),
                        "executor": "command",
                        "request": "Read product state.",
                        "argv": ["cat", "README.md"],
                    }
                ],
                "phase_complete": True,
            },
            "terminal_turn_has_actions",
        ),
        (
            {
                "schema_version": 1,
                "observations": [
                    {
                        "check_id": "CHK-000001",
                        "evidence_type": (
                            "static_inspection"
                        ),
                        "result": "supports",
                        "source_execution_id": (
                            "EXEC-000001"
                        ),
                        "summary": "Static evidence.",
                    }
                ],
                "phase_complete": False,
            },
            "static_observation_has_execution",
        ),
        (
            {
                "schema_version": 1,
                "check_result_proposals": [
                    {
                        "check_id": "CHK-000001",
                        "disposition": "executed",
                        "disposition_reason": None,
                        "related_check_ids": [],
                        "execution_id": None,
                        "outcome": "supports",
                        "evidence_ids": [],
                    }
                ],
                "phase_complete": False,
            },
            "executed_result_missing_evidence",
        ),
        (
            {
                "schema_version": 1,
                "check_result_proposals": [
                    {
                        "check_id": "CHK-000001",
                        "disposition": "executed",
                        "disposition_reason": None,
                        "related_check_ids": [],
                        "execution_id": None,
                        "outcome": None,
                        "evidence_ids": [],
                    }
                ],
                "phase_complete": False,
            },
            "executed_result_missing_outcome",
        ),
        (
            {
                "schema_version": 1,
                "check_result_proposals": [
                    {
                        "check_id": "CHK-000001",
                        "disposition": (
                            "not_applicable"
                        ),
                        "disposition_reason": None,
                        "related_check_ids": [],
                        "execution_id": None,
                        "outcome": None,
                        "evidence_ids": [],
                    }
                ],
                "phase_complete": False,
            },
            "non_executed_result_missing_reason",
        ),
        (
            {
                "schema_version": 1,
                "check_result_proposals": [
                    {
                        "check_id": "CHK-000001",
                        "disposition": "redundant",
                        "disposition_reason": (
                            "Equivalent Check exists."
                        ),
                        "related_check_ids": [],
                        "execution_id": (
                            "EXEC-000001"
                        ),
                        "outcome": None,
                        "evidence_ids": [],
                    }
                ],
                "phase_complete": False,
            },
            "non_executed_result_has_execution",
        ),
        (
            {
                "schema_version": 1,
                "check_result_proposals": [
                    {
                        "check_id": "CHK-000001",
                        "disposition": "redundant",
                        "disposition_reason": (
                            "Equivalent Check exists."
                        ),
                        "related_check_ids": [],
                        "execution_id": None,
                        "outcome": "supports",
                        "evidence_ids": [],
                    }
                ],
                "phase_complete": False,
            },
            "non_executed_result_has_outcome",
        ),
        (
            {
                "schema_version": 1,
                "check_result_proposals": [
                    {
                        "check_id": "CHK-000001",
                        "disposition": "redundant",
                        "disposition_reason": (
                            "Duplicate Check."
                        ),
                        "related_check_ids": [
                            "CHK-000001"
                        ],
                        "execution_id": None,
                        "outcome": None,
                        "evidence_ids": [],
                    }
                ],
                "phase_complete": False,
            },
            "result_self_reference",
        ),
    ],
)
def test_candidate_cross_field_semantics_are_preflighted(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    payload: dict[str, object],
    expected_issue: str,
) -> None:
    repository, task, _ = _install_runtime(
        monkeypatch,
        tmp_path,
    )

    turn = parse_candidate_phase_b_turn(
        payload
    )

    with pytest.raises(
        PhaseBPreflightValidationError,
    ) as exc_info:
        preflight_phase_b_turn(
            repository_path=repository,
            task_directory=task,
            audit_cycle=1,
            expected_task_id="task-1",
            turn=turn,
        )

    assert expected_issue in {
        issue.type
        for issue in exc_info.value.issues
    }

def test_preflight_rejects_new_observation_batch_above_runtime_limit(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    repository, task, _ = _install_runtime(
        monkeypatch,
        tmp_path,
    )

    observation = {
        "check_id": "CHK-000001",
        "evidence_type": "static_inspection",
        "result": "supports",
        "summary": "Current static inspection evidence.",
        "artifacts": [
            "src/example.py",
        ],
    }

    turn = parse_candidate_phase_b_turn(
        {
            "schema_version": 1,
            "observations": [
                observation
                for _ in range(9)
            ],
            "phase_complete": False,
        }
    )

    with pytest.raises(
        PhaseBPreflightValidationError,
    ) as exc_info:
        preflight_phase_b_turn(
            repository_path=repository,
            task_directory=task,
            audit_cycle=1,
            expected_task_id="task-1",
            turn=turn,
        )

    assert len(exc_info.value.issues) == 1

    issue = exc_info.value.issues[0]

    assert issue.type == "batch_limit_exceeded"
    assert issue.action_kind == "observation"
    assert issue.action_index == 9
    assert issue.detail is not None
    assert "9 items" in issue.detail
    assert "maximum is 8" in issue.detail
