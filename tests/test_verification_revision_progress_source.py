"""Verification-revision progress needs an authoritative runtime source.

Reproduced incident (post-fd4d001): a VREV transaction at base
revision 14 produced the authoritative revision-15 PLAN with 45
stages; every replacement verification command passed and the
journal claimed ``converged`` — but the obsolete runtime snapshot
had been cleared, so ``apply_plan_progress`` classified the missing
snapshot as a first-call bootstrap, rejected the lifetime-revised
document against the bootstrap-only stage bound, applied nothing,
and the transaction journaled a false convergence.

The corrections proven here: the revised PLAN is pinned as the
runtime source before any durable continuation, progress is proven
(the bound stage completed plus synchronized state mirrors) before
any ``progress_applied``/``converged`` claim, a faulted application
leaves the journal resumable at ``result_persisted``, and the
false-converged legacy shape heals on replay without re-running the
durably bound verification.
"""

from __future__ import annotations

import sys
from pathlib import Path

import pytest

import long_agent_orchestrator.verification_revision as vr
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
from long_agent_orchestrator.recovery_action_eligibility import (
    evaluate_recovery_actions_deep,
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
    save_verification_preflight_failure,
    save_verification_result,
    verification_preflight_failure_path,
)
from long_agent_orchestrator.verification_revision import (
    VerificationRevisionApplyError,
    VerificationRevisionTransaction,
    apply_verification_revision,
    build_verification_revised_plan,
    load_verification_revision_transaction,
    propose_verification_revision,
    save_verification_revision_transaction,
)

TASK_ID = "vrev-progress-source"
BASE_REVISION = 14
STAGE_COUNT = 45
BOUND_STAGE = "stage-042"
PIPE_COMMAND = "grep -n x f | tail -1"
GOOD_COMMAND = (
    f"{sys.executable} -c "
    + '"print(\'progress-source\')"'
)


def _bound_stage_document() -> StageResultDocument:
    return StageResultDocument(
        schema_version=1,
        stage_number=42,
        outcome="stage_complete",
        summary="Development completed.",
        verification=VerificationResult(
            passed=False,
            commands=[PIPE_COMMAND],
        ),
        human_request=None,
    )


def _lifetime_plan() -> AutonomousPlanDocument:
    """45 stages: 1-41 completed with varied history, 42 bound."""

    stages: list[AutonomousPlanStage] = []
    for index in range(1, STAGE_COUNT + 1):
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
                "last_summary": f"Completed {index}.",
            }
        elif index == 42:
            payload = {
                "stage_id": stage_id,
                "title": "Stage 42",
                "objective": "Do the work.",
                "dependencies": [],
                "acceptance_criteria": ["Checks."],
                "verification_commands": [PIPE_COMMAND],
                "status": "in_progress",
                "attempts": 2,
            }
        else:
            payload = {
                "stage_id": stage_id,
                "title": f"Stage {index}",
                "objective": "Do the work.",
                "dependencies": [],
                "acceptance_criteria": ["Checks."],
                "verification_commands": [GOOD_COMMAND],
                "status": "pending",
                "attempts": 0,
            }
        stages.append(
            AutonomousPlanStage.model_validate(payload)
        )
    return AutonomousPlanDocument(
        task_id=TASK_ID,
        objective="Lifetime fixture",
        revision=BASE_REVISION,
        stages=stages,
    )


