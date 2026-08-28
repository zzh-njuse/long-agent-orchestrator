"""F3: PLAN recovery admission and provable-history bounds.

Every source that can become authoritative through recover-plan —
runtime snapshot, immutable prior revision, and human candidate —
must pass the canonical no-execution verification admission; a human
candidate must additionally preserve every mechanically provable
completed stage, attempt lower bound, and completion record (--approve
plus an arbitrary file is insufficient). The damaged PLAN bytes or
the absence fact are preserved before replacement.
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
    save_autonomous_state,
)
from long_agent_orchestrator.plan_recovery import (
    PlanRecoveryError,
    recover_plan,
)
from long_agent_orchestrator.plan_revision import (
    PlanRevisionRequest,
)
from long_agent_orchestrator.plan_revision_audit import (
    PlanRevisionAuditRecord,
)

TASK_ID = "f3-recovery"
GOOD_COMMAND = "uv run pytest -q"
PIPE_COMMAND = "grep -n x f | tail -1"


def _stage(
    stage_id: str = "stage-001",
    *,
    command: str = GOOD_COMMAND,
    status: str = "pending",
    attempts: int = 0,
    completed_stage_number: int | None = None,
    dependencies: list[str] | None = None,
) -> AutonomousPlanStage:
    return AutonomousPlanStage.model_validate(
        {
            "stage_id": stage_id,
            "title": f"Stage {stage_id}",
            "objective": "Do the work.",
            "dependencies": dependencies or [],
            "acceptance_criteria": ["Checks."],
            "verification_commands": [command],
            "status": status,
            "attempts": attempts,
            "completed_stage_number": completed_stage_number,
        }
    )


def _plan(
    stages: list[AutonomousPlanStage],
    *,
    revision: int = 1,
) -> AutonomousPlanDocument:
    return AutonomousPlanDocument(
        task_id=TASK_ID,
        objective="F3 fixture",
        revision=revision,
        stages=stages,
    )


def _state(
    repository: Path,
    task_directory: Path,
    *,
    completed: int = 0,
) -> AutonomousState:
    state = AutonomousState.model_validate(
        {
            "task_id": TASK_ID,
            "repository_path": str(repository),
            "task_description": "d",
            "base_commit": "abc123",
            "status": "blocked",
            "failure_kind": "plan_invalid",
            "last_stage_result": "plan_invalid",
            "plan_required": True,
            "plan_revision": 1,
            "completed_plan_stages": completed,
        }
    )
    save_autonomous_state(state, task_directory)
    return state


def _audit_for(
    current: AutonomousPlanDocument,
    resulting: AutonomousPlanDocument,
) -> PlanRevisionAuditRecord:
    proposed = resulting.model_copy(deep=True)
    for stage in proposed.stages:
        stage.status = "pending"
        stage.attempts = 0
        stage.completed_stage_number = None
        stage.last_summary = None
    request = PlanRevisionRequest(
        request_id="revision-f3",
        task_id=TASK_ID,
        base_revision=current.revision,
        requested_by_stage_id=current.stages[0].stage_id,
        created_at=datetime(2026, 8, 28, tzinfo=UTC),
        summary="s",
        rationale="r",
        change_types=["stage_structure"],
        proposed_plan=proposed,
    )
    return PlanRevisionAuditRecord(
        request_id="revision-f3",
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


def _candidate_file(
    tmp_path: Path,
    plan: AutonomousPlanDocument,
) -> Path:
    path = tmp_path / "candidate.json"
    path.write_text(
        json.dumps(plan.model_dump(mode="json")),
        encoding="utf-8",
    )
    return path


def test_snapshot_with_forbidden_command_is_skipped(
    tmp_path: Path,
) -> None:
    repository = tmp_path / "repo"
    repository.mkdir()
    task_directory = tmp_path / "task"
    task_directory.mkdir()

    damaged = _plan([_stage(command=PIPE_COMMAND)])
    save_autonomous_plan(repository, damaged)
    save_plan_runtime_snapshot(task_directory, damaged)
    # The authoritative document is gone; only the forbidden
    # snapshot remains as a potential source.
    autonomous_plan_path(repository).unlink()
    # No other recovery source exists.
    _state(repository, task_directory)

    result = recover_plan(
        state=AutonomousState.model_validate(
            {
                "task_id": TASK_ID,
                "repository_path": str(repository),
                "task_description": "d",
                "base_commit": "abc123",
                "status": "blocked",
                "failure_kind": "plan_invalid",
                "plan_required": True,
                "plan_revision": 1,
            }
        ),
        task_directory=task_directory,
        repository_path=repository,
    )
    assert result.choice_required is True
    assert any(
        "fails canonical verification admission" in fact
        for fact in result.record.authority_facts
    )
    # The forbidden snapshot never became authoritative.
    from long_agent_orchestrator.autonomous_plan import (
        AutonomousPlanError,
    )

    with pytest.raises(
        (AutonomousPlanError, FileNotFoundError)
    ):
        load_autonomous_plan(repository)


def test_forbidden_candidate_rejected_even_when_approved(
    tmp_path: Path,
) -> None:
    repository = tmp_path / "repo"
    repository.mkdir()
    task_directory = tmp_path / "task"
    task_directory.mkdir()
    _state(repository, task_directory)

    forbidden = _plan([_stage(command=PIPE_COMMAND)])
    candidate = _candidate_file(tmp_path, forbidden)

    with pytest.raises(
        PlanRecoveryError,
        match="fails canonical verification admission",
    ):
        recover_plan(
            state=AutonomousState.model_validate(
                {
                    "task_id": TASK_ID,
                    "repository_path": str(repository),
                    "task_description": "d",
                    "base_commit": "abc123",
                    "status": "blocked",
                    "failure_kind": "plan_invalid",
                    "plan_required": True,
                }
            ),
            task_directory=task_directory,
            repository_path=repository,
            candidate_path=candidate,
            approve_candidate=True,
        )
    assert not autonomous_plan_path(repository).exists()


def test_history_reset_candidate_rejected(
    tmp_path: Path,
) -> None:
    repository = tmp_path / "repo"
    repository.mkdir()
    task_directory = tmp_path / "task"
    task_directory.mkdir()

    current = _plan([_stage()])
    resulting = _plan(
        [
            _stage(
                status="completed",
                attempts=2,
                completed_stage_number=1,
            )
        ]
    )
    resulting.revision = 2
    save_autonomous_plan(repository, resulting)
    _write_audit(
        task_directory,
        _audit_for(current, resulting),
    )
    # Destroy the authoritative document; the audit remains.
    autonomous_plan_path(repository).unlink()
    _state(repository, task_directory, completed=1)

    # The audit-backed prior revision is an admissible mechanical
    # source and recovers with history intact.
    state = AutonomousState.model_validate(
        {
            "task_id": TASK_ID,
            "repository_path": str(repository),
            "task_description": "d",
            "base_commit": "abc123",
            "status": "blocked",
            "failure_kind": "plan_invalid",
            "plan_required": True,
            "plan_revision": 2,
            "completed_plan_stages": 1,
        }
    )
    save_autonomous_state(state, task_directory)
    result = recover_plan(
        state=state,
        task_directory=task_directory,
        repository_path=repository,
    )
    assert result.choice_required is False
    recovered = load_autonomous_plan(repository)
    assert recovered.stages[0].status == "completed"
    assert recovered.stages[0].attempts == 2

    # A candidate resetting that provable history is rejected even
    # with --approve (candidate applies only when no mechanical
    # source remains, so the audit is removed first).
    reset = _plan([_stage()])
    candidate = _candidate_file(tmp_path, reset)
    autonomous_plan_path(repository).unlink()
    for audit_file in (
        task_directory / "plan-revision-history"
    ).glob("*.json"):
        audit_file.unlink()
    with pytest.raises(
        PlanRecoveryError,
        match="resets provable completion history",
    ):
        recover_plan(
            state=state,
            task_directory=task_directory,
            repository_path=repository,
            candidate_path=candidate,
            approve_candidate=True,
        )


def test_attempt_lower_bound_candidate_rejected(
    tmp_path: Path,
) -> None:
    repository = tmp_path / "repo"
    repository.mkdir()
    task_directory = tmp_path / "task"
    task_directory.mkdir()

    # A recovery episode proves attempt 2 on stage-001.
    import errno

    from long_agent_orchestrator.verification import (
        VerificationCommandResult,
        VerificationRunResult,
        save_verification_result,
    )
    from long_agent_orchestrator.verification_recovery import (
        build_verification_recovery_identity,
        create_verification_recovery_episode,
    )

    source = VerificationRunResult(
        schema_version=1,
        stage_id="stage-001",
        repository_path=str(repository),
        started_at="2026-08-28T00:00:00+00:00",
        completed_at="2026-08-28T00:00:00+00:00",
        status="setup_error",
        passed=False,
        failure_cause="transient_launcher_error",
        launcher_errno=errno.EAGAIN,
        commands=(
            VerificationCommandResult(
                command=GOOD_COMMAND,
                executed_command=GOOD_COMMAND,
                status="setup_error",
                exit_code=127,
                stdout="",
                stderr="busy",
                duration_seconds=0.1,
                failure_cause="transient_launcher_error",
                launcher_errno=errno.EAGAIN,
            ),
        ),
    )
    identity = build_verification_recovery_identity(
        task_id=TASK_ID,
        plan_revision=1,
        stage_id="stage-001",
        development_attempt=2,
        commands=[GOOD_COMMAND],
        source_result=source,
    )
    create_verification_recovery_episode(
        task_directory=task_directory,
        identity=identity,
        source_result=source,
        commands=[GOOD_COMMAND],
        stage_result_kind="stage_complete",
    )
    del save_verification_result

    state = AutonomousState.model_validate(
        {
            "task_id": TASK_ID,
            "repository_path": str(repository),
            "task_description": "d",
            "base_commit": "abc123",
            "status": "blocked",
            "failure_kind": "plan_invalid",
            "plan_required": True,
        }
    )
    save_autonomous_state(state, task_directory)

    zero_attempts = _plan([_stage(attempts=0)])
    candidate = _candidate_file(tmp_path, zero_attempts)
    with pytest.raises(
        PlanRecoveryError,
        match="below the ledger-provable bound",
    ):
        recover_plan(
            state=state,
            task_directory=task_directory,
            repository_path=repository,
            candidate_path=candidate,
            approve_candidate=True,
        )

    # A candidate honoring the bound is applied.
    honoring = _plan([_stage(attempts=2)])
    candidate = _candidate_file(tmp_path, honoring)
    result = recover_plan(
        state=state,
        task_directory=task_directory,
        repository_path=repository,
        candidate_path=candidate,
        approve_candidate=True,
    )
    assert result.choice_required is False
    assert load_autonomous_plan(repository).stages[0].attempts == 2


def test_damaged_bytes_and_absence_preserved(
    tmp_path: Path,
) -> None:
    repository = tmp_path / "repo"
    repository.mkdir()
    task_directory = tmp_path / "task"
    task_directory.mkdir()

    damaged_bytes = b'{"corrupt": true'
    plan = _plan([_stage(status="in_progress", attempts=2)])
    save_autonomous_plan(repository, plan)
    save_plan_runtime_snapshot(task_directory, plan)
    autonomous_plan_path(repository).write_bytes(damaged_bytes)

    state = AutonomousState.model_validate(
        {
            "task_id": TASK_ID,
            "repository_path": str(repository),
            "task_description": "d",
            "base_commit": "abc123",
            "status": "blocked",
            "failure_kind": "plan_invalid",
            "plan_required": True,
            "plan_revision": 1,
        }
    )
    save_autonomous_state(state, task_directory)

    result = recover_plan(
        state=state,
        task_directory=task_directory,
        repository_path=repository,
    )
    assert result.choice_required is False
    evidence = list(
        (task_directory / "plan-recovery-evidence").glob(
            "damaged-plan-*.json"
        )
    )
    assert evidence
    assert evidence[0].read_bytes() == damaged_bytes

    # The absence fact is preserved for a missing document.
    repository2 = tmp_path / "repo2"
    repository2.mkdir()
    task_directory2 = tmp_path / "task2"
    task_directory2.mkdir()
    save_autonomous_plan(repository2, plan)
    save_plan_runtime_snapshot(task_directory2, plan)
    autonomous_plan_path(repository2).unlink()
    save_autonomous_state(
        AutonomousState.model_validate(
            {
                "task_id": TASK_ID,
                "repository_path": str(repository2),
                "task_description": "d",
                "base_commit": "abc123",
                "status": "blocked",
                "failure_kind": "plan_invalid",
                "plan_required": True,
            }
        ),
        task_directory2,
    )
    recover_plan(
        state=AutonomousState.model_validate(
            {
                "task_id": TASK_ID,
                "repository_path": str(repository2),
                "task_description": "d",
                "base_commit": "abc123",
                "status": "blocked",
                "failure_kind": "plan_invalid",
                "plan_required": True,
            }
        ),
        task_directory=task_directory2,
        repository_path=repository2,
    )
    assert (
        task_directory2
        / "plan-recovery-evidence"
        / "damaged-plan-absent.json"
    ).exists()
