from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace
from typing import Any, cast

import pytest

import long_agent_orchestrator.human_required_plan_revision_planning as planning_module
from long_agent_orchestrator.autonomous_invocation import (
    AutonomousInvocationService,
)
from long_agent_orchestrator.autonomous_plan import (
    AutonomousPlanDocument,
    AutonomousPlanStage,
    load_autonomous_plan,
    save_autonomous_plan,
)
from long_agent_orchestrator.autonomous_runtime import (
    AutonomousInvocationContext,
)
from long_agent_orchestrator.autonomous_state import (
    AutonomousState,
)
from long_agent_orchestrator.human_input import (
    PendingHumanInput,
    load_pending_human_input,
    save_pending_human_input,
)
from long_agent_orchestrator.human_required_plan_revision_planning import (
    HumanRequiredPlanRevisionContextError,
    HumanRequiredPlanRevisionInvocationError,
    HumanRequiredPlanRevisionPlanningService,
    HumanRequiredPlanRevisionProtocolError,
)
from long_agent_orchestrator.plan_revision import (
    CurrentStagePlanRevisionCandidate,
    build_current_stage_plan_revision_request,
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
    )


def _candidate_payload() -> dict[str, object]:
    return {
        "summary": (
            "Replace the exhausted integration "
            "repair with bounded navigation repair."
        ),
        "rationale": (
            "Human diagnosis identified an "
            "open-loop E2E navigation flaw."
        ),
        "title": (
            "E2E Navigation Reliability Repair"
        ),
        "objective": (
            "Repair E2E navigation reliability "
            "without broadening product scope."
        ),
        "acceptance_criteria": [
            "Navigation E2E tests are stable.",
            "The repair remains bounded.",
        ],
        "verification_commands": [
            "npm run typecheck",
            "npm run test:e2e -- --workers=1",
        ],
    }


class _FakeInvocation:
    def __init__(
        self,
        *,
        runtime: AutonomousInvocationContext,
        structured_output: (
            dict[str, object] | None
        ),
        success: bool = True,
    ) -> None:
        self.runtime = runtime
        self.structured_output = (
            structured_output
        )
        self.success = success
        self.calls: list[
            dict[str, Any]
        ] = []

    def run(
        self,
        **kwargs: Any,
    ) -> object:
        self.calls.append(
            dict(kwargs)
        )

        result = SimpleNamespace(
            success=self.success,
            structured_output=(
                self.structured_output
            ),
            terminal_reason=(
                None
                if self.success
                else "api_error"
            ),
            failure_kind=(
                None
                if self.success
                else "api_error"
            ),
        )

        return SimpleNamespace(
            state=kwargs["state"],
            outcome=SimpleNamespace(
                result=result
            ),
        )


def _setup(
    tmp_path: Path,
    *,
    structured_output: (
        dict[str, object] | None
    ) = None,
    success: bool = True,
) -> tuple[
    Path,
    Path,
    AutonomousState,
    HumanRequiredPlanRevisionPlanningService,
    _FakeInvocation,
]:
    repository = tmp_path / "repo"
    task_directory = tmp_path / "task"

    repository.mkdir()
    task_directory.mkdir()

    (repository / "docs" / "agent").mkdir(
        parents=True
    )
    (
        repository
        / "docs"
        / "agent"
        / "TASK.md"
    ).write_text(
        "# Task\n",
        encoding="utf-8",
    )

    save_autonomous_plan(
        repository,
        _plan(),
    )

    state = _state(
        repository
    )

    fake = _FakeInvocation(
        runtime=(
            AutonomousInvocationContext(
                task_directory=task_directory,
                repository_path=repository,
                claude_executable="fake-claude",
            )
        ),
        structured_output=(
            _candidate_payload()
            if structured_output is None
            else structured_output
        ),
        success=success,
    )

    service = (
        HumanRequiredPlanRevisionPlanningService(
            invocation=cast(
                AutonomousInvocationService,
                fake,
            ),
            request_id_factory=(
                lambda: "human-revision-001"
            ),
            utc_now=(
                lambda: datetime(
                    2026,
                    8,
                    8,
                    12,
                    0,
                    tzinfo=UTC,
                )
            ),
        )
    )

    return (
        repository,
        task_directory,
        state,
        service,
        fake,
    )


