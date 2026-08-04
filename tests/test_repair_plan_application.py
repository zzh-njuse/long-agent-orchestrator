"""Crash-recovery tests for repair PLAN application transactions."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

import long_agent_orchestrator.repair_plan_application as repair_plan_application
from long_agent_orchestrator.autonomous_plan import (
    AutonomousPlanDocument,
    AutonomousPlanStage,
    begin_plan_stage,
    finish_plan_stage,
    load_autonomous_plan,
    save_autonomous_plan,
)
from long_agent_orchestrator.autonomous_plan_runtime import (
    sync_plan_state,
)
from long_agent_orchestrator.autonomous_state import (
    AutonomousState,
    load_autonomous_state,
    save_autonomous_state,
)
from long_agent_orchestrator.repair_plan_application import (
    RepairPlanApplicationContextError,
    RepairPlanApplicationIntent,
    create_repair_plan_application_intent,
    load_repair_plan_application,
    reconcile_repair_plan_application,
    repair_plan_application_commit_path,
)
from long_agent_orchestrator.repair_plan_proposal import (
    RepairPlanProposal,
)
from long_agent_orchestrator.repair_request import (
    RepairRequestBlocker,
    RepairRequestDocument,
    repair_request_path,
)

_CREATED_AT = "2026-08-04T12:00:00+00:00"
_COMMITTED_AT = "2026-08-04T12:01:00+00:00"


def _current_plan() -> AutonomousPlanDocument:
    return AutonomousPlanDocument(
        task_id="task-1",
        objective="Complete the task.",
        revision=1,
        stages=[
            AutonomousPlanStage(
                stage_id="stage-001",
                title="Initial implementation",
                objective="Implement the initial task.",
                acceptance_criteria=[
                    "Initial implementation works.",
                ],
                verification_commands=[
                    "pytest -q",
                ],
                status="completed",
                attempts=1,
                completed_stage_number=1,
                last_summary="Initial stage completed.",
            )
        ],
    )


def _proposal(
    current: AutonomousPlanDocument,
    *,
    repair_request_id: str = "RRQ-000001",
) -> RepairPlanProposal:
    return RepairPlanProposal(
        repair_request_id=repair_request_id,
        task_id="task-1",
        base_plan_revision=current.revision,
        proposed_plan=AutonomousPlanDocument(
            task_id="task-1",
            objective=current.objective,
            revision=current.revision + 1,
            stages=[
                *[
                    stage.model_copy(deep=True)
                    for stage in current.stages
                ],
                AutonomousPlanStage(
                    stage_id="stage-002",
                    title="Repair requirement",
                    objective="Repair the blocking requirement.",
                    dependencies=[
                        "stage-001",
                    ],
                    acceptance_criteria=[
                        "The blocking behavior is repaired.",
                    ],
                    verification_commands=[
                        "pytest -q",
                    ],
                    repair_for=[
                        "REQ-001",
                    ],
                ),
            ],
        ),
    )


def _repair_request(
    *,
    request_id: str = "RRQ-000001",
    repair_round: int = 1,
    audit_cycle: int = 1,
) -> RepairRequestDocument:
    return RepairRequestDocument(
        repair_request_id=request_id,
        task_id="task-1",
        repair_round=repair_round,
        requirement_revision_id="REQREV-000001",
        source_project_snapshot_id="SNAP-000001",
        source_audit_cycle=audit_cycle,
        source_audit_result=(
            f"audit/cycle-{audit_cycle:03d}/audit-result.json"
        ),
        blocking_requirements=(
            RepairRequestBlocker(
                requirement_id="REQ-001",
                blocker_type="confirmed_gap",
                source="task_auditor",
                check_ids=(
                    "CHK-000001",
                ),
                evidence_ids=(
                    "EVID-000001",
                ),
            ),
        ),
    )


def _persist_repair_request(
    task_directory: Path,
    request: RepairRequestDocument,
) -> None:
    path = repair_request_path(
        task_directory,
        repair_request_id=request.repair_request_id,
    )

    path.parent.mkdir(
        parents=True,
        exist_ok=True,
    )

    path.write_text(
        json.dumps(
            request.model_dump(mode="json"),
            ensure_ascii=False,
            indent=2,
        )
        + "\n",
        encoding="utf-8",
    )


def _state(
    *,
    repository_path: Path,
    current: AutonomousPlanDocument,
) -> AutonomousState:
    return AutonomousState(
        task_id="task-1",
        repository_path=str(repository_path),
        task_description="Test repair PLAN application.",
        base_commit="deadbeef",
        status="paused",
        handoff_ready=False,
        last_stage_result="plan_exhausted",
        plan_required=True,
        plan_path=str(
            repository_path
            / "docs"
            / "agent"
            / "PLAN.json"
        ),
        plan_revision=current.revision,
        plan_stage_count=len(current.stages),
        completed_plan_stages=len(current.stages),
    )


def _setup(
    tmp_path: Path,
) -> tuple[
    Path,
    Path,
    AutonomousPlanDocument,
    RepairPlanProposal,
    AutonomousState,
]:
    repository_path = tmp_path / "repo"
    task_directory = tmp_path / "task"

    repository_path.mkdir()
    task_directory.mkdir()

    current = _current_plan()

    save_autonomous_plan(
        repository_path,
        current,
    )

    request = _repair_request()

    _persist_repair_request(
        task_directory,
        request,
    )

    state = _state(
        repository_path=repository_path,
        current=current,
    )

    save_autonomous_state(
        state,
        task_directory,
    )

    proposal = _proposal(
        current
    )

    return (
        repository_path,
        task_directory,
        current,
        proposal,
        state,
    )


def _create_intent(
    *,
    repository_path: Path,
    task_directory: Path,
    proposal: RepairPlanProposal,
) -> RepairPlanApplicationIntent:
    return create_repair_plan_application_intent(
        repository_path=repository_path,
        task_directory=task_directory,
        proposal=proposal,
        created_at=_CREATED_AT,
    )


def test_intent_then_reconcile_applies_plan_state_and_commit(
    tmp_path: Path,
) -> None:
    (
        repository_path,
        task_directory,
        _current,
        proposal,
        state,
    ) = _setup(tmp_path)

    intent = _create_intent(
        repository_path=repository_path,
        task_directory=task_directory,
        proposal=proposal,
    )

    result = reconcile_repair_plan_application(
        repository_path=repository_path,
        task_directory=task_directory,
        state=state,
        repair_request_id=intent.repair_request_id,
        expected_task_id="task-1",
        committed_at=_COMMITTED_AT,
    )

    assert result.plan_applied is True
    assert result.plan_reused is False
    assert result.state_synced is True
    assert result.state_reused is False
    assert result.commit_created is True
    assert result.transaction.committed is True

    persisted_plan = load_autonomous_plan(
        repository_path,
        expected_task_id="task-1",
    )

    assert persisted_plan == intent.resulting_plan

    persisted_state = load_autonomous_state(
        task_directory
    )

    assert persisted_state is not None
    assert persisted_state.plan_revision == 2
    assert persisted_state.plan_stage_count == 2
    assert persisted_state.completed_plan_stages == 1

    assert repair_plan_application_commit_path(
        task_directory,
        repair_request_id="RRQ-000001",
    ).is_file()


def test_state_write_failure_does_not_advance_caller_state(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    (
        repository_path,
        task_directory,
        _current,
        proposal,
        state,
    ) = _setup(tmp_path)

    intent = _create_intent(
        repository_path=repository_path,
        task_directory=task_directory,
        proposal=proposal,
    )

    original_progress = (
        state.plan_path,
        state.plan_revision,
        state.plan_stage_count,
        state.completed_plan_stages,
        state.last_plan_error,
        state.updated_at,
    )

    def fail_state_write(
        _state: AutonomousState,
        _task_directory: Path,
    ) -> Path:
        raise OSError(
            "simulated state persistence failure"
        )

    with monkeypatch.context() as patch:
        patch.setattr(
            repair_plan_application,
            "save_autonomous_state",
            fail_state_write,
        )

        with pytest.raises(
            RepairPlanApplicationContextError,
            match=(
                "cannot persist AutonomousState "
                "PLAN synchronization"
            ),
        ):
            reconcile_repair_plan_application(
                repository_path=repository_path,
                task_directory=task_directory,
                state=state,
                repair_request_id=(
                    intent.repair_request_id
                ),
                expected_task_id="task-1",
            )

    # PLAN was already durably advanced before the simulated crash.
    assert load_autonomous_plan(
        repository_path,
        expected_task_id="task-1",
    ) == intent.resulting_plan

    # The durable state remains old.
    persisted_state = load_autonomous_state(
        task_directory
    )

    assert persisted_state is not None
    assert persisted_state.plan_revision == 1
    assert persisted_state.plan_stage_count == 1
    assert persisted_state.completed_plan_stages == 1

    # Crucially, the caller-owned object also remains old.
    assert (
        state.plan_path,
        state.plan_revision,
        state.plan_stage_count,
        state.completed_plan_stages,
        state.last_plan_error,
        state.updated_at,
    ) == original_progress

    assert not repair_plan_application_commit_path(
        task_directory,
        repair_request_id="RRQ-000001",
    ).exists()

    # The exact same caller state can now recover the interrupted transaction.
    recovered = reconcile_repair_plan_application(
        repository_path=repository_path,
        task_directory=task_directory,
        state=state,
        repair_request_id=intent.repair_request_id,
        expected_task_id="task-1",
        committed_at=_COMMITTED_AT,
    )

    assert recovered.plan_applied is False
    assert recovered.plan_reused is True
    assert recovered.state_synced is True
    assert recovered.commit_created is True
    assert state.plan_revision == 2


def test_reconcile_recovers_after_plan_write_before_state_write(
    tmp_path: Path,
) -> None:
    (
        repository_path,
        task_directory,
        _current,
        proposal,
        state,
    ) = _setup(tmp_path)

    intent = _create_intent(
        repository_path=repository_path,
        task_directory=task_directory,
        proposal=proposal,
    )

    # Simulate crash after PLAN.json was written but before state sync.
    save_autonomous_plan(
        repository_path,
        intent.resulting_plan,
    )

    result = reconcile_repair_plan_application(
        repository_path=repository_path,
        task_directory=task_directory,
        state=state,
        repair_request_id=intent.repair_request_id,
        expected_task_id="task-1",
        committed_at=_COMMITTED_AT,
    )

    assert result.plan_applied is False
    assert result.plan_reused is True
    assert result.state_synced is True
    assert result.state_reused is False
    assert result.commit_created is True


def test_reconcile_recovers_after_plan_and_state_before_commit(
    tmp_path: Path,
) -> None:
    (
        repository_path,
        task_directory,
        _current,
        proposal,
        state,
    ) = _setup(tmp_path)

    intent = _create_intent(
        repository_path=repository_path,
        task_directory=task_directory,
        proposal=proposal,
    )

    # Simulate crash after both authoritative writes but before commit.json.
    save_autonomous_plan(
        repository_path,
        intent.resulting_plan,
    )

    sync_plan_state(
        state,
        intent.resulting_plan,
        repository_path,
    )

    save_autonomous_state(
        state,
        task_directory,
    )

    result = reconcile_repair_plan_application(
        repository_path=repository_path,
        task_directory=task_directory,
        state=state,
        repair_request_id=intent.repair_request_id,
        expected_task_id="task-1",
        committed_at=_COMMITTED_AT,
    )

    assert result.plan_applied is False
    assert result.plan_reused is True
    assert result.state_synced is False
    assert result.state_reused is True
    assert result.commit_created is True


def test_committed_replay_allows_later_development_plan_progress(
    tmp_path: Path,
) -> None:
    (
        repository_path,
        task_directory,
        _current,
        proposal,
        state,
    ) = _setup(tmp_path)

    intent = _create_intent(
        repository_path=repository_path,
        task_directory=task_directory,
        proposal=proposal,
    )

    first = reconcile_repair_plan_application(
        repository_path=repository_path,
        task_directory=task_directory,
        state=state,
        repair_request_id=intent.repair_request_id,
        expected_task_id="task-1",
        committed_at=_COMMITTED_AT,
    )

    assert first.transaction.committed is True

    # Simulate legitimate Development progress after transaction commit.
    progressed = begin_plan_stage(
        intent.resulting_plan,
        "stage-002",
    )

    progressed = finish_plan_stage(
        progressed,
        stage_id="stage-002",
        stage_number=2,
        summary="Repair stage completed.",
        verification_passed=True,
    )

    save_autonomous_plan(
        repository_path,
        progressed,
    )

    sync_plan_state(
        state,
        progressed,
        repository_path,
    )

    save_autonomous_state(
        state,
        task_directory,
    )

    replay = reconcile_repair_plan_application(
        repository_path=repository_path,
        task_directory=task_directory,
        state=state,
        repair_request_id=intent.repair_request_id,
        expected_task_id="task-1",
    )

    assert replay.transaction.committed is True
    assert replay.plan_applied is False
    assert replay.plan_reused is True
    assert replay.state_synced is False
    assert replay.state_reused is True
    assert replay.commit_created is False

    persisted = load_autonomous_plan(
        repository_path,
        expected_task_id="task-1",
    )

    assert persisted == progressed


def test_reconcile_rejects_third_plan_state(
    tmp_path: Path,
) -> None:
    (
        repository_path,
        task_directory,
        current,
        proposal,
        state,
    ) = _setup(tmp_path)

    intent = _create_intent(
        repository_path=repository_path,
        task_directory=task_directory,
        proposal=proposal,
    )

    conflicting = current.model_copy(
        deep=True
    )

    conflicting.stages[0].title = (
        "Unexpected external PLAN mutation"
    )

    save_autonomous_plan(
        repository_path,
        conflicting,
    )

    with pytest.raises(
        RepairPlanApplicationContextError,
        match="neither application current_plan nor resulting_plan",
    ):
        reconcile_repair_plan_application(
            repository_path=repository_path,
            task_directory=task_directory,
            state=state,
            repair_request_id=intent.repair_request_id,
            expected_task_id="task-1",
        )

    assert not repair_plan_application_commit_path(
        task_directory,
        repair_request_id="RRQ-000001",
    ).exists()


def test_reconcile_rejects_third_state_without_writing_plan(
    tmp_path: Path,
) -> None:
    (
        repository_path,
        task_directory,
        current,
        proposal,
        state,
    ) = _setup(tmp_path)

    intent = _create_intent(
        repository_path=repository_path,
        task_directory=task_directory,
        proposal=proposal,
    )

    state.plan_revision = 99

    save_autonomous_state(
        state,
        task_directory,
    )

    with pytest.raises(
        RepairPlanApplicationContextError,
        match="matches neither application",
    ):
        reconcile_repair_plan_application(
            repository_path=repository_path,
            task_directory=task_directory,
            state=state,
            repair_request_id=intent.repair_request_id,
            expected_task_id="task-1",
        )

    persisted_plan = load_autonomous_plan(
        repository_path,
        expected_task_id="task-1",
    )

    assert persisted_plan == current

    assert not repair_plan_application_commit_path(
        task_directory,
        repair_request_id="RRQ-000001",
    ).exists()


def test_incomplete_application_rejects_stale_repair_request(
    tmp_path: Path,
) -> None:
    (
        repository_path,
        task_directory,
        current,
        proposal,
        state,
    ) = _setup(tmp_path)

    intent = _create_intent(
        repository_path=repository_path,
        task_directory=task_directory,
        proposal=proposal,
    )

    # A later repair request makes RRQ-000001 stale before it committed.
    _persist_repair_request(
        task_directory,
        _repair_request(
            request_id="RRQ-000002",
            repair_round=2,
            audit_cycle=2,
        ),
    )

    with pytest.raises(
        RepairPlanApplicationContextError,
        match="latest repair request",
    ):
        reconcile_repair_plan_application(
            repository_path=repository_path,
            task_directory=task_directory,
            state=state,
            repair_request_id=intent.repair_request_id,
            expected_task_id="task-1",
        )

    persisted_plan = load_autonomous_plan(
        repository_path,
        expected_task_id="task-1",
    )

    assert persisted_plan == current

    assert not repair_plan_application_commit_path(
        task_directory,
        repair_request_id="RRQ-000001",
    ).exists()


def test_load_rejects_commit_binding_tamper(
    tmp_path: Path,
) -> None:
    (
        repository_path,
        task_directory,
        _current,
        proposal,
        state,
    ) = _setup(tmp_path)

    intent = _create_intent(
        repository_path=repository_path,
        task_directory=task_directory,
        proposal=proposal,
    )

    reconcile_repair_plan_application(
        repository_path=repository_path,
        task_directory=task_directory,
        state=state,
        repair_request_id=intent.repair_request_id,
        expected_task_id="task-1",
        committed_at=_COMMITTED_AT,
    )

    commit_path = repair_plan_application_commit_path(
        task_directory,
        repair_request_id="RRQ-000001",
    )

    payload = json.loads(
        commit_path.read_text(
            encoding="utf-8"
        )
    )

    payload[
        "proposal_digest"
    ] = "0" * 64

    commit_path.write_text(
        json.dumps(
            payload,
            ensure_ascii=False,
            indent=2,
        )
        + "\n",
        encoding="utf-8",
    )

    with pytest.raises(
        RepairPlanApplicationContextError,
        match="commit does not match application intent",
    ):
        load_repair_plan_application(
            task_directory=task_directory,
            repair_request_id="RRQ-000001",
            expected_task_id="task-1",
        )
