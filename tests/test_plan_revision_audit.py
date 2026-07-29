import os
from datetime import UTC, datetime
from pathlib import Path

import pytest

from long_agent_orchestrator.autonomous_plan import (
    AutonomousPlanDocument,
    AutonomousPlanStage,
)
from long_agent_orchestrator.plan_revision import PlanRevisionRequest
from long_agent_orchestrator.plan_revision_audit import (
    PlanRevisionAuditConflictError,
    PlanRevisionAuditRecord,
    load_plan_revision_audit,
    plan_revision_audit_directory,
    plan_revision_audit_path,
    save_plan_revision_audit,
)


def _current_plan() -> AutonomousPlanDocument:
    return AutonomousPlanDocument(
        task_id="task-1",
        objective="Complete the original task.",
        revision=1,
        stages=[
            AutonomousPlanStage(
                stage_id="stage-001",
                title="Implementation",
                objective="Implement the behavior.",
                acceptance_criteria=["The behavior works."],
                verification_commands=["pytest -q"],
                status="completed",
                attempts=1,
                completed_stage_number=1,
                last_summary="Implementation completed.",
            )
        ],
    )


def _request(
    *,
    request_id: str = "revision-001",
) -> PlanRevisionRequest:
    current = _current_plan()
    proposed = current.model_copy(deep=True)
    proposed.revision = 2
    proposed.objective = "Complete the revised task."

    for stage in proposed.stages:
        stage.status = "pending"
        stage.attempts = 0
        stage.completed_stage_number = None
        stage.last_summary = None

    return PlanRevisionRequest(
        request_id=request_id,
        task_id="task-1",
        base_revision=1,
        requested_by_stage_id="stage-001",
        created_at=datetime(2026, 7, 29, tzinfo=UTC),
        summary="Revise the objective.",
        rationale="The accepted objective changed.",
        change_types=["objective"],
        proposed_plan=proposed,
    )


def _record(
    *,
    request_id: str = "revision-001",
    decision: str = "approve",
    human_message: str = "approve",
) -> PlanRevisionAuditRecord:
    current = _current_plan()
    request = _request(request_id=request_id)

    if decision == "approve":
        resulting = request.proposed_plan.model_copy(deep=True)
    else:
        resulting = current.model_copy(deep=True)

    return PlanRevisionAuditRecord(
        request_id=request_id,
        task_id="task-1",
        decision=decision,
        resolved_at=datetime(2026, 7, 29, 9, tzinfo=UTC),
        human_message=human_message,
        current_plan=current,
        request=request,
        resulting_plan=resulting,
    )


def test_audit_round_trip(tmp_path: Path) -> None:
    record = _record()

    target = save_plan_revision_audit(tmp_path, record)
    loaded = load_plan_revision_audit(
        tmp_path,
        record.request_id,
    )

    assert target.is_file()
    assert loaded == record


def test_same_record_is_idempotent(tmp_path: Path) -> None:
    record = _record()

    first = save_plan_revision_audit(tmp_path, record)
    second = save_plan_revision_audit(tmp_path, record)

    assert first == second
    assert len(
        list(plan_revision_audit_directory(tmp_path).glob("*.json"))
    ) == 1


def test_same_request_id_with_different_content_conflicts(
    tmp_path: Path,
) -> None:
    original = _record()
    conflicting = _record(human_message="different answer")

    save_plan_revision_audit(tmp_path, original)

    with pytest.raises(PlanRevisionAuditConflictError):
        save_plan_revision_audit(tmp_path, conflicting)

    assert load_plan_revision_audit(
        tmp_path,
        original.request_id,
    ) == original


def test_request_id_cannot_escape_history_directory(
    tmp_path: Path,
) -> None:
    request_id = "../../outside/revision"
    record = _record(request_id=request_id)

    target = save_plan_revision_audit(tmp_path, record)
    history_directory = plan_revision_audit_directory(tmp_path)

    assert target.parent == history_directory
    assert target == plan_revision_audit_path(
        tmp_path,
        request_id,
    )
    assert target.name.endswith(".json")
    assert ".." not in target.name
    assert not (tmp_path / "outside").exists()


def test_reject_and_revise_must_preserve_current_plan() -> None:
    current = _current_plan()
    request = _request()

    for decision in ("reject", "revise"):
        with pytest.raises(
            ValueError,
            match="must preserve the current PLAN",
        ):
            PlanRevisionAuditRecord(
                request_id=request.request_id,
                task_id="task-1",
                decision=decision,
                resolved_at=datetime(2026, 7, 29, 9, tzinfo=UTC),
                human_message=decision,
                current_plan=current,
                request=request,
                resulting_plan=request.proposed_plan,
            )


def test_atomic_creation_failure_leaves_no_record_or_temp_file(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    record = _record()

    def fail_link(
        source: str | bytes | os.PathLike[str] | os.PathLike[bytes],
        destination: str | bytes | os.PathLike[str] | os.PathLike[bytes],
        *,
        src_dir_fd: int | None = None,
        dst_dir_fd: int | None = None,
        follow_symlinks: bool = True,
    ) -> None:
        del (
            source,
            destination,
            src_dir_fd,
            dst_dir_fd,
            follow_symlinks,
        )
        raise OSError("simulated audit write failure")

    monkeypatch.setattr(
        "long_agent_orchestrator.plan_revision_audit.os.link",
        fail_link,
    )

    with pytest.raises(
        OSError,
        match="simulated audit write failure",
    ):
        save_plan_revision_audit(tmp_path, record)

    history_directory = plan_revision_audit_directory(tmp_path)

    assert not plan_revision_audit_path(
        tmp_path,
        record.request_id,
    ).exists()
    assert list(history_directory.glob("*.tmp")) == []
