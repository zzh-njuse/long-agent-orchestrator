"""R2: mechanical reconstruction of invalid verification recovery state.

Every ``HUMAN_REQUIRED(verification_recovery_state_invalid)`` shape
converges from durable evidence alone — trusted terminal result
applied, launched attempt safely rerun through the bounded budget,
stale/orphaned pointer released with one legal verifier execution,
provable definition failure reclassified to the R1 action, and
already-applied replays reported — or fails closed to a structured
human-choice request. Nothing invents success, usage, approval,
session, or truth, and repeated repair is idempotent.
"""

from __future__ import annotations

import errno
import sys
from pathlib import Path

import pytest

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
from long_agent_orchestrator.human_required_escalation import (
    enter_human_required,
)
from long_agent_orchestrator.stage_result import (
    StageResultDocument,
    VerificationResult,
    save_stage_result,
)
from long_agent_orchestrator.verification import (
    VerificationCommandResult,
    VerificationPreflightFailure,
    VerificationRunResult,
    load_verification_result,
    save_verification_preflight_failure,
    save_verification_result,
    verification_result_path,
)
from long_agent_orchestrator.verification_recovery import (
    build_verification_recovery_identity,
    create_verification_recovery_episode,
    load_verification_recovery_document,
    load_verification_recovery_episode,
    record_verification_recovery_result,
    reserve_verification_recovery_attempt,
)
from long_agent_orchestrator.verification_recovery_reconstruction import (
    RecoveryDiagnosisResult,
    VerificationRecoveryRepairError,
    diagnose_verification_recovery_state,
    load_verification_recovery_repair_records,
    repair_verification_recovery_state,
    verification_recovery_choice_request_path,
)
from long_agent_orchestrator.verification_revision import (
    VerificationRevisionProposalError,
    propose_verification_revision,
)

TASK_ID = "recovery-reconstruction"
COMMAND = "uv run pytest -q"
GOOD_COMMAND = (
    f"{sys.executable} -c "
    + '"print(\'reconstructed\')"'
)


def _stage(
    command: str = COMMAND,
    *,
    status: str = "in_progress",
    attempts: int = 1,
) -> AutonomousPlanStage:
    return AutonomousPlanStage.model_validate(
        {
            "stage_id": "stage-001",
            "title": "Stage stage-001",
            "objective": "Implement the planned stage.",
            "dependencies": [],
            "acceptance_criteria": ["External checks pass."],
            "verification_commands": [command],
            "status": status,
            "attempts": attempts,
        }
    )


def _write_plan(
    repository: Path,
    stage: AutonomousPlanStage,
    *,
    revision: int = 1,
) -> AutonomousPlanDocument:
    plan = AutonomousPlanDocument(
        task_id=TASK_ID,
        objective="Reconstruction plan",
        revision=revision,
        stages=[stage],
    )
    save_autonomous_plan(repository, plan)
    return plan


def _base_state(repository: Path) -> AutonomousState:
    return AutonomousState.model_validate(
        {
            "task_id": TASK_ID,
            "repository_path": str(repository),
            "task_description": "Reconstruction task.",
            "base_commit": "abc123",
            "status": "paused",
            "handoff_ready": False,
            "last_stage_result": "stage_complete",
            "plan_required": True,
            "plan_revision": 1,
            "plan_stage_count": 1,
            "completed_plan_stages": 0,
            "current_plan_stage_id": "stage-001",
            "stage_count": 1,
            "verification_recovery_required": True,
        }
    )


def _escalated(
    state: AutonomousState,
    *,
    episode_id: str | None = None,
    detail: str = "invalid recovery state fixture",
) -> AutonomousState:
    state.verification_recovery_required = True
    state.verification_recovery_episode_id = episode_id
    state.last_stage_result = (
        "verification_recovery_state_invalid"
    )
    escalated = enter_human_required(
        state,
        reason="verification_recovery_state_invalid",
        detail=detail,
    )
    for field in AutonomousState.model_fields:
        setattr(
            state,
            field,
            getattr(escalated, field),
        )
    return state


