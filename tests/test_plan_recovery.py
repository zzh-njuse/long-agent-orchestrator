"""R3: PLAN recovery, state reconciliation, and blocked-graph diagnosis.

Field-level authority is derived only from durable evidence: the
immutable plan-revision history owns the document, the PLAN owns
progress mirrors, the attempt/replay ledger owns attempt lower
bounds, and Controller routing rules own continuation facts. Missing,
unparsable, or schema-invalid PLANs recover from the validated
snapshot, the newest immutable prior revision, or a bounded
human-approved candidate. Valid incomplete PLANs with no ready stage
are diagnosed to a mechanical cause and routed to an admissible
action; conflicting credible histories require a structured human
choice.
"""

from __future__ import annotations

import json
from datetime import UTC, datetime
from pathlib import Path

import pytest

from long_agent_orchestrator.autonomous_plan import (
    AutonomousPlanDocument,
    AutonomousPlanStage,
    autonomous_plan_path,
    load_autonomous_plan,
    save_autonomous_plan,
    save_plan_runtime_snapshot,
)
from long_agent_orchestrator.autonomous_state import (
    AutonomousState,
    load_autonomous_state,
    save_autonomous_state,
)
from long_agent_orchestrator.plan_recovery import (
    GraphDiagnosis,
    PlanRecoveryError,
    diagnose_blocked_graph,
    load_plan_recovery_records,
    plan_health,
    reconcile_plan_state,
    recover_plan,
    resolve_blocked_graph,
)
from long_agent_orchestrator.plan_revision_audit import (
    PlanRevisionAuditRecord,
)
from long_agent_orchestrator.stage_result import (
    StageResultDocument,
    VerificationResult,
    save_stage_result,
)
from long_agent_orchestrator.verification import (
    VerificationCommandResult,
    VerificationRunResult,
    save_verification_result,
)

TASK_ID = "plan-recovery"
COMMAND = "uv run pytest -q"


def _stage(
    stage_id: str,
    *,
    dependencies: list[str] | None = None,
    status: str = "pending",
    attempts: int = 0,
    max_attempts: int = 3,
    completed_stage_number: int | None = None,
) -> AutonomousPlanStage:
    return AutonomousPlanStage.model_validate(
        {
            "stage_id": stage_id,
            "title": f"Stage {stage_id}",
            "objective": "Implement the planned stage.",
            "dependencies": dependencies or [],
            "acceptance_criteria": ["External checks pass."],
            "verification_commands": [COMMAND],
            "status": status,
            "attempts": attempts,
            "max_attempts": max_attempts,
            "completed_stage_number": completed_stage_number,
        }
    )


def _plan(stages: list[AutonomousPlanStage]) -> AutonomousPlanDocument:
    return AutonomousPlanDocument(
        task_id=TASK_ID,
        objective="Plan recovery fixture",
        revision=1,
        stages=stages,
    )


def _write_plan(
    repository: Path,
    plan: AutonomousPlanDocument,
) -> None:
    save_autonomous_plan(repository, plan)


def _state(repository: Path, **overrides: object) -> AutonomousState:
    fields: dict[str, object] = {
        "task_id": TASK_ID,
        "repository_path": str(repository),
        "task_description": "Plan recovery task.",
        "base_commit": "abc123",
        "status": "blocked",
        "handoff_ready": False,
        "failure_kind": "plan_invalid",
        "last_stage_result": "plan_invalid",
        "plan_required": True,
        "plan_revision": 1,
        "plan_stage_count": 1,
        "completed_plan_stages": 0,
        "current_plan_stage_id": None,
        "stage_count": 0,
    }
    fields.update(overrides)
    return AutonomousState.model_validate(fields)


def _persisted(tmp_path: Path) -> AutonomousState:
    return load_autonomous_state(tmp_path / "task")


