"""Durable Audit Result and Requirement State application tests."""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace
from typing import cast

import pytest

import long_agent_orchestrator.audit_result_persistence as persistence
from long_agent_orchestrator.audit_result import (
    AuditResultDocument,
    CandidateRequirementAuditResult,
)
from long_agent_orchestrator.audit_result_persistence import (
    AuditResultPersistenceConflictError,
    AuditResultPersistenceContextError,
    audit_result_path,
    load_audit_result,
    persist_audit_result_and_apply_requirement_state,
)
from long_agent_orchestrator.requirement_contract_runtime import (
    ParsedRequirement,
)
from long_agent_orchestrator.requirement_state import (
    build_requirement_state,
    load_requirement_state,
    save_requirement_state,
    set_human_status,
)


def _requirement(
    *,
    verification: str,
) -> ParsedRequirement:
    return cast(
        ParsedRequirement,
        SimpleNamespace(
            requirement_id=(
                "REQ-001"
            ),
            required=True,
            verification=(
                verification
            ),
        ),
    )


def _install_context(
    monkeypatch: pytest.MonkeyPatch,
    *,
    revision: str = "REQREV-000001",
    snapshot: str = "SNAP-000001",
) -> None:
    monkeypatch.setattr(
        persistence,
        "load_audit_context",
        lambda **_: (
            SimpleNamespace(
                requirement_revision_id=(
                    revision
                ),
                project_snapshot_id=(
                    snapshot
                ),
            )
        ),
    )


def _install_state(
    task_directory: Path,
    *,
    verification: str,
    human_verified: bool = False,
) -> None:
    state = (
        build_requirement_state(
            requirement_revision_id=(
                "REQREV-000001"
            ),
            project_snapshot_id=(
                "SNAP-000001"
            ),
            audit_cycle=1,
            requirements={
                "REQ-001": (
                    _requirement(
                        verification=(
                            verification
                        )
                    )
                )
            },
        )
    )

    if human_verified:
        state = set_human_status(
            state=state,
            requirement_id=(
                "REQ-001"
            ),
            status="verified",
        )

    save_requirement_state(
        task_directory=(
            task_directory
        ),
        state=state,
    )


def _result(
    *,
    verdict: str,
    rationale: str = (
        "Validated whole-cycle Auditor verdict."
    ),
) -> AuditResultDocument:
    return AuditResultDocument(
        schema_version=1,
        task_id="task-1",
        audit_cycle=1,
        requirement_revision_id=(
            "REQREV-000001"
        ),
        project_snapshot_id=(
            "SNAP-000001"
        ),
        audit_input_fingerprint=(
            "sha256:"
            + "a" * 64
        ),
        audit_plan_fingerprint=(
            "sha256:"
            + "b" * 64
        ),
        requirements={
            "REQ-001": (
                CandidateRequirementAuditResult(
                    automated_verdict=(
                        verdict
                    ),
                    rationale=rationale,
                )
            )
        },
    )


