"""Tests for Controller-owned immutable Evidence persistence."""

import json
from pathlib import Path

import pytest

from long_agent_orchestrator.evidence_store import (
    EvidenceConflictError,
    EvidenceSchemaError,
    EvidenceStoreIntegrityError,
    audit_cycle_directory,
    evidence_path,
    list_evidence,
    load_evidence,
    next_evidence_id,
    persist_evidence,
    persist_reserved_evidence,
)


def _persist(
    task: Path,
    *,
    audit_cycle: int = 1,
    requirement_id: str = "REQ-001",
    producer: str = "task_auditor",
    evidence_type: str = "runtime_interaction",
    result: str = "supports",
    summary: str = "Observed required behavior.",
):
    return persist_evidence(
        task_directory=task,
        audit_cycle=audit_cycle,
        requirement_id=requirement_id,
        requirement_revision_id=(
            "REQREV-000001"
        ),
        project_snapshot_id=(
            "SNAP-000001"
        ),
        producer=producer,  # type: ignore[arg-type]
        evidence_type=evidence_type,  # type: ignore[arg-type]
        result=result,  # type: ignore[arg-type]
        created_at=(
            "2026-08-03T08:00:00+00:00"
        ),
        summary=summary,
        details={
            "command": "pytest -q",
            "exit_code": 0,
            "passed": True,
            "nested": {
                "count": 3,
                "value": None,
            },
        },
        artifacts=[
            "artifacts/runtime-trace.json",
        ],
    )


def test_persist_and_load_evidence_round_trip(
    tmp_path: Path,
) -> None:
    task = tmp_path / "task"

    created = _persist(task)

    assert (
        created.evidence_id
        == "EVID-000001"
    )
    assert created.audit_cycle == 1
    assert (
        created.requirement_id
        == "REQ-001"
    )
    assert (
        created.requirement_revision_id
        == "REQREV-000001"
    )
    assert (
        created.project_snapshot_id
        == "SNAP-000001"
    )
    assert (
        created.producer
        == "task_auditor"
    )
    assert (
        created.type
        == "runtime_interaction"
    )
    assert created.result == "supports"

    loaded = load_evidence(
        task_directory=task,
        audit_cycle=1,
        evidence_id="EVID-000001",
    )

    assert loaded == created


def test_evidence_path_uses_audit_cycle_layout(
    tmp_path: Path,
) -> None:
    task = tmp_path / "task"

    assert evidence_path(
        task,
        audit_cycle=2,
        evidence_id="EVID-000123",
    ) == (
        task
        / "audit"
        / "cycle-002"
        / "evidence"
        / "EVID-000123.json"
    )

    assert audit_cycle_directory(
        task,
        12,
    ) == (
        task
        / "audit"
        / "cycle-012"
    )


def test_evidence_ids_are_task_global_across_cycles(
    tmp_path: Path,
) -> None:
    task = tmp_path / "task"

    first = _persist(
        task,
        audit_cycle=1,
    )
    second = _persist(
        task,
        audit_cycle=1,
    )
    third = _persist(
        task,
        audit_cycle=2,
    )

    assert [
        first.evidence_id,
        second.evidence_id,
        third.evidence_id,
    ] == [
        "EVID-000001",
        "EVID-000002",
        "EVID-000003",
    ]


def test_list_evidence_returns_sorted_cycle_records(
    tmp_path: Path,
) -> None:
    task = tmp_path / "task"

    _persist(
        task,
        audit_cycle=1,
        requirement_id="REQ-001",
    )
    _persist(
        task,
        audit_cycle=2,
        requirement_id="REQ-OTHER",
    )
    _persist(
        task,
        audit_cycle=1,
        requirement_id="REQ-002",
    )

    cycle_one = list_evidence(
        task_directory=task,
        audit_cycle=1,
    )

    assert [
        item.evidence_id
        for item in cycle_one
    ] == [
        "EVID-000001",
        "EVID-000003",
    ]

    assert [
        item.requirement_id
        for item in cycle_one
    ] == [
        "REQ-001",
        "REQ-002",
    ]


def test_list_missing_cycle_returns_empty_tuple(
    tmp_path: Path,
) -> None:
    assert list_evidence(
        task_directory=(
            tmp_path / "task"
        ),
        audit_cycle=1,
    ) == ()