def _audit(
    current: AutonomousPlanDocument,
    resulting: AutonomousPlanDocument,
    *,
    request_id: str = "revision-001",
) -> PlanRevisionAuditRecord:
    from long_agent_orchestrator.plan_revision import (
        PlanRevisionRequest,
    )

    proposed = resulting.model_copy(deep=True)
    for stage in proposed.stages:
        stage.status = "pending"
        stage.attempts = 0
        stage.completed_stage_number = None
        stage.last_summary = None

    request = PlanRevisionRequest(
        request_id=request_id,
        task_id=TASK_ID,
        base_revision=current.revision,
        requested_by_stage_id=current.stages[0].stage_id,
        created_at=datetime(2026, 8, 28, tzinfo=UTC),
        summary="Revise.",
        rationale="Rationale.",
        change_types=["stage_structure"],
        proposed_plan=proposed,
    )
    return PlanRevisionAuditRecord(
        request_id=request_id,
        task_id=TASK_ID,
        decision="approve",
        resolved_at=datetime(2026, 8, 28, tzinfo=UTC),
        human_message="approve",
        current_plan=current,
        request=request,
        resulting_plan=resulting,
    )


def _write_audit(
    task_directory: Path,
    record: PlanRevisionAuditRecord,
) -> None:
    # The audit store validates request presence through the model;
    # persist through the raw directory with the full record shape.
    from long_agent_orchestrator.plan_revision_audit import (
        plan_revision_audit_path,
    )

    target = plan_revision_audit_path(
        task_directory,
        record.request_id,
    )
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(
        json.dumps(
            record.model_dump(mode="json"),
            ensure_ascii=False,
            indent=2,
            default=str,
        )
        + "\n",
        encoding="utf-8",
    )


def test_plan_health_classification(tmp_path: Path) -> None:
    repository = tmp_path / "repo"
    repository.mkdir()

    assert plan_health(repository)[0] == "missing"

    autonomous_plan_path(repository).parent.mkdir(
        parents=True,
        exist_ok=True,
    )
    autonomous_plan_path(repository).write_text(
        "{not json",
        encoding="utf-8",
    )
    assert plan_health(repository)[0] == "unparsable"

    autonomous_plan_path(repository).write_text(
        json.dumps({"schema_version": 1, "task_id": "other"}),
        encoding="utf-8",
    )
    assert plan_health(repository)[0] == "schema_invalid"

    _write_plan(repository, _plan([_stage("stage-001")]))
    health, plan, reason = plan_health(
        repository,
        expected_task_id=TASK_ID,
    )
    assert health == "valid"
    assert plan is not None and reason is None


def test_recover_plan_prefers_snapshot(tmp_path: Path) -> None:
    repository = tmp_path / "repo"
    repository.mkdir()
    task_directory = tmp_path / "task"
    task_directory.mkdir()

    plan = _plan(
        [
            _stage(
                "stage-001",
                status="completed",
                attempts=1,
                completed_stage_number=1,
            )
        ]
    )
    _write_plan(repository, plan)
    save_plan_runtime_snapshot(task_directory, plan)

    # Destroy the authoritative document.
    autonomous_plan_path(repository).unlink()

    state = _state(repository)
    save_autonomous_state(state, task_directory)

    result = recover_plan(
        state=state,
        task_directory=task_directory,
        repository_path=repository,
    )
    assert result.choice_required is False
    assert "snapshot" in result.record.authority_facts[1]

    recovered = load_autonomous_plan(repository)
    assert recovered == plan
    persisted = _persisted(tmp_path)
    assert persisted.status == "paused"
    assert persisted.plan_revision == 1


def test_recover_plan_uses_revision_history(tmp_path: Path) -> None:
    repository = tmp_path / "repo"
    repository.mkdir()
    task_directory = tmp_path / "task"
    task_directory.mkdir()

    current = _plan([_stage("stage-001")])
    resulting = _plan(
        [
            _stage(
                "stage-001",
                status="completed",
                attempts=1,
                completed_stage_number=1,
            ),
            _stage("stage-002", dependencies=["stage-001"]),
        ]
    )
    resulting.revision = 2
    _write_plan(repository, current)
    _write_audit(
        task_directory,
        _audit(current, resulting),
    )

    # Corrupt the authoritative document; no snapshot exists.
    autonomous_plan_path(repository).write_text(
        "[]",
        encoding="utf-8",
    )

    state = _state(repository)
    state.plan_revision = 2
    save_autonomous_state(state, task_directory)

    result = recover_plan(
        state=state,
        task_directory=task_directory,
        repository_path=repository,
    )
    assert result.choice_required is False
    recovered = load_autonomous_plan(repository)
    assert recovered.revision == 2
    assert [stage.stage_id for stage in recovered.stages] == [
        "stage-001",
        "stage-002",
    ]


