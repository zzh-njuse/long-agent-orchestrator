import json
from datetime import UTC, datetime
from pathlib import Path

from long_agent_orchestrator.autonomous_plan import (
    AutonomousPlanDocument,
    AutonomousPlanStage,
    load_autonomous_plan,
    save_autonomous_plan,
)
from long_agent_orchestrator.autonomous_state import (
    AutonomousState,
    load_autonomous_state,
)
from long_agent_orchestrator.human_input import (
    load_pending_human_input,
)
from long_agent_orchestrator.plan_revision import (
    PlanRevisionRequest,
    plan_revision_request_path,
    save_plan_revision_request,
)
from long_agent_orchestrator.plan_revision_runtime import (
    process_plan_revision_request,
)


def _current_plan() -> AutonomousPlanDocument:
    return AutonomousPlanDocument(
        task_id="task-1",
        objective="Complete the original task.",
        revision=1,
        stages=[
            AutonomousPlanStage(
                stage_id="stage-001",
                title="Implementation",
                objective="Implement the original behavior.",
                acceptance_criteria=["Original behavior works."],
                verification_commands=["pytest -q"],
                status="completed",
                attempts=1,
                completed_stage_number=1,
                last_summary="Original stage completed.",
            )
        ],
    )


def _request(
    *,
    request_id: str = "revision-001",
    change_types: list[str] | None = None,
    proposed_objective: str = "Complete the revised task.",
) -> PlanRevisionRequest:
    current = _current_plan()
    proposed = current.model_copy(deep=True)
    proposed.revision = 2
    proposed.objective = proposed_objective

    for stage in proposed.stages:
        stage.status = "pending"
        stage.attempts = 0
        stage.completed_stage_number = None
        stage.last_summary = None

    return PlanRevisionRequest(
        request_id=request_id,
        task_id="task-1",
        base_revision=1,
        requested_by_stage_id="stage-001",
        created_at=datetime(2026, 7, 29, tzinfo=UTC),
        summary="Revise the PLAN objective.",
        rationale="The original objective no longer matches the work.",
        change_types=change_types or ["objective"],
        proposed_plan=proposed,
    )


def _state(repository_path: Path) -> AutonomousState:
    return AutonomousState(
        task_id="task-1",
        repository_path=str(repository_path),
        task_description="Test PLAN revision runtime.",
        base_commit="abc123",
        status="paused",
        handoff_ready=True,
        stage_count=1,
        plan_required=True,
        plan_revision=1,
    )


def _setup(tmp_path: Path) -> tuple[Path, Path, AutonomousState]:
    repository_path = tmp_path / "repo"
    task_directory = tmp_path / "state"
    repository_path.mkdir()
    task_directory.mkdir()

    save_autonomous_plan(repository_path, _current_plan())
    return repository_path, task_directory, _state(repository_path)


def test_missing_request_is_noop(tmp_path: Path) -> None:
    repository_path, task_directory, state = _setup(tmp_path)

    result = process_plan_revision_request(
        state=state,
        task_directory=task_directory,
        repository_path=repository_path,
    )

    assert result.action == "none"
    assert load_pending_human_input(task_directory) is None


def test_human_review_creates_no_deadline_pending(
    tmp_path: Path,
) -> None:
    repository_path, task_directory, state = _setup(tmp_path)
    request = _request()
    save_plan_revision_request(repository_path, request)

    result = process_plan_revision_request(
        state=state,
        task_directory=task_directory,
        repository_path=repository_path,
    )

    pending = load_pending_human_input(task_directory)
    saved_state = load_autonomous_state(task_directory)

    assert result.action == "human_review"
    assert pending is not None
    assert pending.request_id == request.request_id
    assert pending.input_type == "plan_revision"
    assert pending.deadline is None

    assert saved_state is not None
    assert saved_state.status == "waiting_input"
    assert saved_state.pending_input_type == "plan_revision"
    assert saved_state.last_stage_result == "plan_revision_pending_input"

    assert plan_revision_request_path(repository_path).is_file()
    assert load_autonomous_plan(repository_path) == _current_plan()


def test_human_review_creation_is_idempotent(
    tmp_path: Path,
) -> None:
    repository_path, task_directory, state = _setup(tmp_path)
    request = _request()
    save_plan_revision_request(repository_path, request)

    first = process_plan_revision_request(
        state=state,
        task_directory=task_directory,
        repository_path=repository_path,
    )
    second = process_plan_revision_request(
        state=state,
        task_directory=task_directory,
        repository_path=repository_path,
    )

    assert first.action == "human_review"
    assert second.action == "human_review"
    assert first.pending == second.pending


def test_rejected_request_is_cleared_and_does_not_wait(
    tmp_path: Path,
) -> None:
    repository_path, task_directory, state = _setup(tmp_path)

    request = _request(
        change_types=["acceptance_criteria"],
    )
    save_plan_revision_request(repository_path, request)

    result = process_plan_revision_request(
        state=state,
        task_directory=task_directory,
        repository_path=repository_path,
    )

    assert result.action == "rejected"
    assert not plan_revision_request_path(repository_path).exists()
    assert load_pending_human_input(task_directory) is None
    assert state.status == "paused"
    assert "rejected" in (state.last_plan_error or "")


def test_invalid_json_blocks_and_preserves_request(
    tmp_path: Path,
) -> None:
    repository_path, task_directory, state = _setup(tmp_path)

    path = plan_revision_request_path(repository_path)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("{invalid", encoding="utf-8")

    result = process_plan_revision_request(
        state=state,
        task_directory=task_directory,
        repository_path=repository_path,
    )

    assert result.action == "blocked"
    assert state.status == "blocked"
    assert state.failure_kind == "plan_revision_invalid"
    assert path.is_file()


def test_stage_human_request_conflict_blocks(
    tmp_path: Path,
) -> None:
    repository_path, task_directory, state = _setup(tmp_path)
    save_plan_revision_request(repository_path, _request())

    result = process_plan_revision_request(
        state=state,
        task_directory=task_directory,
        repository_path=repository_path,
        has_stage_human_request=True,
    )

    assert result.action == "blocked"
    assert state.status == "blocked"
    assert "cannot submit both" in (state.last_plan_error or "")
    assert plan_revision_request_path(repository_path).is_file()


def test_runtime_plan_revision_does_not_change_authoritative_plan(
    tmp_path: Path,
) -> None:
    repository_path, task_directory, state = _setup(tmp_path)
    before = json.loads(
        (
            repository_path / "docs" / "agent" / "PLAN.json"
        ).read_text(encoding="utf-8")
    )
    save_plan_revision_request(repository_path, _request())

    process_plan_revision_request(
        state=state,
        task_directory=task_directory,
        repository_path=repository_path,
    )

    after = json.loads(
        (
            repository_path / "docs" / "agent" / "PLAN.json"
        ).read_text(encoding="utf-8")
    )

    assert after == before
