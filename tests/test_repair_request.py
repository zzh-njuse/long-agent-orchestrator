"""Controller-owned immutable repair-request tests."""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace
from typing import cast

import pytest

import long_agent_orchestrator.repair_request as repair
from long_agent_orchestrator.repair_request import (
    RepairRequestConflictError,
    RepairRequestContextError,
    RepairRequestDocument,
    create_repair_request,
    list_repair_requests,
    load_repair_request,
)
from long_agent_orchestrator.task_audit_runtime_decision import (
    TaskAuditRuntimeDecision,
)


def _decision(
    *,
    audit_cycle: int = 1,
    snapshot_id: str = "SNAP-000001",
    blockers: tuple[str, ...] = ("REQ-001",),
    action: str = "repair_required",
) -> TaskAuditRuntimeDecision:
    return TaskAuditRuntimeDecision(
        action=cast(
            object,
            action,
        ),
        task_id="task-1",
        audit_cycle=audit_cycle,
        requirement_revision_id="REQREV-000001",
        project_snapshot_id=snapshot_id,
        blocking_requirement_ids=blockers,
        pending_requirement_ids=(),
    )


def _result_entry(
    *,
    verdict: str = "confirmed_gap",
    check_ids: tuple[str, ...] = ("CHK-000001",),
    evidence_ids: tuple[str, ...] = ("EVID-000001",),
) -> object:
    return SimpleNamespace(
        automated_verdict=verdict,
        check_ids=check_ids,
        evidence_ids=evidence_ids,
    )


def _audit_result(
    *,
    snapshot_id: str = "SNAP-000001",
    requirements: dict[str, object] | None = None,
) -> object:
    return SimpleNamespace(
        requirement_revision_id="REQREV-000001",
        project_snapshot_id=snapshot_id,
        requirements=(
            requirements
            if requirements is not None
            else {
                "REQ-001": _result_entry(),
            }
        ),
    )


def _state_entry(
    *,
    automated_status: str = "confirmed_gap",
    human_status: str = "not_required",
) -> object:
    return SimpleNamespace(
        automated_status=automated_status,
        human_status=human_status,
    )


def _state(
    *,
    audit_cycle: int = 1,
    snapshot_id: str = "SNAP-000001",
    requirements: dict[str, object] | None = None,
) -> object:
    return SimpleNamespace(
        requirement_revision_id="REQREV-000001",
        project_snapshot_id=snapshot_id,
        audit_cycle=audit_cycle,
        requirements=(
            requirements
            if requirements is not None
            else {
                "REQ-001": _state_entry(),
            }
        ),
    )


def _install_context(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    *,
    audit_result: object | None = None,
    state: object | None = None,
    blockers: tuple[str, ...] = ("REQ-001",),
) -> None:
    task = tmp_path / "task"
    task.mkdir(
        parents=True,
        exist_ok=True,
    )

    monkeypatch.setattr(
        repair,
        "load_audit_result",
        lambda **_: (
            audit_result
            if audit_result is not None
            else _audit_result()
        ),
    )

    monkeypatch.setattr(
        repair,
        "load_requirement_state",
        lambda **_: (
            state
            if state is not None
            else _state()
        ),
    )

    monkeypatch.setattr(
        repair,
        "required_blocking_requirement_ids",
        lambda _state: blockers,
    )

    monkeypatch.setattr(
        repair,
        "audit_result_path",
        lambda *_args, **kwargs: (
            task
            / "audit"
            / f"cycle-{kwargs['audit_cycle']:03d}"
            / "audit-result.json"
        ),
    )


