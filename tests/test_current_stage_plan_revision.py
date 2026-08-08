from datetime import UTC, datetime

import pytest
from pydantic import ValidationError

from long_agent_orchestrator.autonomous_plan import (
    AutonomousPlanDocument,
    AutonomousPlanStage,
)
from long_agent_orchestrator.plan_revision import (
    CurrentStagePlanRevisionCandidate,
    PlanRevisionRequestError,
    build_current_stage_plan_revision_request,
    screen_plan_revision_request,
)
from long_agent_orchestrator.plan_revision_resolution import (
    merge_approved_plan,
)


def _current_plan() -> AutonomousPlanDocument:
    return AutonomousPlanDocument(
        task_id="task-1",
        objective="Complete the task.",
        revision=1,
        stages=[
            AutonomousPlanStage(
                stage_id="stage-001",
                title="Foundation",
                objective="Complete foundation work.",
                acceptance_criteria=[
                    "Foundation is complete.",
                ],
                verification_commands=[
                    "pytest foundation",
                ],
                status="completed",
                attempts=1,
                completed_stage_number=1,
                last_summary="Foundation complete.",
            ),
            AutonomousPlanStage(
                stage_id="stage-002",
                title="Old integration repair",
                objective="Repair integration.",
                dependencies=[
                    "stage-001",
                ],
                acceptance_criteria=[
                    "Integration passes.",
                ],
                verification_commands=[
                    "pytest integration",
                ],
                status="in_progress",
                attempts=3,
                max_attempts=3,
                last_summary=(
                    "Third bounded Development attempt failed."
                ),
            ),
            AutonomousPlanStage(
                stage_id="stage-003",
                title="Final validation",
                objective="Validate the final product.",
                dependencies=[
                    "stage-002",
                ],
                acceptance_criteria=[
                    "Final validation passes.",
                ],
                verification_commands=[
                    "pytest final",
                ],
            ),
        ],
    )


def _candidate() -> CurrentStagePlanRevisionCandidate:
    return CurrentStagePlanRevisionCandidate(
        summary=(
            "Replace the exhausted integration repair "
            "with a bounded E2E navigation repair."
        ),
        rationale=(
            "Human diagnosis found that the prior stage "
            "used an unreliable open-loop E2E navigation model."
        ),
        title="E2E Navigation Reliability Repair",
        objective=(
            "Repair E2E navigation reliability without "
            "changing product runtime behavior."
        ),
        acceptance_criteria=[
            "Navigation tests are stable.",
            "Product source code is unchanged unless new "
            "evidence proves a product defect.",
        ],
        verification_commands=[
            "npm run typecheck",
            "npm run test:e2e -- --workers=1",
        ],
    )


def test_builder_creates_semantic_revision_only() -> None:
    current = _current_plan()

    request = build_current_stage_plan_revision_request(
        current_plan=current,
        requested_by_stage_id="stage-002",
        candidate=_candidate(),
        request_id="human-revision-001",
        created_at=datetime(
            2026,
            8,
            8,
            12,
            0,
            tzinfo=UTC,
        ),
    )

    assert request.task_id == "task-1"
    assert request.base_revision == 1
    assert request.proposed_plan.revision == 2
    assert request.requested_by_stage_id == "stage-002"

    assert request.change_types == [
        "stage_structure",
        "acceptance_criteria",
        "verification_commands",
    ]

    # A proposal carries semantics only. No model/human-authored runtime
    # state survives into the request.
    for stage in request.proposed_plan.stages:
        assert stage.status == "pending"
        assert stage.attempts == 0
        assert stage.max_attempts == 3
        assert stage.completed_stage_number is None
        assert stage.last_summary is None

    proposed = request.proposed_plan.stages[1]
    assert proposed.stage_id == "stage-002"
    assert proposed.dependencies == [
        "stage-001",
    ]

    # The bounded helper cannot rewrite unrelated stage semantics.
    assert (
        request.proposed_plan.stages[0].title
        == current.stages[0].title
    )
    assert (
        request.proposed_plan.stages[2].title
        == current.stages[2].title
    )


def test_generated_request_passes_existing_screening() -> None:
    current = _current_plan()

    request = build_current_stage_plan_revision_request(
        current_plan=current,
        requested_by_stage_id="stage-002",
        candidate=_candidate(),
        request_id="human-revision-001",
        created_at=datetime.now(UTC),
    )

    screening = screen_plan_revision_request(
        current,
        request,
    )

    assert screening.decision == "human_review"
    assert set(
        screening.detected_change_types
    ) == {
        "stage_structure",
        "acceptance_criteria",
        "verification_commands",
    }


def test_approved_merge_is_not_attempt_four() -> None:
    current = _current_plan()

    request = build_current_stage_plan_revision_request(
        current_plan=current,
        requested_by_stage_id="stage-002",
        candidate=_candidate(),
        request_id="human-revision-001",
        created_at=datetime.now(UTC),
    )

    merged = merge_approved_plan(
        current,
        request.proposed_plan,
    )

    # Unchanged completed work keeps its Controller-owned runtime history.
    assert merged.stages[0].status == "completed"
    assert merged.stages[0].attempts == 1
    assert (
        merged.stages[0].completed_stage_number
        == 1
    )

    # The exhausted old semantic stage was 3/3. The approved revision changes
    # its semantics, therefore this is a new logical stage definition in PLAN
    # revision 2 and starts at 0/3. It is not Development attempt 4.
    revised = merged.stages[1]
    assert revised.title == (
        "E2E Navigation Reliability Repair"
    )
    assert revised.status == "pending"
    assert revised.attempts == 0
    assert revised.max_attempts == 3
    assert revised.completed_stage_number is None

    # Downstream untouched pending work remains pending.
    assert merged.stages[2].status == "pending"
    assert merged.stages[2].attempts == 0


def test_no_semantic_change_is_rejected() -> None:
    current = _current_plan()
    stage = current.stages[1]

    candidate = CurrentStagePlanRevisionCandidate(
        summary="No-op proposal.",
        rationale="No-op proposal.",
        title=stage.title,
        objective=stage.objective,
        acceptance_criteria=list(
            stage.acceptance_criteria
        ),
        verification_commands=list(
            stage.verification_commands
        ),
    )

    with pytest.raises(
        PlanRevisionRequestError,
        match="no substantive semantic change",
    ):
        build_current_stage_plan_revision_request(
            current_plan=current,
            requested_by_stage_id="stage-002",
            candidate=candidate,
            request_id="human-revision-001",
            created_at=datetime.now(UTC),
        )


def test_candidate_rejects_unknown_fields() -> None:
    with pytest.raises(ValidationError):
        CurrentStagePlanRevisionCandidate.model_validate(
            {
                "summary": "summary",
                "rationale": "rationale",
                "title": "title",
                "objective": "objective",
                "acceptance_criteria": [
                    "criterion",
                ],
                "verification_commands": [
                    "pytest",
                ],
                "attempts": 999,
            }
        )
