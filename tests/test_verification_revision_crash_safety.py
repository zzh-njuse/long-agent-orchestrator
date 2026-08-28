"""F2: crash safety of the verification-revision apply transaction.

The apply is a phase-explicit journaled transaction. These tests
inject a crash at every durable write boundary — after each journal
phase, around the PLAN save, the boundary clear, the state restore,
before and after the verification execution, and before the progress
application — and prove that replay resumes exactly the pending step:
no skipped verification (an apply record plus an advanced PLAN is not
convergence), no duplicated durable result application, and no
partial authority left behind.

Frozen execution semantics (second post-review correction C3):
external verification-command execution is AT LEAST ONCE. A crash
after a command produced external effects but before its result is
durably bound may replay the command once; the guarantees are that
exactly one durably bound result is authoritative, that terminal
result is applied to PLAN progress at most once, and replay never
skips a required verification.
"""

from __future__ import annotations

import sys
from pathlib import Path

import pytest

import long_agent_orchestrator.verification_revision as vr
from long_agent_orchestrator.autonomous_plan import (
    load_autonomous_plan,
    save_autonomous_plan,
    save_plan_runtime_snapshot,
)
from long_agent_orchestrator.autonomous_state import (
    AutonomousState,
    load_autonomous_state,
)
from long_agent_orchestrator.verification import (
    VerificationPreflightFailure,
    load_verification_result,
    save_verification_preflight_failure,
    verification_result_path,
)
from long_agent_orchestrator.verification_revision import (
    VerificationRevisionApplyError,
    apply_verification_revision,
    load_verification_revision_transaction,
    propose_verification_revision,
)

TASK_ID = "vrev-crash"
PIPE_COMMAND = "grep -n x f | tail -1"
GOOD_COMMAND = (
    f"{sys.executable} -c "
    + '"print(\'crash-safe\')"'
)


class _Crash(Exception):
    """Injected process death at a write boundary."""


def _write_fixture(
    tmp_path: Path,
    name: str,
) -> tuple[Path, Path, AutonomousState]:
    repository = tmp_path / f"repo-{name}"
    repository.mkdir()
    task_directory = tmp_path / f"task-{name}"
    task_directory.mkdir()

    from long_agent_orchestrator.autonomous_plan import (
        AutonomousPlanDocument,
        AutonomousPlanStage,
    )

    stage = AutonomousPlanStage.model_validate(
        {
            "stage_id": "stage-001",
            "title": "Stage",
            "objective": "Do the work.",
            "dependencies": [],
            "acceptance_criteria": ["Checks."],
            "verification_commands": [PIPE_COMMAND],
            "status": "in_progress",
            "attempts": 1,
        }
    )
    plan = AutonomousPlanDocument(
        task_id=TASK_ID,
        objective="Crash fixture",
        revision=1,
        stages=[stage],
    )
    save_autonomous_plan(repository, plan)
    save_plan_runtime_snapshot(task_directory, plan)

    from long_agent_orchestrator.stage_result import (
        StageResultDocument,
        VerificationResult,
        save_stage_result,
    )

    save_stage_result(
        repository,
        StageResultDocument(
            schema_version=1,
            stage_number=1,
            outcome="stage_complete",
            summary="Done.",
            verification=VerificationResult(
                passed=False,
                commands=[PIPE_COMMAND],
            ),
            human_request=None,
        ),
    )
    save_verification_preflight_failure(
        task_directory,
        VerificationPreflightFailure(
            stage_id="stage-001",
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
            "plan_revision": 1,
            "current_plan_stage_id": "stage-001",
            "stage_count": 1,
        }
    )
    # Drive the production escalation to the motivating hard stop.
    from long_agent_orchestrator.autonomous_plan_runtime import (
        apply_plan_progress,
    )
    from long_agent_orchestrator.stage_result import (
        StageResultDocument as SRD,
    )
    from long_agent_orchestrator.stage_runner import (
        STAGE_COMPLETE_RESULT,
    )

    apply_plan_progress(
        state=state,
        repository_path=repository,
        task_directory=task_directory,
        stage_result=STAGE_COMPLETE_RESULT,
        stage_document=SRD(
            schema_version=1,
            stage_number=1,
            outcome="stage_complete",
            summary="Done.",
            verification=VerificationResult(
                passed=False,
                commands=[PIPE_COMMAND],
            ),
            human_request=None,
        ),
    )
    escalated = load_autonomous_state(task_directory)
    assert escalated.status == "human_required"
    return repository, task_directory, escalated