def _stage_result_document() -> StageResultDocument:
    return StageResultDocument(
        schema_version=1,
        stage_number=1,
        outcome="stage_complete",
        summary="Development completed.",
        verification=VerificationResult(
            passed=True,
            commands=[COMMAND],
        ),
        human_request=None,
    )


def _terminal_result(
    repository: Path,
    *,
    command: str = COMMAND,
    passed: bool = True,
    completed_at: str = "2026-08-28T00:00:02+00:00",
) -> VerificationRunResult:
    return VerificationRunResult(
        schema_version=1,
        stage_id="stage-001",
        repository_path=str(repository),
        started_at="2026-08-28T00:00:01+00:00",
        completed_at=completed_at,
        status="passed" if passed else "failed",
        passed=passed,
        commands=(
            VerificationCommandResult(
                command=command,
                executed_command=command,
                status="passed" if passed else "failed",
                exit_code=0 if passed else 1,
                stdout="",
                stderr="",
                duration_seconds=0.2,
            ),
        ),
    )


def _transient_source(
    repository: Path,
    command: str = COMMAND,
) -> VerificationRunResult:
    return VerificationRunResult(
        schema_version=1,
        stage_id="stage-001",
        repository_path=str(repository),
        started_at="2026-08-28T00:00:00+00:00",
        completed_at="2026-08-28T00:00:01+00:00",
        status="setup_error",
        passed=False,
        failure_cause="transient_launcher_error",
        launcher_errno=errno.EAGAIN,
        commands=(
            VerificationCommandResult(
                command=command,
                executed_command=command,
                status="setup_error",
                exit_code=127,
                stdout="",
                stderr="launcher busy",
                duration_seconds=0.05,
                failure_cause="transient_launcher_error",
                launcher_errno=errno.EAGAIN,
            ),
        ),
    )


def _create_episode(
    task_directory: Path,
    repository: Path,
    *,
    plan_revision: int = 1,
    development_attempt: int = 1,
    command: str = COMMAND,
) -> str:
    source = _transient_source(repository, command)
    identity = build_verification_recovery_identity(
        task_id=TASK_ID,
        plan_revision=plan_revision,
        stage_id="stage-001",
        development_attempt=development_attempt,
        commands=[command],
        source_result=source,
    )
    episode = create_verification_recovery_episode(
        task_directory=task_directory,
        identity=identity,
        source_result=source,
        commands=[command],
        stage_result_kind="stage_complete",
    )
    return episode.episode_id


def test_terminal_replay_already_applied(tmp_path: Path) -> None:
    repository = tmp_path / "repo"
    repository.mkdir()
    task_directory = tmp_path / "task"
    task_directory.mkdir()

    stage = AutonomousPlanStage.model_validate(
        {
            "stage_id": "stage-001",
            "title": "Stage stage-001",
            "objective": "Implement the planned stage.",
            "dependencies": [],
            "acceptance_criteria": ["External checks pass."],
            "verification_commands": [COMMAND],
            "status": "completed",
            "attempts": 1,
            "completed_stage_number": 1,
            "last_summary": "Completed.",
        }
    )
    _write_plan(repository, stage)

    result = _terminal_result(repository)
    save_verification_result(task_directory, result)

    episode_id = _create_episode(task_directory, repository)
    reserve_verification_recovery_attempt(
        task_directory=task_directory,
        episode_id=episode_id,
    )
    record_verification_recovery_result(
        task_directory=task_directory,
        episode_id=episode_id,
        attempt_id=(
            load_verification_recovery_episode(
                task_directory,
                episode_id,
            ).attempts[-1].attempt_id
        ),
        result=result,
        commands=[COMMAND],
    )

    state = _escalated(
        _base_state(repository),
        episode_id=episode_id,
    )

    diagnosis = diagnose_verification_recovery_state(
        state=state,
        task_directory=task_directory,
        repository_path=repository,
    )
    assert isinstance(diagnosis, RecoveryDiagnosisResult)
    assert (
        diagnosis.diagnosis
        == "terminal_replay_already_applied"
    )

    repair = repair_verification_recovery_state(
        state=state,
        task_directory=task_directory,
        repository_path=repository,
    )
    assert repair.choice_required is False
    persisted = load_autonomous_state(task_directory)
    assert persisted.status == "paused"
    assert persisted.verification_recovery_required is False
    assert persisted.verification_recovery_episode_id is None
    assert persisted.last_stage_result == "plan_exhausted"

    records = load_verification_recovery_repair_records(
        task_directory
    )
    assert len(records) == 1
    assert (
        records[0].diagnosis
        == "terminal_replay_already_applied"
    )

    # Idempotent replay: the converged task reports the same repair.
    replay = repair_verification_recovery_state(
        state=persisted,
        task_directory=task_directory,
        repository_path=repository,
    )
    assert replay.replayed is True


