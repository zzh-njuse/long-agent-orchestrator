"""Bootstrap stage bound vs lifetime PLAN capacity.

The initial model-authored decomposition is bounded by
MAX_BOOTSTRAP_PLAN_STAGES, while the persistent PLAN document may grow up
to MAX_PLAN_STAGES over its lifetime through explicit human-approved
revisions (including bounded multi-slice decomposition) and Task Audit
repair-stage appends.
"""

from datetime import UTC, datetime
from pathlib import Path

import pytest
from pydantic import ValidationError

from long_agent_orchestrator.autonomous_plan import (
    MAX_BOOTSTRAP_PLAN_STAGES,
    MAX_PLAN_STAGES,
    AutonomousPlanDocument,
    AutonomousPlanError,
    AutonomousPlanStage,
    load_autonomous_plan,
    normalize_bootstrap_plan,
    save_autonomous_plan,
)
from long_agent_orchestrator.plan_revision import (
    CurrentStagePlanRevisionCandidate,
    CurrentStagePlanRevisionSlice,
    PlanRevisionRequestError,
    build_current_stage_plan_revision_request,
    screen_plan_revision_request,
)
from long_agent_orchestrator.plan_revision_resolution import (
    merge_approved_plan,
)


def _stage(
    index: int,
    *,
    completed: bool,
) -> AutonomousPlanStage:
    return AutonomousPlanStage(
        stage_id=f"stage-{index:03d}",
        title=f"Stage {index}",
        objective=f"Complete stage {index}.",
        dependencies=(
            [f"stage-{index - 1:03d}"] if index > 1 else []
        ),
        acceptance_criteria=[f"Stage {index} passes."],
        verification_commands=[f"pytest stage-{index:03d}"],
        **(
            {
                "status": "completed",
                "attempts": 1,
                "completed_stage_number": index,
                "last_summary": "Done.",
            }
            if completed
            else {}
        ),
    )


def _plan(
    stage_count: int,
    *,
    completed: int,
) -> AutonomousPlanDocument:
    assert 0 <= completed < stage_count

    stages = [
        _stage(index, completed=index <= completed)
        for index in range(1, stage_count + 1)
    ]

    # The first incomplete stage is the exhausted current stage.
    stages[completed].status = "in_progress"
    stages[completed].attempts = 3
    stages[completed].max_attempts = 3

    return AutonomousPlanDocument(
        task_id="capacity-task",
        objective="Complete the task.",
        revision=1,
        stages=stages,
    )


def test_constants_pin_the_two_bounds() -> None:
    assert MAX_BOOTSTRAP_PLAN_STAGES == 30
    assert MAX_PLAN_STAGES == 999


def test_bootstrap_plan_of_thirty_stages_is_accepted() -> None:
    plan = _plan(30, completed=29)

    normalized = normalize_bootstrap_plan(plan)

    assert len(normalized.stages) == 30
    for stage in normalized.stages:
        assert stage.status == "pending"
        assert stage.attempts == 0


def test_bootstrap_plan_of_thirty_one_stages_is_rejected() -> None:
    plan = _plan(31, completed=29)

    with pytest.raises(
        AutonomousPlanError,
        match="bootstrap PLAN must not exceed",
    ):
        normalize_bootstrap_plan(plan)


def test_plan_document_represents_up_to_lifetime_capacity() -> None:
    # A document at exactly the lifetime bound is representable and
    # loadable; only bootstrap normalizes it away.
    plan = _plan(MAX_PLAN_STAGES, completed=0)

    normalized_plan = plan.model_copy(deep=True)
    for stage in normalized_plan.stages:
        stage.status = "pending"
        stage.attempts = 0
        stage.completed_stage_number = None
        stage.last_summary = None

    validated = AutonomousPlanDocument.model_validate(
        normalized_plan.model_dump(mode="json")
    )

    assert len(validated.stages) == MAX_PLAN_STAGES


def test_lifetime_plan_above_capacity_is_rejected() -> None:
    stages = [
        {
            "stage_id": f"stage-{index:03d}",
            "title": f"Stage {index}",
            "objective": f"Complete stage {index}.",
            "dependencies": (
                [f"stage-{index - 1:03d}"] if index > 1 else []
            ),
            "acceptance_criteria": ["Passes."],
            "verification_commands": ["pytest"],
        }
        for index in range(1, MAX_PLAN_STAGES + 2)
    ]

    with pytest.raises(ValidationError):
        AutonomousPlanDocument(
            task_id="capacity-task",
            objective="Complete the task.",
            revision=1,
            stages=stages,
        )


def _slice(title: str) -> CurrentStagePlanRevisionSlice:
    return CurrentStagePlanRevisionSlice(
        title=title,
        objective=f"Implement {title}.",
        acceptance_criteria=[f"{title} passes."],
        verification_commands=[f"pytest {title}"],
    )


def test_human_approved_revision_grows_thirty_to_thirty_three(
    tmp_path: Path,
) -> None:
    current = _plan(30, completed=29)

    candidate = CurrentStagePlanRevisionCandidate(
        summary="Decompose the exhausted final stage.",
        rationale="The final stage is too broad for one budget.",
        title="Final Slice A",
        objective="Implement the first bounded slice.",
        acceptance_criteria=["Slice A passes."],
        verification_commands=["pytest slice-a"],
        continuation_slices=[
            _slice("Final Slice B"),
            _slice("Final Slice C"),
            _slice("Final Slice D"),
        ],
    )

    request = build_current_stage_plan_revision_request(
        current_plan=current,
        requested_by_stage_id="stage-030",
        candidate=candidate,
        request_id="human-plan-revision-grow",
        created_at=datetime.now(UTC),
    )

    screening = screen_plan_revision_request(current, request)
    assert screening.decision == "human_review"

    merged = merge_approved_plan(
        current,
        request.proposed_plan,
    )

    assert len(merged.stages) == 33

    # The grown PLAN persists and reloads under the lifetime capacity.
    save_autonomous_plan(tmp_path, merged)
    reloaded = load_autonomous_plan(tmp_path)

    assert len(reloaded.stages) == 33
    assert reloaded.revision == 2

    # Stage IDs remain contiguous and three-digit compatible.
    assert [
        stage.stage_id for stage in reloaded.stages
    ] == [f"stage-{index:03d}" for index in range(1, 34)]


def test_multi_slice_cannot_exceed_lifetime_capacity() -> None:
    # A plan at 999 stages cannot grow by even one continuation slice.
    current = _plan(MAX_PLAN_STAGES, completed=997)

    candidate = CurrentStagePlanRevisionCandidate(
        summary="Decompose the exhausted final stage.",
        rationale="The plan is already at capacity.",
        title="Final Slice A",
        objective="Implement the first bounded slice.",
        acceptance_criteria=["Slice A passes."],
        verification_commands=["pytest slice-a"],
        continuation_slices=[_slice("Final Slice B")],
    )

    with pytest.raises(
        PlanRevisionRequestError,
        match="lifetime PLAN capacity",
    ):
        build_current_stage_plan_revision_request(
            current_plan=current,
            requested_by_stage_id="stage-999",
            candidate=candidate,
            request_id="human-plan-revision-cap",
            created_at=datetime.now(UTC),
        )


def test_bootstrap_prompt_states_bootstrap_bound_only() -> None:
    from long_agent_orchestrator.autonomous_plan import (
        bootstrap_plan_contract,
    )

    contract = bootstrap_plan_contract(
        Path("/repo"),
        task_id="capacity-task",
    )

    assert f"1-{MAX_BOOTSTRAP_PLAN_STAGES}" in contract
    assert "human-approved revisions" in contract