def _propose(
    state: AutonomousState,
    task_directory: Path,
    repository: Path,
):
    return propose_verification_revision(
        state=state,
        task_directory=task_directory,
        repository_path=repository,
        proposed_commands=[GOOD_COMMAND],
        justification="Use a policy-conforming command.",
    )


def _make_proposal(
    repository: Path,
    task_directory: Path,
    state: AutonomousState,
):
    return _propose(state, task_directory, repository)


class _Recorder:
    def __init__(self, real, crash_after: int) -> None:
        self.real = real
        self.crash_after = crash_after
        self.calls = 0

    def __call__(self, *args, **kwargs):
        self.calls += 1
        result = self.real(*args, **kwargs)
        if self.calls > self.crash_after:
            raise _Crash("injected")
        return result


def _run_with_injected_crash(
    monkeypatch,
    target: str,
    crash_after: int,
    *,
    proposal_id: str,
    repository: Path,
    task_directory: Path,
) -> None:
    """Apply once with an injected crash after N successful calls."""

    real = getattr(vr, target)
    recorder = _Recorder(real, crash_after)
    monkeypatch.setattr(vr, target, recorder)
    with pytest.raises(_Crash):
        apply_verification_revision(
            state=load_autonomous_state(task_directory),
            task_directory=task_directory,
            repository_path=repository,
            proposal_id=proposal_id,
        )
    monkeypatch.setattr(vr, target, real)


def _converge(
    repository: Path,
    task_directory: Path,
    proposal_id: str,
):
    return apply_verification_revision(
        state=load_autonomous_state(task_directory),
        task_directory=task_directory,
        repository_path=repository,
        proposal_id=proposal_id,
    )


def _assert_converged(
    repository: Path,
    task_directory: Path,
    result,
) -> None:
    assert result.phase == "converged"
    plan = load_autonomous_plan(repository)
    assert plan.revision == 2
    assert plan.stages[0].status == "completed"
    assert plan.stages[0].verification_commands == [GOOD_COMMAND]
    executed = load_verification_result(task_directory)
    assert [
        command.command for command in executed.commands
    ] == [GOOD_COMMAND]
    persisted = load_autonomous_state(task_directory)
    assert persisted.status == "paused"


def test_crash_after_prepared_journal_before_apply_record(
    tmp_path: Path, monkeypatch
) -> None:
    repository, task_directory, state = _write_fixture(
        tmp_path, "prepared"
    )
    proposal = _make_proposal(repository, task_directory, state)

    _run_with_injected_crash(
        monkeypatch,
        "save_verification_revision_apply_record",
        0,
        proposal_id=proposal.proposal_id,
        repository=repository,
        task_directory=task_directory,
    )
    journal = load_verification_revision_transaction(
        task_directory,
        proposal.proposal_id,
    )
    assert journal is not None
    assert journal.phase == "prepared"

    result = _converge(
        repository, task_directory, proposal.proposal_id
    )
    _assert_converged(repository, task_directory, result)


def test_crash_after_apply_record_before_plan_save(
    tmp_path: Path, monkeypatch
) -> None:
    repository, task_directory, state = _write_fixture(
        tmp_path, "plan-save"
    )
    proposal = _make_proposal(repository, task_directory, state)

    _run_with_injected_crash(
        monkeypatch,
        "save_autonomous_plan",
        0,
        proposal_id=proposal.proposal_id,
        repository=repository,
        task_directory=task_directory,
    )
    journal = load_verification_revision_transaction(
        task_directory,
        proposal.proposal_id,
    )
    assert journal is not None
    assert journal.phase == "prepared"

    result = _converge(
        repository, task_directory, proposal.proposal_id
    )
    _assert_converged(repository, task_directory, result)


