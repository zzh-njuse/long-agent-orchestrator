"""R1: canonical no-execution admission for PLAN verification definitions.

Every path that makes ``verification_commands`` authoritative must pass
the single command-policy authority first: stage commencement (before
the attempt is committed), initial PLAN acceptance, PLAN-revision
screening, approved-revision application, and repair-plan intent. A
failing definition escalates the existing
``verification_infrastructure_unresolved`` Failure Escalation with a
durable typed ``verification_definition_invalid`` cause and never
executes anything.
"""

from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path

from long_agent_orchestrator.autonomous_plan import (
    AutonomousPlanDocument,
    AutonomousPlanStage,
    load_autonomous_plan,
    save_autonomous_plan,
)
from long_agent_orchestrator.autonomous_plan_runtime import (
    apply_plan_progress,
    prepare_next_plan_stage,
)
from long_agent_orchestrator.autonomous_state import (
    AutonomousState,
    load_autonomous_state,
)
from long_agent_orchestrator.human_input_runtime import (
    HumanResolution,
)
from long_agent_orchestrator.plan_revision import (
    PlanRevisionRequest,
    save_plan_revision_request,
    screen_plan_revision_request,
)
from long_agent_orchestrator.plan_revision_resolution import (
    apply_plan_revision_resolution,
)
from long_agent_orchestrator.stage_result import (
    StageResultDocument,
    VerificationResult,
)
from long_agent_orchestrator.stage_runner import (
    STAGE_COMPLETE_RESULT,
)
from long_agent_orchestrator.verification import (
    verification_result_path,
)
from long_agent_orchestrator.verification_definition_admission import (
    VerificationDefinitionFailureRecord,
    load_verification_definition_failure,
    verification_definition_failure_path,
)

TASK_ID = "definition-admission"
VALID_COMMAND = "uv run pytest -q"

# The fixture family named by the plan: pipe, &&, negation-adjacent
# shell text, and redirection are all statically rejectable; the blank
# command exercises the verifier_contract category.
PREFLIGHT_REJECT_FIXTURES = [
    (
        "pipe",
        "grep -n x docs/agent/DECISIONS.md | tail -1",
        "command_policy",
    ),
    (
        "and-chain",
        "grep a f && grep b f",
        "command_policy",
    ),
    (
        "redirection",
        "grep -n x f > out.txt",
        "command_policy",
    ),
    (
        "blank-command",
        "   ",
        "verifier_contract",
    ),
]


def _stage(
    command: str,
    *,
    stage_id: str = "stage-001",
    dependencies: list[str] | None = None,
) -> AutonomousPlanStage:
    return AutonomousPlanStage.model_validate(
        {
            "stage_id": stage_id,
            "title": f"Stage {stage_id}",
            "objective": "Implement the planned stage.",
            "dependencies": dependencies or [],
            "acceptance_criteria": ["External checks pass."],
            "verification_commands": [command],
        }
    )


def _plan(
    stages: list[AutonomousPlanStage],
    *,
    revision: int = 1,
) -> AutonomousPlanDocument:
    return AutonomousPlanDocument(
        task_id=TASK_ID,
        objective="Admission fixture plan",
        revision=revision,
        stages=stages,
    )


def _state(repository: Path) -> AutonomousState:
    return AutonomousState.model_validate(
        {
            "task_id": TASK_ID,
            "repository_path": str(repository),
            "task_description": "Admission fixture task.",
            "base_commit": "abc123",
            "status": "paused",
            "handoff_ready": True,
            "last_stage_result": "stage_complete",
            "plan_required": True,
            "plan_revision": 1,
            "plan_stage_count": 1,
            "completed_plan_stages": 0,
            "stage_count": 0,
        }
    )


def _task_directory(tmp_path: Path) -> Path:
    task_directory = tmp_path / "task"
    task_directory.mkdir()
    return task_directory


def test_stage_commencement_admits_before_attempt_commit(
    tmp_path: Path,
) -> None:
    """A valid definition commences normally (control case)."""

    repository = tmp_path / "repo"
    repository.mkdir()
    task_directory = _task_directory(tmp_path)
    save_autonomous_plan(
        repository,
        _plan([_stage(VALID_COMMAND)]),
    )

    selected = prepare_next_plan_stage(
        state=_state(repository),
        repository_path=repository,
        task_directory=task_directory,
    )

    assert selected is not None
    assert selected.status == "in_progress"


