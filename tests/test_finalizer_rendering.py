import pytest

from long_agent_orchestrator.autonomous_plan import (
    AutonomousPlanStage,
)
from long_agent_orchestrator.autonomous_state import AutonomousState
from long_agent_orchestrator.finalizer_rendering import (
    FinalizerRenderingError,
    build_recovery_stage_result,
    render_recovery_handoff,
)
from long_agent_orchestrator.finalizer_result import (
    FinalizerResultDocument,
    validate_finalizer_result_document,
)
from long_agent_orchestrator.handoff_docs import (
    REQUIRED_HANDOFF_SECTIONS,
)
from long_agent_orchestrator.verification import (
    VerificationCommandResult,
    VerificationCommandStatus,
    VerificationRunResult,
)


def _state() -> AutonomousState:
    return AutonomousState(
        task_id="task-001",
        repository_path="/tmp/repository",
        task_description="Test flexible rendering",
        base_commit="abc123",
        plan_required=True,
        plan_revision=1,
        plan_stage_count=17,
        completed_plan_stages=15,
        current_plan_stage_id="stage-016",
        current_plan_stage_title="E2E tests with Playwright",
        stage_count=15,
    )


def _plan_stage() -> AutonomousPlanStage:
    return AutonomousPlanStage(
        stage_id="stage-016",
        title="E2E tests with Playwright",
        objective="Add stable browser workflow coverage.",
        dependencies=["stage-015"],
        acceptance_criteria=[
            "The main browser workflow passes."
        ],
        verification_commands=[
            "npx playwright test"
        ],
        status="in_progress",
        attempts=3,
        max_attempts=4,
    )


def _verification(
    *,
    stage_id: str = "stage-016",
    status: VerificationCommandStatus = "timeout",
    passed: bool = False,
) -> VerificationRunResult:
    return VerificationRunResult(
        schema_version=1,
        stage_id=stage_id,
        repository_path="/tmp/repository",
        started_at="2026-07-31T08:00:00+00:00",
        completed_at="2026-07-31T08:05:00+00:00",
        status=status,
        passed=passed,
        commands=(
            VerificationCommandResult(
                command="npx playwright test",
                executed_command="npx playwright test",
                status=status,
                exit_code=0 if passed else 124,
                stdout="4 tests discovered" if passed else "",
                stderr=(
                    ""
                    if passed
                    else "waiting for #loot-ui-root"
                ),
                duration_seconds=300.0,
            ),
        ),
    )


def _finalizer_result(
    *,
    sections: list[dict[str, object]] | None = None,
    current_stage_acceptance_incomplete: bool = True,
    human_request: dict[str, str] | None = None,
) -> FinalizerResultDocument:
    return validate_finalizer_result_document(
        {
            "schema_version": 1,
            "summary": (
                "Playwright coverage exists, but external "
                "verification did not pass."
            ),
            "sections": (
                sections
                if sections is not None
                else [
                    {
                        "target": "completed_work",
                        "title": None,
                        "markdown": (
                            "- Added Playwright configuration.\n"
                            "- Added four E2E tests."
                        ),
                    },
                    {
                        "target": "architecture",
                        "title": None,
                        "markdown": (
                            "`e2e/player-workflow.spec.ts` "
                            "covers the workflow."
                        ),
                    },
                    {
                        "target": "known_issues",
                        "title": "Interaction failure",
                        "markdown": (
                            "The loot UI does not appear "
                            "after pressing F."
                        ),
                    },
                    {
                        "target": "next_actions",
                        "title": None,
                        "markdown": (
                            "Inspect keyboard event handling."
                        ),
                    },
                    {
                        "target": "additional",
                        "title": "Failure analysis",
                        "markdown": (
                            "The development-session claim "
                            "is not authoritative."
                        ),
                    },
                ]
            ),
            "current_stage_acceptance_incomplete": current_stage_acceptance_incomplete,
            "acceptance_gap_reason": (
                "External browser verification did not pass."
                if current_stage_acceptance_incomplete
                else None
            ),
            "human_request": human_request,
        }
    )


def test_required_heading_order_is_preserved() -> None:
    rendered = render_recovery_handoff(
        state=_state(),
        plan_stage=_plan_stage(),
        verification=_verification(),
        finalizer_result=_finalizer_result(),
        updated_at="2026-07-31T08:06:00+00:00",
    )

    positions = [
        rendered.index(f"## {heading}")
        for heading in REQUIRED_HANDOFF_SECTIONS
    ]

    assert positions == sorted(positions)


def test_progress_comes_from_controller_state() -> None:
    rendered = render_recovery_handoff(
        state=_state(),
        plan_stage=_plan_stage(),
        verification=_verification(),
        finalizer_result=_finalizer_result(),
        updated_at="2026-07-31T08:06:00+00:00",
    )

    assert (
        "Persistent plan progress: 15/17 stages completed."
        in rendered
    )
    assert "Recorded plan attempt: 3/4." in rendered


def test_verification_comes_from_external_report() -> None:
    rendered = render_recovery_handoff(
        state=_state(),
        plan_stage=_plan_stage(),
        verification=_verification(),
        finalizer_result=_finalizer_result(),
        updated_at="2026-07-31T08:06:00+00:00",
    )

    assert "- Status: `timeout`" in rendered
    assert "- Passed: `false`" in rendered
    assert "- Exit code: `124`" in rendered
    assert "waiting for #loot-ui-root" in rendered