def test_recover_plan_human_candidate_requires_approval(
    tmp_path: Path,
) -> None:
    repository = tmp_path / "repo"
    repository.mkdir()
    task_directory = tmp_path / "task"
    task_directory.mkdir()

    state = _state(repository)
    save_autonomous_state(state, task_directory)

    candidate_path = tmp_path / "candidate.json"
    candidate = _plan([_stage("stage-001")])
    candidate_path.write_text(
        json.dumps(candidate.model_dump(mode="json")),
        encoding="utf-8",
    )

    with pytest.raises(PlanRecoveryError, match="--approve"):
        recover_plan(
            state=state,
            task_directory=task_directory,
            repository_path=repository,
            candidate_path=candidate_path,
        )

    result = recover_plan(
        state=state,
        task_directory=task_directory,
        repository_path=repository,
        candidate_path=candidate_path,
        approve_candidate=True,
    )
    assert result.choice_required is False
    assert load_autonomous_plan(repository) == candidate

    # A mismatched task_id candidate never applies.
    wrong = candidate.model_copy(deep=True)
    wrong.task_id = "other-task"
    wrong_path = tmp_path / "wrong.json"
    wrong_path.write_text(
        json.dumps(wrong.model_dump(mode="json")),
        encoding="utf-8",
    )
    autonomous_plan_path(repository).unlink()
    with pytest.raises(PlanRecoveryError, match="task_id"):
        recover_plan(
            state=state,
            task_directory=task_directory,
            repository_path=repository,
            candidate_path=wrong_path,
            approve_candidate=True,
        )


def test_recover_plan_without_sources_requires_choice(
    tmp_path: Path,
) -> None:
    repository = tmp_path / "repo"
    repository.mkdir()
    task_directory = tmp_path / "task"
    task_directory.mkdir()

    state = _state(repository)
    save_autonomous_state(state, task_directory)

    result = recover_plan(
        state=state,
        task_directory=task_directory,
        repository_path=repository,
    )
    assert result.choice_required is True
    assert (
        task_directory
        / "plan-recovery-choice-request.json"
    ).exists()
    assert load_plan_recovery_records(task_directory)


def test_reconcile_updates_stale_mirror_from_history(
    tmp_path: Path,
) -> None:
    repository = tmp_path / "repo"
    repository.mkdir()
    task_directory = tmp_path / "task"
    task_directory.mkdir()

    current = _plan([_stage("stage-001")])
    resulting = _plan(
        [
            _stage(
                "stage-001",
                status="completed",
                attempts=1,
                completed_stage_number=1,
            )
        ]
    )
    resulting.revision = 2
    _write_plan(repository, current)
    _write_audit(task_directory, _audit(current, resulting))

    state = _state(
        repository,
        status="blocked",
        failure_kind="plan_incomplete",
        last_stage_result="plan_incomplete",
        plan_revision=2,
        completed_plan_stages=0,
    )
    save_autonomous_state(state, task_directory)

    # The on-disk PLAN regressed to revision 1 while the immutable
    # history holds the approved revision 2: history wins.
    result = reconcile_plan_state(
        state=state,
        task_directory=task_directory,
        repository_path=repository,
    )
    assert result.choice_required is False
    assert result.plan is not None
    assert result.plan.revision == 2
    persisted = _persisted(tmp_path)
    assert persisted.plan_revision == 2
    assert persisted.completed_plan_stages == 1
    assert persisted.last_stage_result == "plan_exhausted"


