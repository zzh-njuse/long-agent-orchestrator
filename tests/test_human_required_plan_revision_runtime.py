from datetime import UTC, datetime
from pathlib import Path

import pytest

import long_agent_orchestrator.human_required_plan_revision_runtime as runtime_module
from long_agent_orchestrator.autonomous_plan import (
    AutonomousPlanDocument,
    AutonomousPlanStage,
    load_autonomous_plan,
    save_autonomous_plan,
)
from long_agent_orchestrator.autonomous_state import (
    AutonomousState,
    load_autonomous_state,
    save_autonomous_state,
)
from long_agent_orchestrator.human_input import (
    PendingHumanInput,
    load_pending_human_input,
    save_pending_human_input,
)
from long_agent_orchestrator.human_required_plan_revision_runtime import (
    HumanRequiredPlanRevisionPublicationError,
    publish_human_required_plan_revision_request,
)
from long_agent_orchestrator.plan_revision import (
    CurrentStagePlanRevisionCandidate,
    PlanRevisionRequest,
    build_current_stage_plan_revision_request,
    load_plan_revision_request,
    plan_revision_request_path,
    save_plan_revision_request,
)


def _plan() -> AutonomousPlanDocument:
    return AutonomousPlanDocument(
        task_id="task-1",
        objective="Complete the task.",
        revision=1,
        stages=[
            AutonomousPlanStage(
                stage_id="stage-001",
                title="Foundation",
                objective="Complete foundation.",
                acceptance_criteria=[
                    "Foundation passes.",
                ],
                verification_commands=[
                    "pytest foundation",
                ],
                status="completed",
                attempts=1,
                completed_stage_number=1,
                last_summary="Done.",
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
                    "Third Development attempt failed."
                ),
            ),
            AutonomousPlanStage(
                stage_id="stage-003",
                title="Final validation",
                objective="Validate final behavior.",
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


def _state(
    repository: Path,
) -> AutonomousState:
    return AutonomousState(
        task_id="task-1",
        repository_path=str(repository),
        task_description="Test task.",
        base_commit="deadbeef",
        status="human_required",
        plan_required=True,
        plan_revision=1,
        plan_stage_count=3,
        completed_plan_stages=1,
        current_plan_stage_id="stage-002",
        current_plan_stage_title=(
            "Old integration repair"
        ),
        stage_count=1,
        handoff_ready=False,
        last_stage_result="human_required",
        human_required_reason=(
            "development_blocked"
        ),
        human_required_detail=(
            "Stage stage-002 exhausted its "
            "Development attempt budget: 3/3."
        ),
        stage_attempt_retry_pending=False,
        active_call=False,
    )


def _candidate(
    *,
    title: str = (
        "E2E Navigation Reliability Repair"
    ),
) -> CurrentStagePlanRevisionCandidate:
    return CurrentStagePlanRevisionCandidate(
        summary=(
            "Replace the exhausted integration repair "
            "with bounded E2E navigation repair."
        ),
        rationale=(
            "Human diagnosis identified an "
            "open-loop E2E navigation flaw."
        ),
        title=title,
        objective=(
            "Repair E2E navigation reliability "
            "without broadening product scope."
        ),
        acceptance_criteria=[
            "Navigation E2E tests are stable.",
            "The repair remains bounded.",
        ],
        verification_commands=[
            "npm run typecheck",
            "npm run test:e2e -- --workers=1",
        ],
    )


def _request(
    plan: AutonomousPlanDocument,
    *,
    request_id: str = "human-revision-001",
    title: str = (
        "E2E Navigation Reliability Repair"
    ),
) -> PlanRevisionRequest:
    return build_current_stage_plan_revision_request(
        current_plan=plan,
        requested_by_stage_id="stage-002",
        candidate=_candidate(
            title=title
        ),
        request_id=request_id,
        created_at=datetime(
            2026,
            8,
            8,
            12,
            0,
            tzinfo=UTC,
        ),
    )


def _setup(
    tmp_path: Path,
) -> tuple[
    Path,
    Path,
    AutonomousState,
    AutonomousPlanDocument,
    PlanRevisionRequest,
]:
    repository = tmp_path / "repo"
    task_directory = tmp_path / "task"

    repository.mkdir()
    task_directory.mkdir()

    plan = _plan()
    save_autonomous_plan(
        repository,
        plan,
    )

    state = _state(
        repository
    )
    save_autonomous_state(
        state,
        task_directory,
    )

    request = _request(
        plan
    )

    return (
        repository,
        task_directory,
        state,
        plan,
        request,
    )


def test_publish_enters_human_review_without_applying_plan(
    tmp_path: Path,
) -> None:
    (
        repository,
        task_directory,
        state,
        original_plan,
        request,
    ) = _setup(tmp_path)

    result = (
        publish_human_required_plan_revision_request(
            state=state,
            task_directory=task_directory,
            repository_path=repository,
            request=request,
        )
    )

    assert result.action == "human_review"
    assert result.request == request
    assert result.pending is not None

    assert state.status == "waiting_input"
    assert state.pending_input_type == (
        "plan_revision"
    )
    assert state.last_stage_result == (
        "plan_revision_pending_input"
    )

    saved_state = load_autonomous_state(
        task_directory
    )
    assert saved_state is not None
    assert saved_state.status == "waiting_input"
    assert saved_state.pending_input_type == (
        "plan_revision"
    )

    pending = load_pending_human_input(
        task_directory
    )
    assert pending is not None
    assert pending.request_id == (
        request.request_id
    )
    assert pending.input_type == "plan_revision"

    # Publication never approves or applies the proposal.
    assert load_autonomous_plan(
        repository
    ) == original_plan
    assert load_plan_revision_request(
        repository
    ) == request


def test_publication_does_not_create_attempt_four(
    tmp_path: Path,
) -> None:
    (
        repository,
        task_directory,
        state,
        _original_plan,
        request,
    ) = _setup(tmp_path)

    publish_human_required_plan_revision_request(
        state=state,
        task_directory=task_directory,
        repository_path=repository,
        request=request,
    )

    authoritative = load_autonomous_plan(
        repository
    )

    exhausted = authoritative.stages[1]
    assert exhausted.status == "in_progress"
    assert exhausted.attempts == 3
    assert exhausted.max_attempts == 3


def test_different_existing_request_is_not_overwritten(
    tmp_path: Path,
) -> None:
    (
        repository,
        task_directory,
        state,
        plan,
        request,
    ) = _setup(tmp_path)

    existing = _request(
        plan,
        request_id="different-request",
        title="Different bounded repair",
    )
    save_plan_revision_request(
        repository,
        existing,
    )

    with pytest.raises(
        HumanRequiredPlanRevisionPublicationError,
        match="refusing to overwrite",
    ):
        publish_human_required_plan_revision_request(
            state=state,
            task_directory=task_directory,
            repository_path=repository,
            request=request,
        )

    assert load_plan_revision_request(
        repository
    ) == existing
    assert load_pending_human_input(
        task_directory
    ) is None
    assert state.status == "human_required"


def test_identical_persisted_request_is_replay_safe(
    tmp_path: Path,
) -> None:
    (
        repository,
        task_directory,
        state,
        _plan,
        request,
    ) = _setup(tmp_path)

    # Simulate a crash after atomic request persistence but before the
    # Controller processed it into waiting_input.
    save_plan_revision_request(
        repository,
        request,
    )

    result = (
        publish_human_required_plan_revision_request(
            state=state,
            task_directory=task_directory,
            repository_path=repository,
            request=request,
        )
    )

    assert result.action == "human_review"
    assert state.status == "waiting_input"

    pending = load_pending_human_input(
        task_directory
    )
    assert pending is not None
    assert pending.request_id == request.request_id


def test_matching_pending_artifact_is_replay_safe(
    tmp_path: Path,
) -> None:
    (
        repository,
        task_directory,
        state,
        _plan,
        request,
    ) = _setup(tmp_path)

    save_plan_revision_request(
        repository,
        request,
    )

    save_pending_human_input(
        PendingHumanInput(
            schema_version=1,
            request_id=request.request_id,
            task_id=state.task_id,
            question="Approve revision?",
            recommendation="Review it.",
            fallback="No automatic fallback.",
            created_at=(
                "2026-08-08T12:00:00+00:00"
            ),
            deadline=None,
            stage_number=state.stage_count,
            input_type="plan_revision",
        ),
        task_directory,
    )

    result = (
        publish_human_required_plan_revision_request(
            state=state,
            task_directory=task_directory,
            repository_path=repository,
            request=request,
        )
    )

    assert result.action == "human_review"
    assert state.status == "waiting_input"
    assert state.pending_input_type == (
        "plan_revision"
    )


def test_unrelated_pending_input_fails_before_request_write(
    tmp_path: Path,
) -> None:
    (
        repository,
        task_directory,
        state,
        _plan,
        request,
    ) = _setup(tmp_path)

    save_pending_human_input(
        PendingHumanInput(
            schema_version=1,
            request_id="other-request",
            task_id=state.task_id,
            question="Other question?",
            recommendation="Other recommendation.",
            fallback="Other fallback.",
            created_at=(
                "2026-08-08T12:00:00+00:00"
            ),
            deadline=None,
            stage_number=state.stage_count,
            input_type="stage_decision",
        ),
        task_directory,
    )

    with pytest.raises(
        HumanRequiredPlanRevisionPublicationError,
        match="another human input",
    ):
        publish_human_required_plan_revision_request(
            state=state,
            task_directory=task_directory,
            repository_path=repository,
            request=request,
        )

    assert not plan_revision_request_path(
        repository
    ).exists()
    assert state.status == "human_required"


@pytest.mark.parametrize(
    (
        "status",
        "reason",
    ),
    [
        (
            "paused",
            "development_blocked",
        ),
        (
            "human_required",
            "repair_limit_reached",
        ),
    ],
)
def test_invalid_macro_state_fails_before_write(
    tmp_path: Path,
    status: str,
    reason: str,
) -> None:
    (
        repository,
        task_directory,
        state,
        _plan,
        request,
    ) = _setup(tmp_path)

    state.status = status  # type: ignore[assignment]
    state.human_required_reason = reason  # type: ignore[assignment]

    with pytest.raises(
        HumanRequiredPlanRevisionPublicationError
    ):
        publish_human_required_plan_revision_request(
            state=state,
            task_directory=task_directory,
            repository_path=repository,
            request=request,
        )

    assert not plan_revision_request_path(
        repository
    ).exists()
    assert load_pending_human_input(
        task_directory
    ) is None


def test_request_must_target_exact_current_stage(
    tmp_path: Path,
) -> None:
    (
        repository,
        task_directory,
        state,
        plan,
        _request_value,
    ) = _setup(tmp_path)

    other = plan.model_copy(
        deep=True
    )
    other.stages[2].status = "in_progress"
    other.stages[2].attempts = 3

    request = (
        build_current_stage_plan_revision_request(
            current_plan=other,
            requested_by_stage_id="stage-003",
            candidate=_candidate(),
            request_id="wrong-stage-request",
            created_at=datetime.now(UTC),
        )
    )

    with pytest.raises(
        HumanRequiredPlanRevisionPublicationError,
        match="current exhausted",
    ):
        publish_human_required_plan_revision_request(
            state=state,
            task_directory=task_directory,
            repository_path=repository,
            request=request,
        )

    assert not plan_revision_request_path(
        repository
    ).exists()


def test_requirement_authority_failure_precedes_write(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    (
        repository,
        task_directory,
        state,
        _plan,
        request,
    ) = _setup(tmp_path)

    def fail_authority(
        _state: AutonomousState,
        _task_directory: Path,
        *,
        repository_path: Path,
    ) -> AutonomousState:
        assert repository_path == repository

        failed = _state.model_copy(
            deep=True
        )
        failed.status = "human_required"
        failed.human_required_reason = (
            "requirement_revision_required"
        )
        failed.human_required_detail = (
            "synthetic requirement source drift"
        )
        failed.last_stage_result = (
            "human_required"
        )
        failed.handoff_ready = False
        return failed

    monkeypatch.setattr(
        runtime_module,
        "enforce_requirement_source_authority",
        fail_authority,
    )

    result = (
        publish_human_required_plan_revision_request(
            state=state,
            task_directory=task_directory,
            repository_path=repository,
            request=request,
        )
    )

    assert result.action == "blocked"

    # The live state must reflect the durable Controller authority result,
    # rather than remaining development_blocked after post-planning drift.
    assert state.status == "human_required"
    assert state.human_required_reason == (
        "requirement_revision_required"
    )
    assert state.human_required_detail == (
        "synthetic requirement source drift"
    )

    assert not plan_revision_request_path(
        repository
    ).exists()
    assert load_pending_human_input(
        task_directory
    ) is None
