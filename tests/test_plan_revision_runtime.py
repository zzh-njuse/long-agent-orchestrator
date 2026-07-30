import inspect
import json
from datetime import UTC, datetime
from pathlib import Path

import long_agent_orchestrator.cli as cli_module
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
from long_agent_orchestrator.cli import (
    _process_post_stage_human_requests,
)
from long_agent_orchestrator.human_input import (
    load_pending_human_input,
)
from long_agent_orchestrator.human_input_runtime import (
    HumanResolution,
    load_human_resolution,
    save_human_resolution,
)
from long_agent_orchestrator.plan_revision import (
    PlanRevisionRequest,
    plan_revision_request_path,
    save_plan_revision_request,
)
from long_agent_orchestrator.plan_revision_audit import (
    PlanRevisionAuditRecord,
    load_plan_revision_audit,
    plan_revision_audit_directory,
    save_plan_revision_audit,
)
from long_agent_orchestrator.plan_revision_resolution import (
    apply_plan_revision_resolution,
    parse_plan_revision_decision,
)
from long_agent_orchestrator.plan_revision_runtime import (
    process_plan_revision_request,
)
from long_agent_orchestrator.stage_result import HumanRequest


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
        (repository_path / "docs" / "agent" / "PLAN.json").read_text(encoding="utf-8")
    )
    save_plan_revision_request(repository_path, _request())

    process_plan_revision_request(
        state=state,
        task_directory=task_directory,
        repository_path=repository_path,
    )

    after = json.loads(
        (repository_path / "docs" / "agent" / "PLAN.json").read_text(encoding="utf-8")
    )

    assert after == before


def _resolution(
    *,
    request_id: str = "revision-001",
    message: str = "approve",
    source: str = "human",
) -> HumanResolution:
    return HumanResolution(
        schema_version=1,
        task_id="task-1",
        request_id=request_id,
        question="Approve PLAN revision?",
        recommendation="Review the proposed PLAN.",
        fallback="No automatic fallback.",
        resolution=message,
        source=source,
        resolved_at="2026-07-29T09:00:00+00:00",
        input_type="plan_revision",
    )


def test_plan_revision_decision_parser_is_conservative() -> None:
    assert parse_plan_revision_decision("approve") == "approve"
    assert parse_plan_revision_decision("批准") == "approve"
    assert parse_plan_revision_decision("reject") == "reject"
    assert parse_plan_revision_decision("拒绝") == "reject"

    # Extra/ambiguous text must never accidentally approve.
    assert parse_plan_revision_decision("approve after changes") == "revise"
    assert parse_plan_revision_decision("Please change stage 2") == "revise"


def test_approve_applies_revision_and_preserves_unchanged_runtime(
    tmp_path: Path,
) -> None:
    repository_path, task_directory, state = _setup(tmp_path)
    save_plan_revision_request(repository_path, _request())

    result = apply_plan_revision_resolution(
        state=state,
        task_directory=task_directory,
        repository_path=repository_path,
        resolution=_resolution(),
    )

    applied = load_autonomous_plan(repository_path)

    assert result.action == "applied"
    assert applied.revision == 2
    assert applied.objective == "Complete the revised task."
    assert applied.stages[0].status == "completed"
    assert applied.stages[0].attempts == 1
    assert applied.stages[0].completed_stage_number == 1
    assert not plan_revision_request_path(repository_path).exists()
    assert state.plan_revision == 2
    assert state.last_stage_result == "plan_exhausted"

    audit = load_plan_revision_audit(
        task_directory,
        "revision-001",
    )
    assert audit is not None
    assert audit.decision == "approve"
    assert audit.current_plan.revision == 1
    assert audit.resulting_plan.revision == 2
    assert audit.resulting_plan == applied


def test_reject_keeps_current_plan_and_clears_request(
    tmp_path: Path,
) -> None:
    repository_path, task_directory, state = _setup(tmp_path)
    before = load_autonomous_plan(repository_path)
    save_plan_revision_request(repository_path, _request())

    result = apply_plan_revision_resolution(
        state=state,
        task_directory=task_directory,
        repository_path=repository_path,
        resolution=_resolution(message="reject"),
    )

    assert result.action == "rejected"
    assert load_autonomous_plan(repository_path) == before
    assert not plan_revision_request_path(repository_path).exists()
    assert state.plan_revision == 1

    audit = load_plan_revision_audit(
        task_directory,
        "revision-001",
    )
    assert audit is not None
    assert audit.decision == "reject"
    assert audit.current_plan == before
    assert audit.resulting_plan == before