def test_preflight_failure_no_launch_reclassifies_to_r1(
    tmp_path: Path,
) -> None:
    repository = tmp_path / "repo"
    repository.mkdir()
    task_directory = tmp_path / "task"
    task_directory.mkdir()

    _write_plan(repository, _stage())
    save_stage_result(
        repository,
        _stage_result_document(),
    )
    save_verification_preflight_failure(
        task_directory,
        VerificationPreflightFailure(
            stage_id="stage-001",
            category="command_policy",
            reason="Shell operators are not allowed",
            command_index=1,
            command=COMMAND,
        ),
    )

    # A dangling pointer: the episode ledger never existed.
    state = _escalated(
        _base_state(repository),
        episode_id=None,
    )

    repair = repair_verification_recovery_state(
        state=state,
        task_directory=task_directory,
        repository_path=repository,
    )
    assert repair.record.diagnosis == (
        "preflight_failure_no_launch"
    )
    persisted = load_autonomous_state(task_directory)
    assert persisted.status == "human_required"
    assert (
        persisted.human_required_reason
        == "verification_infrastructure_unresolved"
    )
    assert persisted.verification_recovery_required is False

    # The R1 repair is now admissible on the reclassified state.
    with pytest.raises(
        VerificationRevisionProposalError,
        match="fail canonical preflight",
    ):
        propose_verification_revision(
            state=persisted,
            task_directory=task_directory,
            repository_path=repository,
            proposed_commands=[COMMAND + " | wc -l"],
            justification="Still invalid.",
        )


def test_terminal_result_not_applied(tmp_path: Path) -> None:
    repository = tmp_path / "repo"
    repository.mkdir()
    task_directory = tmp_path / "task"
    task_directory.mkdir()

    _write_plan(repository, _stage())
    save_stage_result(
        repository,
        _stage_result_document(),
    )

    result = _terminal_result(repository)
    save_verification_result(task_directory, result)

    episode_id = _create_episode(task_directory, repository)
    reserve_verification_recovery_attempt(
        task_directory=task_directory,
        episode_id=episode_id,
    )

    state = _escalated(
        _base_state(repository),
        episode_id=episode_id,
    )

    repair = repair_verification_recovery_state(
        state=state,
        task_directory=task_directory,
        repository_path=repository,
    )
    assert repair.record.diagnosis == (
        "terminal_result_not_applied"
    )
    assert repair.verification_status == "passed"

    # The trusted result was applied to the ledger and the PLAN.
    episode = load_verification_recovery_episode(
        task_directory,
        episode_id,
    )
    assert episode.status == "resolved"
    plan = load_autonomous_plan(repository)
    assert plan.stages[0].status == "completed"

    persisted = load_autonomous_state(task_directory)
    assert persisted.status == "paused"
    assert persisted.verification_recovery_required is False