def test_success_is_read_only_proposal_only(
    tmp_path: Path,
) -> None:
    (
        repository,
        task_directory,
        state,
        service,
        fake,
    ) = _setup(tmp_path)

    before_plan = load_autonomous_plan(
        repository
    )

    result = service.run(
        state=state,
        diagnosis=(
            "The previous E2E harness used "
            "open-loop wall-clock navigation."
        ),
        max_turns=7,
    )

    assert len(fake.calls) == 1
    call = fake.calls[0]

    assert call["call_kind"] == (
        "human_required_plan_revision_planning"
    )
    assert call["resume_session_id"] is None
    assert call["permission_mode"] == "default"
    assert call["allowed_tools"] == (
        "Read",
        "Glob",
        "Grep",
    )
    assert call["available_tools"] == (
        "Read",
        "Glob",
        "Grep",
    )
    assert call["include_environment_capabilities"] is False

    assert result.state is state
    assert state.status == "human_required"
    assert state.human_required_reason == (
        "development_blocked"
    )

    assert result.request.request_id == (
        "human-revision-001"
    )
    assert result.request.base_revision == 1
    assert result.request.proposed_plan.revision == 2
    assert (
        result.request.requested_by_stage_id
        == "stage-002"
    )

    revised = (
        result.request.proposed_plan.stages[1]
    )
    assert revised.title == (
        "E2E Navigation Reliability Repair"
    )
    assert revised.status == "pending"
    assert revised.attempts == 0

    # Planning service does not publish or apply anything.
    assert not plan_revision_request_path(
        repository
    ).exists()
    assert load_pending_human_input(
        task_directory
    ) is None
    assert load_autonomous_plan(
        repository
    ) == before_plan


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
def test_ineligible_macro_state_rejected_before_model(
    tmp_path: Path,
    status: str,
    reason: str,
) -> None:
    (
        _repository,
        _task_directory,
        state,
        service,
        fake,
    ) = _setup(tmp_path)

    state.status = status  # type: ignore[assignment]
    state.human_required_reason = reason  # type: ignore[assignment]

    with pytest.raises(
        HumanRequiredPlanRevisionContextError
    ):
        service.run(
            state=state,
            diagnosis="Human diagnosis.",
            max_turns=4,
        )

    assert fake.calls == []


def test_blank_diagnosis_rejected_before_model(
    tmp_path: Path,
) -> None:
    (
        _repository,
        _task_directory,
        state,
        service,
        fake,
    ) = _setup(tmp_path)

    with pytest.raises(
        HumanRequiredPlanRevisionContextError,
        match="diagnosis",
    ):
        service.run(
            state=state,
            diagnosis="   ",
            max_turns=4,
        )

    assert fake.calls == []


def test_unexhausted_stage_rejected_before_model(
    tmp_path: Path,
) -> None:
    (
        repository,
        _task_directory,
        state,
        service,
        fake,
    ) = _setup(tmp_path)

    plan = load_autonomous_plan(
        repository
    )
    plan.stages[1].attempts = 2
    save_autonomous_plan(
        repository,
        plan,
    )

    with pytest.raises(
        HumanRequiredPlanRevisionContextError,
        match="exhausted",
    ):
        service.run(
            state=state,
            diagnosis="Human diagnosis.",
            max_turns=4,
        )

    assert fake.calls == []


def test_existing_pending_input_rejected_before_model(
    tmp_path: Path,
) -> None:
    (
        _repository,
        task_directory,
        state,
        service,
        fake,
    ) = _setup(tmp_path)

    save_pending_human_input(
        PendingHumanInput(
            schema_version=1,
            request_id="other-request",
            task_id="task-1",
            question="Question?",
            recommendation="Recommendation.",
            fallback="Fallback.",
            created_at=(
                "2026-08-08T12:00:00+00:00"
            ),
            deadline=None,
            stage_number=1,
            input_type="stage_decision",
        ),
        task_directory,
    )

    with pytest.raises(
        HumanRequiredPlanRevisionContextError,
        match="already pending",
    ):
        service.run(
            state=state,
            diagnosis="Human diagnosis.",
            max_turns=4,
        )

    assert fake.calls == []