def test_stage_commencement_rejects_preflight_fixture_family(
    tmp_path: Path,
) -> None:
    """Invalid definitions escalate without consuming the attempt."""

    for name, command, category in PREFLIGHT_REJECT_FIXTURES:
        repository = tmp_path / f"repo-{name}"
        repository.mkdir()
        task_directory = tmp_path / f"task-{name}"
        task_directory.mkdir()
        plan = _plan([_stage(command)])
        save_autonomous_plan(repository, plan)
        state = _state(repository)

        selected = prepare_next_plan_stage(
            state=state,
            repository_path=repository,
            task_directory=task_directory,
        )

        assert selected is None, name
        persisted = load_autonomous_state(task_directory)
        assert persisted.status == "human_required", name
        assert (
            persisted.human_required_reason
            == "verification_infrastructure_unresolved"
        ), name
        # enter_human_required forces last_stage_result to the macro
        # marker; the admission marker survives in the source snapshot.
        assert (
            persisted.human_required_source_last_stage_result
            == "verification_definition_invalid"
        ), name

        record = load_verification_definition_failure(
            task_directory
        )
        assert record is not None, name
        assert record.task_id == TASK_ID, name
        assert record.plan_revision == 1, name
        assert record.stage_id == "stage-001", name
        assert record.source == "plan_admission", name
        assert record.admission_scope == "stage_commencement", name
        assert record.category == category, name
        assert record.reason.strip(), name

        # Zero launch proof: no verification result was produced and
        # the stage never consumed its Development attempt.
        assert not verification_result_path(
            task_directory
        ).exists(), name
        reloaded = load_autonomous_plan(repository)
        assert reloaded.stages[0].status == "pending", name
        assert reloaded.stages[0].attempts == 0, name


def test_bootstrap_acceptance_admits_whole_plan(
    tmp_path: Path,
) -> None:
    """Initial PLAN acceptance rejects any invalid future stage."""

    repository = tmp_path / "repo"
    repository.mkdir()
    task_directory = _task_directory(tmp_path)
    save_autonomous_plan(
        repository,
        _plan(
            [
                _stage(VALID_COMMAND),
                _stage(
                    "grep -n x f | wc -l",
                    stage_id="stage-002",
                    dependencies=["stage-001"],
                ),
            ]
        ),
    )

    state = _state(repository)
    state.current_plan_stage_id = "stage-001"
    from long_agent_orchestrator.verification import (
        VerificationCommandResult,
        VerificationRunResult,
        save_verification_result,
    )

    save_verification_result(
        task_directory,
        VerificationRunResult(
            schema_version=1,
            stage_id="stage-001",
            repository_path=str(repository),
            started_at="2026-08-28T00:00:00+00:00",
            completed_at="2026-08-28T00:00:01+00:00",
            status="passed",
            passed=True,
            commands=(
                VerificationCommandResult(
                    command=VALID_COMMAND,
                    executed_command=VALID_COMMAND,
                    status="passed",
                    exit_code=0,
                    stdout="",
                    stderr="",
                    duration_seconds=1.0,
                ),
            ),
        ),
    )
    stage_document = StageResultDocument(
        schema_version=1,
        stage_number=1,
        outcome="stage_complete",
        summary="Stage completed.",
        verification=VerificationResult(
            passed=True,
            commands=[VALID_COMMAND],
        ),
        human_request=None,
    )

    apply_plan_progress(
        state=state,
        repository_path=repository,
        task_directory=task_directory,
        stage_result=STAGE_COMPLETE_RESULT,
        stage_document=stage_document,
    )

    persisted = load_autonomous_state(task_directory)
    assert persisted.status == "human_required"
    assert (
        persisted.human_required_reason
        == "verification_infrastructure_unresolved"
    )

    record = load_verification_definition_failure(
        task_directory
    )
    assert record is not None
    assert record.stage_id == "stage-002"
    assert record.admission_scope == "bootstrap_acceptance"
    assert record.category == "command_policy"
    # Admission fired before the bootstrap attempt was committed: the
    # stage keeps its pristine runtime shape for the repaired resume.
    reloaded = load_autonomous_plan(repository)
    assert reloaded.stages[0].status == "pending"
    assert reloaded.stages[0].attempts == 0


