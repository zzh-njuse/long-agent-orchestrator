"""Tests for immutable controlled-execution provenance."""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from pydantic import ValidationError

from long_agent_orchestrator.controlled_execution_provenance import (
    ControlledExecutionProvenanceConflictError,
    ControlledExecutionProvenanceDocument,
    ControlledExecutionProvenanceIntegrityError,
    ControlledExecutionProvenanceSchemaError,
    execution_provenance_path,
    list_execution_provenance,
    load_execution_provenance,
    next_execution_id,
    persist_execution_provenance,
)


def _cycle(
    task_directory: Path,
    number: int,
) -> Path:
    path = task_directory / "audit" / f"cycle-{number:03d}"

    path.mkdir(
        parents=True,
        exist_ok=True,
    )

    return path


def _document(
    *,
    execution_id: str = "EXEC-000001",
    audit_cycle: int = 1,
) -> ControlledExecutionProvenanceDocument:
    return ControlledExecutionProvenanceDocument(
        schema_version=1,
        execution_id=execution_id,
        task_id="task-001",
        audit_cycle=audit_cycle,
        requirement_revision_id=("REQREV-000001"),
        project_snapshot_id=("SNAP-000001"),
        requirement_id="REQ-1",
        check_id="CHK-000001",
        candidate_digest=("b" * 64),
        execution_request_index=1,
        candidate_request=("Run the requested behavior check."),
        requested_method=("test_execution"),
        command_policy_version=("system_runtime_v1"),
        dependency_policy=("system_runtime_only"),
        requested_argv=(
            "python3",
            "-m",
            "pytest",
        ),
        approved_argv=(
            "/usr/bin/python3",
            "-m",
            "pytest",
        ),
        executable_path=("/usr/bin/python3"),
        project_fingerprint=("sha256:" + ("a" * 64)),
        workspace_file_count=12,
        sandbox_provider=("linux_namespace_v1"),
        filesystem_policy=("snapshot_workspace_chroot_v1"),
        network_policy=("isolated_network_namespace_v1"),
        privilege_policy=("drop_all_caps_no_new_privs_v1"),
        actual_argv=(
            "/usr/bin/python3",
            "-m",
            "pytest",
        ),
        timeout_seconds=30.0,
        max_output_characters=30000,
        started_at=("2026-08-04T15:00:00+00:00"),
        completed_at=("2026-08-04T15:00:02+00:00"),
        status="passed",
        exit_code=0,
        stdout="1 passed\n",
        stderr="",
        duration_seconds=2.0,
    )


def test_document_rejects_blank_candidate_request() -> None:
    payload = _document().model_dump(mode="python")

    payload["candidate_request"] = "   "

    with pytest.raises(
        ValidationError,
    ):
        ControlledExecutionProvenanceDocument.model_validate(payload)


def test_document_rejects_invalid_candidate_digest() -> None:
    payload = _document().model_dump(mode="python")

    payload["candidate_digest"] = "not-a-digest"

    with pytest.raises(
        ValidationError,
    ):
        ControlledExecutionProvenanceDocument.model_validate(payload)


def test_document_rejects_unprefixed_project_fingerprint() -> None:
    payload = _document().model_dump(mode="python")

    payload["project_fingerprint"] = "a" * 64

    with pytest.raises(
        ValidationError,
    ):
        ControlledExecutionProvenanceDocument.model_validate(payload)


def test_document_rejects_actual_argv_drift() -> None:
    payload = _document().model_dump(mode="python")

    payload["actual_argv"] = (
        "/usr/bin/python3",
        "-V",
    )

    with pytest.raises(
        ValidationError,
        match="actual_argv must exactly match approved_argv",
    ):
        ControlledExecutionProvenanceDocument.model_validate(payload)


def test_document_rejects_executable_identity_drift() -> None:
    payload = _document().model_dump(mode="python")

    payload["executable_path"] = "/usr/bin/other"

    with pytest.raises(
        ValidationError,
        match="approved_argv",
    ):
        ControlledExecutionProvenanceDocument.model_validate(payload)


def test_document_rejects_naive_timestamps() -> None:
    payload = _document().model_dump(mode="python")

    payload["started_at"] = "2026-08-04T15:00:00"

    with pytest.raises(
        ValidationError,
        match="timezone",
    ):
        ControlledExecutionProvenanceDocument.model_validate(payload)