def test_create_automated_repair_request(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    _install_context(
        monkeypatch,
        tmp_path,
    )

    task = tmp_path / "task"

    document = create_repair_request(
        task_directory=task,
        decision=_decision(),
    )

    assert document.repair_request_id == "RRQ-000001"
    assert document.repair_round == 1
    assert document.task_id == "task-1"
    assert document.requirement_revision_id == "REQREV-000001"
    assert document.source_project_snapshot_id == "SNAP-000001"
    assert document.source_audit_cycle == 1
    assert (
        document.source_audit_result
        == "audit/cycle-001/audit-result.json"
    )

    assert len(document.blocking_requirements) == 1

    blocker = document.blocking_requirements[0]

    assert blocker.requirement_id == "REQ-001"
    assert blocker.blocker_type == "confirmed_gap"
    assert blocker.source == "task_auditor"
    assert blocker.check_ids == ("CHK-000001",)
    assert blocker.evidence_ids == ("EVID-000001",)
    assert document.policy.full_reaudit_after_repair is True

    loaded = load_repair_request(
        task_directory=task,
        repair_request_id="RRQ-000001",
        expected_task_id="task-1",
    )

    assert loaded == document


def test_insufficient_evidence_is_supported(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    _install_context(
        monkeypatch,
        tmp_path,
        audit_result=_audit_result(
            requirements={
                "REQ-001": _result_entry(
                    verdict="insufficient_evidence",
                ),
            }
        ),
        state=_state(
            requirements={
                "REQ-001": _state_entry(
                    automated_status="insufficient_evidence",
                ),
            }
        ),
    )

    document = create_repair_request(
        task_directory=tmp_path / "task",
        decision=_decision(),
    )

    assert (
        document
        .blocking_requirements[0]
        .blocker_type
        == "insufficient_evidence"
    )


def test_same_audit_cycle_is_idempotent(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    _install_context(
        monkeypatch,
        tmp_path,
    )

    task = tmp_path / "task"
    decision = _decision()

    first = create_repair_request(
        task_directory=task,
        decision=decision,
    )

    second = create_repair_request(
        task_directory=task,
        decision=decision,
    )

    assert second == first

    requests = list_repair_requests(
        task_directory=task,
        expected_task_id="task-1",
    )

    assert requests == (first,)


def test_second_audit_cycle_gets_next_request_and_round(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    _install_context(
        monkeypatch,
        tmp_path,
    )

    task = tmp_path / "task"

    first = create_repair_request(
        task_directory=task,
        decision=_decision(),
    )

    assert first.repair_round == 1

    monkeypatch.setattr(
        repair,
        "load_requirement_state",
        lambda **_: _state(
            audit_cycle=2,
            snapshot_id="SNAP-000002",
        ),
    )

    monkeypatch.setattr(
        repair,
        "load_audit_result",
        lambda **_: _audit_result(
            snapshot_id="SNAP-000002",
        ),
    )

    second = create_repair_request(
        task_directory=task,
        decision=_decision(
            audit_cycle=2,
            snapshot_id="SNAP-000002",
        ),
    )

    assert second.repair_request_id == "RRQ-000002"
    assert second.repair_round == 2
    assert second.source_audit_cycle == 2


def test_non_repair_decision_is_rejected(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    _install_context(
        monkeypatch,
        tmp_path,
    )

    with pytest.raises(
        RepairRequestContextError,
        match="action=repair_required",
    ):
        create_repair_request(
            task_directory=tmp_path / "task",
            decision=_decision(
                blockers=(),
                action="complete",
            ),
        )


def test_requirement_state_identity_mismatch_fails_closed(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    _install_context(
        monkeypatch,
        tmp_path,
        state=_state(
            snapshot_id="SNAP-999999",
        ),
    )

    with pytest.raises(
        RepairRequestContextError,
        match="Requirement State",
    ):
        create_repair_request(
            task_directory=tmp_path / "task",
            decision=_decision(),
        )


def test_audit_result_identity_mismatch_fails_closed(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    _install_context(
        monkeypatch,
        tmp_path,
        audit_result=_audit_result(
            snapshot_id="SNAP-999999",
        ),
    )

    with pytest.raises(
        RepairRequestContextError,
        match="Audit Result",
    ):
        create_repair_request(
            task_directory=tmp_path / "task",
            decision=_decision(),
        )


def test_runtime_blockers_must_match_requirement_state(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    _install_context(
        monkeypatch,
        tmp_path,
        blockers=(
            "REQ-001",
            "REQ-002",
        ),
    )

    with pytest.raises(
        RepairRequestContextError,
        match="decision blockers",
    ):
        create_repair_request(
            task_directory=tmp_path / "task",
            decision=_decision(),
        )


def test_audit_verdict_must_match_requirement_state(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    _install_context(
        monkeypatch,
        tmp_path,
        audit_result=_audit_result(
            requirements={
                "REQ-001": _result_entry(
                    verdict="verified",
                ),
            }
        ),
    )

    with pytest.raises(
        RepairRequestContextError,
        match="automated verdict",
    ):
        create_repair_request(
            task_directory=tmp_path / "task",
            decision=_decision(),
        )


def test_human_rejection_uses_validated_human_evidence(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    _install_context(
        monkeypatch,
        tmp_path,
        audit_result=_audit_result(
            requirements={
                "REQ-001": _result_entry(
                    verdict="verified",
                ),
            }
        ),
        state=_state(
            requirements={
                "REQ-001": _state_entry(
                    automated_status="verified",
                    human_status="rejected",
                ),
            }
        ),
    )

    monkeypatch.setattr(
        repair,
        "load_human_verification_application",
        lambda **_: SimpleNamespace(
            request_id="HVRQ-000001",
            task_id="task-1",
            audit_cycle=1,
            requirement_revision_id=(
                "REQREV-000001"
            ),
            project_snapshot_id=(
                "SNAP-000001"
            ),
            requirements=(
                SimpleNamespace(
                    requirement_id="REQ-001",
                    status="rejected",
                    evidence_id="EVID-000777",
                ),
            ),
        ),
    )

    monkeypatch.setattr(
        repair,
        "load_evidence",
        lambda **_: SimpleNamespace(
            evidence_id="EVID-000777",
            requirement_id="REQ-001",
            requirement_revision_id=(
                "REQREV-000001"
            ),
            project_snapshot_id=(
                "SNAP-000001"
            ),
            audit_cycle=1,
            producer="human",
            type="human_observation",
            result="contradicts",
            details={
                "human_verification_request_id": (
                    "HVRQ-000001"
                ),
                "human_verification_status": (
                    "rejected"
                ),
            },
        ),
    )

    document = create_repair_request(
        task_directory=(
            tmp_path / "task"
        ),
        decision=_decision(),
    )

    blocker = (
        document.blocking_requirements[0]
    )

    assert (
        blocker.requirement_id
        == "REQ-001"
    )

    assert (
        blocker.blocker_type
        == "human_rejected"
    )

    assert blocker.source == "human"
    assert blocker.check_ids == ()

    assert blocker.evidence_ids == (
        "EVID-000777",
    )


def test_human_rejection_fails_closed_on_invalid_human_evidence(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    _install_context(
        monkeypatch,
        tmp_path,
        audit_result=_audit_result(
            requirements={
                "REQ-001": _result_entry(
                    verdict="verified",
                ),
            }
        ),
        state=_state(
            requirements={
                "REQ-001": _state_entry(
                    automated_status="verified",
                    human_status="rejected",
                ),
            }
        ),
    )

    monkeypatch.setattr(
        repair,
        "load_human_verification_application",
        lambda **_: SimpleNamespace(
            request_id="HVRQ-000001",
            task_id="task-1",
            audit_cycle=1,
            requirement_revision_id=(
                "REQREV-000001"
            ),
            project_snapshot_id=(
                "SNAP-000001"
            ),
            requirements=(
                SimpleNamespace(
                    requirement_id="REQ-001",
                    status="rejected",
                    evidence_id="EVID-000777",
                ),
            ),
        ),
    )

    monkeypatch.setattr(
        repair,
        "load_evidence",
        lambda **_: SimpleNamespace(
            evidence_id="EVID-000777",
            requirement_id="REQ-001",
            requirement_revision_id=(
                "REQREV-000001"
            ),
            project_snapshot_id=(
                "SNAP-000001"
            ),
            audit_cycle=1,
            producer="human",
            type="human_observation",
            result="supports",
            details={
                "human_verification_request_id": (
                    "HVRQ-000001"
                ),
                "human_verification_status": (
                    "rejected"
                ),
            },
        ),
    )

    with pytest.raises(
        RepairRequestContextError,
        match=(
            "authoritatively prove rejection"
        ),
    ):
        create_repair_request(
            task_directory=(
                tmp_path / "task"
            ),
            decision=_decision(),
        )


def test_existing_same_cycle_different_payload_conflicts(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    _install_context(
        monkeypatch,
        tmp_path,
    )

    task = tmp_path / "task"
    decision = _decision()

    create_repair_request(
        task_directory=task,
        decision=decision,
    )

    monkeypatch.setattr(
        repair,
        "load_audit_result",
        lambda **_: _audit_result(
            requirements={
                "REQ-001": _result_entry(
                    check_ids=(
                        "CHK-000002",
                    ),
                ),
            }
        ),
    )

    with pytest.raises(
        RepairRequestConflictError,
        match="conflicts",
    ):
        create_repair_request(
            task_directory=task,
            decision=decision,
        )


def test_list_requires_contiguous_request_ids(
    tmp_path: Path,
) -> None:
    root = (
        tmp_path
        / "task"
        / "audit"
        / "repair-requests"
        / "RRQ-000002"
    )

    root.mkdir(
        parents=True,
    )

    document = RepairRequestDocument(
        repair_request_id="RRQ-000002",
        task_id="task-1",
        repair_round=1,
        requirement_revision_id="REQREV-000001",
        source_project_snapshot_id="SNAP-000001",
        source_audit_cycle=1,
        source_audit_result="audit/cycle-001/audit-result.json",
        blocking_requirements=(
            repair.RepairRequestBlocker(
                requirement_id="REQ-001",
                blocker_type="confirmed_gap",
                source="task_auditor",
                check_ids=("CHK-000001",),
                evidence_ids=("EVID-000001",),
            ),
        ),
    )

    (
        root
        / "repair-request.json"
    ).write_text(
        document.model_dump_json(
            indent=2,
        ),
        encoding="utf-8",
    )

    with pytest.raises(
        RepairRequestContextError,
        match="contiguous sequence",
    ):
        list_repair_requests(
            task_directory=tmp_path / "task",
            expected_task_id="task-1",
        )