def _revision_request(
    current: AutonomousPlanDocument,
    *,
    verification_commands: list[str],
) -> PlanRevisionRequest:
    proposed = current.model_copy(deep=True)
    proposed.revision = current.revision + 1
    proposed.stages[0].verification_commands = (
        verification_commands
    )
    return PlanRevisionRequest(
        request_id="revision-001",
        task_id=current.task_id,
        base_revision=current.revision,
        requested_by_stage_id="stage-001",
        created_at=datetime(2026, 8, 28, tzinfo=UTC),
        summary="Fix the verification definition.",
        rationale="The definition is invalid.",
        change_types=["verification_commands"],
        proposed_plan=proposed,
    )


def test_revision_screening_rejects_invalid_definitions(
    tmp_path: Path,
) -> None:
    repository = tmp_path / "repo"
    repository.mkdir()
    current = _plan([_stage(VALID_COMMAND)])

    request = _revision_request(
        current,
        verification_commands=[
            "grep -n x f && echo done"
        ],
    )
    screening = screen_plan_revision_request(
        current,
        request,
        repository_path=repository,
    )
    assert screening.decision == "rejected"
    assert any(
        "fail canonical preflight" in reason
        for reason in screening.reasons
    )

    valid_request = _revision_request(
        current,
        verification_commands=["uv run ruff check ."],
    )
    valid_screening = screen_plan_revision_request(
        current,
        valid_request,
        repository_path=repository,
    )
    assert valid_screening.decision == "human_review"


def test_approved_revision_application_admits_definitions(
    tmp_path: Path,
) -> None:
    """A revision that would apply an invalid definition blocks closed."""

    repository = tmp_path / "repo"
    repository.mkdir()
    task_directory = _task_directory(tmp_path)
    current = _plan([_stage(VALID_COMMAND)])
    save_autonomous_plan(repository, current)
    save_plan_revision_request(
        repository,
        _revision_request(
            current,
            verification_commands=["grep -n x f > out.txt"],
        ),
    )

    state = _state(repository)
    state.status = "waiting_input"
    state.pending_input_type = "plan_revision"

    result = apply_plan_revision_resolution(
        state=state,
        task_directory=task_directory,
        repository_path=repository,
        resolution=HumanResolution(
            schema_version=1,
            task_id=TASK_ID,
            request_id="revision-001",
            question="Approve PLAN revision?",
            recommendation="Review the proposed PLAN.",
            fallback="No automatic fallback.",
            resolution="approve",
            source="human",
            resolved_at="2026-08-28T09:00:00+00:00",
            input_type="plan_revision",
        ),
    )

    assert result.action == "blocked"
    persisted = load_autonomous_state(task_directory)
    assert persisted.status == "blocked"
    assert (
        persisted.failure_kind
        == "plan_revision_resolution_invalid"
    )
    # The authoritative PLAN is unchanged.
    assert load_autonomous_plan(repository) == current


def test_record_schema_round_trip(tmp_path: Path) -> None:
    record = VerificationDefinitionFailureRecord(
        task_id=TASK_ID,
        plan_revision=3,
        stage_id="stage-002",
        source="plan_admission",
        admission_scope="revision_screening",
        category="command_policy",
        reason="Shell operators are not allowed",
        command_index=1,
        command="grep a f | wc -l",
        detected_at="2026-08-28T00:00:00+00:00",
        evidence_reference="verification-definition-failure.json",
    )
    from long_agent_orchestrator.verification_definition_admission import (
        save_verification_definition_failure,
    )

    save_verification_definition_failure(
        tmp_path,
        record,
    )
    assert (
        load_verification_definition_failure(tmp_path)
        == record
    )
    assert verification_definition_failure_path(
        tmp_path
    ).name == "verification-definition-failure.json"