def test_launched_attempt_safe_rerun(tmp_path: Path) -> None:
    repository = tmp_path / "repo"
    repository.mkdir()
    task_directory = tmp_path / "task"
    task_directory.mkdir()

    _write_plan(repository, _stage(GOOD_COMMAND))
    save_stage_result(
        repository,
        _stage_result_document(),
    )

    episode_id = _create_episode(
        task_directory,
        repository,
        command=GOOD_COMMAND,
    )
    reserve_verification_recovery_attempt(
        task_directory=task_directory,
        episode_id=episode_id,
    )

    state = _escalated(
        _base_state(repository),
        episode_id=episode_id,
    )

    repair = repair_verification_recovery_state(
        state=state,
        task_directory=task_directory,
        repository_path=repository,
    )
    assert repair.record.diagnosis == (
        "launched_attempt_safe_rerun"
    )
    assert repair.verification_status == "passed"

    # The interrupted reservation still counted toward the bound and
    # the rerun resolved; PLAN progress was applied from the durable
    # STAGE_RESULT, never a Development call.
    episode = load_verification_recovery_episode(
        task_directory,
        episode_id,
    )
    assert episode.status == "resolved"
    plan = load_autonomous_plan(repository)
    assert plan.stages[0].status == "completed"
    persisted = load_autonomous_state(task_directory)
    assert persisted.status == "paused"
    assert persisted.verification_recovery_required is False


def test_stale_orphaned_episode_reruns_once(tmp_path: Path) -> None:
    repository = tmp_path / "repo"
    repository.mkdir()
    task_directory = tmp_path / "task"
    task_directory.mkdir()

    _write_plan(repository, _stage(GOOD_COMMAND))
    save_stage_result(
        repository,
        _stage_result_document(),
    )

    # The pointed episode is scoped to an older PLAN revision: stale.
    stale_episode_id = _create_episode(
        task_directory,
        repository,
        plan_revision=0 + 1,
        command=GOOD_COMMAND,
    )
    # Advance the plan so the episode identity no longer matches.
    plan = load_autonomous_plan(repository)
    plan.revision = 2
    save_autonomous_plan(repository, plan)

    state = _base_state(repository)
    state.plan_revision = 2
    state = _escalated(state, episode_id=stale_episode_id)

    repair = repair_verification_recovery_state(
        state=state,
        task_directory=task_directory,
        repository_path=repository,
    )
    assert repair.record.diagnosis == (
        "stale_or_orphaned_episode"
    )
    assert repair.verification_status == "passed"

    executed = load_verification_result(task_directory)
    assert [item.command for item in executed.commands] == [
        GOOD_COMMAND
    ]
    plan_after = load_autonomous_plan(repository)
    assert plan_after.stages[0].status == "completed"

    # The append-only episode ledger is preserved as evidence.
    document = load_verification_recovery_document(
        task_directory
    )
    assert len(document.episodes) == 1
    persisted = load_autonomous_state(task_directory)
    assert persisted.verification_recovery_episode_id is None


def test_contradictory_evidence_requires_human_choice(
    tmp_path: Path,
) -> None:
    repository = tmp_path / "repo"
    repository.mkdir()
    task_directory = tmp_path / "task"
    task_directory.mkdir()

    _write_plan(repository, _stage())
    # A result exists but does not cover the current definition and
    # there is no valid STAGE_RESULT or usable evidence.
    save_verification_result(
        task_directory,
        _terminal_result(repository, command="other-cmd"),
    )

    state = _escalated(
        _base_state(repository),
        episode_id=None,
    )
    from long_agent_orchestrator.autonomous_state import (
        save_autonomous_state,
    )

    save_autonomous_state(state, task_directory)

    repair = repair_verification_recovery_state(
        state=state,
        task_directory=task_directory,
        repository_path=repository,
    )
    assert repair.record.diagnosis == (
        "contradictory_evidence"
    )
    assert repair.choice_required is True

    persisted = load_autonomous_state(task_directory)
    assert persisted.status == "human_required"
    assert (
        persisted.human_required_reason
        == "verification_recovery_state_invalid"
    )
    assert verification_recovery_choice_request_path(
        task_directory
    ).exists()


