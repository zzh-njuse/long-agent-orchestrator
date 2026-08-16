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


# ══════════════════════════════════════════════════════════════════
# Non-final multi-slice decomposition over a pristine pending suffix
# ══════════════════════════════════════════════════════════════════


def _completed_stage(
    index: int,
    *,
    previous_dependency: bool | None = None,
) -> AutonomousPlanStage:
    follows_previous = (
        index > 1 if previous_dependency is None else previous_dependency
    )

    return AutonomousPlanStage(
        stage_id=f"stage-{index:03d}",
        title=f"Completed stage {index}",
        objective=f"Complete stage {index}.",
        dependencies=(
            [f"stage-{index - 1:03d}"] if follows_previous else []
        ),
        acceptance_criteria=[f"Stage {index} passes."],
        verification_commands=[f"pytest stage-{index:03d}"],
        status="completed",
        attempts=1,
        completed_stage_number=index,
        last_summary="Done.",
    )


def _pristine_suffix_stage(
    index: int,
    *,
    dependencies: list[str],
    repair_for: list[str] | None = None,
) -> AutonomousPlanStage:
    return AutonomousPlanStage(
        stage_id=f"stage-{index:03d}",
        title=f"Pristine suffix stage {index}",
        objective=f"Complete suffix stage {index}.",
        dependencies=dependencies,
        acceptance_criteria=[f"Suffix stage {index} passes."],
        verification_commands=[f"pytest suffix-{index:03d}"],
        repair_for=repair_for or [],
    )


def _exhausted_stage(
    index: int,
    *,
    repair_for: list[str] | None = None,
) -> AutonomousPlanStage:
    return AutonomousPlanStage(
        stage_id=f"stage-{index:03d}",
        title=f"Exhausted stage {index}",
        objective=f"Complete the exhausted stage {index} work.",
        dependencies=[f"stage-{index - 1:03d}"],
        acceptance_criteria=[f"Exhausted stage {index} passes."],
        verification_commands=[f"pytest exhausted-{index:03d}"],
        repair_for=repair_for or [],
        status="in_progress",
        attempts=3,
        max_attempts=3,
        last_summary="Third bounded Development attempt failed.",
    )


def _non_final_plan(
    *,
    completed_stages: int,
    suffix_stages: list[AutonomousPlanStage],
    exhausted_repair_for: list[str] | None = None,
) -> AutonomousPlanDocument:
    """Completed prefix + exhausted current stage + given suffix stages."""

    exhausted_index = completed_stages + 1

    return AutonomousPlanDocument(
        task_id="task-1",
        objective="Complete the task.",
        revision=1,
        stages=[
            *(
                _completed_stage(index)
                for index in range(
                    1,
                    completed_stages + 1,
                )
            ),
            _exhausted_stage(
                exhausted_index,
                repair_for=exhausted_repair_for,
            ),
            *suffix_stages,
        ],
    )


def test_non_final_two_slice_revision_with_pristine_suffix() -> None:
    current = _non_final_plan(
        completed_stages=1,
        suffix_stages=[
            _pristine_suffix_stage(
                3,
                dependencies=["stage-002"],
            ),
        ],
    )

    candidate = CurrentStagePlanRevisionCandidate(
        summary="Split the exhausted non-final stage.",
        rationale="The stage is too broad for one budget.",
        title="Replacement Slice",
        objective="Implement the replacement slice.",
        acceptance_criteria=["Replacement slice passes."],
        verification_commands=["pytest replacement-slice"],
        continuation_slices=[_slice("Continuation Slice")],
    )

    request = build_current_stage_plan_revision_request(
        current_plan=current,
        requested_by_stage_id="stage-002",
        candidate=candidate,
        request_id="human-revision-non-final",
        created_at=datetime.now(UTC),
    )

    proposed = request.proposed_plan

    # 3 -> 4 stages: replacement + one inserted continuation slice + the
    # shifted pristine suffix stage.
    assert len(proposed.stages) == 4
    assert [
        stage.stage_id for stage in proposed.stages
    ] == [f"stage-{index:03d}" for index in range(1, 5)]

    # Slice 1 keeps the exhausted stage's ID and original dependencies.
    assert proposed.stages[1].title == "Replacement Slice"
    assert proposed.stages[1].dependencies == ["stage-001"]

    # Inserted continuation slice chains onto slice 1.
    assert proposed.stages[2].title == "Continuation Slice"
    assert proposed.stages[2].dependencies == ["stage-002"]

    # The old suffix stage is shifted with translated dependencies: the
    # direct dependency on the exhausted stage redirects to the FINAL
    # inserted slice, never to slice 1 alone.
    assert proposed.stages[3].title == "Pristine suffix stage 3"
    assert proposed.stages[3].dependencies == ["stage-003"]
    assert proposed.stages[3].dependencies != ["stage-002"]

    screening = screen_plan_revision_request(current, request)
    assert screening.decision == "human_review"
    assert set(screening.detected_change_types) == set(
        request.change_types
    )