@pytest.mark.parametrize(
    "producer",
    [
        "development_agent",
        "external_verifier",
        "task_auditor",
        "human",
    ],
)
def test_all_producers_are_accepted(
    tmp_path: Path,
    producer: str,
) -> None:
    created = _persist(
        tmp_path / producer,
        producer=producer,
    )

    assert created.producer == producer


@pytest.mark.parametrize(
    "evidence_type",
    [
        "static_inspection",
        "test_execution",
        "runtime_interaction",
        "measurement",
        "human_observation",
    ],
)
def test_all_evidence_types_are_accepted(
    tmp_path: Path,
    evidence_type: str,
) -> None:
    created = _persist(
        tmp_path / evidence_type,
        evidence_type=evidence_type,
    )

    assert created.type == evidence_type


@pytest.mark.parametrize(
    "result",
    [
        "supports",
        "contradicts",
        "inconclusive",
        "execution_error",
    ],
)
def test_all_evidence_results_are_accepted(
    tmp_path: Path,
    result: str,
) -> None:
    created = _persist(
        tmp_path / result,
        result=result,
    )

    assert created.result == result


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("producer", "developer"),
        ("evidence_type", "screenshot"),
        ("result", "passed"),
    ],
)
def test_invalid_enums_are_rejected(
    tmp_path: Path,
    field: str,
    value: str,
) -> None:
    kwargs = {
        field: value,
    }

    with pytest.raises(
        EvidenceSchemaError,
    ):
        _persist(
            tmp_path / "task",
            **kwargs,
        )


def test_blank_summary_is_rejected(
    tmp_path: Path,
) -> None:
    with pytest.raises(
        EvidenceSchemaError,
        match="summary",
    ):
        _persist(
            tmp_path / "task",
            summary="   ",
        )


def test_artifacts_must_be_nonblank_and_unique(
    tmp_path: Path,
) -> None:
    task = tmp_path / "task"

    with pytest.raises(
        EvidenceSchemaError,
        match="blank",
    ):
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
            evidence_type="measurement",
            result="supports",
            created_at=(
                "2026-08-03T08:00:00+00:00"
            ),
            summary="Measured behavior.",
            artifacts=[""],
        )

    with pytest.raises(
        EvidenceSchemaError,
        match="duplicates",
    ):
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
            evidence_type="measurement",
            result="supports",
            created_at=(
                "2026-08-03T08:00:00+00:00"
            ),
            summary="Measured behavior.",
            artifacts=[
                "trace.json",
                "trace.json",
            ],
        )


def test_created_at_requires_timezone(
    tmp_path: Path,
) -> None:
    with pytest.raises(
        EvidenceSchemaError,
        match="timezone",
    ):
        persist_evidence(
            task_directory=(
                tmp_path / "task"
            ),
            audit_cycle=1,
            requirement_id="REQ-001",
            requirement_revision_id=(
                "REQREV-000001"
            ),
            project_snapshot_id=(
                "SNAP-000001"
            ),
            producer="task_auditor",
            evidence_type="measurement",
            result="supports",
            created_at=(
                "2026-08-03T08:00:00"
            ),
            summary="Measured behavior.",
        )


def test_unknown_top_level_field_is_rejected(
    tmp_path: Path,
) -> None:
    task = tmp_path / "task"
    _persist(task)

    path = evidence_path(
        task,
        audit_cycle=1,
        evidence_id="EVID-000001",
    )

    payload = json.loads(
        path.read_text(
            encoding="utf-8"
        )
    )
    payload["unexpected"] = True

    path.write_text(
        json.dumps(
            payload,
            indent=2,
        )
        + "\n",
        encoding="utf-8",
    )

    with pytest.raises(
        EvidenceSchemaError,
        match="unexpected",
    ):
        load_evidence(
            task_directory=task,
            audit_cycle=1,
            evidence_id="EVID-000001",
        )


