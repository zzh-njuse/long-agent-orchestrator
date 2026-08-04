"""PLAN repair coverage metadata tests."""

from __future__ import annotations

from datetime import UTC, datetime

import pytest
from pydantic import ValidationError

from long_agent_orchestrator.autonomous_plan import (
    AutonomousPlanDocument,
    AutonomousPlanStage,
    plan_stage_context,
)
from long_agent_orchestrator.plan_revision import (
    PlanRevisionRequest,
    screen_plan_revision_request,
)
from long_agent_orchestrator.plan_revision_resolution import (
    merge_approved_plan,
)


def _stage(
    *,
    repair_for: list[str] | None = None,
    completed: bool = False,
) -> AutonomousPlanStage:
    return AutonomousPlanStage(
        stage_id="stage-001",
        title="Repair integration",
        objective="Repair the integration path.",
        acceptance_criteria=[
            "The integration behaves correctly.",
        ],
        verification_commands=[
            "pytest -q",
        ],
        repair_for=(
            repair_for
            if repair_for is not None
            else []
        ),
        status=(
            "completed"
            if completed
            else "pending"
        ),
        attempts=(
            1
            if completed
            else 0
        ),
        completed_stage_number=(
            1
            if completed
            else None
        ),
        last_summary=(
            "Completed."
            if completed
            else None
        ),
    )


def _plan(
    *,
    revision: int = 1,
    stage: AutonomousPlanStage | None = None,
) -> AutonomousPlanDocument:
    return AutonomousPlanDocument(
        task_id="task-1",
        objective="Complete the task.",
        revision=revision,
        stages=[
            (
                stage
                if stage is not None
                else _stage()
            )
        ],
    )


def test_ordinary_stage_defaults_to_no_repair_coverage() -> None:
    stage = _stage()

    assert stage.repair_for == []


def test_repair_stage_accepts_requirement_ids() -> None:
    stage = _stage(
        repair_for=[
            "REQ-001",
            "UI.002",
        ]
    )

    assert stage.repair_for == [
        "REQ-001",
        "UI.002",
    ]


def test_duplicate_repair_requirement_is_rejected() -> None:
    with pytest.raises(
        ValidationError,
        match="must not contain duplicate",
    ):
        _stage(
            repair_for=[
                "REQ-001",
                "REQ-001",
            ]
        )


@pytest.mark.parametrize(
    "requirement_id",
    [
        "",
        " REQ-001",
        "REQ 001",
        "-REQ-001",
        "REQ/001",
    ],
)
def test_invalid_repair_requirement_id_is_rejected(
    requirement_id: str,
) -> None:
    with pytest.raises(
        ValidationError,
        match="Requirement ID format",
    ):
        _stage(
            repair_for=[
                requirement_id,
            ]
        )


def test_plan_stage_context_exposes_repair_coverage() -> None:
    context = plan_stage_context(
        _stage(
            repair_for=[
                "REQ-001",
                "REQ-002",
            ]
        )
    )

    assert "Repair coverage:" in context
    assert "- REQ-001" in context
    assert "- REQ-002" in context
    assert (
        "do not claim that any Requirement is satisfied"
        in context
    )


def test_ordinary_stage_context_has_no_repair_section() -> None:
    context = plan_stage_context(
        _stage()
    )

    assert "Repair coverage:" not in context


def test_repair_for_change_is_semantic_plan_change() -> None:
    current = _plan(
        stage=_stage()
    )

    proposed = _plan(
        revision=2,
        stage=_stage(
            repair_for=[
                "REQ-001",
            ]
        ),
    )

    request = PlanRevisionRequest(
        request_id="repair-metadata-1",
        task_id="task-1",
        base_revision=1,
        requested_by_stage_id="stage-001",
        created_at=datetime(
            2026,
            8,
            4,
            tzinfo=UTC,
        ),
        summary="Add repair coverage metadata.",
        rationale=(
            "The stage now represents Task Audit repair work."
        ),
        change_types=[
            "stage_structure",
        ],
        proposed_plan=proposed,
    )

    result = screen_plan_revision_request(
        current,
        request,
    )

    assert result.decision == "human_review"
    assert result.detected_change_types == [
        "stage_structure",
    ]


def test_changed_repair_metadata_does_not_preserve_runtime_state() -> None:
    current = _plan(
        stage=_stage(
            completed=True,
        )
    )

    proposed = _plan(
        revision=2,
        stage=_stage(
            repair_for=[
                "REQ-001",
            ]
        ),
    )

    merged = merge_approved_plan(
        current,
        proposed,
    )

    stage = merged.stages[0]

    assert stage.repair_for == [
        "REQ-001",
    ]
    assert stage.status == "pending"
    assert stage.attempts == 0
    assert stage.completed_stage_number is None
    assert stage.last_summary is None