def test_document_rejects_reverse_timestamps() -> None:
    payload = _document().model_dump(mode="python")

    payload["completed_at"] = "2026-08-04T14:59:59+00:00"

    with pytest.raises(
        ValidationError,
        match="completed_at",
    ):
        ControlledExecutionProvenanceDocument.model_validate(payload)


def test_next_execution_id_is_task_global(
    tmp_path: Path,
) -> None:
    task_directory = tmp_path / "task"

    _cycle(
        task_directory,
        1,
    )

    persist_execution_provenance(
        task_directory=task_directory,
        document=_document(),
    )

    _cycle(
        task_directory,
        2,
    )

    assert next_execution_id(task_directory) == "EXEC-000002"

    persist_execution_provenance(
        task_directory=task_directory,
        document=_document(
            execution_id=("EXEC-000002"),
            audit_cycle=2,
        ),
    )

    assert next_execution_id(task_directory) == "EXEC-000003"


def test_persistence_is_immutable(
    tmp_path: Path,
) -> None:
    task_directory = tmp_path / "task"

    _cycle(
        task_directory,
        1,
    )

    document = _document()

    persist_execution_provenance(
        task_directory=task_directory,
        document=document,
    )

    with pytest.raises(
        ControlledExecutionProvenanceConflictError,
    ):
        persist_execution_provenance(
            task_directory=task_directory,
            document=document,
        )


def test_persistence_rejects_skipped_identity(
    tmp_path: Path,
) -> None:
    task_directory = tmp_path / "task"

    _cycle(
        task_directory,
        1,
    )

    with pytest.raises(
        ControlledExecutionProvenanceConflictError,
        match="next task-global identity",
    ):
        persist_execution_provenance(
            task_directory=task_directory,
            document=_document(execution_id=("EXEC-000002")),
        )


def test_load_and_list_round_trip(
    tmp_path: Path,
) -> None:
    task_directory = tmp_path / "task"

    _cycle(
        task_directory,
        1,
    )

    first = _document()

    persist_execution_provenance(
        task_directory=task_directory,
        document=first,
    )

    loaded = load_execution_provenance(
        task_directory=task_directory,
        audit_cycle=1,
        execution_id="EXEC-000001",
    )

    assert loaded == first

    assert list_execution_provenance(
        task_directory=task_directory,
        audit_cycle=1,
    ) == (first,)


def test_load_rejects_filename_identity_mismatch(
    tmp_path: Path,
) -> None:
    task_directory = tmp_path / "task"

    directory = (
        _cycle(
            task_directory,
            1,
        )
        / "executions"
    )

    directory.mkdir(
        parents=True,
        exist_ok=True,
    )

    path = directory / "EXEC-000001.json"

    payload = _document(execution_id="EXEC-000002").model_dump(mode="json")

    path.write_text(
        json.dumps(payload),
        encoding="utf-8",
    )

    with pytest.raises(
        ControlledExecutionProvenanceSchemaError,
        match="execution_id",
    ):
        load_execution_provenance(
            task_directory=task_directory,
            audit_cycle=1,
            execution_id="EXEC-000001",
        )


def test_duplicate_task_global_execution_identity_is_corruption(
    tmp_path: Path,
) -> None:
    task_directory = tmp_path / "task"

    first = (
        _cycle(
            task_directory,
            1,
        )
        / "executions"
    )

    second = (
        _cycle(
            task_directory,
            2,
        )
        / "executions"
    )

    first.mkdir()
    second.mkdir()

    payload = _document().model_dump(mode="json")

    encoded = json.dumps(payload)

    (first / "EXEC-000001.json").write_text(
        encoded,
        encoding="utf-8",
    )

    (second / "EXEC-000001.json").write_text(
        encoded,
        encoding="utf-8",
    )

    with pytest.raises(
        ControlledExecutionProvenanceIntegrityError,
        match="duplicate persisted execution_id",
    ):
        next_execution_id(task_directory)


def test_extra_fields_are_rejected() -> None:
    payload = _document().model_dump(mode="python")

    payload["auditor_claim"] = "trust me"

    with pytest.raises(
        ValidationError,
    ):
        ControlledExecutionProvenanceDocument.model_validate(payload)


def test_provenance_path_rejects_invalid_id(
    tmp_path: Path,
) -> None:
    with pytest.raises(
        ValueError,
        match="EXEC-000001",
    ):
        execution_provenance_path(
            tmp_path,
            audit_cycle=1,
            execution_id="EXEC-1",
        )