def test_document_evidence_id_must_match_filename(
    tmp_path: Path,
) -> None:
    task = tmp_path / "task"
    _persist(task)

    path = evidence_path(
        task,
        audit_cycle=1,
        evidence_id="EVID-000001",
    )

    payload = json.loads(
        path.read_text(
            encoding="utf-8"
        )
    )
    payload["evidence_id"] = (
        "EVID-000099"
    )

    path.write_text(
        json.dumps(
            payload,
            indent=2,
        )
        + "\n",
        encoding="utf-8",
    )

    with pytest.raises(
        EvidenceSchemaError,
        match="evidence_id",
    ):
        load_evidence(
            task_directory=task,
            audit_cycle=1,
            evidence_id="EVID-000001",
        )


def test_document_audit_cycle_must_match_storage_cycle(
    tmp_path: Path,
) -> None:
    task = tmp_path / "task"
    _persist(task)

    path = evidence_path(
        task,
        audit_cycle=1,
        evidence_id="EVID-000001",
    )

    payload = json.loads(
        path.read_text(
            encoding="utf-8"
        )
    )
    payload["audit_cycle"] = 2

    path.write_text(
        json.dumps(
            payload,
            indent=2,
        )
        + "\n",
        encoding="utf-8",
    )

    with pytest.raises(
        EvidenceSchemaError,
        match="audit_cycle",
    ):
        load_evidence(
            task_directory=task,
            audit_cycle=1,
            evidence_id="EVID-000001",
        )


def test_duplicate_persisted_evidence_identity_is_detected(
    tmp_path: Path,
) -> None:
    task = tmp_path / "task"

    _persist(
        task,
        audit_cycle=1,
    )

    original = evidence_path(
        task,
        audit_cycle=1,
        evidence_id="EVID-000001",
    )

    duplicate = evidence_path(
        task,
        audit_cycle=2,
        evidence_id="EVID-000001",
    )
    duplicate.parent.mkdir(
        parents=True,
        exist_ok=True,
    )
    duplicate.write_bytes(
        original.read_bytes()
    )

    with pytest.raises(
        EvidenceStoreIntegrityError,
        match="duplicate persisted evidence_id",
    ):
        _persist(
            task,
            audit_cycle=3,
        )


def test_nonmatching_files_do_not_affect_id_allocation(
    tmp_path: Path,
) -> None:
    task = tmp_path / "task"

    directory = (
        task
        / "audit"
        / "cycle-001"
        / "evidence"
    )
    directory.mkdir(
        parents=True,
    )

    (directory / "README.txt").write_text(
        "not evidence\n",
        encoding="utf-8",
    )
    (directory / "EVID-invalid.json").write_text(
        "{}\n",
        encoding="utf-8",
    )

    created = _persist(task)

    assert (
        created.evidence_id
        == "EVID-000001"
    )


def test_evidence_json_contains_no_runtime_status_field(
    tmp_path: Path,
) -> None:
    task = tmp_path / "task"

    _persist(task)

    path = evidence_path(
        task,
        audit_cycle=1,
        evidence_id="EVID-000001",
    )

    payload = json.loads(
        path.read_text(
            encoding="utf-8"
        )
    )

    assert "stale" not in payload
    assert "valid" not in payload
    assert "verified" not in payload
    assert "final_status" not in payload


def test_missing_evidence_preserves_file_not_found(
    tmp_path: Path,
) -> None:
    with pytest.raises(
        FileNotFoundError,
    ):
        load_evidence(
            task_directory=(
                tmp_path / "task"
            ),
            audit_cycle=1,
            evidence_id="EVID-000001",
        )



def test_next_evidence_id_preview_does_not_persist(
    tmp_path: Path,
) -> None:
    task = tmp_path / "task"

    assert (
        next_evidence_id(
            task
        )
        == "EVID-000001"
    )

    assert list_evidence(
        task_directory=task,
        audit_cycle=1,
    ) == ()



def test_reserved_evidence_persists_exact_next_identity(
    tmp_path: Path,
) -> None:
    task = tmp_path / "task"

    created = persist_reserved_evidence(
        task_directory=task,
        audit_cycle=1,
        evidence_id="EVID-000001",
        requirement_id="REQ-001",
        requirement_revision_id=(
            "REQREV-000001"
        ),
        project_snapshot_id=(
            "SNAP-000001"
        ),
        producer="task_auditor",
        evidence_type=(
            "static_inspection"
        ),
        result="supports",
        created_at=(
            "2026-08-04T12:00:00+00:00"
        ),
        summary=(
            "Reserved Evidence."
        ),
    )

    assert (
        created.evidence_id
        == "EVID-000001"
    )

    assert (
        next_evidence_id(
            task
        )
        == "EVID-000002"
    )