def test_missing_optional_buckets_use_neutral_fallbacks() -> None:
    rendered = render_recovery_handoff(
        state=_state(),
        plan_stage=_plan_stage(),
        verification=_verification(),
        finalizer_result=_finalizer_result(
            sections=[]
        ),
        updated_at="2026-07-31T08:06:00+00:00",
    )

    assert "Finalizer summary:" in rendered
    assert (
        "No architecture change was identified "
        "by the finalizer."
        in rendered
    )
    assert "External verification did not pass" in rendered
    assert "Continue current-stage development:" in rendered


def test_repeated_section_targets_are_combined_in_order() -> None:
    rendered = render_recovery_handoff(
        state=_state(),
        plan_stage=_plan_stage(),
        verification=_verification(),
        finalizer_result=_finalizer_result(
            sections=[
                {
                    "target": "known_issues",
                    "title": "First",
                    "markdown": "First issue.",
                },
                {
                    "target": "known_issues",
                    "title": "Second",
                    "markdown": "Second issue.",
                },
            ]
        ),
        updated_at="2026-07-31T08:06:00+00:00",
    )

    assert rendered.index("### First") < rendered.index(
        "### Second"
    )


def test_embedded_h1_and_h2_are_downgraded_not_rejected() -> None:
    rendered = render_recovery_handoff(
        state=_state(),
        plan_stage=_plan_stage(),
        verification=_verification(),
        finalizer_result=_finalizer_result(
            sections=[
                {
                    "target": "completed_work",
                    "title": None,
                    "markdown": (
                        "# Main detail\n"
                        "Content.\n"
                        "## Nested detail\n"
                        "More content."
                    ),
                }
            ]
        ),
        updated_at="2026-07-31T08:06:00+00:00",
    )

    assert "### Main detail" in rendered
    assert "### Nested detail" in rendered
    assert "\n# Main detail" not in rendered
    assert "\n## Nested detail" not in rendered


def test_additional_sections_remain_freeform_h2_sections() -> None:
    rendered = render_recovery_handoff(
        state=_state(),
        plan_stage=_plan_stage(),
        verification=_verification(),
        finalizer_result=_finalizer_result(),
        updated_at="2026-07-31T08:06:00+00:00",
    )

    assert "## Failure analysis" in rendered
    assert (
        "The development-session claim "
        "is not authoritative."
        in rendered
    )


def test_failed_verification_cannot_produce_task_complete() -> None:
    result = build_recovery_stage_result(
        stage_number=16,
        plan_stage=_plan_stage(),
        verification=_verification(),
        finalizer_result=_finalizer_result(
            current_stage_acceptance_incomplete=False
        ),
        all_plan_stages_completed=True,
    )

    assert result.outcome == "stage_complete"
    assert result.verification.passed is False


def test_task_complete_requires_all_controller_conditions() -> None:
    result = build_recovery_stage_result(
        stage_number=17,
        plan_stage=_plan_stage(),
        verification=_verification(
            status="passed",
            passed=True,
        ),
        finalizer_result=_finalizer_result(
            current_stage_acceptance_incomplete=False
        ),
        all_plan_stages_completed=True,
    )

    assert result.outcome == "task_complete"
    assert result.verification.passed is True


def test_pending_human_request_prevents_task_complete() -> None:
    result = build_recovery_stage_result(
        stage_number=17,
        plan_stage=_plan_stage(),
        verification=_verification(
            status="passed",
            passed=True,
        ),
        finalizer_result=_finalizer_result(
            current_stage_acceptance_incomplete=False,
            human_request={
                "question": "Keep the fallback?",
                "recommendation": "Keep it for one release.",
                "fallback": "Remove it next stage.",
            },
        ),
        all_plan_stages_completed=True,
    )

    assert result.outcome == "stage_complete"
    assert result.human_request is not None


def test_stage_binding_mismatch_is_rejected() -> None:
    with pytest.raises(
        FinalizerRenderingError,
        match="expected stage-016, got stage-001",
    ):
        render_recovery_handoff(
            state=_state(),
            plan_stage=_plan_stage(),
            verification=_verification(
                stage_id="stage-001"
            ),
            finalizer_result=_finalizer_result(),
            updated_at="2026-07-31T08:06:00+00:00",
        )


def test_rendering_is_deterministic() -> None:
    arguments = {
        "state": _state(),
        "plan_stage": _plan_stage(),
        "verification": _verification(),
        "finalizer_result": _finalizer_result(),
        "updated_at": "2026-07-31T08:06:00+00:00",
    }

    assert render_recovery_handoff(
        **arguments
    ) == render_recovery_handoff(**arguments)



def test_successful_recovery_renders_post_decision_progress() -> None:
    rendered = render_recovery_handoff(
        state=_state(),
        plan_stage=_plan_stage(),
        verification=_verification(
            status="passed",
            passed=True,
        ),
        finalizer_result=_finalizer_result(
            current_stage_acceptance_incomplete=False
        ),
        updated_at="2026-07-31T08:06:00+00:00",
    )

    assert (
        "Persistent plan progress: 16/17 stages completed."
        in rendered
    )
    assert (
        "Persistent plan progress: 15/17 stages completed."
        not in rendered
    )


def test_development_required_keeps_pre_acceptance_progress() -> None:
    rendered = render_recovery_handoff(
        state=_state(),
        plan_stage=_plan_stage(),
        verification=_verification(
            status="passed",
            passed=True,
        ),
        finalizer_result=_finalizer_result(
            current_stage_acceptance_incomplete=True
        ),
        updated_at="2026-07-31T08:06:00+00:00",
    )

    assert (
        "Persistent plan progress: 15/17 stages completed."
        in rendered
    )
    assert (
        "Persistent plan progress: 16/17 stages completed."
        not in rendered
    )