def test_non_final_multi_slice_with_rich_suffix_dependencies() -> None:
    """Suffix dependencies beyond the exhausted stage must not break screening.

    The old successor depends on both the exhausted stage and a completed
    prefix stage. A plain per-stage-ID diff would flag the inserted slice's
    narrower dependencies as an undeclared ``dependencies`` change; the
    decomposition-aware diff must compare the suffix through the
    Controller's renumbering instead.
    """

    current = _non_final_plan(
        completed_stages=1,
        suffix_stages=[
            _pristine_suffix_stage(
                3,
                dependencies=["stage-002", "stage-001"],
            ),
        ],
    )

    candidate = CurrentStagePlanRevisionCandidate(
        summary="Split the exhausted non-final stage.",
        rationale="The stage is too broad for one budget.",
        title="Replacement Slice",
        objective="Implement the replacement slice.",
        acceptance_criteria=["Replacement slice passes."],
        verification_commands=["pytest replacement-slice"],
        continuation_slices=[_slice("Continuation Slice")],
    )

    request = build_current_stage_plan_revision_request(
        current_plan=current,
        requested_by_stage_id="stage-002",
        candidate=candidate,
        request_id="human-revision-rich-suffix",
        created_at=datetime.now(UTC),
    )

    # The exhausted-stage dependency redirects to the final slice; the
    # completed-prefix dependency is preserved unchanged.
    assert request.proposed_plan.stages[3].dependencies == [
        "stage-003",
        "stage-001",
    ]

    screening = screen_plan_revision_request(current, request)
    assert screening.decision == "human_review"
    assert set(screening.detected_change_types) == set(
        request.change_types
    )