def test_revision_feedback_requires_new_request(
    tmp_path: Path,
) -> None:
    repository_path, task_directory, state = _setup(tmp_path)
    before = load_autonomous_plan(repository_path)
    save_plan_revision_request(repository_path, _request())

    result = apply_plan_revision_resolution(
        state=state,
        task_directory=task_directory,
        repository_path=repository_path,
        resolution=_resolution(message="Revise stage 1 acceptance criteria."),
    )

    assert result.action == "revision_requested"
    assert load_autonomous_plan(repository_path) == before
    assert not plan_revision_request_path(repository_path).exists()
    assert "new request is required" in (state.last_plan_error or "")

    audit = load_plan_revision_audit(
        task_directory,
        "revision-001",
    )
    assert audit is not None
    assert audit.decision == "revise"
    assert audit.current_plan == before
    assert audit.resulting_plan == before


def test_stale_request_is_blocked_and_preserved(
    tmp_path: Path,
) -> None:
    repository_path, task_directory, state = _setup(tmp_path)
    save_plan_revision_request(repository_path, _request())

    newer = _current_plan()
    newer.revision = 2
    save_autonomous_plan(repository_path, newer)

    result = apply_plan_revision_resolution(
        state=state,
        task_directory=task_directory,
        repository_path=repository_path,
        resolution=_resolution(),
    )

    assert result.action == "blocked"
    assert state.status == "blocked"
    assert plan_revision_request_path(repository_path).exists()


def test_plan_revision_fallback_is_rejected(
    tmp_path: Path,
) -> None:
    repository_path, task_directory, state = _setup(tmp_path)
    save_plan_revision_request(repository_path, _request())

    result = apply_plan_revision_resolution(
        state=state,
        task_directory=task_directory,
        repository_path=repository_path,
        resolution=_resolution(source="fallback"),
    )

    assert result.action == "blocked"
    assert state.status == "blocked"
    assert plan_revision_request_path(repository_path).exists()


def test_post_stage_flow_creates_plan_revision_pending(
    tmp_path: Path,
) -> None:
    repository_path, task_directory, state = _setup(tmp_path)
    state.handoff_ready = False
    state.last_stage_result = "verification_failed"

    save_plan_revision_request(repository_path, _request())

    action = _process_post_stage_human_requests(
        state=state,
        task_directory=task_directory,
        repository_path=repository_path,
        human_wait_minutes=15,
        stage_document=None,
    )

    pending = load_pending_human_input(task_directory)

    assert action == "waiting_input"
    assert state.status == "waiting_input"
    assert state.pending_input_type == "plan_revision"
    assert state.last_stage_result == "plan_revision_pending_input"
    assert pending is not None
    assert pending.input_type == "plan_revision"
    assert pending.deadline is None


def test_post_stage_flow_rejected_revision_continues_current_plan(
    tmp_path: Path,
) -> None:
    repository_path, task_directory, state = _setup(tmp_path)

    save_plan_revision_request(
        repository_path,
        _request(change_types=["acceptance_criteria"]),
    )

    action = _process_post_stage_human_requests(
        state=state,
        task_directory=task_directory,
        repository_path=repository_path,
        human_wait_minutes=15,
        stage_document=None,
    )

    assert action == "none"
    assert state.status == "paused"
    assert load_pending_human_input(task_directory) is None
    assert not plan_revision_request_path(repository_path).exists()
    assert "rejected" in (state.last_plan_error or "")


def test_post_stage_flow_blocks_dual_human_requests(
    tmp_path: Path,
) -> None:
    repository_path, task_directory, state = _setup(tmp_path)
    save_plan_revision_request(repository_path, _request())

    class StageDocument:
        human_request = HumanRequest(
            question="Choose deployment target?",
            recommendation="Use staging.",
            fallback="Do not deploy.",
        )

    action = _process_post_stage_human_requests(
        state=state,
        task_directory=task_directory,
        repository_path=repository_path,
        human_wait_minutes=15,
        stage_document=StageDocument(),  # type: ignore[arg-type]
    )

    assert action == "blocked"
    assert state.status == "blocked"
    assert state.failure_kind == "plan_revision_invalid"
    assert "cannot submit both" in (state.last_plan_error or "")
    assert plan_revision_request_path(repository_path).exists()


