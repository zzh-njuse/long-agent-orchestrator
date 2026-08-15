from datetime import UTC, datetime

import pytest
from pydantic import ValidationError

from long_agent_orchestrator.autonomous_plan import (
    AutonomousPlanDocument,
    AutonomousPlanStage,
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


# ══════════════════════════════════════════════════════════════════
# Bounded multi-slice decomposition
# ══════════════════════════════════════════════════════════════════


def _slice(
    title: str,
) -> CurrentStagePlanRevisionSlice:
    return CurrentStagePlanRevisionSlice(
        title=title,
        objective=f"Implement {title}.",
        acceptance_criteria=[f"{title} passes."],
        verification_commands=[f"pytest {title}"],
    )


def _exhausted_final_stage_plan(
    *,
    completed_stages: int = 29,
) -> AutonomousPlanDocument:
    """001..completed stages completed; final stage exhausted in_progress."""

    stages = [
        AutonomousPlanStage(
            stage_id=f"stage-{index:03d}",
            title=f"Completed stage {index}",
            objective=f"Complete stage {index}.",
            dependencies=(
                [f"stage-{index - 1:03d}"]
                if index > 1
                else []
            ),
            acceptance_criteria=[f"Stage {index} passes."],
            verification_commands=[f"pytest stage-{index:03d}"],
            status="completed",
            attempts=1,
            completed_stage_number=index,
            last_summary="Done.",
        )
        for index in range(
            1,
            completed_stages + 1,
        )
    ]

    final_index = completed_stages + 1

    stages.append(
        AutonomousPlanStage(
            stage_id=f"stage-{final_index:03d}",
            title="Exhausted final stage",
            objective="Complete the exhausted final work.",
            dependencies=[f"stage-{completed_stages:03d}"],
            acceptance_criteria=["Final work passes."],
            verification_commands=["pytest final"],
            status="in_progress",
            attempts=3,
            max_attempts=3,
            last_summary=(
                "Third bounded Development attempt failed."
            ),
        )
    )

    return AutonomousPlanDocument(
        task_id="task-1",
        objective="Complete the task.",
        revision=1,
        stages=stages,
    )


def test_one_slice_candidate_remains_backward_compatible() -> None:
    candidate = CurrentStagePlanRevisionCandidate.model_validate(
        {
            "summary": "Replace the exhausted stage.",
            "rationale": "The stage needs bounded replacement.",
            "title": "Replacement",
            "objective": "Implement the replacement.",
            "acceptance_criteria": ["Replacement passes."],
            "verification_commands": ["pytest replacement"],
        }
    )

    assert candidate.continuation_slices == []

    current = _current_plan()

    request = build_current_stage_plan_revision_request(
        current_plan=current,
        requested_by_stage_id="stage-002",
        candidate=candidate,
        request_id="human-revision-001",
        created_at=datetime.now(UTC),
    )

    # Exactly the historical single-stage shape: no appended stages.
    assert (
        len(request.proposed_plan.stages)
        == len(current.stages)
    )
    assert (
        request.proposed_plan.stages[-1].stage_id
        == "stage-003"
    )


def test_four_slice_final_stage_decomposition() -> None:
    current = _exhausted_final_stage_plan()

    assert len(current.stages) == 30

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
        request_id="human-revision-004",
        created_at=datetime.now(UTC),
    )

    proposed = request.proposed_plan

    # stage-030 -> slice 1; stage-031..033 -> continuation slices 2..4.
    assert len(proposed.stages) == 33
    assert [
        stage.stage_id for stage in proposed.stages
    ] == [f"stage-{index:03d}" for index in range(1, 34)]

    # Revision increments exactly once.
    assert proposed.revision == 2
    assert request.base_revision == 1

    # Completed historical stages keep their semantics unchanged.
    for index in range(29):
        current_stage = current.stages[index]
        proposed_stage = proposed.stages[index]
        assert proposed_stage.title == current_stage.title
        assert proposed_stage.objective == current_stage.objective
        assert (
            proposed_stage.acceptance_criteria
            == current_stage.acceptance_criteria
        )
        assert (
            proposed_stage.verification_commands
            == current_stage.verification_commands
        )

    # Replacement semantics on stage-030.
    assert proposed.stages[29].title == "Final Slice A"
    assert proposed.stages[29].dependencies == ["stage-029"]

    # Mechanically chained continuation dependencies: every later slice
    # waits for the previous slice.
    assert proposed.stages[30].stage_id == "stage-031"
    assert proposed.stages[30].dependencies == ["stage-030"]
    assert proposed.stages[30].title == "Final Slice B"
    assert proposed.stages[31].dependencies == ["stage-031"]
    assert proposed.stages[32].dependencies == ["stage-032"]

    # Runtime fields remain Controller-owned in the proposal.
    for stage in proposed.stages:
        assert stage.status == "pending"
        assert stage.attempts == 0
        assert stage.completed_stage_number is None
        assert stage.last_summary is None

    # The structural change is declared and screening accepts it.
    assert "stage_structure" in request.change_types

    screening = screen_plan_revision_request(current, request)
    assert screening.decision == "human_review"
    assert "stage_structure" in screening.detected_change_types