def test_gate_rejects_unrelated_state(tmp_path: Path) -> None:
    repository = tmp_path / "repo"
    repository.mkdir()
    task_directory = tmp_path / "task"
    task_directory.mkdir()

    state = _base_state(repository)

    with pytest.raises(
        VerificationRecoveryRepairError,
        match="verification_recovery_state_invalid",
    ):
        repair_verification_recovery_state(
            state=state,
            task_directory=task_directory,
            repository_path=repository,
        )

    # No result was ever launched by the gate itself.
    assert not verification_result_path(
        task_directory
    ).exists()


def test_stale_episode_progress_applies_on_lifetime_plan(
    tmp_path: Path, monkeypatch
) -> None:
    """Shared incident fix: a 45-stage lifetime PLAN converges.

    Without the pinned runtime source, the missing snapshot would
    classify this recovery-path progress application as a first-call
    bootstrap and reject the document against the bootstrap-only
    stage bound, leaving the repair falsely converged.
    """

    repository = tmp_path / "repo-lifetime"
    repository.mkdir()
    task_directory = tmp_path / "task-lifetime"
    task_directory.mkdir()

    stages = []
    for index in range(1, 46):
        stage_id = f"stage-{index:03d}"
        if index < 42:
            payload = {
                "stage_id": stage_id,
                "title": f"Stage {index}",
                "objective": "Do the work.",
                "dependencies": [],
                "acceptance_criteria": ["Checks."],
                "verification_commands": [GOOD_COMMAND],
                "status": "completed",
                "attempts": 1 + (index % 3),
                "completed_stage_number": index,
            }
        elif index == 42:
            payload = {
                "stage_id": stage_id,
                "title": "Stage 42",
                "objective": "Do the work.",
                "dependencies": [],
                "acceptance_criteria": ["Checks."],
                "verification_commands": [GOOD_COMMAND],
                "status": "in_progress",
                "attempts": 2,
            }
        else:
            payload = {
                "stage_id": stage_id,
                "title": f"Stage {index}",
                "objective": "Do the work.",
                "dependencies": ["stage-042"],
                "acceptance_criteria": ["Checks."],
                "verification_commands": [GOOD_COMMAND],
                "status": "pending",
                "attempts": 0,
            }
        stages.append(
            AutonomousPlanStage.model_validate(payload)
        )
    plan = AutonomousPlanDocument(
        task_id=TASK_ID,
        objective="Lifetime fixture",
        revision=2,
        stages=stages,
    )
    save_autonomous_plan(repository, plan)
    save_stage_result(
        repository,
        StageResultDocument(
            schema_version=1,
            stage_number=42,
            outcome="stage_complete",
            summary="Development completed.",
            verification=VerificationResult(
                passed=True,
                commands=[GOOD_COMMAND],
            ),
            human_request=None,
        ),
    )
    stale_episode_id = _create_episode(
        task_directory,
        repository,
        plan_revision=1,
        command=GOOD_COMMAND,
    )

    state = AutonomousState.model_validate(
        {
            "task_id": TASK_ID,
            "repository_path": str(repository),
            "task_description": "d",
            "base_commit": "abc123",
            "status": "paused",
            "plan_required": True,
            "plan_revision": 2,
            "plan_stage_count": 45,
            "completed_plan_stages": 41,
            "current_plan_stage_id": "stage-042",
            "stage_count": 42,
        }
    )
    state = _escalated(state, episode_id=stale_episode_id)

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

    repair = repair_verification_recovery_state(
        state=state,
        task_directory=task_directory,
        repository_path=repository,
    )
    assert repair.choice_required is False
    assert repair.record.diagnosis == (
        "stale_or_orphaned_episode"
    )
    plan_after = load_autonomous_plan(repository)
    assert len(plan_after.stages) == 45
    assert plan_after.stages[41].status == "completed"
    for index in range(41):
        assert (
            plan_after.stages[index].attempts
            == 1 + ((index + 1) % 3)
        )
    persisted = load_autonomous_state(task_directory)
    assert persisted.completed_plan_stages == 42
    assert persisted.plan_revision == 2