def test_new_audit_result_persists_before_updating_requirement_state(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    task = (
        tmp_path
        / "task"
    )

    _install_context(
        monkeypatch
    )

    _install_state(
        task,
        verification="auto",
    )

    result = (
        persist_audit_result_and_apply_requirement_state(
            task_directory=task,
            audit_cycle=1,
            expected_task_id=(
                "task-1"
            ),
            result=_result(
                verdict="verified"
            ),
        )
    )

    assert (
        result.audit_result_created
        is True
    )

    assert (
        result.requirement_state_changed
        is True
    )

    assert (
        result.audit_result_path
        .is_file()
    )

    loaded_result = (
        load_audit_result(
            task_directory=task,
            audit_cycle=1,
            expected_task_id=(
                "task-1"
            ),
        )
    )

    assert (
        loaded_result
        == result.audit_result
    )

    state = (
        load_requirement_state(
            task_directory=task
        )
    )

    assert (
        state.requirements[
            "REQ-001"
        ].automated_status
        == "verified"
    )

    assert (
        state.requirements[
            "REQ-001"
        ].final_status
        == "verified"
    )


def test_exact_retry_reuses_immutable_result_and_is_state_idempotent(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    task = (
        tmp_path
        / "task"
    )

    _install_context(
        monkeypatch
    )

    _install_state(
        task,
        verification="auto",
    )

    document = _result(
        verdict="verified"
    )

    first = (
        persist_audit_result_and_apply_requirement_state(
            task_directory=task,
            audit_cycle=1,
            expected_task_id=(
                "task-1"
            ),
            result=document,
        )
    )

    second = (
        persist_audit_result_and_apply_requirement_state(
            task_directory=task,
            audit_cycle=1,
            expected_task_id=(
                "task-1"
            ),
            result=document,
        )
    )

    assert (
        first.audit_result_created
        is True
    )

    assert (
        second.audit_result_created
        is False
    )

    assert (
        second.requirement_state_changed
        is False
    )

    assert (
        second.requirement_state
        == first.requirement_state
    )


def test_conflicting_existing_audit_result_fails_closed(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    task = (
        tmp_path
        / "task"
    )

    _install_context(
        monkeypatch
    )

    _install_state(
        task,
        verification="auto",
    )

    persist_audit_result_and_apply_requirement_state(
        task_directory=task,
        audit_cycle=1,
        expected_task_id=(
            "task-1"
        ),
        result=_result(
            verdict="verified"
        ),
    )

    with pytest.raises(
        AuditResultPersistenceConflictError,
        match="immutable",
    ):
        persist_audit_result_and_apply_requirement_state(
            task_directory=task,
            audit_cycle=1,
            expected_task_id=(
                "task-1"
            ),
            result=_result(
                verdict=(
                    "insufficient_evidence"
                ),
                rationale=(
                    "A different immutable verdict."
                ),
            ),
        )


def test_result_context_mismatch_fails_before_persistence(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    task = (
        tmp_path
        / "task"
    )

    _install_context(
        monkeypatch,
        snapshot="SNAP-000002",
    )

    _install_state(
        task,
        verification="auto",
    )

    with pytest.raises(
        AuditResultPersistenceContextError,
        match="Project Snapshot",
    ):
        persist_audit_result_and_apply_requirement_state(
            task_directory=task,
            audit_cycle=1,
            expected_task_id=(
                "task-1"
            ),
            result=_result(
                verdict="verified"
            ),
        )

    assert not (
        audit_result_path(
            task,
            audit_cycle=1,
        )
        .exists()
    )


def test_requirement_state_context_mismatch_fails_before_persistence(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    task = (
        tmp_path
        / "task"
    )

    _install_context(
        monkeypatch
    )

    state = (
        build_requirement_state(
            requirement_revision_id=(
                "REQREV-000001"
            ),
            project_snapshot_id=(
                "SNAP-000002"
            ),
            audit_cycle=1,
            requirements={
                "REQ-001": (
                    _requirement(
                        verification="auto"
                    )
                )
            },
        )
    )

    save_requirement_state(
        task_directory=task,
        state=state,
    )

    with pytest.raises(
        AuditResultPersistenceContextError,
        match="Requirement State",
    ):
        persist_audit_result_and_apply_requirement_state(
            task_directory=task,
            audit_cycle=1,
            expected_task_id=(
                "task-1"
            ),
            result=_result(
                verdict="verified"
            ),
        )

    assert not (
        audit_result_path(
            task,
            audit_cycle=1,
        )
        .exists()
    )


def test_hybrid_application_preserves_existing_human_verification(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    task = (
        tmp_path
        / "task"
    )

    _install_context(
        monkeypatch
    )

    _install_state(
        task,
        verification="hybrid",
        human_verified=True,
    )

    result = (
        persist_audit_result_and_apply_requirement_state(
            task_directory=task,
            audit_cycle=1,
            expected_task_id=(
                "task-1"
            ),
            result=_result(
                verdict="verified"
            ),
        )
    )

    entry = (
        result
        .requirement_state
        .requirements[
            "REQ-001"
        ]
    )

    assert (
        entry.automated_status
        == "verified"
    )

    assert (
        entry.human_status
        == "verified"
    )

    assert (
        entry.final_status
        == "verified"
    )


def test_manual_not_required_preserves_pending_human_state(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    task = (
        tmp_path
        / "task"
    )

    _install_context(
        monkeypatch
    )

    _install_state(
        task,
        verification="manual",
    )

    result = (
        persist_audit_result_and_apply_requirement_state(
            task_directory=task,
            audit_cycle=1,
            expected_task_id=(
                "task-1"
            ),
            result=_result(
                verdict="not_required"
            ),
        )
    )

    entry = (
        result
        .requirement_state
        .requirements[
            "REQ-001"
        ]
    )

    assert (
        entry.automated_status
        == "not_required"
    )

    assert (
        entry.human_status
        == "pending"
    )

    assert (
        entry.final_status
        == "pending"
    )


def test_retry_recovers_after_crash_between_result_and_state_write(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    task = (
        tmp_path
        / "task"
    )

    _install_context(
        monkeypatch
    )

    _install_state(
        task,
        verification="auto",
    )

    document = _result(
        verdict="verified"
    )

    real_save = (
        persistence
        .save_requirement_state
    )

    def crash_before_state_save(
        **kwargs: object,
    ) -> Path:
        raise RuntimeError(
            "simulated crash after audit result"
        )

    monkeypatch.setattr(
        persistence,
        "save_requirement_state",
        crash_before_state_save,
    )

    with pytest.raises(
        RuntimeError,
        match="simulated crash",
    ):
        persist_audit_result_and_apply_requirement_state(
            task_directory=task,
            audit_cycle=1,
            expected_task_id=(
                "task-1"
            ),
            result=document,
        )

    assert (
        audit_result_path(
            task,
            audit_cycle=1,
        )
        .is_file()
    )

    stale_state = (
        load_requirement_state(
            task_directory=task
        )
    )

    assert (
        stale_state.requirements[
            "REQ-001"
        ].automated_status
        == "pending"
    )

    monkeypatch.setattr(
        persistence,
        "save_requirement_state",
        real_save,
    )

    recovered = (
        persist_audit_result_and_apply_requirement_state(
            task_directory=task,
            audit_cycle=1,
            expected_task_id=(
                "task-1"
            ),
            result=document,
        )
    )

    assert (
        recovered.audit_result_created
        is False
    )

    assert (
        recovered.requirement_state_changed
        is True
    )

    assert (
        recovered
        .requirement_state
        .requirements[
            "REQ-001"
        ]
        .automated_status
        == "verified"
    )