def test_multi_slice_approval_preserves_completed_runtime() -> None:
    current = _exhausted_final_stage_plan()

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
        request_id="human-revision-004",
        created_at=datetime.now(UTC),
    )

    merged = merge_approved_plan(
        current,
        request.proposed_plan,
    )

    # Completed 001..029 runtime preserved.
    for index in range(29):
        assert merged.stages[index].status == "completed"
        assert merged.stages[index].attempts == 1
        assert (
            merged.stages[index].completed_stage_number
            == index + 1
        )

    # Replacement and continuation stages start as fresh logical
    # definitions: pending with an untouched budget.
    for index in range(29, 33):
        assert merged.stages[index].status == "pending"
        assert merged.stages[index].attempts == 0
        assert merged.stages[index].max_attempts == 3
        assert merged.stages[index].completed_stage_number is None

    # Revision increments exactly once through the approved merge.
    assert merged.revision == 2
    assert len(merged.stages) == 33


def test_continuation_slice_cannot_author_mechanical_fields() -> None:
    with pytest.raises(ValidationError):
        CurrentStagePlanRevisionCandidate.model_validate(
            {
                "summary": "Split the stage.",
                "rationale": "Too broad.",
                "title": "Slice A",
                "objective": "Implement slice A.",
                "acceptance_criteria": ["A passes."],
                "verification_commands": ["pytest a"],
                "continuation_slices": [
                    {
                        "title": "Slice B",
                        "objective": "Implement slice B.",
                        "acceptance_criteria": ["B passes."],
                        "verification_commands": ["pytest b"],
                        "stage_id": "stage-099",
                    }
                ],
            }
        )

    with pytest.raises(ValidationError):
        CurrentStagePlanRevisionCandidate.model_validate(
            {
                "summary": "Split the stage.",
                "rationale": "Too broad.",
                "title": "Slice A",
                "objective": "Implement slice A.",
                "acceptance_criteria": ["A passes."],
                "verification_commands": ["pytest a"],
                "continuation_slices": [
                    {
                        "title": "Slice B",
                        "objective": "Implement slice B.",
                        "acceptance_criteria": ["B passes."],
                        "verification_commands": ["pytest b"],
                        "dependencies": ["stage-001"],
                    }
                ],
            }
        )

    with pytest.raises(ValidationError):
        CurrentStagePlanRevisionCandidate.model_validate(
            {
                "summary": "Split the stage.",
                "rationale": "Too broad.",
                "title": "Slice A",
                "objective": "Implement slice A.",
                "acceptance_criteria": ["A passes."],
                "verification_commands": ["pytest a"],
                "continuation_slices": [
                    {
                        "title": "Slice B",
                        "objective": "Implement slice B.",
                        "acceptance_criteria": ["B passes."],
                        "verification_commands": ["pytest b"],
                        "attempts": 99,
                    }
                ],
            }
        )


def test_more_than_bounded_slices_fails_validation() -> None:
    from long_agent_orchestrator.plan_revision import (
        MAX_STAGE_REVISION_SLICES,
    )

    payload: dict[str, object] = {
        "summary": "Split the stage.",
        "rationale": "Too broad.",
        "title": "Slice A",
        "objective": "Implement slice A.",
        "acceptance_criteria": ["A passes."],
        "verification_commands": ["pytest a"],
        "continuation_slices": [
            {
                "title": f"Slice {index}",
                "objective": f"Implement slice {index}.",
                "acceptance_criteria": [f"{index} passes."],
                "verification_commands": [f"pytest {index}"],
            }
            for index in range(
                MAX_STAGE_REVISION_SLICES
            )
        ],
    }

    with pytest.raises(ValidationError):
        CurrentStagePlanRevisionCandidate.model_validate(payload)


def test_multi_slice_non_final_stage_fails_closed() -> None:
    current = _current_plan()

    # stage-002 is exhausted but NOT the final stage (stage-003 exists).
    candidate = CurrentStagePlanRevisionCandidate(
        summary="Split the middle stage.",
        rationale="Too broad.",
        title="Replacement",
        objective="Implement the replacement.",
        acceptance_criteria=["Replacement passes."],
        verification_commands=["pytest replacement"],
        continuation_slices=[_slice("Continuation")],
    )

    with pytest.raises(
        PlanRevisionRequestError,
        match="final PLAN stage",
    ):
        build_current_stage_plan_revision_request(
            current_plan=current,
            requested_by_stage_id="stage-002",
            candidate=candidate,
            request_id="human-revision-middle",
            created_at=datetime.now(UTC),
        )


def test_repair_for_is_copied_mechanically_to_continuations() -> None:
    current = _exhausted_final_stage_plan()

    # The exhausted final stage carries Controller-owned repair coverage.
    current.stages[29].repair_for = ["REQ-1"]

    candidate = CurrentStagePlanRevisionCandidate(
        summary="Decompose the exhausted repair stage.",
        rationale="Too broad.",
        title="Repair Slice A",
        objective="Implement repair slice A.",
        acceptance_criteria=["Repair slice A passes."],
        verification_commands=["pytest repair-a"],
        continuation_slices=[_slice("Repair Slice B")],
    )

    request = build_current_stage_plan_revision_request(
        current_plan=current,
        requested_by_stage_id="stage-030",
        candidate=candidate,
        request_id="human-revision-repair",
        created_at=datetime.now(UTC),
    )

    # The model never authors repair coverage: the exhausted stage's
    # metadata is copied mechanically onto every replacement slice.
    assert request.proposed_plan.stages[29].repair_for == ["REQ-1"]
    assert request.proposed_plan.stages[30].repair_for == ["REQ-1"]