def test_crash_after_plan_save_before_boundary_clear(
    tmp_path: Path, monkeypatch
) -> None:
    repository, task_directory, state = _write_fixture(
        tmp_path, "boundary"
    )
    proposal = _make_proposal(repository, task_directory, state)

    _run_with_injected_crash(
        monkeypatch,
        "clear_verification_definition_failure",
        0,
        proposal_id=proposal.proposal_id,
        repository=repository,
        task_directory=task_directory,
    )
    journal = load_verification_revision_transaction(
        task_directory,
        proposal.proposal_id,
    )
    assert journal.phase == "plan_applied"
    # The escalation boundary is still intact.
    assert (
        task_directory
        / "verification-preflight-failure.json"
    ).exists()

    result = _converge(
        repository, task_directory, proposal.proposal_id
    )
    _assert_converged(repository, task_directory, result)


def test_crash_after_boundary_clear_before_state_restore(
    tmp_path: Path, monkeypatch
) -> None:
    repository, task_directory, state = _write_fixture(
        tmp_path, "restore"
    )
    proposal = _make_proposal(repository, task_directory, state)

    _run_with_injected_crash(
        monkeypatch,
        "restore_human_required_source_state",
        0,
        proposal_id=proposal.proposal_id,
        repository=repository,
        task_directory=task_directory,
    )
    journal = load_verification_revision_transaction(
        task_directory,
        proposal.proposal_id,
    )
    assert journal.phase == "boundary_cleared"

    result = _converge(
        repository, task_directory, proposal.proposal_id
    )
    _assert_converged(repository, task_directory, result)


def test_crash_after_state_restore_before_verification(
    tmp_path: Path, monkeypatch
) -> None:
    """The review's confirmed loss: replay must run the verification.

    On baseline b2669c9 this replay entered the converged shortcut
    (state left HUMAN_REQUIRED, PLAN advanced) and returned success
    with no verification result — silently losing the verification.
    """

    repository, task_directory, state = _write_fixture(
        tmp_path, "before-verification"
    )
    proposal = _make_proposal(repository, task_directory, state)

    runs: list[int] = []
    real_run = vr.run_verification_commands

    def counting_run(**kwargs):
        runs.append(1)
        return real_run(**kwargs)

    monkeypatch.setattr(
        vr, "run_verification_commands", counting_run
    )
    with pytest.raises(_Crash):
        # Crash at the first state save: the transaction is durable
        # (boundary cleared) but verification never started.
        real_save = vr.save_autonomous_state
        counter = {"calls": 0}

        def crashing_save(state_arg, task_dir):
            counter["calls"] += 1
            real_save(state_arg, task_dir)
            if counter["calls"] >= 1:
                raise _Crash("injected")

        monkeypatch.setattr(
            vr, "save_autonomous_state", crashing_save
        )
        apply_verification_revision(
            state=load_autonomous_state(task_directory),
            task_directory=task_directory,
            repository_path=repository,
            proposal_id=proposal.proposal_id,
        )
    monkeypatch.setattr(
        vr, "save_autonomous_state", real_save
    )

    journal = load_verification_revision_transaction(
        task_directory,
        proposal.proposal_id,
    )
    assert journal.phase == "boundary_cleared"
    assert not verification_result_path(task_directory).exists()

    # At-least-once (frozen semantics): the pending verification ran
    # nothing durable before the crash, so replay executes it and
    # binds exactly one durable result.
    result = apply_verification_revision(
        state=load_autonomous_state(task_directory),
        task_directory=task_directory,
        repository_path=repository,
        proposal_id=proposal.proposal_id,
    )
    assert len(runs) == 1
    _assert_converged(repository, task_directory, result)
    assert result.verification_status == "passed"


