"""Repair PLAN proposal Controller-validation tests."""

from __future__ import annotations

from pathlib import Path

import pytest
from pydantic import ValidationError

import long_agent_orchestrator.repair_plan_proposal as repair_plan
from long_agent_orchestrator.autonomous_plan import (
    AutonomousPlanDocument,
    AutonomousPlanStage,
    PlanStageStatus,
)
from long_agent_orchestrator.repair_plan_proposal import (
    RepairPlanProposal,
    RepairPlanProposalContextError,
    RepairPlanProposalValidationError,
    validate_repair_plan_proposal,
    validate_repair_plan_proposal_runtime,
)
from long_agent_orchestrator.repair_request import (
    RepairRequestBlocker,
    RepairRequestDocument,
)


def _completed_stage(
    stage_id: str,
    *,
    completed_stage_number: int,
) -> AutonomousPlanStage:
    return AutonomousPlanStage(
        stage_id=stage_id,
        title=f"Completed {stage_id}",
        objective=f"Complete {stage_id}.",
        acceptance_criteria=[
            f"{stage_id} works.",
        ],
        verification_commands=[
            "pytest -q",
        ],
        status="completed",
        attempts=1,
        completed_stage_number=(
            completed_stage_number
        ),
        last_summary=(
            f"{stage_id} completed."
        ),
    )


def _repair_stage(
    stage_id: str,
    *,
    repair_for: list[str],
    dependencies: list[str] | None = None,
    status: PlanStageStatus = "pending",
    attempts: int = 0,
    max_attempts: int = 3,
    completed_stage_number: int | None = None,
    last_summary: str | None = None,
) -> AutonomousPlanStage:
    return AutonomousPlanStage(
        stage_id=stage_id,
        title=f"Repair {stage_id}",
        objective=f"Repair blockers in {stage_id}.",
        dependencies=(
            dependencies
            if dependencies is not None
            else []
        ),
        acceptance_criteria=[
            "The repair path is implemented.",
        ],
        verification_commands=[
            "pytest -q",
        ],
        repair_for=repair_for,
        status=status,
        attempts=attempts,
        max_attempts=max_attempts,
        completed_stage_number=(
            completed_stage_number
        ),
        last_summary=last_summary,
    )


def _current_plan(
    *,
    completed: bool = True,
) -> AutonomousPlanDocument:
    stages = [
        _completed_stage(
            "stage-001",
            completed_stage_number=1,
        ),
        _completed_stage(
            "stage-002",
            completed_stage_number=2,
        ),
    ]

    if not completed:
        stages[1] = AutonomousPlanStage(
            stage_id="stage-002",
            title="Incomplete stage",
            objective="Finish stage two.",
            dependencies=[
                "stage-001",
            ],
            acceptance_criteria=[
                "Stage two works.",
            ],
            verification_commands=[
                "pytest -q",
            ],
        )

    return AutonomousPlanDocument(
        task_id="task-1",
        objective="Complete the task.",
        revision=1,
        stages=stages,
    )


def _repair_request(
    *,
    request_id: str = "RRQ-000001",
    blocker_ids: tuple[str, ...] = (
        "REQ-001",
        "REQ-002",
    ),
) -> RepairRequestDocument:
    return RepairRequestDocument(
        repair_request_id=request_id,
        task_id="task-1",
        repair_round=1,
        requirement_revision_id=(
            "REQREV-000001"
        ),
        source_project_snapshot_id=(
            "SNAP-000001"
        ),
        source_audit_cycle=1,
        source_audit_result=(
            "audit/cycle-001/"
            "audit-result.json"
        ),
        blocking_requirements=tuple(
            RepairRequestBlocker(
                requirement_id=(
                    requirement_id
                ),
                blocker_type=(
                    "confirmed_gap"
                ),
                source="task_auditor",
                check_ids=(
                    f"CHK-{index:06d}",
                ),
                evidence_ids=(
                    f"EVID-{index:06d}",
                ),
            )
            for index, requirement_id
            in enumerate(
                blocker_ids,
                start=1,
            )
        ),
    )


def _proposal(
    *,
    current: AutonomousPlanDocument | None = None,
    repair_request_id: str = "RRQ-000001",
    objective: str = "Complete the task.",
    stages: list[AutonomousPlanStage] | None = None,
) -> RepairPlanProposal:
    base = (
        current
        if current is not None
        else _current_plan()
    )

    proposed_stages = (
        stages
        if stages is not None
        else [
            *[
                stage.model_copy(
                    deep=True
                )
                for stage in base.stages
            ],
            _repair_stage(
                "stage-003",
                repair_for=[
                    "REQ-001",
                    "REQ-002",
                ],
                dependencies=[
                    "stage-002",
                ],
            ),
        ]
    )

    return RepairPlanProposal(
        repair_request_id=(
            repair_request_id
        ),
        task_id="task-1",
        base_plan_revision=(
            base.revision
        ),
        proposed_plan=(
            AutonomousPlanDocument(
                task_id="task-1",
                objective=objective,
                revision=(
                    base.revision
                    + 1
                ),
                stages=proposed_stages,
            )
        ),
    )