def _escalated_fixture(
    tmp_path: Path,
    name: str,
) -> tuple[Path, Path]:
    """A 45-stage task escalated at the bound stage's definition."""

    repository = tmp_path / f"repo-{name}"
    repository.mkdir()
    task_directory = tmp_path / f"task-{name}"
    task_directory.mkdir()

    plan = _lifetime_plan()
    save_autonomous_plan(repository, plan)
    save_plan_runtime_snapshot(task_directory, plan)
    save_stage_result(
        repository,
        _bound_stage_document(),
    )
    save_verification_preflight_failure(
        task_directory,
        VerificationPreflightFailure(
            stage_id=BOUND_STAGE,
            category="command_policy",
            reason="Shell operators are not allowed: ['|']",
            command_index=1,
            command=PIPE_COMMAND,
        ),
    )
    state = AutonomousState.model_validate(
        {
            "task_id": TASK_ID,
            "repository_path": str(repository),
            "task_description": "d",
            "base_commit": "abc123",
            "status": "paused",
            "plan_required": True,
            "plan_revision": BASE_REVISION,
            "plan_stage_count": STAGE_COUNT,
            "completed_plan_stages": 41,
            "current_plan_stage_id": BOUND_STAGE,
            "stage_count": 42,
        }
    )
    from long_agent_orchestrator.autonomous_plan_runtime import (
        apply_plan_progress,
    )
    from long_agent_orchestrator.stage_runner import (
        STAGE_COMPLETE_RESULT,
    )

    apply_plan_progress(
        state=state,
        repository_path=repository,
        task_directory=task_directory,
        stage_result=STAGE_COMPLETE_RESULT,
        stage_document=_bound_stage_document(),
    )
    escalated = load_autonomous_state(task_directory)
    assert escalated.status == "human_required"
    assert (
        escalated.human_required_reason
        == "verification_infrastructure_unresolved"
    )
    return repository, task_directory


def _forbid_bootstrap(monkeypatch) -> list[str]:
    """Record (and forbid) any bootstrap normalization attempt."""

    import long_agent_orchestrator.autonomous_plan_runtime as apr

    calls: list[str] = []

    def forbidden(plan):
        calls.append("normalize_bootstrap_plan")
        raise AssertionError(
            "bootstrap normalization must never run for a "
            "revised lifetime PLAN"
        )

    monkeypatch.setattr(
        apr,
        "normalize_bootstrap_plan",
        forbidden,
    )
    return calls


def _propose(repository, task_directory):
    return propose_verification_revision(
        state=load_autonomous_state(task_directory),
        task_directory=task_directory,
        repository_path=repository,
        proposed_commands=[GOOD_COMMAND],
        justification="Use a policy-conforming command.",
    )


def test_revised_lifetime_plan_progress_applies(
    tmp_path: Path, monkeypatch
) -> None:
    """45-stage human-revised PLAN converges without bootstrap."""

    repository, task_directory = _escalated_fixture(
        tmp_path, "lifetime"
    )
    proposal = _propose(repository, task_directory)
    bootstrap_calls = _forbid_bootstrap(monkeypatch)

    result = apply_verification_revision(
        state=load_autonomous_state(task_directory),
        task_directory=task_directory,
        repository_path=repository,
        proposal_id=proposal.proposal_id,
    )
    assert result.verification_status == "passed"

    applied = load_autonomous_plan(repository)
    assert applied.revision == BASE_REVISION + 1
    assert len(applied.stages) == STAGE_COUNT
    bound = applied.stages[41]
    assert bound.stage_id == BOUND_STAGE
    assert bound.status == "completed"
    assert bound.attempts == 2
    for index in range(41):
        stage = applied.stages[index]
        assert stage.status == "completed", stage.stage_id
        assert stage.attempts == 1 + ((index + 1) % 3)
        assert (
            stage.completed_stage_number == index + 1
        )
    for index in range(42, STAGE_COUNT):
        assert (
            applied.stages[index].status == "pending"
        )
        assert applied.stages[index].attempts == 0

    persisted = load_autonomous_state(task_directory)
    assert persisted.plan_revision == BASE_REVISION + 1
    assert persisted.plan_stage_count == STAGE_COUNT
    assert persisted.completed_plan_stages == 42
    assert bootstrap_calls == []