def test_reconcile_conflicting_history_requires_choice(
    tmp_path: Path,
) -> None:
    repository = tmp_path / "repo"
    repository.mkdir()
    task_directory = tmp_path / "task"
    task_directory.mkdir()

    plan = _plan([_stage("stage-001")])
    plan.revision = 7
    _write_plan(repository, plan)

    state = _state(repository, plan_revision=3)
    save_autonomous_state(state, task_directory)

    result = reconcile_plan_state(
        state=state,
        task_directory=task_directory,
        repository_path=repository,
    )
    assert result.choice_required is True
    assert any(
        "no approving revision-history record" in fact
        for fact in result.record.authority_facts
    )
    assert (
        task_directory
        / "plan-recovery-choice-request.json"
    ).exists()


def _graph_state(
    repository: Path,
    plan: AutonomousPlanDocument,
    **overrides: object,
) -> AutonomousState:
    in_progress = next(
        (
            stage
            for stage in plan.stages
            if stage.status == "in_progress"
        ),
        None,
    )
    fields: dict[str, object] = {
        "task_id": TASK_ID,
        "repository_path": str(repository),
        "task_description": "Graph task.",
        "base_commit": "abc123",
        "status": "blocked",
        "handoff_ready": False,
        "failure_kind": "plan_blocked",
        "last_stage_result": "plan_blocked",
        "plan_required": True,
        "plan_revision": plan.revision,
        "plan_stage_count": len(plan.stages),
        "completed_plan_stages": sum(
            1
            for stage in plan.stages
            if stage.status == "completed"
        ),
        "current_plan_stage_id": (
            None
            if in_progress is None
            else in_progress.stage_id
        ),
        "stage_count": 0,
    }
    fields.update(overrides)
    return AutonomousState.model_validate(fields)


def test_graph_in_progress_without_pointer_reconciles(
    tmp_path: Path,
) -> None:
    repository = tmp_path / "repo"
    repository.mkdir()
    task_directory = tmp_path / "task"
    task_directory.mkdir()

    plan = _plan([_stage("stage-001", status="in_progress", attempts=1)])
    _write_plan(repository, plan)

    state = _graph_state(repository, plan, current_plan_stage_id=None)
    save_autonomous_state(state, task_directory)

    diagnosis = diagnose_blocked_graph(
        plan,
        state=state,
        task_directory=task_directory,
        repository_path=repository,
    )
    assert isinstance(diagnosis, GraphDiagnosis)
    assert (
        diagnosis.cause == "state_pointer_disagreement"
    )

    result = resolve_blocked_graph(
        state=state,
        task_directory=task_directory,
        repository_path=repository,
    )
    assert result.choice_required is False
    persisted = _persisted(tmp_path)
    assert persisted.current_plan_stage_id == "stage-001"
    assert persisted.status == "paused"
    assert persisted.handoff_ready is True


def test_graph_exhausted_dependency_escalates_revision(
    tmp_path: Path,
) -> None:
    repository = tmp_path / "repo"
    repository.mkdir()
    task_directory = tmp_path / "task"
    task_directory.mkdir()

    plan = _plan(
        [
            _stage(
                "stage-001",
                status="blocked",
                attempts=3,
            ),
            _stage(
                "stage-002",
                dependencies=["stage-001"],
            ),
        ]
    )
    _write_plan(repository, plan)

    state = _graph_state(repository, plan)
    save_autonomous_state(state, task_directory)

    result = resolve_blocked_graph(
        state=state,
        task_directory=task_directory,
        repository_path=repository,
    )
    assert result.choice_required is False
    persisted = _persisted(tmp_path)
    assert persisted.status == "human_required"
    assert persisted.human_required_reason == "development_blocked"