def test_valid_append_only_repair_plan() -> None:
    current = _current_plan()
    request = _repair_request()

    result = (
        validate_repair_plan_proposal(
            proposal=_proposal(
                current=current
            ),
            repair_request=request,
            current_plan=current,
        )
    )

    assert result.appended_stage_ids == (
        "stage-003",
    )

    assert (
        result.covered_requirement_ids
        == (
            "REQ-001",
            "REQ-002",
        )
    )


def test_multiple_stages_may_cover_shared_blockers() -> None:
    current = _current_plan()

    proposal = _proposal(
        current=current,
        stages=[
            *[
                stage.model_copy(
                    deep=True
                )
                for stage in current.stages
            ],
            _repair_stage(
                "stage-003",
                repair_for=[
                    "REQ-001",
                ],
                dependencies=[
                    "stage-002",
                ],
            ),
            _repair_stage(
                "stage-004",
                repair_for=[
                    "REQ-001",
                    "REQ-002",
                ],
                dependencies=[
                    "stage-003",
                ],
            ),
        ],
    )

    result = validate_repair_plan_proposal(
        proposal=proposal,
        repair_request=_repair_request(),
        current_plan=current,
    )

    assert result.appended_stage_ids == (
        "stage-003",
        "stage-004",
    )


def test_proposal_requires_next_revision() -> None:
    current = _current_plan()

    with pytest.raises(
        ValidationError,
        match=(
            "base_plan_revision \\+ 1"
        ),
    ):
        RepairPlanProposal(
            repair_request_id=(
                "RRQ-000001"
            ),
            task_id="task-1",
            base_plan_revision=1,
            proposed_plan=(
                current.model_copy(
                    deep=True
                )
            ),
        )


def test_current_plan_must_be_exhausted() -> None:
    current = _current_plan(
        completed=False
    )

    proposal = _proposal(
        current=current,
    )

    with pytest.raises(
        RepairPlanProposalValidationError,
        match="fully completed",
    ):
        validate_repair_plan_proposal(
            proposal=proposal,
            repair_request=(
                _repair_request()
            ),
            current_plan=current,
        )


def test_base_revision_must_match_current_plan() -> None:
    current = _current_plan()

    proposal = _proposal(
        current=current
    ).model_copy(
        update={
            "base_plan_revision": 2,
        }
    )

    with pytest.raises(
        RepairPlanProposalContextError,
        match="base_plan_revision",
    ):
        validate_repair_plan_proposal(
            proposal=proposal,
            repair_request=(
                _repair_request()
            ),
            current_plan=current,
        )


def test_repair_plan_cannot_change_objective() -> None:
    current = _current_plan()

    with pytest.raises(
        RepairPlanProposalValidationError,
        match="preserve.*objective",
    ):
        validate_repair_plan_proposal(
            proposal=_proposal(
                current=current,
                objective=(
                    "Replace the task."
                ),
            ),
            repair_request=(
                _repair_request()
            ),
            current_plan=current,
        )


def test_historical_stage_cannot_change() -> None:
    current = _current_plan()

    historical = [
        stage.model_copy(
            deep=True
        )
        for stage in current.stages
    ]

    historical[0].title = (
        "Rewritten historical stage"
    )

    proposal = _proposal(
        current=current,
        stages=[
            *historical,
            _repair_stage(
                "stage-003",
                repair_for=[
                    "REQ-001",
                    "REQ-002",
                ],
            ),
        ],
    )

    with pytest.raises(
        RepairPlanProposalValidationError,
        match="historical stage exactly",
    ):
        validate_repair_plan_proposal(
            proposal=proposal,
            repair_request=(
                _repair_request()
            ),
            current_plan=current,
        )


def test_repair_plan_must_append_new_stage() -> None:
    current = _current_plan()

    proposal = _proposal(
        current=current,
        stages=[
            stage.model_copy(
                deep=True
            )
            for stage in current.stages
        ],
    )

    with pytest.raises(
        RepairPlanProposalValidationError,
        match="append at least one",
    ):
        validate_repair_plan_proposal(
            proposal=proposal,
            repair_request=(
                _repair_request()
            ),
            current_plan=current,
        )


