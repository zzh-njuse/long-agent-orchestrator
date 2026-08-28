"""R1: bounded human-approved repair of invalid verification definitions.

``autonomous-revise-verification`` closes the motivating reachability
gap: a persisted PLAN whose ``verification_commands`` fail the
canonical policy escalates as
``verification_infrastructure_unresolved``, and only this transaction
repairs the authoritative definition — bounded single-field revision,
explicit approval, immutable audit, obsolete-boundary clear, and a
resume at verification that never re-runs Development.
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
from long_agent_orchestrator.autonomous_plan_runtime import (
    apply_plan_progress,
    prepare_next_plan_stage,
)
from long_agent_orchestrator.autonomous_state import (
    AutonomousState,
    load_autonomous_state,
)
from long_agent_orchestrator.stage_result import (
    StageResultDocument,
    VerificationResult,
)
from long_agent_orchestrator.stage_runner import (
    STAGE_COMPLETE_RESULT,
)
from long_agent_orchestrator.verification import (
    VerificationCommandResult,
    VerificationPreflightFailure,
    VerificationRunResult,
    load_verification_result,
    save_verification_preflight_failure,
    save_verification_result,
    verification_preflight_failure_path,
    verification_result_path,
)
from long_agent_orchestrator.verification_definition_admission import (
    load_verification_definition_failure,
)
from long_agent_orchestrator.verification_revision import (
    VerificationRevisionApplyError,
    VerificationRevisionContext,
    VerificationRevisionEligibilityError,
    VerificationRevisionProposalError,
    apply_verification_revision,
    propose_verification_revision,
    verification_revision_eligibility,
)

TASK_ID = "verification-revision"
PIPE_COMMAND = "grep -n x docs/agent/DECISIONS.md | tail -1"
UNKNOWN_EXECUTABLE = "definitely-not-a-real-binary-xyz --check"

# A real, deterministic, passing verification command.
GOOD_COMMAND = (
    f"{sys.executable} -c "
    + '"print(\'repaired\')"'
)


def _stage(command: str) -> AutonomousPlanStage:
    return AutonomousPlanStage.model_validate(
        {
            "stage_id": "stage-001",
            "title": "Stage stage-001",
            "objective": "Implement the planned stage.",
            "dependencies": [],
            "acceptance_criteria": ["External checks pass."],
            "verification_commands": [command],
        }
    )


def _write_plan(
    repository: Path,
    command: str,
    *,
    in_progress: bool = False,
    attempts: int = 0,
) -> AutonomousPlanDocument:
    stage = _stage(command)
    if in_progress:
        stage.status = "in_progress"
        stage.attempts = attempts
    plan = AutonomousPlanDocument(
        task_id=TASK_ID,
        objective="Verification revision plan",
        revision=1,
        stages=[stage],
    )
    save_autonomous_plan(repository, plan)
    return plan


def _state(
    repository: Path,
    *,
    current_stage: str | None = "stage-001",
) -> AutonomousState:
    return AutonomousState.model_validate(
        {
            "task_id": TASK_ID,
            "repository_path": str(repository),
            "task_description": "Verification revision task.",
            "base_commit": "abc123",
            "status": "paused",
            "handoff_ready": False,
            "last_stage_result": "stage_complete",
            "plan_required": True,
            "plan_revision": 1,
            "plan_stage_count": 1,
            "completed_plan_stages": 0,
            "current_plan_stage_id": current_stage,
            "stage_count": 1,
        }
    )


def _stage_document() -> StageResultDocument:
    return StageResultDocument(
        schema_version=1,
        stage_number=1,
        outcome="stage_complete",
        summary="Development completed; verification definition failed.",
        verification=VerificationResult(
            passed=False,
            commands=[PIPE_COMMAND],
        ),
        human_request=None,
    )


def _write_stage_result(repository: Path) -> None:
    document = _stage_document()
    from long_agent_orchestrator.stage_result import (
        save_stage_result,
    )

    save_stage_result(repository, document)


def _transient_setup_error(
    repository: Path,
    command: str,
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
                duration_seconds=0.1,
                failure_cause="transient_launcher_error",
                launcher_errno=errno.EAGAIN,
            ),
        ),
    )


def _save_snapshot(
    repository: Path,
    task_directory: Path,
) -> None:
    """Persist the pre-call plan runtime snapshot (post-development)."""

    from long_agent_orchestrator.autonomous_plan import (
        save_plan_runtime_snapshot,
    )

    save_plan_runtime_snapshot(
        task_directory,
        load_autonomous_plan(repository),
    )


def _execution_time_escalated_state(
    repository: Path,
    task_directory: Path,
) -> AutonomousState:
    """Build the motivating case through the production escalation.

    A legacy-persisted definition (commenced before admission existed)
    fails execution-time preflight after Development completed: the
    preflight failure record is durable, nothing was launched, and
    ``apply_plan_progress`` escalated fail closed.
    """

    _write_plan(
        repository,
        PIPE_COMMAND,
        in_progress=True,
        attempts=1,
    )
    _save_snapshot(repository, task_directory)
    _write_stage_result(repository)
    save_verification_preflight_failure(
        task_directory,
        VerificationPreflightFailure(
            stage_id="stage-001",
            category="command_policy",
            reason=(
                "Shell operators are not allowed in verification "
                "commands: ['|']"
            ),
            command_index=1,
            command=PIPE_COMMAND,
        ),
    )

    state = _state(repository)
    stage_document = _stage_document()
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
    return persisted


def test_execution_time_evidence_full_transaction(
    tmp_path: Path,
) -> None:
    repository = tmp_path / "repo"
    repository.mkdir()
    task_directory = tmp_path / "task"
    task_directory.mkdir()

    state = _execution_time_escalated_state(
        repository,
        task_directory,
    )

    # Zero launch before repair: the preflight failure produced no
    # execution evidence.
    assert not verification_result_path(task_directory).exists()

    # Eligibility derives execution-time evidence.
    eligibility = verification_revision_eligibility(
        state=state,
        task_directory=task_directory,
        repository_path=repository,
    )
    assert isinstance(eligibility, VerificationRevisionContext)
    assert eligibility.evidence.source == "stage_execution"
    assert eligibility.resume_mode == "verification"

    # Propose: identical candidate rejected, invalid candidate
    # rejected by the canonical preflight, valid candidate persisted.
    with pytest.raises(
        VerificationRevisionProposalError,
        match="must differ",
    ):
        propose_verification_revision(
            state=state,
            task_directory=task_directory,
            repository_path=repository,
            proposed_commands=[PIPE_COMMAND],
            justification="Keep the broken definition.",
        )
    with pytest.raises(
        VerificationRevisionProposalError,
        match="fail canonical preflight",
    ):
        propose_verification_revision(
            state=state,
            task_directory=task_directory,
            repository_path=repository,
            proposed_commands=[PIPE_COMMAND + " | wc -l"],
            justification="Still broken.",
        )

    proposal = propose_verification_revision(
        state=state,
        task_directory=task_directory,
        repository_path=repository,
        proposed_commands=[GOOD_COMMAND],
        justification=(
            "Replace the piped grep with a single executable check "
            "that obeys the command policy."
        ),
    )
    assert proposal.base_revision == 1
    assert proposal.stage_id == "stage-001"
    assert proposal.evidence_source == "stage_execution"

    # Approve: bounded revision, preserved history, one legal launch.
    result = apply_verification_revision(
        state=state,
        task_directory=task_directory,
        repository_path=repository,
        proposal_id=proposal.proposal_id,
    )
    assert result.replayed is False
    assert result.record.resulting_revision == 2
    assert result.verification_status == "passed"

    plan = load_autonomous_plan(repository)
    assert plan.revision == 2
    assert plan.stages[0].verification_commands == [GOOD_COMMAND]
    # History preserved: the committed attempt and in-flight status
    # were never reset; the completed stage finished from them.
    assert plan.stages[0].attempts == 1
    assert plan.stages[0].status == "completed"

    # Exactly one legal verification executed after approval.
    executed = load_verification_result(task_directory)
    assert executed.passed is True
    assert [item.command for item in executed.commands] == [
        GOOD_COMMAND
    ]

    # The obsolete boundary is cleared; no development was re-run
    # (stage completed straight from the repaired verification).
    assert not verification_preflight_failure_path(
        task_directory
    ).exists()
    final_state = load_autonomous_state(task_directory)
    assert final_state.status == "paused"
    assert final_state.last_stage_result == "plan_exhausted"

    # Replay after full completion: no second launch, byte-identical
    # verification evidence.
    evidence_before = verification_result_path(
        task_directory
    ).read_bytes()
    replay = apply_verification_revision(
        state=final_state,
        task_directory=task_directory,
        repository_path=repository,
        proposal_id=proposal.proposal_id,
    )
    assert replay.replayed is True
    assert (
        verification_result_path(task_directory).read_bytes()
        == evidence_before
    )


def test_admission_evidence_repair_restores_continuation(
    tmp_path: Path,
) -> None:
    """Admission-time failure repairs without launching verification."""

    repository = tmp_path / "repo"
    repository.mkdir()
    task_directory = tmp_path / "task"
    task_directory.mkdir()
    _write_plan(repository, PIPE_COMMAND)

    state = _state(repository, current_stage=None)
    state.handoff_ready = True
    state.last_stage_result = "stage_complete"
    save = prepare_next_plan_stage(
        state=state,
        repository_path=repository,
        task_directory=task_directory,
    )
    assert save is None
    persisted = load_autonomous_state(task_directory)
    assert persisted.status == "human_required"
    assert (
        load_verification_definition_failure(task_directory)
        is not None
    )

    proposal = propose_verification_revision(
        state=persisted,
        task_directory=task_directory,
        repository_path=repository,
        proposed_commands=[GOOD_COMMAND],
        justification="Admit a policy-conforming definition.",
    )
    result = apply_verification_revision(
        state=persisted,
        task_directory=task_directory,
        repository_path=repository,
        proposal_id=proposal.proposal_id,
    )
    assert result.record.resume_mode == (
        "development_continuation"
    )
    assert result.verification_status is None

    plan = load_autonomous_plan(repository)
    assert plan.revision == 2
    assert plan.stages[0].verification_commands == [GOOD_COMMAND]
    assert plan.stages[0].status == "pending"
    assert plan.stages[0].attempts == 0

    # No verification was launched: nothing to verify yet.
    assert not verification_result_path(task_directory).exists()
    assert (
        load_verification_definition_failure(task_directory)
        is None
    )

    repaired = load_autonomous_state(task_directory)
    assert repaired.status == "paused"
    assert repaired.handoff_ready is True


def test_unknown_executable_recovery_evidence_repair(
    tmp_path: Path,
) -> None:
    """An unrepairable recovery episode is repairable definition evidence.

    A transient launcher failure enters bounded verification recovery;
    the recovery attempt discovers the executable does not exist
    (ENOENT, nontransient), the episode terminates ``unrepairable``,
    and the task escalates. The revision replaces the definition and
    resumes at verification with one legal launch.
    """

    repository = tmp_path / "repo"
    repository.mkdir()
    task_directory = tmp_path / "task"
    task_directory.mkdir()

    _write_plan(
        repository,
        UNKNOWN_EXECUTABLE,
        in_progress=True,
        attempts=1,
    )
    _save_snapshot(repository, task_directory)
    _write_stage_result(repository)
    save_verification_result(
        task_directory,
        _transient_setup_error(
            repository,
            UNKNOWN_EXECUTABLE,
        ),
    )

    state = _state(repository)
    apply_plan_progress(
        state=state,
        repository_path=repository,
        task_directory=task_directory,
        stage_result=STAGE_COMPLETE_RESULT,
        stage_document=_stage_document(),
    )

    persisted = load_autonomous_state(task_directory)
    assert persisted.status == "human_required"
    assert (
        persisted.human_required_reason
        == "verification_infrastructure_unresolved"
    )
    assert persisted.verification_recovery_required is True

    eligibility = verification_revision_eligibility(
        state=persisted,
        task_directory=task_directory,
        repository_path=repository,
    )
    assert isinstance(eligibility, VerificationRevisionContext)
    assert eligibility.evidence.source == "verification_recovery"

    proposal = propose_verification_revision(
        state=persisted,
        task_directory=task_directory,
        repository_path=repository,
        proposed_commands=[GOOD_COMMAND],
        justification="Use an executable that exists.",
    )
    result = apply_verification_revision(
        state=persisted,
        task_directory=task_directory,
        repository_path=repository,
        proposal_id=proposal.proposal_id,
    )
    assert result.verification_status == "passed"

    plan = load_autonomous_plan(repository)
    assert plan.revision == 2
    assert plan.stages[0].status == "completed"

    # The append-only episode ledger stays as evidence; only the
    # workflow pointer was released.
    from long_agent_orchestrator.verification_recovery import (
        load_verification_recovery_document,
    )

    document = load_verification_recovery_document(task_directory)
    assert len(document.episodes) == 1
    repaired_state = load_autonomous_state(task_directory)
    assert repaired_state.verification_recovery_required is False
    assert (
        repaired_state.verification_recovery_episode_id
        is None
    )


def test_eligibility_rejects_wrong_state_and_missing_evidence(
    tmp_path: Path,
) -> None:
    repository = tmp_path / "repo"
    repository.mkdir()
    task_directory = tmp_path / "task"
    task_directory.mkdir()
    _write_plan(repository, PIPE_COMMAND, in_progress=True)

    paused = _state(repository)
    eligibility = verification_revision_eligibility(
        state=paused,
        task_directory=task_directory,
        repository_path=repository,
    )
    assert isinstance(eligibility, list)
    assert any(
        "human_required" in reason for reason in eligibility
    )

    wrong_reason = paused.model_copy(deep=True)
    wrong_reason.status = "human_required"
    wrong_reason.human_required_reason = "development_blocked"
    eligibility = verification_revision_eligibility(
        state=wrong_reason,
        task_directory=task_directory,
        repository_path=repository,
    )
    assert isinstance(eligibility, list)
    assert any(
        "verification_infrastructure_unresolved" in reason
        for reason in eligibility
    )

    # Right macro state, but no durable evidence.
    escalated = paused.model_copy(deep=True)
    escalated.status = "human_required"
    escalated.human_required_reason = (
        "verification_infrastructure_unresolved"
    )
    eligibility = verification_revision_eligibility(
        state=escalated,
        task_directory=task_directory,
        repository_path=repository,
    )
    assert isinstance(eligibility, list)
    assert any(
        "evidence" in reason for reason in eligibility
    )

    with pytest.raises(
        VerificationRevisionEligibilityError
    ):
        propose_verification_revision(
            state=escalated,
            task_directory=task_directory,
            repository_path=repository,
            proposed_commands=[GOOD_COMMAND],
            justification="No evidence.",
        )


def test_apply_rejects_unknown_and_unbound_proposals(
    tmp_path: Path,
) -> None:
    repository = tmp_path / "repo"
    repository.mkdir()
    task_directory = tmp_path / "task"
    task_directory.mkdir()
    state = _execution_time_escalated_state(
        repository,
        task_directory,
    )

    with pytest.raises(
        VerificationRevisionApplyError,
        match="does not exist",
    ):
        apply_verification_revision(
            state=state,
            task_directory=task_directory,
            repository_path=repository,
            proposal_id="VREV-" + "0" * 64,
        )

    # A proposal whose definition drifted away fails closed: the
    # durable evidence no longer matches the authoritative PLAN.
    proposal = propose_verification_revision(
        state=state,
        task_directory=task_directory,
        repository_path=repository,
        proposed_commands=[GOOD_COMMAND],
        justification="Fix the definition.",
    )
    plan = load_autonomous_plan(repository)
    plan.stages[0].verification_commands = [
        "uv run ruff check ."
    ]
    save_autonomous_plan(repository, plan)
    with pytest.raises(
        VerificationRevisionApplyError,
        match="evidence",
    ):
        apply_verification_revision(
            state=state,
            task_directory=task_directory,
            repository_path=repository,
            proposal_id=proposal.proposal_id,
        )