def test_faulted_progress_application_stays_resumable(
    tmp_path: Path, monkeypatch
) -> None:
    """A no-op progress application never claims convergence."""

    repository, task_directory = _escalated_fixture(
        tmp_path, "fault"
    )
    proposal = _propose(repository, task_directory)
    _forbid_bootstrap(monkeypatch)

    runs: list[int] = []
    real_run = vr.run_verification_commands

    def counting_run(**kwargs):
        runs.append(1)
        return real_run(**kwargs)

    real_progress = vr.apply_plan_progress

    def no_progress(**kwargs):
        # The application returns without applying anything.
        return None

    monkeypatch.setattr(
        vr, "run_verification_commands", counting_run
    )
    monkeypatch.setattr(
        vr, "apply_plan_progress", no_progress
    )
    with pytest.raises(
        VerificationRevisionApplyError,
        match="stays resumable at result_persisted",
    ):
        apply_verification_revision(
            state=load_autonomous_state(task_directory),
            task_directory=task_directory,
            repository_path=repository,
            proposal_id=proposal.proposal_id,
        )
    journal = load_verification_revision_transaction(
        task_directory,
        proposal.proposal_id,
    )
    assert journal is not None
    assert journal.phase == "result_persisted"
    assert (
        load_autonomous_plan(repository)
        .stages[41]
        .status
        == "in_progress"
    )

    monkeypatch.setattr(
        vr, "apply_plan_progress", real_progress
    )
    result = apply_verification_revision(
        state=load_autonomous_state(task_directory),
        task_directory=task_directory,
        repository_path=repository,
        proposal_id=proposal.proposal_id,
    )
    # Idempotent replay: the durably bound result is never re-run.
    assert runs == [1]
    assert result.verification_status == "passed"
    applied = load_autonomous_plan(repository)
    assert applied.stages[41].status == "completed"
    persisted = load_autonomous_state(task_directory)
    assert persisted.completed_plan_stages == 42
    assert persisted.plan_revision == BASE_REVISION + 1
    journal = load_verification_revision_transaction(
        task_directory,
        proposal.proposal_id,
    )
    assert journal is not None
    assert journal.phase == "converged"


def test_false_converged_legacy_shape_heals_on_replay(
    tmp_path: Path, monkeypatch
) -> None:
    """journal=converged with absent progress repairs on replay."""

    repository, task_directory = _escalated_fixture(
        tmp_path, "legacy"
    )
    proposal = _propose(repository, task_directory)
    bootstrap_calls = _forbid_bootstrap(monkeypatch)

    # Craft the reproduced durable incident shape: the revised PLAN
    # is authoritative, the replacement verification is durably
    # bound, the journal falsely claims convergence, the obsolete
    # boundary artifacts are gone, and the state mirrors stayed at
    # the pre-revision values with the bootstrap rejection error.
    current = load_autonomous_plan(repository)
    revised = build_verification_revised_plan(
        current,
        stage_id=BOUND_STAGE,
        proposed_commands=[GOOD_COMMAND],
    )
    save_autonomous_plan(repository, revised)
    save_verification_result(
        task_directory,
        VerificationRunResult(
            schema_version=1,
            stage_id=BOUND_STAGE,
            repository_path=str(repository),
            started_at="2026-08-28T00:00:00+00:00",
            completed_at="2026-08-28T00:00:01+00:00",
            status="passed",
            passed=True,
            commands=(
                VerificationCommandResult(
                    command=GOOD_COMMAND,
                    executed_command=GOOD_COMMAND,
                    status="passed",
                    exit_code=0,
                    stdout="",
                    stderr="",
                    duration_seconds=0.1,
                ),
            ),
        ),
    )
    save_verification_revision_transaction(
        task_directory,
        VerificationRevisionTransaction(
            proposal_id=proposal.proposal_id,
            task_id=TASK_ID,
            stage_id=BOUND_STAGE,
            base_revision=BASE_REVISION,
            resume_mode="verification",
            phase="converged",
            updated_at="2026-08-28T00:00:02+00:00",
        ),
    )
    from long_agent_orchestrator.verification_definition_admission import (
        clear_verification_definition_failure,
    )

    clear_verification_definition_failure(task_directory)
    verification_preflight_failure_path(
        task_directory
    ).unlink(missing_ok=True)
    from long_agent_orchestrator.autonomous_plan import (
        _plan_snapshot_path,
    )

    _plan_snapshot_path(task_directory).unlink(
        missing_ok=True,
    )
    incident = AutonomousState.model_validate(
        {
            "task_id": TASK_ID,
            "repository_path": str(repository),
            "task_description": "d",
            "base_commit": "abc123",
            "status": "paused",
            "failure_kind": None,
            "last_stage_result": "plan_invalid",
            "last_plan_error": (
                "bootstrap PLAN must not exceed 30 stages, got "
                "45; the lifetime bound of 90 stages only applies "
                "to later human-approved revisions"
            ),
            "last_error": (
                "Persistent plan error: bootstrap PLAN must not "
                "exceed 30 stages, got 45; the lifetime bound of "
                "90 stages only applies to later human-approved "
                "revisions"
            ),
            "plan_required": True,
            "plan_revision": BASE_REVISION,
            "plan_stage_count": STAGE_COUNT,
            "completed_plan_stages": 41,
            "current_plan_stage_id": BOUND_STAGE,
            "stage_count": 42,
        }
    )
    save_autonomous_state(incident, task_directory)

    # The unhealed transaction keeps the action executable — a
    # converged marker alone never suppresses the progress proof.
    eligibility = evaluate_recovery_actions_deep(
        state=incident,
        task_directory=task_directory,
        repository_path=repository,
    )
    assert "revise-verification-definition" in (
        eligibility.admissible_actions
    )

    runs: list[int] = []
    real_run = vr.run_verification_commands

    def counting_run(**kwargs):
        runs.append(1)
        return real_run(**kwargs)

    monkeypatch.setattr(
        vr, "run_verification_commands", counting_run
    )
    result = apply_verification_revision(
        state=load_autonomous_state(task_directory),
        task_directory=task_directory,
        repository_path=repository,
        proposal_id=proposal.proposal_id,
    )
    # The durably bound verification is applied, never re-run.
    assert runs == []
    assert result.verification_status == "passed"
    applied = load_autonomous_plan(repository)
    assert applied.stages[41].status == "completed"
    assert len(applied.stages) == STAGE_COUNT
    persisted = load_autonomous_state(task_directory)
    assert persisted.plan_revision == BASE_REVISION + 1
    assert persisted.completed_plan_stages == 42
    assert persisted.last_error is None
    journal = load_verification_revision_transaction(
        task_directory,
        proposal.proposal_id,
    )
    assert journal is not None
    assert journal.phase == "converged"
    assert bootstrap_calls == []
    assert autonomous_plan_path(repository).exists()