def test_at_least_once_execution_after_crash_before_result_save(
    tmp_path: Path, monkeypatch
) -> None:
    """At-least-once execution with a single authoritative result.

    A crash after the command executed but before its result was
    persisted leaves no durable evidence of the first attempt, so
    replay MUST execute again (the provider sees two attempts). The
    durable guarantees hold: exactly one bound result is
    authoritative and PLAN progress is applied once.
    """

    repository, task_directory, state = _write_fixture(
        tmp_path, "result-save"
    )
    proposal = _make_proposal(repository, task_directory, state)

    runs: list[int] = []
    real_run = vr.run_verification_commands

    def counting_run(**kwargs):
        runs.append(1)
        real_run(**kwargs)
        # Process dies after execution, before the result is saved.
        raise _Crash("injected")

    monkeypatch.setattr(
        vr, "run_verification_commands", counting_run
    )
    with pytest.raises(_Crash):
        apply_verification_revision(
            state=load_autonomous_state(task_directory),
            task_directory=task_directory,
            repository_path=repository,
            proposal_id=proposal.proposal_id,
        )
    assert not verification_result_path(task_directory).exists()

    def durable_run(**kwargs):
        runs.append(1)
        return real_run(**kwargs)

    monkeypatch.setattr(
        vr, "run_verification_commands", durable_run
    )
    result = _converge(
        repository, task_directory, proposal.proposal_id
    )
    # At-least-once: the first (lost) attempt is permitted, so the
    # provider saw two executions; exactly one durable result is
    # authoritative and progress was applied once.
    assert len(runs) == 2
    _assert_converged(repository, task_directory, result)
    from long_agent_orchestrator.verification import (
        load_verification_result,
    )

    durable = load_verification_result(task_directory)
    assert durable.passed is True
    assert [item.command for item in durable.commands] == [
        GOOD_COMMAND
    ]
    plan_after = load_autonomous_plan(repository)
    assert plan_after.stages[0].status == "completed"
    assert plan_after.stages[0].attempts == 1

    # The durable terminal result is applied at most once: a
    # post-convergence replay executes nothing more and the progress
    # facts stay single-application.
    apply_verification_revision(
        state=load_autonomous_state(task_directory),
        task_directory=task_directory,
        repository_path=repository,
        proposal_id=proposal.proposal_id,
    )
    assert len(runs) == 2
    plan_final = load_autonomous_plan(repository)
    assert plan_final.stages[0].attempts == 1
    assert plan_final.stages[0].status == "completed"


def test_crash_after_result_before_progress(
    tmp_path: Path, monkeypatch
) -> None:
    """Result durable, progress missing: replay applies progress only."""

    repository, task_directory, state = _write_fixture(
        tmp_path, "progress"
    )
    proposal = _make_proposal(repository, task_directory, state)

    runs: list[int] = []
    real_run = vr.run_verification_commands

    def counting_run(**kwargs):
        runs.append(1)
        return real_run(**kwargs)

    monkeypatch.setattr(
        vr, "run_verification_commands", counting_run
    )
    real_progress = vr.apply_plan_progress

    def crashing_progress(**kwargs):
        # Process dies before the progress application mutates
        # anything: the PLAN stays un-converged.
        raise _Crash("injected")

    monkeypatch.setattr(
        vr, "apply_plan_progress", crashing_progress
    )
    # The thrown application surfaces as the resumable transaction
    # error; the journal stays at result_persisted (never a false
    # progress_applied/converged claim).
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

    def durable_run(**kwargs):
        runs.append(1)
        return real_run(**kwargs)

    monkeypatch.setattr(
        vr, "run_verification_commands", durable_run
    )
    monkeypatch.setattr(
        vr, "apply_plan_progress", real_progress
    )

    # The verification result IS durable; the stage is NOT completed.
    assert verification_result_path(task_directory).exists()
    assert (
        load_autonomous_plan(repository).stages[0].status
        != "completed"
    )

    result = _converge(
        repository, task_directory, proposal.proposal_id
    )
    # Progress-only convergence: the durable result is never re-run.
    assert len(runs) == 1
    _assert_converged(repository, task_directory, result)


