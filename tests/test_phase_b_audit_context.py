"""Phase B authoritative Auditor context tests."""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace

import pytest

import long_agent_orchestrator.phase_b_audit_context as context_module
from long_agent_orchestrator.phase_b_audit_context import (
    PhaseBAuditContextError,
    build_phase_b_audit_context,
)


def _install_context_runtime(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    *,
    execution_task_id: str = "task-1",
    evidence_source_execution_id: (
        str | None
    ) = "EXEC-000001",
) -> tuple[
    Path,
    Path,
]:
    repository = (
        tmp_path / "repository"
    )
    repository.mkdir()

    task = (
        tmp_path / "task"
    )
    task.mkdir()

    audit_context = SimpleNamespace(
        audit_cycle=1,
        requirement_revision_id=(
            "REQREV-000001"
        ),
        project_snapshot_id=(
            "SNAP-000001"
        ),
    )

    snapshot = SimpleNamespace(
        project_snapshot_id=(
            "SNAP-000001"
        ),
        head_commit="a" * 40,
        fingerprint=(
            "sha256:"
            + "b" * 64
        ),
        files=(),
    )

    check = SimpleNamespace(
        check_id="CHK-000001",
    )

    plan = SimpleNamespace(
        task_id="task-1",
        requirements={
            "REQ-001": (
                SimpleNamespace(
                    checks=(
                        check,
                    )
                )
            )
        },
    )

    execution = SimpleNamespace(
        execution_id="EXEC-000001",
        task_id=execution_task_id,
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

    evidence = SimpleNamespace(
        evidence_id="EVID-000001",
        requirement_id="REQ-001",
        requirement_revision_id=(
            "REQREV-000001"
        ),
        project_snapshot_id=(
            "SNAP-000001"
        ),
        source_execution_id=(
            evidence_source_execution_id
        ),
    )

    monkeypatch.setattr(
        context_module,
        "load_audit_context",
        lambda **kwargs: (
            audit_context
        ),
    )

    monkeypatch.setattr(
        context_module,
        "assert_audit_cycle_snapshot_current",
        lambda **kwargs: (
            snapshot
        ),
    )

    monkeypatch.setattr(
        context_module,
        "load_project_snapshot",
        lambda **kwargs: snapshot,
    )

    monkeypatch.setattr(
        context_module,
        "load_frozen_requirement_sources",
        lambda **kwargs: (
            SimpleNamespace(
                source_path=(
                    "requirements.md"
                ),
                markdown=(
                    "# Authoritative Requirements"
                ),
            ),
        ),
    )

    monkeypatch.setattr(
        context_module,
        "parse_frozen_requirement_revision",
        lambda **kwargs: {
            "REQ-001": object(),
        },
    )

    monkeypatch.setattr(
        context_module,
        "load_audit_plan",
        lambda **kwargs: plan,
    )

    monkeypatch.setattr(
        context_module,
        "list_phase_b_added_checks",
        lambda **kwargs: (),
    )

    monkeypatch.setattr(
        context_module,
        "list_execution_provenance",
        lambda **kwargs: (
            execution,
        ),
    )

    monkeypatch.setattr(
        context_module,
        "list_evidence",
        lambda **kwargs: (
            evidence,
        ),
    )

    monkeypatch.setattr(
        context_module,
        "list_check_results",
        lambda **kwargs: (),
    )

    return repository, task


def test_context_loads_authoritative_phase_b_state(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    repository, task = (
        _install_context_runtime(
            monkeypatch,
            tmp_path,
        )
    )

    context = (
        build_phase_b_audit_context(
            repository_path=repository,
            task_directory=task,
            audit_cycle=1,
            expected_task_id="task-1",
        )
    )

    assert (
        context.task_id
        == "task-1"
    )

    assert (
        context.audit_context
        .requirement_revision_id
        == "REQREV-000001"
    )

    assert (
        context.project_snapshot
        .project_snapshot_id
        == "SNAP-000001"
    )

    assert (
        context.all_check_ids
        == (
            "CHK-000001",
        )
    )

    assert (
        context.finalized_check_ids
        == ()
    )

    assert (
        context.outstanding_check_ids
        == (
            "CHK-000001",
        )
    )

    assert (
        context.executions[
            0
        ].execution_id
        == "EXEC-000001"
    )

    assert (
        context.evidence[
            0
        ].source_execution_id
        == "EXEC-000001"
    )


def test_context_rejects_execution_from_other_task(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    repository, task = (
        _install_context_runtime(
            monkeypatch,
            tmp_path,
            execution_task_id=(
                "other-task"
            ),
        )
    )

    with pytest.raises(
        PhaseBAuditContextError,
        match="task_id",
    ):
        build_phase_b_audit_context(
            repository_path=repository,
            task_directory=task,
            audit_cycle=1,
            expected_task_id="task-1",
        )


def test_context_rejects_evidence_with_missing_source_execution(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    repository, task = (
        _install_context_runtime(
            monkeypatch,
            tmp_path,
            evidence_source_execution_id=(
                "EXEC-000002"
            ),
        )
    )

    with pytest.raises(
        PhaseBAuditContextError,
        match="missing controlled execution",
    ):
        build_phase_b_audit_context(
            repository_path=repository,
            task_directory=task,
            audit_cycle=1,
            expected_task_id="task-1",
        )


def test_context_tracks_finalized_and_outstanding_checks(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    repository, task = (
        _install_context_runtime(
            monkeypatch,
            tmp_path,
        )
    )

    monkeypatch.setattr(
        context_module,
        "list_check_results",
        lambda **kwargs: (
            SimpleNamespace(
                check_id=(
                    "CHK-000001"
                )
            ),
        ),
    )

    context = (
        build_phase_b_audit_context(
            repository_path=repository,
            task_directory=task,
            audit_cycle=1,
            expected_task_id="task-1",
        )
    )

    assert (
        context.finalized_check_ids
        == (
            "CHK-000001",
        )
    )

    assert (
        context.outstanding_check_ids
        == ()
    )


def test_expected_task_id_must_not_be_blank(
    tmp_path: Path,
) -> None:
    with pytest.raises(
        ValueError,
        match="expected_task_id",
    ):
        build_phase_b_audit_context(
            repository_path=(
                tmp_path
            ),
            task_directory=(
                tmp_path
            ),
            audit_cycle=1,
            expected_task_id="   ",
        )