def test_existing_revision_request_rejected_before_model(
    tmp_path: Path,
) -> None:
    (
        repository,
        _task_directory,
        state,
        service,
        fake,
    ) = _setup(tmp_path)

    current = load_autonomous_plan(
        repository
    )

    request = (
        build_current_stage_plan_revision_request(
            current_plan=current,
            requested_by_stage_id="stage-002",
            candidate=(
                CurrentStagePlanRevisionCandidate
                .model_validate(
                    _candidate_payload()
                )
            ),
            request_id="existing-request",
            created_at=datetime.now(UTC),
        )
    )

    save_plan_revision_request(
        repository,
        request,
    )

    with pytest.raises(
        HumanRequiredPlanRevisionContextError,
        match="unresolved",
    ):
        service.run(
            state=state,
            diagnosis="Human diagnosis.",
            max_turns=4,
        )

    assert fake.calls == []


def test_requirement_authority_failure_precedes_model(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    (
        _repository,
        _task_directory,
        state,
        service,
        fake,
    ) = _setup(tmp_path)

    def fail_authority(
        **_kwargs: object,
    ) -> None:
        raise RuntimeError(
            "synthetic requirement authority failure"
        )

    monkeypatch.setattr(
        planning_module,
        "assert_active_requirement_sources_unchanged",
        fail_authority,
    )

    with pytest.raises(
        RuntimeError,
        match="requirement authority",
    ):
        service.run(
            state=state,
            diagnosis="Human diagnosis.",
            max_turns=4,
        )

    assert fake.calls == []


def test_model_failure_is_not_a_plan_revision(
    tmp_path: Path,
) -> None:
    (
        repository,
        task_directory,
        state,
        service,
        _fake,
    ) = _setup(
        tmp_path,
        success=False,
    )

    with pytest.raises(
        HumanRequiredPlanRevisionInvocationError
    ):
        service.run(
            state=state,
            diagnosis="Human diagnosis.",
            max_turns=4,
        )

    assert not plan_revision_request_path(
        repository
    ).exists()
    assert load_pending_human_input(
        task_directory
    ) is None


def test_invalid_structured_output_is_protocol_error(
    tmp_path: Path,
) -> None:
    (
        repository,
        task_directory,
        state,
        service,
        _fake,
    ) = _setup(
        tmp_path,
        structured_output={
            "title": "Incomplete",
        },
    )

    with pytest.raises(
        HumanRequiredPlanRevisionProtocolError
    ):
        service.run(
            state=state,
            diagnosis="Human diagnosis.",
            max_turns=4,
        )

    assert not plan_revision_request_path(
        repository
    ).exists()
    assert load_pending_human_input(
        task_directory
    ) is None


# ══════════════════════════════════════════════════════════════════
# Bounded slice protocol availability guidance
# ══════════════════════════════════════════════════════════════════


def _prompt(
    plan: AutonomousPlanDocument,
    *,
    repository: Path,
) -> str:
    from long_agent_orchestrator.human_required_plan_revision_planning import (
        build_human_required_plan_revision_prompt,
    )

    state = _state(repository)
    state.plan_stage_count = len(plan.stages)

    current_stage = plan.stages[1]

    return build_human_required_plan_revision_prompt(
        state=state,
        current_plan=plan,
        current_stage=current_stage,
        diagnosis="Split the remaining work.",
    )


def test_prompt_allows_multi_slice_over_pristine_suffix(
    tmp_path: Path,
) -> None:
    # stage-003 is pristine pending work after the exhausted stage-002.
    prompt = _prompt(_plan(), repository=tmp_path)

    assert "Multi-slice decomposition IS available here" in prompt
    assert "pristine pending" in prompt


def test_prompt_blocks_multi_slice_over_started_suffix(
    tmp_path: Path,
) -> None:
    plan = _plan()
    plan.stages[2].attempts = 1

    prompt = _prompt(plan, repository=tmp_path)

    assert "Multi-slice decomposition is NOT available here" in prompt
    assert "attempts=1" in prompt


def test_prompt_allows_multi_slice_on_final_exhausted_stage(
    tmp_path: Path,
) -> None:
    plan = _plan()
    plan.stages.pop()

    prompt = _prompt(plan, repository=tmp_path)

    assert "Multi-slice decomposition IS available here" in prompt
    assert "final PLAN stage" in prompt