def test_all_stage_execution_paths_use_shared_outcome_processor() -> None:
    from long_agent_orchestrator.autonomous_development_stage import (
        DevelopmentStageService,
    )
    from long_agent_orchestrator.autonomous_stage_outcome import (
        StageOutcomeProcessor,
    )

    cli_source = inspect.getsource(cli_module)
    processor_source = inspect.getsource(StageOutcomeProcessor.process)
    development_source = inspect.getsource(DevelopmentStageService.run_once)

    # One factory definition plus start, resume, and
    # LangGraph development-stage construction.
    assert cli_source.count("_create_stage_outcome_processor(") == 4

    # The legacy handler remains only as its definition and
    # the compatibility callback used by the shared processor.
    assert cli_source.count("_process_post_stage_human_requests(") == 2

    assert "self.process_post_stage_human_requests(" in processor_source
    assert "outcome_processor.process(" in development_source


def test_audit_failure_preserves_plan_and_request(
    tmp_path: Path,
    monkeypatch,
) -> None:
    repository_path, task_directory, state = _setup(tmp_path)
    before = load_autonomous_plan(repository_path)
    save_plan_revision_request(repository_path, _request())

    def fail_audit(*args: object, **kwargs: object) -> Path:
        del args, kwargs
        raise OSError("simulated audit failure")

    monkeypatch.setattr(
        "long_agent_orchestrator.plan_revision_resolution.save_plan_revision_audit",
        fail_audit,
    )

    result = apply_plan_revision_resolution(
        state=state,
        task_directory=task_directory,
        repository_path=repository_path,
        resolution=_resolution(),
    )

    assert result.action == "blocked"
    assert state.status == "blocked"
    assert load_autonomous_plan(repository_path) == before
    assert plan_revision_request_path(repository_path).exists()
    assert (
        load_plan_revision_audit(
            task_directory,
            "revision-001",
        )
        is None
    )


def test_existing_identical_audit_is_idempotent(
    tmp_path: Path,
) -> None:
    repository_path, task_directory, state = _setup(tmp_path)
    current = load_autonomous_plan(repository_path)
    request = _request()
    save_plan_revision_request(repository_path, request)

    from long_agent_orchestrator.plan_revision_resolution import (
        merge_approved_plan,
    )

    resulting = merge_approved_plan(
        current,
        request.proposed_plan,
    )
    resolution = _resolution()

    save_plan_revision_audit(
        task_directory,
        PlanRevisionAuditRecord(
            request_id=request.request_id,
            task_id=request.task_id,
            decision="approve",
            resolved_at=datetime.fromisoformat(resolution.resolved_at),
            human_message=resolution.resolution,
            current_plan=current,
            request=request,
            resulting_plan=resulting,
        ),
    )

    result = apply_plan_revision_resolution(
        state=state,
        task_directory=task_directory,
        repository_path=repository_path,
        resolution=resolution,
    )

    assert result.action == "applied"
    assert load_autonomous_plan(repository_path) == resulting
    assert len(list(plan_revision_audit_directory(task_directory).glob("*.json"))) == 1


def test_successful_plan_resolution_clears_transaction_intent(
    tmp_path: Path,
) -> None:
    repository_path, task_directory, state = _setup(tmp_path)
    save_plan_revision_request(repository_path, _request())

    resolution = _resolution()
    save_human_resolution(resolution, task_directory)

    result = apply_plan_revision_resolution(
        state=state,
        task_directory=task_directory,
        repository_path=repository_path,
        resolution=resolution,
    )

    assert result.action == "applied"
    assert load_human_resolution(task_directory) is None


def test_blocked_plan_resolution_preserves_transaction_intent(
    tmp_path: Path,
    monkeypatch,
) -> None:
    repository_path, task_directory, state = _setup(tmp_path)
    save_plan_revision_request(repository_path, _request())

    resolution = _resolution()
    save_human_resolution(resolution, task_directory)

    def fail_audit(*args: object, **kwargs: object) -> Path:
        del args, kwargs
        raise OSError("simulated audit failure")

    monkeypatch.setattr(
        "long_agent_orchestrator.plan_revision_resolution.save_plan_revision_audit",
        fail_audit,
    )

    result = apply_plan_revision_resolution(
        state=state,
        task_directory=task_directory,
        repository_path=repository_path,
        resolution=resolution,
    )

    assert result.action == "blocked"
    assert load_human_resolution(task_directory) == resolution
    assert plan_revision_request_path(repository_path).exists()