def test_full_convergence_replay_never_reruns(
    tmp_path: Path, monkeypatch
) -> None:
    """A converged transaction replays without any verification."""

    repository, task_directory, state = _write_fixture(
        tmp_path, "replay"
    )
    proposal = _make_proposal(repository, task_directory, state)

    runs: list[int] = []
    real_run = vr.run_verification_commands

    def counting_run(**kwargs):
        runs.append(1)
        return real_run(**kwargs)

    monkeypatch.setattr(
        vr, "run_verification_commands", counting_run
    )
    apply_verification_revision(
        state=load_autonomous_state(task_directory),
        task_directory=task_directory,
        repository_path=repository,
        proposal_id=proposal.proposal_id,
    )
    assert len(runs) == 1
    evidence_before = verification_result_path(
        task_directory
    ).read_bytes()

    replay = apply_verification_revision(
        state=load_autonomous_state(task_directory),
        task_directory=task_directory,
        repository_path=repository,
        proposal_id=proposal.proposal_id,
    )
    assert replay.replayed is True
    assert replay.phase == "converged"
    assert len(runs) == 1
    assert (
        verification_result_path(task_directory).read_bytes()
        == evidence_before
    )


def test_journal_binding_mismatch_fails_closed(
    tmp_path: Path, monkeypatch
) -> None:
    repository, task_directory, state = _write_fixture(
        tmp_path, "binding"
    )
    proposal = _make_proposal(repository, task_directory, state)

    # Crash after the journal is prepared, then tamper with it.
    _run_with_injected_crash(
        monkeypatch,
        "save_verification_revision_apply_record",
        0,
        proposal_id=proposal.proposal_id,
        repository=repository,
        task_directory=task_directory,
    )
    journal_path = (
        task_directory
        / "verification-revision-transactions"
        / f"{proposal.proposal_id}.json"
    )
    import json as _json

    payload = _json.loads(journal_path.read_text())
    payload["stage_id"] = "stage-999"
    journal_path.write_text(
        _json.dumps(payload), encoding="utf-8"
    )

    with pytest.raises(
        VerificationRevisionApplyError,
        match="does not match the proposal binding",
    ):
        _converge(
            repository, task_directory, proposal.proposal_id
        )


# ── C4: atomic journal replacement ────────────────────────────────


def _journal_replace_crash(
    monkeypatch,
    journal_path: Path,
    *,
    crash_call: int,
    before_replace: bool,
) -> None:
    """Crash exactly at the journal's ``os.replace`` boundary.

    The injection patches ``os.replace`` itself and filters by the
    full destination journal path (the apply record shares the
    journal's filename in a sibling directory), so the temp file is
    already written and fsynced when the crash fires.
    ``before_replace`` never reaches the real replace (the prior
    phase survives and the temp is cleaned up by the writer);
    otherwise the real replace runs first and the crash exposes the
    new phase.
    """

    import os

    real_replace = os.replace
    calls = {"n": 0}

    def wrapper(src, dst):
        if Path(dst) != journal_path:
            return real_replace(src, dst)
        calls["n"] += 1
        if calls["n"] == crash_call and before_replace:
            raise _Crash("injected before replacement")
        result = real_replace(src, dst)
        if calls["n"] == crash_call:
            raise _Crash("injected after replacement")
        return result

    monkeypatch.setattr(
        os,
        "replace",
        wrapper,
    )


