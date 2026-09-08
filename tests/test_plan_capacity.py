"""PLAN stage capacity after the bootstrap quota removal.

The arbitrary 30-stage bootstrap cap (``MAX_BOOTSTRAP_PLAN_STAGES``) has
been removed. The only remaining capacity bound is the technical
three-digit stage-ID namespace, ``MAX_PLAN_STAGES = 999``. The initial
model-authored decomposition may use as many stages as the task structure
requires (up to that technical bound), and the persistent PLAN document
may then grow further over its lifetime through explicit human-approved
revisions (including bounded multi-slice decomposition) and Task Audit
repair-stage appends.
"""

from datetime import UTC, datetime
from pathlib import Path

import pytest
from pydantic import ValidationError

import long_agent_orchestrator.autonomous_plan as autonomous_plan_module
from long_agent_orchestrator.autonomous_plan import (
    MAX_PLAN_STAGES,
    AutonomousPlanDocument,
    AutonomousPlanStage,
    bootstrap_plan_contract,
    load_autonomous_plan,
    normalize_bootstrap_plan,
    save_autonomous_plan,
)
from long_agent_orchestrator.autonomous_state import AutonomousState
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


def test_constant_pins_the_technical_capacity() -> None:
    assert MAX_PLAN_STAGES == 999


def test_no_bootstrap_stage_quota_constant_exists() -> None:
    assert not hasattr(
        autonomous_plan_module,
        "MAX_BOOTSTRAP_PLAN_STAGES",
    )


def test_bootstrap_plan_above_the_old_quota_is_accepted() -> None:
    # 45 stages exceed the removed 30-stage rule and normalize cleanly.
    plan = _plan(45, completed=44)

    normalized = normalize_bootstrap_plan(plan)

    assert len(normalized.stages) == 45
    for stage in normalized.stages:
        assert stage.status == "pending"
        assert stage.attempts == 0


def test_bootstrap_plan_at_technical_capacity_is_accepted() -> None:
    # The initial decomposition may use the whole three-digit namespace.
    plan = _plan(MAX_PLAN_STAGES, completed=0)

    normalized = normalize_bootstrap_plan(plan)

    assert len(normalized.stages) == MAX_PLAN_STAGES
    for stage in normalized.stages:
        assert stage.status == "pending"
        assert stage.attempts == 0


def test_bootstrap_plan_above_technical_capacity_is_rejected() -> None:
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


def test_plan_document_represents_up_to_lifetime_capacity() -> None:
    # A document at exactly the lifetime bound is representable and
    # loadable.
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


def test_bootstrap_contract_contains_no_stage_count_quota() -> None:
    contract = bootstrap_plan_contract(
        Path("/repo"),
        task_id="capacity-task",
    )

    # The removed 30-stage rule must not appear anywhere in the legacy
    # archive contract.
    assert "1-30" not in contract
    assert "30 stages" not in contract
    assert "MAX_BOOTSTRAP_PLAN_STAGES" not in contract
    assert "no orchestrator sizing quota" in contract


def test_planning_prompt_contains_no_stage_count_quota() -> None:
    from long_agent_orchestrator.autonomous_plan_bootstrap import (
        build_bootstrap_planning_prompt,
    )

    state = AutonomousState(
        task_id="capacity-task",
        repository_path="/repo",
        task_description="test task",
        base_commit="abc123",
        status="paused",
        plan_required=True,
    )

    prompt = build_bootstrap_planning_prompt(state=state)

    assert "1-30" not in prompt
    assert "30 stages" not in prompt
    assert "MAX_BOOTSTRAP_PLAN_STAGES" not in prompt
    assert "no sizing quota" in prompt
    assert "stage-999" in prompt