def test_non_final_four_slice_revision_shifts_suffix_correctly() -> None:
    current = _non_final_plan(
        completed_stages=5,
        suffix_stages=[
            _pristine_suffix_stage(
                7,
                dependencies=["stage-006", "stage-002"],
                repair_for=["REQ-SUFFIX-A"],
            ),
            _pristine_suffix_stage(
                8,
                dependencies=["stage-007"],
            ),
            _pristine_suffix_stage(
                9,
                dependencies=[
                    "stage-007",
                    "stage-008",
                    "stage-001",
                ],
                repair_for=["REQ-SUFFIX-B"],
            ),
        ],
        exhausted_repair_for=["REQ-EXHAUSTED"],
    )

    candidate = CurrentStagePlanRevisionCandidate(
        summary="Decompose the exhausted stage into four slices.",
        rationale="Four bounded slices are required.",
        title="Slice One",
        objective="Implement slice one.",
        acceptance_criteria=["Slice one passes."],
        verification_commands=["pytest slice-one"],
        continuation_slices=[
            _slice("Slice Two"),
            _slice("Slice Three"),
            _slice("Slice Four"),
        ],
    )

    request = build_current_stage_plan_revision_request(
        current_plan=current,
        requested_by_stage_id="stage-006",
        candidate=candidate,
        request_id="human-revision-four-slices",
        created_at=datetime.now(UTC),
    )

    proposed = request.proposed_plan

    # 9 -> 12 stages; every ID stays contiguous.
    assert len(proposed.stages) == 12
    assert [
        stage.stage_id for stage in proposed.stages
    ] == [f"stage-{index:03d}" for index in range(1, 13)]

    # Replacement preserves the exhausted stage's dependencies.
    assert proposed.stages[5].title == "Slice One"
    assert proposed.stages[5].dependencies == ["stage-005"]

    # Inserted slices chain mechanically and copy repair coverage.
    assert proposed.stages[6].dependencies == ["stage-006"]
    assert proposed.stages[7].dependencies == ["stage-007"]
    assert proposed.stages[8].dependencies == ["stage-008"]
    for index in range(5, 9):
        assert proposed.stages[index].repair_for == ["REQ-EXHAUSTED"]

    # Shifted suffix: old 007/008/009 become 010/011/012.
    shifted_pairs = list(
        zip(
            current.stages[6:],
            proposed.stages[9:],
            strict=True,
        )
    )

    assert [
        (old.stage_id, new.stage_id)
        for old, new in shifted_pairs
    ] == [
        ("stage-007", "stage-010"),
        ("stage-008", "stage-011"),
        ("stage-009", "stage-012"),
    ]

    # Old 007 depended on the exhausted stage (redirected to the final
    # inserted slice stage-009) and on completed stage-002 (unchanged).
    assert proposed.stages[9].dependencies == [
        "stage-009",
        "stage-002",
    ]
    assert proposed.stages[9].repair_for == ["REQ-SUFFIX-A"]

    # Suffix-internal dependencies remap through the shift mapping.
    assert proposed.stages[10].dependencies == ["stage-010"]
    assert proposed.stages[11].dependencies == [
        "stage-010",
        "stage-011",
        "stage-001",
    ]
    assert proposed.stages[11].repair_for == ["REQ-SUFFIX-B"]

    # Every shifted suffix field is structurally preserved except the
    # Controller-owned ID and dependency fields.
    for old_stage, new_stage in shifted_pairs:
        old_payload = old_stage.model_dump()
        new_payload = new_stage.model_dump()

        for field in ("stage_id", "dependencies"):
            old_payload.pop(field)
            new_payload.pop(field)

        assert new_payload == old_payload

    screening = screen_plan_revision_request(current, request)
    assert screening.decision == "human_review"
    assert set(screening.detected_change_types) == set(
        request.change_types
    )


@pytest.mark.parametrize(
    "mutation",
    [
        "attempts_started",
        "in_progress",
        "completed",
        "blocked",
        "last_summary_history",
    ],
)
def test_non_final_multi_slice_fails_closed_on_unsafe_suffix(
    mutation: str,
) -> None:
    suffix = _pristine_suffix_stage(
        3,
        dependencies=["stage-002"],
    )

    # stage-002 stays the exhausted in_progress current stage unless the
    # plan validator forbids that combination for the mutated suffix.
    requested_stage = _exhausted_stage(2)

    if mutation == "attempts_started":
        suffix.attempts = 1
    elif mutation == "in_progress":
        # Only one stage may be in_progress: the suffix holds it here, so
        # the requested stage is an unstarted pending stage.
        requested_stage = AutonomousPlanStage(
            stage_id="stage-002",
            title="Unstarted stage",
            objective="Complete the unstarted work.",
            dependencies=["stage-001"],
            acceptance_criteria=["Unstarted work passes."],
            verification_commands=["pytest unstarted"],
        )
        suffix.status = "in_progress"
        suffix.attempts = 1
        # An in_progress stage needs completed dependencies.
        suffix.dependencies = ["stage-001"]
    elif mutation == "completed":
        suffix.status = "completed"
        suffix.attempts = 1
        suffix.completed_stage_number = 3
        suffix.last_summary = "Done."
        # A completed stage needs completed dependencies.
        suffix.dependencies = ["stage-001"]
    elif mutation == "blocked":
        suffix.status = "blocked"
        suffix.attempts = 3
        suffix.max_attempts = 3
        suffix.last_summary = "Failed."
    elif mutation == "last_summary_history":
        suffix.last_summary = "A previous attempt summary."

    current = AutonomousPlanDocument(
        task_id="task-1",
        objective="Complete the task.",
        revision=1,
        stages=[
            _completed_stage(1),
            requested_stage,
            suffix,
        ],
    )

    candidate = CurrentStagePlanRevisionCandidate(
        summary="Split the exhausted non-final stage.",
        rationale="Too broad.",
        title="Replacement Slice",
        objective="Implement the replacement slice.",
        acceptance_criteria=["Replacement slice passes."],
        verification_commands=["pytest replacement-slice"],
        continuation_slices=[_slice("Continuation Slice")],
    )

    with pytest.raises(
        PlanRevisionRequestError,
        match="pristine pending work",
    ):
        build_current_stage_plan_revision_request(
            current_plan=current,
            requested_by_stage_id="stage-002",
            candidate=candidate,
            request_id="human-revision-unsafe-suffix",
            created_at=datetime.now(UTC),
        )