def test_journal_initial_write_crash_before_replace(
    tmp_path: Path, monkeypatch
) -> None:
    """No journal exists yet; replay starts the transaction fresh."""

    repository, task_directory, state = _write_fixture(
        tmp_path, "journal-initial-before"
    )
    proposal = _make_proposal(repository, task_directory, state)
    journal_path = (
        task_directory
        / "verification-revision-transactions"
        / f"{proposal.proposal_id}.json"
    )

    _journal_replace_crash(
        monkeypatch,
        journal_path,
        crash_call=1,
        before_replace=True,
    )
    with pytest.raises(_Crash):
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
    assert journal is None
    # The crash fired at the replace boundary: the temp file was
    # written and fsynced, then cleaned up by the writer.
    journal_dir = (
        task_directory / "verification-revision-transactions"
    )
    assert (
        list(journal_dir.glob(".*.tmp"))
        == []
    )

    monkeypatch.undo()
    result = _converge(
        repository, task_directory, proposal.proposal_id
    )
    _assert_converged(repository, task_directory, result)
    assert result.verification_status == "passed"


def test_journal_later_phase_crash_before_replace(
    tmp_path: Path, monkeypatch
) -> None:
    """The prior phase survives; the durable result binds on replay."""

    repository, task_directory, state = _write_fixture(
        tmp_path, "journal-later-before"
    )
    proposal = _make_proposal(repository, task_directory, state)

    # The result file becomes durable, then the process dies before
    # the journal advance past verification_started.
    real_save = vr.save_verification_result

    def crashing_save(task_dir, result):
        real_save(task_dir, result)
        raise _Crash("injected after result save")

    monkeypatch.setattr(
        vr,
        "save_verification_result",
        crashing_save,
    )
    with pytest.raises(_Crash):
        apply_verification_revision(
            state=load_autonomous_state(task_directory),
            task_directory=task_directory,
            repository_path=repository,
            proposal_id=proposal.proposal_id,
        )
    monkeypatch.undo()

    journal = load_verification_revision_transaction(
        task_directory,
        proposal.proposal_id,
    )
    assert journal is not None
    assert journal.phase == "verification_started"

    # The durable result is bound without executing the provider
    # command again, and the transaction converges.
    runs: list[int] = []
    real_run = vr.run_verification_commands

    def counting_run(**kwargs):
        runs.append(1)
        return real_run(**kwargs)

    monkeypatch.setattr(
        vr, "run_verification_commands", counting_run
    )
    result = _converge(
        repository, task_directory, proposal.proposal_id
    )
    assert runs == []
    _assert_converged(repository, task_directory, result)


def test_journal_later_phase_crash_after_replace(
    tmp_path: Path, monkeypatch
) -> None:
    """The new phase is exposed; replay continues from it."""

    repository, task_directory, state = _write_fixture(
        tmp_path, "journal-later-after"
    )
    proposal = _make_proposal(repository, task_directory, state)
    journal_path = (
        task_directory
        / "verification-revision-transactions"
        / f"{proposal.proposal_id}.json"
    )

    _journal_replace_crash(
        monkeypatch,
        journal_path,
        crash_call=3,
        before_replace=False,
    )
    with pytest.raises(_Crash):
        apply_verification_revision(
            state=load_autonomous_state(task_directory),
            task_directory=task_directory,
            repository_path=repository,
            proposal_id=proposal.proposal_id,
        )
    monkeypatch.undo()

    journal = load_verification_revision_transaction(
        task_directory,
        proposal.proposal_id,
    )
    assert journal is not None
    assert journal.phase in {
        "boundary_cleared",
        "verification_started",
        "result_persisted",
    }

    runs: list[int] = []
    real_run = vr.run_verification_commands

    def counting_run(**kwargs):
        runs.append(1)
        return real_run(**kwargs)

    monkeypatch.setattr(
        vr, "run_verification_commands", counting_run
    )
    result = _converge(
        repository, task_directory, proposal.proposal_id
    )
    # No more than the permitted at-least-once retry; the durable
    # result binds and progress is applied once.
    assert len(runs) <= 1
    _assert_converged(repository, task_directory, result)
    plan_final = load_autonomous_plan(repository)
    assert plan_final.stages[0].attempts == 1