def test_reserved_evidence_rejects_non_next_identity(
    tmp_path: Path,
) -> None:
    task = tmp_path / "task"

    with pytest.raises(
        EvidenceConflictError,
        match=(
            "exact next task-global "
            "Evidence identity"
        ),
    ):
        persist_reserved_evidence(
            task_directory=task,
            audit_cycle=1,
            evidence_id=(
                "EVID-000002"
            ),
            requirement_id="REQ-001",
            requirement_revision_id=(
                "REQREV-000001"
            ),
            project_snapshot_id=(
                "SNAP-000001"
            ),
            producer="task_auditor",
            evidence_type=(
                "static_inspection"
            ),
            result="supports",
            created_at=(
                "2026-08-04T12:00:00+00:00"
            ),
            summary=(
                "Wrong reservation."
            ),
        )

    assert list_evidence(
        task_directory=task,
        audit_cycle=1,
    ) == ()


def test_reserved_evidence_continues_after_existing_evidence(
    tmp_path: Path,
) -> None:
    task = tmp_path / "task"

    first = _persist(
        task
    )

    second = persist_reserved_evidence(
        task_directory=task,
        audit_cycle=1,
        evidence_id="EVID-000002",
        requirement_id="REQ-001",
        requirement_revision_id=(
            "REQREV-000001"
        ),
        project_snapshot_id=(
            "SNAP-000001"
        ),
        producer="task_auditor",
        evidence_type=(
            "static_inspection"
        ),
        result="supports",
        created_at=(
            "2026-08-04T12:01:00+00:00"
        ),
        summary=(
            "Second Evidence."
        ),
    )

    assert (
        first.evidence_id,
        second.evidence_id,
    ) == (
        "EVID-000001",
        "EVID-000002",
    )

def test_execution_source_provenance_round_trip(
    tmp_path: Path,
) -> None:
    task = tmp_path / "task"

    created = persist_evidence(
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
            "2026-08-04T12:00:00+00:00"
        ),
        summary=(
            "Observed controlled execution."
        ),
        source_execution_id=(
            "EXEC-000001"
        ),
    )

    assert (
        created.source_execution_id
        == "EXEC-000001"
    )

    loaded = load_evidence(
        task_directory=task,
        audit_cycle=1,
        evidence_id=(
            created.evidence_id
        ),
    )

    assert (
        loaded.source_execution_id
        == "EXEC-000001"
    )


def test_reserved_evidence_preserves_execution_source(
    tmp_path: Path,
) -> None:
    task = tmp_path / "task"

    created = persist_reserved_evidence(
        task_directory=task,
        audit_cycle=1,
        evidence_id="EVID-000001",
        requirement_id="REQ-001",
        requirement_revision_id=(
            "REQREV-000001"
        ),
        project_snapshot_id=(
            "SNAP-000001"
        ),
        producer="task_auditor",
        evidence_type=(
            "test_execution"
        ),
        result="supports",
        created_at=(
            "2026-08-04T12:00:00+00:00"
        ),
        summary=(
            "Observed controlled test."
        ),
        source_execution_id=(
            "EXEC-000123"
        ),
    )

    assert (
        created.source_execution_id
        == "EXEC-000123"
    )


def test_evidence_without_execution_source_remains_valid(
    tmp_path: Path,
) -> None:
    created = _persist(
        tmp_path / "task"
    )

    assert (
        created.source_execution_id
        is None
    )


def test_execution_source_requires_exec_identity_format(
    tmp_path: Path,
) -> None:
    with pytest.raises(
        EvidenceSchemaError,
        match="source_execution_id",
    ):
        persist_evidence(
            task_directory=(
                tmp_path / "task"
            ),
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
                "2026-08-04T12:00:00+00:00"
            ),
            summary=(
                "Invalid provenance."
            ),
            source_execution_id=(
                "EXEC-bad"
            ),
        )