def test_healed_transaction_stays_healed_after_later_revision(
    tmp_path: Path, monkeypatch
) -> None:
    """A later legitimate revision never revives a healed VREV."""

    from long_agent_orchestrator.verification_revision import (
        unhealed_verification_revision_transaction,
    )

    repository, task_directory = _escalated_fixture(
        tmp_path, "historical"
    )
    proposal = _propose(repository, task_directory)
    _forbid_bootstrap(monkeypatch)

    apply_verification_revision(
        state=load_autonomous_state(task_directory),
        task_directory=task_directory,
        repository_path=repository,
        proposal_id=proposal.proposal_id,
    )
    # Fully healed right after the apply.
    assert (
        unhealed_verification_revision_transaction(
            state=load_autonomous_state(task_directory),
            task_directory=task_directory,
            repository_path=repository,
        )
        is None
    )

    # A later legitimate human-approved revision advances the PLAN
    # (here: the same stages at revision 16) and the synchronized
    # state follows it.
    advanced = load_autonomous_plan(repository)
    advanced = advanced.model_copy(deep=True)
    advanced.revision = BASE_REVISION + 2
    save_autonomous_plan(repository, advanced)
    advanced_state = load_autonomous_state(task_directory)
    advanced_state.plan_revision = advanced.revision
    save_autonomous_state(advanced_state, task_directory)

    # The historical 14->15 transaction stays healed, and the action
    # is not advertised solely because of it.
    assert (
        unhealed_verification_revision_transaction(
            state=load_autonomous_state(task_directory),
            task_directory=task_directory,
            repository_path=repository,
        )
        is None
    )
    eligibility = evaluate_recovery_actions_deep(
        state=load_autonomous_state(task_directory),
        task_directory=task_directory,
        repository_path=repository,
    )
    assert "revise-verification-definition" not in (
        eligibility.admissible_actions
    )

    # The strict active-application proof still demands the exact
    # resulting revision: a replay against the advanced plan fails
    # closed instead of converging onto a foreign revision.
    from long_agent_orchestrator.verification_revision import (
        VerificationRevisionApplyError as _ApplyError,
    )

    with pytest.raises(_ApplyError):
        apply_verification_revision(
            state=load_autonomous_state(task_directory),
            task_directory=task_directory,
            repository_path=repository,
            proposal_id=proposal.proposal_id,
        )