def _save_approved_recovery_audit(
    *,
    repository_path: Path,
    task_directory: Path,
    resolution: HumanResolution,
) -> tuple[
    AutonomousPlanDocument,
    AutonomousPlanDocument,
]:
    current = load_autonomous_plan(repository_path)
    request = _request(
        request_id=resolution.request_id,
    )

    from long_agent_orchestrator.plan_revision_resolution import (
        merge_approved_plan,
    )

    resulting = merge_approved_plan(
        current,
        request.proposed_plan,
    )

    save_plan_revision_audit(
        task_directory,
        PlanRevisionAuditRecord(
            request_id=request.request_id,
            task_id=request.task_id,
            decision="approve",
            resolved_at=datetime.fromisoformat(resolution.resolved_at),
            human_message=resolution.resolution,
            current_plan=current,
            request=request,
            resulting_plan=resulting,
        ),
    )

    return current, resulting


def test_recovers_when_audit_exists_before_plan_update(
    tmp_path: Path,
) -> None:
    repository_path, task_directory, state = _setup(tmp_path)
    resolution = _resolution()
    save_human_resolution(resolution, task_directory)
    save_plan_revision_request(repository_path, _request())

    _current, resulting = _save_approved_recovery_audit(
        repository_path=repository_path,
        task_directory=task_directory,
        resolution=resolution,
    )

    result = apply_plan_revision_resolution(
        state=state,
        task_directory=task_directory,
        repository_path=repository_path,
        resolution=resolution,
    )

    assert result.action == "applied"
    assert load_autonomous_plan(repository_path) == resulting
    assert not plan_revision_request_path(repository_path).exists()
    assert load_human_resolution(task_directory) is None
    assert state.plan_revision == 2


def test_recovers_when_plan_updated_but_request_remains(
    tmp_path: Path,
) -> None:
    repository_path, task_directory, state = _setup(tmp_path)
    resolution = _resolution()
    save_human_resolution(resolution, task_directory)
    save_plan_revision_request(repository_path, _request())

    _current, resulting = _save_approved_recovery_audit(
        repository_path=repository_path,
        task_directory=task_directory,
        resolution=resolution,
    )
    save_autonomous_plan(repository_path, resulting)

    result = apply_plan_revision_resolution(
        state=state,
        task_directory=task_directory,
        repository_path=repository_path,
        resolution=resolution,
    )

    assert result.action == "applied"
    assert load_autonomous_plan(repository_path) == resulting
    assert not plan_revision_request_path(repository_path).exists()
    assert load_human_resolution(task_directory) is None
    assert state.plan_revision == 2


def test_recovers_when_request_already_removed(
    tmp_path: Path,
) -> None:
    repository_path, task_directory, state = _setup(tmp_path)
    resolution = _resolution()
    save_human_resolution(resolution, task_directory)

    _current, resulting = _save_approved_recovery_audit(
        repository_path=repository_path,
        task_directory=task_directory,
        resolution=resolution,
    )
    save_autonomous_plan(repository_path, resulting)

    result = apply_plan_revision_resolution(
        state=state,
        task_directory=task_directory,
        repository_path=repository_path,
        resolution=resolution,
    )

    assert result.action == "applied"
    assert load_autonomous_plan(repository_path) == resulting
    assert load_human_resolution(task_directory) is None
    assert state.status == "paused"
    assert state.plan_revision == 2


def test_recovery_blocks_when_plan_matches_neither_audit_state(
    tmp_path: Path,
) -> None:
    repository_path, task_directory, state = _setup(tmp_path)
    resolution = _resolution()
    save_human_resolution(resolution, task_directory)
    save_plan_revision_request(repository_path, _request())

    _save_approved_recovery_audit(
        repository_path=repository_path,
        task_directory=task_directory,
        resolution=resolution,
    )

    unrelated = _current_plan()
    unrelated.revision = 3
    unrelated.objective = "Unrelated concurrent PLAN."
    save_autonomous_plan(repository_path, unrelated)

    result = apply_plan_revision_resolution(
        state=state,
        task_directory=task_directory,
        repository_path=repository_path,
        resolution=resolution,
    )

    assert result.action == "blocked"
    assert state.status == "blocked"
    assert load_autonomous_plan(repository_path) == unrelated
    assert plan_revision_request_path(repository_path).exists()
    assert load_human_resolution(task_directory) == resolution