@pytest.mark.parametrize(
    (
        "status",
        "attempts",
        "max_attempts",
        "completed_stage_number",
        "last_summary",
        "match",
    ),
    [
        (
            "in_progress",
            0,
            3,
            None,
            None,
            "status=pending",
        ),
        (
            "pending",
            1,
            3,
            None,
            None,
            "attempts=0",
        ),
        (
            "pending",
            0,
            4,
            None,
            None,
            "max_attempts=3",
        ),
        (
            "completed",
            0,
            3,
            3,
            None,
            "status=pending",
        ),
        (
            "pending",
            0,
            3,
            None,
            "Already done.",
            "last_summary",
        ),
    ],
)
def test_new_stage_runtime_must_be_clean(
    status: PlanStageStatus,
    attempts: int,
    max_attempts: int,
    completed_stage_number: int | None,
    last_summary: str | None,
    match: str,
) -> None:
    current = _current_plan()

    new_stage = _repair_stage(
        "stage-003",
        repair_for=[
            "REQ-001",
            "REQ-002",
        ],
        status=status,
        attempts=attempts,
        max_attempts=max_attempts,
        completed_stage_number=(
            completed_stage_number
        ),
        last_summary=last_summary,
    )

    proposal = _proposal(
        current=current,
        stages=[
            *[
                stage.model_copy(
                    deep=True
                )
                for stage in current.stages
            ],
            new_stage,
        ],
    )

    with pytest.raises(
        RepairPlanProposalValidationError,
        match=match,
    ):
        validate_repair_plan_proposal(
            proposal=proposal,
            repair_request=(
                _repair_request()
            ),
            current_plan=current,
        )


def test_new_stage_requires_repair_for() -> None:
    current = _current_plan()

    proposal = _proposal(
        current=current,
        stages=[
            *[
                stage.model_copy(
                    deep=True
                )
                for stage in current.stages
            ],
            _repair_stage(
                "stage-003",
                repair_for=[],
            ),
        ],
    )

    with pytest.raises(
        RepairPlanProposalValidationError,
        match="non-empty repair_for",
    ):
        validate_repair_plan_proposal(
            proposal=proposal,
            repair_request=(
                _repair_request()
            ),
            current_plan=current,
        )


def test_repair_for_cannot_reference_non_blocker() -> None:
    current = _current_plan()

    proposal = _proposal(
        current=current,
        stages=[
            *[
                stage.model_copy(
                    deep=True
                )
                for stage in current.stages
            ],
            _repair_stage(
                "stage-003",
                repair_for=[
                    "REQ-001",
                    "REQ-999",
                ],
            ),
        ],
    )

    with pytest.raises(
        RepairPlanProposalValidationError,
        match="outside the repair request",
    ):
        validate_repair_plan_proposal(
            proposal=proposal,
            repair_request=(
                _repair_request()
            ),
            current_plan=current,
        )


def test_every_blocker_must_be_covered() -> None:
    current = _current_plan()

    proposal = _proposal(
        current=current,
        stages=[
            *[
                stage.model_copy(
                    deep=True
                )
                for stage in current.stages
            ],
            _repair_stage(
                "stage-003",
                repair_for=[
                    "REQ-001",
                ],
            ),
        ],
    )

    with pytest.raises(
        RepairPlanProposalValidationError,
        match="REQ-002",
    ):
        validate_repair_plan_proposal(
            proposal=proposal,
            repair_request=(
                _repair_request()
            ),
            current_plan=current,
        )


def test_runtime_requires_latest_repair_request(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    current = _current_plan()

    monkeypatch.setattr(
        repair_plan,
        "load_autonomous_plan",
        lambda *_args, **_kwargs: (
            current
        ),
    )

    monkeypatch.setattr(
        repair_plan,
        "list_repair_requests",
        lambda **_kwargs: (
            _repair_request(
                request_id="RRQ-000001",
            ),
            _repair_request(
                request_id="RRQ-000002",
            ),
        ),
    )

    with pytest.raises(
        RepairPlanProposalContextError,
        match="latest repair request",
    ):
        validate_repair_plan_proposal_runtime(
            repository_path=(
                tmp_path
                / "repo"
            ),
            task_directory=(
                tmp_path
                / "task"
            ),
            proposal=_proposal(
                current=current,
                repair_request_id=(
                    "RRQ-000001"
                ),
            ),
        )


def test_runtime_accepts_latest_repair_request(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    current = _current_plan()
    latest = _repair_request(
        request_id="RRQ-000002",
    )

    monkeypatch.setattr(
        repair_plan,
        "load_autonomous_plan",
        lambda *_args, **_kwargs: (
            current
        ),
    )

    monkeypatch.setattr(
        repair_plan,
        "list_repair_requests",
        lambda **_kwargs: (
            _repair_request(
                request_id="RRQ-000001",
            ),
            latest,
        ),
    )

    result = (
        validate_repair_plan_proposal_runtime(
            repository_path=(
                tmp_path
                / "repo"
            ),
            task_directory=(
                tmp_path
                / "task"
            ),
            proposal=_proposal(
                current=current,
                repair_request_id=(
                    "RRQ-000002"
                ),
            ),
        )
    )

    assert (
        result.repair_request
        == latest
    )