def test_foreign_failure_marker_blocks_heal_preserving_bytes(
    tmp_path: Path, monkeypatch
) -> None:
    """An unrelated later failure is never cleared by the heal."""

    repository, task_directory = _escalated_fixture(
        tmp_path, "foreign"
    )
    proposal = _propose(repository, task_directory)
    _forbid_bootstrap(monkeypatch)

    # Same false-converged durable shape as the reproduced incident,
    # but the state carries an unrelated LATER failure marker.
    current = load_autonomous_plan(repository)
    revised = build_verification_revised_plan(
        current,
        stage_id=BOUND_STAGE,
        proposed_commands=[GOOD_COMMAND],
    )
    save_autonomous_plan(repository, revised)
    save_verification_result(
        task_directory,
        VerificationRunResult(
            schema_version=1,
            stage_id=BOUND_STAGE,
            repository_path=str(repository),
            started_at="2026-08-28T00:00:00+00:00",
            completed_at="2026-08-28T00:00:01+00:00",
            status="passed",
            passed=True,
            commands=(
                VerificationCommandResult(
                    command=GOOD_COMMAND,
                    executed_command=GOOD_COMMAND,
                    status="passed",
                    exit_code=0,
                    stdout="",
                    stderr="",
                    duration_seconds=0.1,
                ),
            ),
        ),
    )
    save_verification_revision_transaction(
        task_directory,
        VerificationRevisionTransaction(
            proposal_id=proposal.proposal_id,
            task_id=TASK_ID,
            stage_id=BOUND_STAGE,
            base_revision=BASE_REVISION,
            resume_mode="verification",
            phase="converged",
            updated_at="2026-08-28T00:00:02+00:00",
        ),
    )
    from long_agent_orchestrator.autonomous_plan import (
        _plan_snapshot_path,
    )
    from long_agent_orchestrator.verification_definition_admission import (
        clear_verification_definition_failure,
    )

    clear_verification_definition_failure(task_directory)
    verification_preflight_failure_path(
        task_directory
    ).unlink(missing_ok=True)
    _plan_snapshot_path(task_directory).unlink(missing_ok=True)
    foreign = AutonomousState.model_validate(
        {
            "task_id": TASK_ID,
            "repository_path": str(repository),
            "task_description": "d",
            "base_commit": "abc123",
            "status": "blocked",
            "failure_kind": "process_error",
            "last_stage_result": "error:process_error",
            "last_plan_error": (
                "later unrelated invocation failure"
            ),
            "last_error": "later unrelated invocation failure",
            "plan_required": True,
            "plan_revision": BASE_REVISION,
            "plan_stage_count": STAGE_COUNT,
            "completed_plan_stages": 41,
            "current_plan_stage_id": BOUND_STAGE,
            "stage_count": 42,
        }
    )
    save_autonomous_state(foreign, task_directory)

    plan_bytes = autonomous_plan_path(repository).read_bytes()
    state_bytes = (
        task_directory / "autonomous-state.json"
    ).read_bytes()
    journal_path = (
        task_directory
        / "verification-revision-transactions"
        / f"{proposal.proposal_id}.json"
    )
    journal_bytes = journal_path.read_bytes()

    with pytest.raises(
        VerificationRevisionApplyError,
        match="unrelated failure",
    ):
        apply_verification_revision(
            state=load_autonomous_state(task_directory),
            task_directory=task_directory,
            repository_path=repository,
            proposal_id=proposal.proposal_id,
        )

    # Fail-closed before any authoritative mutation: PLAN, state,
    # and journal bytes are unchanged and no new convergence claim
    # exists; the foreign marker survives untouched.
    assert (
        autonomous_plan_path(repository).read_bytes()
        == plan_bytes
    )
    assert (
        task_directory / "autonomous-state.json"
    ).read_bytes() == state_bytes
    assert journal_path.read_bytes() == journal_bytes
    assert (
        load_autonomous_plan(repository)
        .stages[41]
        .status
        == "in_progress"
    )
    persisted = load_autonomous_state(task_directory)
    assert persisted.failure_kind == "process_error"
    assert (
        persisted.last_error
        == "later unrelated invocation failure"
    )
    journal = load_verification_revision_transaction(
        task_directory,
        proposal.proposal_id,
    )
    assert journal is not None
    assert journal.phase == "converged"