def test_non_final_multi_slice_cannot_exceed_lifetime_capacity() -> None:
    from long_agent_orchestrator.autonomous_plan import (
        MAX_PLAN_STAGES,
    )

    # A 999-stage plan whose exhausted stage leaves one pristine suffix
    # stage cannot grow by even one inserted slice.
    stages: list[AutonomousPlanStage] = [
        _completed_stage(
            index,
            previous_dependency=index > 1,
        )
        for index in range(1, MAX_PLAN_STAGES - 1)
    ]
    stages.append(_exhausted_stage(MAX_PLAN_STAGES - 1))
    stages.append(
        _pristine_suffix_stage(
            MAX_PLAN_STAGES,
            dependencies=[
                f"stage-{MAX_PLAN_STAGES - 1:03d}",
            ],
        )
    )

    current = AutonomousPlanDocument(
        task_id="task-1",
        objective="Complete the task.",
        revision=1,
        stages=stages,
    )

    candidate = CurrentStagePlanRevisionCandidate(
        summary="Split the exhausted non-final stage.",
        rationale="The plan is already at capacity.",
        title="Replacement Slice",
        objective="Implement the replacement slice.",
        acceptance_criteria=["Replacement slice passes."],
        verification_commands=["pytest replacement-slice"],
        continuation_slices=[_slice("Continuation Slice")],
    )

    with pytest.raises(
        PlanRevisionRequestError,
        match="lifetime PLAN capacity",
    ):
        build_current_stage_plan_revision_request(
            current_plan=current,
            requested_by_stage_id=f"stage-{MAX_PLAN_STAGES - 1:03d}",
            candidate=candidate,
            request_id="human-revision-capacity",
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


# ══════════════════════════════════════════════════════════════════
# Real R2 shape regression
# ══════════════════════════════════════════════════════════════════


def _real_r2_plan() -> AutonomousPlanDocument:
    """The live R2 checkpoint shape at PLAN revision 7.

    stage-001..031 completed (each 1/3, the historical accounting
    artifact), stage-032 exhausted in_progress 3/3 carrying the three
    Requirement repair tags, and one pristine pending final-verification
    suffix stage.
    """

    return AutonomousPlanDocument(
        task_id="delta-loot-simulator-qwen38-vnext-e2e-r2",
        objective="Complete the R2 product milestone.",
        revision=7,
        stages=[
            *(
                _completed_stage(index)
                for index in range(1, 32)
            ),
            AutonomousPlanStage(
                stage_id="stage-032",
                title=(
                    "REQ-WEAPON-001 and REQ-WORLD-002 public-surface E2E"
                ),
                objective=(
                    "Land deterministic public-surface and minimap E2E "
                    "coverage."
                ),
                dependencies=["stage-031"],
                acceptance_criteria=[
                    "Weapon public-surface E2E passes.",
                    "World minimap E2E passes.",
                ],
                verification_commands=[
                    "npm run test:e2e -- --workers=1",
                ],
                repair_for=[
                    "REQ-DRAG-001",
                    "REQ-WEAPON-001",
                    "REQ-WORLD-002",
                ],
                status="in_progress",
                attempts=3,
                max_attempts=3,
                last_summary=(
                    "Third bounded Development attempt failed."
                ),
            ),
            AutonomousPlanStage(
                stage_id="stage-033",
                title=(
                    "Truthful evidence regeneration and one clean "
                    "authoritative verification"
                ),
                objective=(
                    "Regenerate truthful evidence and run one clean "
                    "authoritative verification."
                ),
                dependencies=["stage-032"],
                acceptance_criteria=[
                    "Evidence is regenerated truthfully.",
                    "One clean authoritative verification passes.",
                ],
                verification_commands=[
                    "npm run verify:authoritative",
                ],
            ),
        ],
    )


def _real_r2_candidate() -> (
    CurrentStagePlanRevisionCandidate
):
    return CurrentStagePlanRevisionCandidate(
        summary=(
            "Decompose the exhausted stage-032 into WEAPON and WORLD "
            "slices before the final verification stage."
        ),
        rationale=(
            "Three Development attempts could not land both expansions; "
            "each Requirement needs its own bounded deterministic E2E "
            "budget."
        ),
        title=(
            "REQ-WEAPON-001 deterministic public-surface E2E"
        ),
        objective=(
            "Land the REQ-WEAPON-001 deterministic public-surface E2E "
            "expansion."
        ),
        acceptance_criteria=[
            "REQ-WEAPON-001 public-surface E2E passes deterministically.",
        ],
        verification_commands=[
            "npm run test:e2e:weapon -- --workers=1",
        ],
        continuation_slices=[
            CurrentStagePlanRevisionSlice(
                title=(
                    "REQ-WORLD-002 deterministic minimap E2E"
                ),
                objective=(
                    "Land the REQ-WORLD-002 deterministic minimap E2E "
                    "coverage."
                ),
                acceptance_criteria=[
                    "REQ-WORLD-002 minimap E2E passes deterministically.",
                ],
                verification_commands=[
                    "npm run test:e2e:world -- --workers=1",
                ],
            ),
        ],
    )


def test_real_r2_shape_non_final_decomposition_proposal() -> None:
    current = _real_r2_plan()

    request = build_current_stage_plan_revision_request(
        current_plan=current,
        requested_by_stage_id="stage-032",
        candidate=_real_r2_candidate(),
        request_id="human-plan-revision-r2",
        created_at=datetime.now(UTC),
    )

    assert request.base_revision == 7

    proposed = request.proposed_plan

    # Revision increments exactly once for the whole decomposition.
    assert proposed.revision == 8
    assert len(proposed.stages) == 34
    assert [
        stage.stage_id for stage in proposed.stages
    ] == [f"stage-{index:03d}" for index in range(1, 35)]

    # Completed history 001..031 is preserved exactly (semantics only;
    # runtime ownership moves to the approved merge).
    for old_stage, proposed_stage in zip(
        current.stages[:31],
        proposed.stages[:31],
        strict=True,
    ):
        old_payload = old_stage.model_dump()
        proposed_payload = proposed_stage.model_dump()

        for field in (
            "status",
            "attempts",
            "max_attempts",
            "completed_stage_number",
            "last_summary",
        ):
            old_payload.pop(field)
            proposed_payload.pop(field)

        assert proposed_payload == old_payload

    # stage-032: replacement slice 1, pending 0/3, original dependencies,
    # mechanically copied repair coverage.
    weapon = proposed.stages[31]
    assert weapon.stage_id == "stage-032"
    assert (
        weapon.title
        == "REQ-WEAPON-001 deterministic public-surface E2E"
    )
    assert weapon.status == "pending"
    assert weapon.attempts == 0
    assert weapon.max_attempts == 3
    assert weapon.dependencies == ["stage-031"]
    assert weapon.repair_for == [
        "REQ-DRAG-001",
        "REQ-WEAPON-001",
        "REQ-WORLD-002",
    ]

    # stage-033: inserted continuation slice.
    world = proposed.stages[32]
    assert world.stage_id == "stage-033"
    assert (
        world.title
        == "REQ-WORLD-002 deterministic minimap E2E"
    )
    assert world.status == "pending"
    assert world.attempts == 0
    assert world.dependencies == ["stage-032"]
    assert world.repair_for == weapon.repair_for

    # stage-034: the ORIGINAL old stage-033 final verification semantics,
    # shifted, waiting on the final inserted slice — not on WEAPON alone.
    final_verify = proposed.stages[33]
    assert final_verify.stage_id == "stage-034"
    assert final_verify.title == current.stages[32].title
    assert final_verify.objective == current.stages[32].objective
    assert (
        final_verify.acceptance_criteria
        == current.stages[32].acceptance_criteria
    )
    assert (
        final_verify.verification_commands
        == current.stages[32].verification_commands
    )
    assert final_verify.dependencies == ["stage-033"]
    assert final_verify.dependencies != ["stage-032"]
    assert final_verify.repair_for == []
    assert final_verify.status == "pending"
    assert final_verify.attempts == 0

    # One explicitly approvable revision request.
    screening = screen_plan_revision_request(current, request)
    assert screening.decision == "human_review"
    assert set(screening.detected_change_types) == set(
        request.change_types
    )


def test_real_r2_shape_non_final_decomposition_approval() -> None:
    current = _real_r2_plan()

    request = build_current_stage_plan_revision_request(
        current_plan=current,
        requested_by_stage_id="stage-032",
        candidate=_real_r2_candidate(),
        request_id="human-plan-revision-r2",
        created_at=datetime.now(UTC),
    )

    merged = merge_approved_plan(
        current,
        request.proposed_plan,
    )

    # Same structural shape; revision increments exactly once.
    assert merged.revision == 8
    assert len(merged.stages) == 34

    # Completed prefix history is preserved exactly.
    for index in range(31):
        assert merged.stages[index].status == "completed"
        assert merged.stages[index].attempts == 1
        assert (
            merged.stages[index].completed_stage_number
            == index + 1
        )
        assert (
            merged.stages[index].last_summary
            == current.stages[index].last_summary
        )

    # Replacement, inserted and shifted stages all start as fresh logical
    # definitions: pending 0/3 with no completion history.
    for index in range(31, 34):
        assert merged.stages[index].status == "pending"
        assert merged.stages[index].attempts == 0
        assert merged.stages[index].max_attempts == 3
        assert merged.stages[index].completed_stage_number is None
        assert merged.stages[index].last_summary is None

    assert merged.stages[31].title == (
        "REQ-WEAPON-001 deterministic public-surface E2E"
    )
    assert merged.stages[32].title == (
        "REQ-WORLD-002 deterministic minimap E2E"
    )
    assert merged.stages[33].title == current.stages[32].title
    assert merged.stages[33].dependencies == ["stage-033"]


def test_non_final_multi_slice_with_unchanged_replacement_criteria() -> None:
    """Recognition is required, not merely permitted.

    Slice 1 keeps the exhausted stage's acceptance criteria while the
    inserted slice differs from the old suffix stage it displaces
    ID-wise. A plain per-stage-ID diff would report an undeclared
    ``acceptance_criteria`` change and block the human's approval; the
    decomposition-aware diff must attribute the delta correctly.
    """

    current = _non_final_plan(
        completed_stages=1,
        suffix_stages=[
            _pristine_suffix_stage(
                3,
                dependencies=["stage-002"],
            ),
        ],
    )

    exhausted = current.stages[1]

    candidate = CurrentStagePlanRevisionCandidate(
        summary="Split the exhausted non-final stage.",
        rationale="Only the objective and verification narrowed.",
        title="Narrower Replacement",
        objective="Implement the narrower replacement.",
        acceptance_criteria=list(
            exhausted.acceptance_criteria
        ),
        verification_commands=["pytest narrowed"],
        continuation_slices=[_slice("Continuation Slice")],
    )

    request = build_current_stage_plan_revision_request(
        current_plan=current,
        requested_by_stage_id="stage-002",
        candidate=candidate,
        request_id="human-revision-same-criteria",
        created_at=datetime.now(UTC),
    )

    assert set(request.change_types) == {
        "stage_structure",
        "verification_commands",
    }

    screening = screen_plan_revision_request(current, request)
    assert screening.decision == "human_review"
    assert set(screening.detected_change_types) == set(
        request.change_types
    )