def test_graph_missing_completion_applies_result(
    tmp_path: Path,
) -> None:
    repository = tmp_path / "repo"
    repository.mkdir()
    task_directory = tmp_path / "task"
    task_directory.mkdir()

    plan = _plan([_stage("stage-001")])
    _write_plan(repository, plan)

    save_stage_result(
        repository,
        StageResultDocument(
            schema_version=1,
            stage_number=1,
            outcome="stage_complete",
            summary="Completed.",
            verification=VerificationResult(
                passed=True,
                commands=[COMMAND],
            ),
            human_request=None,
        ),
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
                    command=COMMAND,
                    executed_command=COMMAND,
                    status="passed",
                    exit_code=0,
                    stdout="",
                    stderr="",
                    duration_seconds=0.1,
                ),
            ),
        ),
    )

    state = _graph_state(repository, plan)
    save_autonomous_state(state, task_directory)

    result = resolve_blocked_graph(
        state=state,
        task_directory=task_directory,
        repository_path=repository,
    )
    assert result.choice_required is False
    applied = load_autonomous_plan(repository)
    assert applied.stages[0].status == "completed"


def test_graph_missing_completion_applies_on_lifetime_plan(
    tmp_path: Path,
    monkeypatch,
) -> None:
    """Shared incident fix: a 45-stage lifetime PLAN converges.

    Without the pinned runtime source, the missing snapshot would
    classify this graph-path completion application as a first-call
    bootstrap and reject the document against the bootstrap-only
    stage bound.
    """

    repository = tmp_path / "repo"
    repository.mkdir()
    task_directory = tmp_path / "task"
    task_directory.mkdir()

    stages = []
    for index in range(1, 46):
        stage_id = f"stage-{index:03d}"
        if index < 42:
            stage = _stage(
                stage_id,
                status="completed",
                attempts=1 + (index % 3),
                completed_stage_number=index,
            )
        elif index == 42:
            stage = _stage(stage_id)
        else:
            stage = _stage(
                stage_id,
                dependencies=["stage-042"],
            )
        stages.append(stage)
    plan = _plan(stages)
    _write_plan(repository, plan)

    save_stage_result(
        repository,
        StageResultDocument(
            schema_version=1,
            stage_number=42,
            outcome="stage_complete",
            summary="Completed.",
            verification=VerificationResult(
                passed=True,
                commands=[COMMAND],
            ),
            human_request=None,
        ),
    )
    save_verification_result(
        task_directory,
        VerificationRunResult(
            schema_version=1,
            stage_id="stage-042",
            repository_path=str(repository),
            started_at="2026-08-28T00:00:00+00:00",
            completed_at="2026-08-28T00:00:01+00:00",
            status="passed",
            passed=True,
            commands=(
                VerificationCommandResult(
                    command=COMMAND,
                    executed_command=COMMAND,
                    status="passed",
                    exit_code=0,
                    stdout="",
                    stderr="",
                    duration_seconds=0.1,
                ),
            ),
        ),
    )

    state = _graph_state(repository, plan)
    save_autonomous_state(state, task_directory)

    import long_agent_orchestrator.autonomous_plan_runtime as apr

    def forbidden(plan_arg):
        raise AssertionError(
            "bootstrap normalization must never run for a "
            "revised lifetime PLAN"
        )

    monkeypatch.setattr(
        apr,
        "normalize_bootstrap_plan",
        forbidden,
    )

    result = resolve_blocked_graph(
        state=state,
        task_directory=task_directory,
        repository_path=repository,
    )
    assert result.choice_required is False
    applied = load_autonomous_plan(repository)
    assert len(applied.stages) == 45
    assert applied.stages[41].status == "completed"
    for index in range(41):
        assert (
            applied.stages[index].attempts
            == 1 + ((index + 1) % 3)
        )


def test_graph_inconsistent_status_restores_pending(
    tmp_path: Path,
) -> None:
    repository = tmp_path / "repo"
    repository.mkdir()
    task_directory = tmp_path / "task"
    task_directory.mkdir()

    plan = _plan(
        [
            _stage(
                "stage-001",
                status="blocked",
                attempts=1,
            )
        ]
    )
    _write_plan(repository, plan)

    state = _graph_state(repository, plan)
    save_autonomous_state(state, task_directory)

    result = resolve_blocked_graph(
        state=state,
        task_directory=task_directory,
        repository_path=repository,
    )
    assert result.choice_required is False
    restored = load_autonomous_plan(repository)
    assert restored.stages[0].status == "pending"
    assert restored.stages[0].attempts == 1
