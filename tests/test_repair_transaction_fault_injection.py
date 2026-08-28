"""F4: intent-first, crash-safe multi-artifact repair transactions.

Every R2/R3/R4 repair collects all contradictions before any
authoritative mutation, persists its deterministic immutable intent
record (content-addressed on task/cause/source/target — never the
wall clock) before the first authority write, and converges
idempotently after an injected crash at any write boundary. No
choice_required is ever returned after a mutation; repeated
invocation never duplicates a durable verification result, history,
attempts, revisions, or audit records (external command execution is
at least once; the durability guarantees are on the bound result).
"""

from __future__ import annotations

import errno
import json
import sys
from pathlib import Path

import pytest

import long_agent_orchestrator.plan_recovery as pr
import long_agent_orchestrator.requirement_authority_repair as rar
import long_agent_orchestrator.verification_recovery_reconstruction as vrr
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
    load_plan_recovery_records,
    reconcile_plan_state,
    recover_plan,
)
from long_agent_orchestrator.requirement_authority_repair import (
    load_requirement_authority_repair_records,
    repair_requirement_authority,
)
from long_agent_orchestrator.verification_recovery_reconstruction import (
    load_verification_recovery_repair_records,
    repair_verification_recovery_state,
)

TASK_ID = "f4-injection"
GOOD_COMMAND = (
    f"{sys.executable} -c "
    + '"print(\'f4\')"'
)


class _Crash(Exception):
    """Injected process death at a write boundary."""


def _stage(
    *,
    status: str = "in_progress",
    attempts: int = 1,
) -> AutonomousPlanStage:
    return AutonomousPlanStage.model_validate(
        {
            "stage_id": "stage-001",
            "title": "Stage",
            "objective": "Do the work.",
            "dependencies": [],
            "acceptance_criteria": ["Checks."],
            "verification_commands": [GOOD_COMMAND],
            "status": status,
            "attempts": attempts,
        }
    )


def _plan(
    stages: list[AutonomousPlanStage] | None = None,
    *,
    revision: int = 1,
) -> AutonomousPlanDocument:
    return AutonomousPlanDocument(
        task_id=TASK_ID,
        objective="F4 fixture",
        revision=revision,
        stages=stages or [_stage()],
    )


def _state(
    repository: Path,
    task_directory: Path,
    **overrides: object
) -> AutonomousState:
    fields: dict[str, object] = {
        "task_id": TASK_ID,
        "repository_path": str(repository),
        "task_description": "d",
        "base_commit": "abc123",
        "status": "blocked",
        "failure_kind": "plan_invalid",
        "last_stage_result": "plan_invalid",
        "plan_required": True,
        "plan_revision": 1,
        "current_plan_stage_id": "stage-001",
        "stage_count": 1,
    }
    fields.update(overrides)
    state = AutonomousState.model_validate(fields)
    save_autonomous_state(state, task_directory)
    return state


# ── R3 recover-plan: crash between intent and authority writes ────


def test_recover_plan_intent_survives_crash_before_plan_write(
    tmp_path: Path, monkeypatch
) -> None:
    repository = tmp_path / "repo"
    repository.mkdir()
    task_directory = tmp_path / "task"
    task_directory.mkdir()
    plan = _plan([_stage(attempts=2)])
    save_autonomous_plan(repository, plan)
    save_plan_runtime_snapshot(task_directory, plan)
    autonomous_plan_path(repository).unlink()
    _state(repository, task_directory)

    # Crash after the intent record, before the PLAN write.
    real_save_plan = pr.save_autonomous_plan

    def crashing_save(*args, **kwargs):
        raise _Crash("injected")

    monkeypatch.setattr(pr, "save_autonomous_plan", crashing_save)
    with pytest.raises(_Crash):
        recover_plan(
            state=load_autonomous_state(task_directory),
            task_directory=task_directory,
            repository_path=repository,
        )
    monkeypatch.setattr(
        pr, "save_autonomous_plan", real_save_plan
    )

    # The intent record exists; nothing became authoritative yet.
    records = load_plan_recovery_records(task_directory)
    assert len(records) == 1
    assert records[0].outcome == "recovered"
    assert not autonomous_plan_path(repository).exists()

    # Replay converges onto the SAME record — no duplicate audit.
    result = recover_plan(
        state=load_autonomous_state(task_directory),
        task_directory=task_directory,
        repository_path=repository,
    )
    assert result.choice_required is False
    recovered = load_autonomous_plan(repository)
    assert recovered.stages[0].attempts == 2
    assert len(load_plan_recovery_records(task_directory)) == 1


def test_recover_plan_crash_before_state_save_converges(
    tmp_path: Path, monkeypatch
) -> None:
    repository = tmp_path / "repo"
    repository.mkdir()
    task_directory = tmp_path / "task"
    task_directory.mkdir()
    plan = _plan([_stage(attempts=2)])
    save_autonomous_plan(repository, plan)
    save_plan_runtime_snapshot(task_directory, plan)
    autonomous_plan_path(repository).write_text(
        "{corrupt", encoding="utf-8"
    )
    _state(repository, task_directory)

    real_save_state = pr.save_autonomous_state

    def crashing_save(*args, **kwargs):
        raise _Crash("injected")

    monkeypatch.setattr(pr, "save_autonomous_state", crashing_save)
    with pytest.raises(_Crash):
        recover_plan(
            state=load_autonomous_state(task_directory),
            task_directory=task_directory,
            repository_path=repository,
        )
    monkeypatch.setattr(
        pr, "save_autonomous_state", real_save_state
    )

    result = recover_plan(
        state=load_autonomous_state(task_directory),
        task_directory=task_directory,
        repository_path=repository,
    )
    assert result.choice_required is False
    persisted = load_autonomous_state(task_directory)
    assert persisted.status == "paused"
    assert len(load_plan_recovery_records(task_directory)) == 1


# ── R3 reconcile: contradictions never follow mutations ──────────


def test_reconcile_choice_never_follows_mutation(
    tmp_path: Path, monkeypatch
) -> None:
    repository = tmp_path / "repo"
    repository.mkdir()
    task_directory = tmp_path / "task"
    task_directory.mkdir()

    plan = _plan()
    plan.revision = 7
    save_autonomous_plan(repository, plan)

    _state(
        repository,
        task_directory,
        plan_revision=3,
    )

    saved_plan: list[bytes] = []
    real_save_plan = pr.save_autonomous_plan

    def spying_save(repo, plan_arg):
        saved_plan.append(b"mutated")
        return real_save_plan(repo, plan_arg)

    monkeypatch.setattr(pr, "save_autonomous_plan", spying_save)
    result = reconcile_plan_state(
        state=load_autonomous_state(task_directory),
        task_directory=task_directory,
        repository_path=repository,
    )
    monkeypatch.setattr(
        pr, "save_autonomous_plan", real_save_plan
    )

    # Conflicting history → choice, and NO authority mutation ran.
    assert result.choice_required is True
    assert saved_plan == []
    assert load_autonomous_plan(repository).revision == 7


def test_reconcile_replay_never_duplicates_records(
    tmp_path: Path,
) -> None:
    repository = tmp_path / "repo"
    repository.mkdir()
    task_directory = tmp_path / "task"
    task_directory.mkdir()

    save_autonomous_plan(repository, _plan())
    _state(
        repository,
        task_directory,
        plan_revision=1,
        plan_stage_count=3,
        completed_plan_stages=0,
        current_plan_stage_id=None,
    )

    first = reconcile_plan_state(
        state=load_autonomous_state(task_directory),
        task_directory=task_directory,
        repository_path=repository,
    )
    assert first.choice_required is False
    count_after_first = len(
        load_plan_recovery_records(task_directory)
    )

    # Repeated invocation converges without new audit records.
    second = reconcile_plan_state(
        state=load_autonomous_state(task_directory),
        task_directory=task_directory,
        repository_path=repository,
    )
    assert second.replayed is True
    assert len(
        load_plan_recovery_records(task_directory)
    ) == count_after_first


# ── R2 repair: intent record before every mutation ───────────────


def _r2_fixture(
    tmp_path: Path,
    name: str,
) -> tuple[Path, Path]:
    repository = tmp_path / f"repo-{name}"
    repository.mkdir()
    task_directory = tmp_path / f"task-{name}"
    task_directory.mkdir()
    save_autonomous_plan(repository, _plan())
    base = AutonomousState.model_validate(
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
            "verification_recovery_required": True,
        }
    )
    from long_agent_orchestrator.human_required_escalation import (
        enter_human_required,
    )

    escalated = enter_human_required(
        base,
        reason="verification_recovery_state_invalid",
        detail="fixture",
    )
    save_autonomous_state(escalated, task_directory)
    return repository, task_directory


def _terminal_replay_fixture(
    tmp_path: Path,
    name: str,
) -> tuple[Path, Path]:
    """A converged terminal replay whose pointer was never released."""

    repository, task_directory = _r2_fixture(
        tmp_path, name
    )
    plan = _plan(
        [
            AutonomousPlanStage.model_validate(
                {
                    "stage_id": "stage-001",
                    "title": "Stage",
                    "objective": "Do the work.",
                    "dependencies": [],
                    "acceptance_criteria": ["Checks."],
                    "verification_commands": [GOOD_COMMAND],
                    "status": "completed",
                    "attempts": 1,
                    "completed_stage_number": 1,
                }
            )
        ]
    )
    save_autonomous_plan(repository, plan)

    from long_agent_orchestrator.verification import (
        VerificationCommandResult,
        VerificationRunResult,
        save_verification_result,
    )

    terminal = VerificationRunResult(
        schema_version=1,
        stage_id="stage-001",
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
    )
    save_verification_result(task_directory, terminal)

    from long_agent_orchestrator.verification_recovery import (
        build_verification_recovery_identity,
        create_verification_recovery_episode,
        load_verification_recovery_episode,
        record_verification_recovery_result,
        reserve_verification_recovery_attempt,
    )

    transient = VerificationRunResult(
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
                command=GOOD_COMMAND,
                executed_command=GOOD_COMMAND,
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
    identity = build_verification_recovery_identity(
        task_id=TASK_ID,
        plan_revision=1,
        stage_id="stage-001",
        development_attempt=1,
        commands=[GOOD_COMMAND],
        source_result=transient,
    )
    episode = create_verification_recovery_episode(
        task_directory=task_directory,
        identity=identity,
        source_result=transient,
        commands=[GOOD_COMMAND],
        stage_result_kind="stage_complete",
    )
    reserve_verification_recovery_attempt(
        task_directory=task_directory,
        episode_id=episode.episode_id,
    )
    record_verification_recovery_result(
        task_directory=task_directory,
        episode_id=episode.episode_id,
        attempt_id=(
            load_verification_recovery_episode(
                task_directory,
                episode.episode_id,
            ).attempts[-1].attempt_id
        ),
        result=terminal,
        commands=[GOOD_COMMAND],
    )
    state = load_autonomous_state(task_directory)
    state.verification_recovery_episode_id = (
        episode.episode_id
    )
    save_autonomous_state(state, task_directory)
    return repository, task_directory


def test_r2_intent_record_precedes_mutation(
    tmp_path: Path, monkeypatch
) -> None:
    repository, task_directory = _terminal_replay_fixture(
        tmp_path, "intent-order"
    )

    order: list[str] = []
    real_save_record = (
        vrr.save_verification_recovery_repair_record
    )
    real_save_state = vrr.save_autonomous_state

    def spy_record(task_dir, record):
        order.append("record")
        return real_save_record(task_dir, record)

    def spy_state(*args, **kwargs):
        order.append("state")
        return real_save_state(*args, **kwargs)

    monkeypatch.setattr(
        vrr,
        "save_verification_recovery_repair_record",
        spy_record,
    )
    monkeypatch.setattr(
        vrr, "save_autonomous_state", spy_state
    )
    result = repair_verification_recovery_state(
        state=load_autonomous_state(task_directory),
        task_directory=task_directory,
        repository_path=repository,
    )
    monkeypatch.setattr(
        vrr,
        "save_verification_recovery_repair_record",
        real_save_record,
    )
    monkeypatch.setattr(
        vrr, "save_autonomous_state", real_save_state
    )

    assert result.record.diagnosis == (
        "terminal_replay_already_applied"
    )
    # The immutable intent record precedes the first state mutation.
    assert order.index("record") < order.index("state")
    # Repeated invocation replays without duplicate audit.
    replay = repair_verification_recovery_state(
        state=load_autonomous_state(task_directory),
        task_directory=task_directory,
        repository_path=repository,
    )
    assert replay.replayed is True
    assert len(
        load_verification_recovery_repair_records(
            task_directory
        )
    ) == 1


def test_r2_crash_after_intent_converges(
    tmp_path: Path, monkeypatch
) -> None:
    repository, task_directory = _terminal_replay_fixture(
        tmp_path, "crash-resume"
    )

    real_restore = vrr._restore_routing

    def crashing_restore(*args, **kwargs):
        raise _Crash("injected")

    monkeypatch.setattr(
        vrr, "_restore_routing", crashing_restore
    )
    with pytest.raises(_Crash):
        repair_verification_recovery_state(
            state=load_autonomous_state(task_directory),
            task_directory=task_directory,
            repository_path=repository,
        )
    monkeypatch.setattr(
        vrr, "_restore_routing", real_restore
    )

    # The intent record survived the crash; the state is still in
    # the escalation shape, so the next invocation resumes the SAME
    # transaction instead of duplicating audit.
    records = load_verification_recovery_repair_records(
        task_directory
    )
    assert len(records) == 1

    result = repair_verification_recovery_state(
        state=load_autonomous_state(task_directory),
        task_directory=task_directory,
        repository_path=repository,
    )
    assert result.choice_required is False
    assert result.record.repair_id == records[0].repair_id
    persisted = load_autonomous_state(task_directory)
    assert persisted.status == "paused"
    assert persisted.verification_recovery_required is False
    assert len(
        load_verification_recovery_repair_records(
            task_directory
        )
    ) == 1


# ── R4 authority repair: intent before activation ────────────────


def _r4_fixture(
    tmp_path: Path,
) -> tuple[Path, Path]:
    import subprocess

    repository = tmp_path / "repo-r4"
    (repository / "docs").mkdir(parents=True)
    (repository / "docs" / "requirements.md").write_text(
        "### REQ-F4-001 — F\n\n"
        "Required: yes\nVerification: auto\n\n"
        "Requirement:\nDo it.\n\n"
        "Acceptance:\n- It works.\n\n"
        "Verification Constraints:\n- Run it.\n",
        encoding="utf-8",
    )
    subprocess.run(
        ["git", "init", "-q"], cwd=repository, check=True
    )
    subprocess.run(
        ["git", "add", "-A"], cwd=repository, check=True
    )
    subprocess.run(
        [
            "git",
            "-c",
            "user.email=f@example.invalid",
            "-c",
            "user.name=f",
            "commit",
            "-q",
            "-m",
            "f",
        ],
        cwd=repository,
        check=True,
    )
    task_directory = tmp_path / "task-r4"
    task_directory.mkdir()
    from long_agent_orchestrator.requirement_bootstrap import (
        bootstrap_authoritative_requirement_revision,
    )

    bootstrap_authoritative_requirement_revision(
        repository_path=repository,
        task_directory=task_directory,
        requirement_paths=[Path("docs/requirements.md")],
    )
    from long_agent_orchestrator.audit_runtime import (
        active_requirement_revision_path,
    )

    active_requirement_revision_path(
        task_directory
    ).write_text("{corrupt", encoding="utf-8")
    state = AutonomousState.model_validate(
        {
            "task_id": TASK_ID,
            "repository_path": str(repository),
            "task_description": "d",
            "base_commit": "abc123",
            "status": "blocked",
            "failure_kind": "requirement_revision_invalid",
            "plan_required": True,
        }
    )
    save_autonomous_state(state, task_directory)
    return repository, task_directory


def test_r4_intent_precedes_activation_and_replays(
    tmp_path: Path, monkeypatch
) -> None:
    repository, task_directory = _r4_fixture(tmp_path)

    order: list[str] = []
    real_save = rar._save_record
    real_activate = rar.activate_requirement_revision

    def spy_save(task_dir, record):
        order.append("record")
        return real_save(task_dir, record)

    def spy_activate(**kwargs):
        order.append("activate")
        return real_activate(**kwargs)

    monkeypatch.setattr(rar, "_save_record", spy_save)
    monkeypatch.setattr(
        rar, "activate_requirement_revision", spy_activate
    )
    result = repair_requirement_authority(
        state=load_autonomous_state(task_directory),
        task_directory=task_directory,
        repository_path=repository,
        target_revision="REQREV-000001",
    )
    monkeypatch.setattr(rar, "_save_record", real_save)
    monkeypatch.setattr(
        rar,
        "activate_requirement_revision",
        real_activate,
    )

    assert result.record.action == "pointer_rebuilt"
    assert order.index("record") < order.index("activate")

    # A re-invocation on the converged (paused) state refuses to
    # double-repair, and the audit set stays singular.
    with pytest.raises(
        rar.RequirementAuthorityRepairError
    ):
        repair_requirement_authority(
            state=load_autonomous_state(task_directory),
            task_directory=task_directory,
            repository_path=repository,
            target_revision="REQREV-000001",
        )
    assert len(
        load_requirement_authority_repair_records(
            task_directory
        )
    ) == 1


def test_r4_crash_after_intent_resumes_to_convergence(
    tmp_path: Path, monkeypatch
) -> None:
    repository, task_directory = _r4_fixture(tmp_path)

    real_activate = rar.activate_requirement_revision

    def crashing_activate(**kwargs):
        raise _Crash("injected")

    monkeypatch.setattr(
        rar,
        "activate_requirement_revision",
        crashing_activate,
    )
    with pytest.raises(_Crash):
        repair_requirement_authority(
            state=load_autonomous_state(task_directory),
            task_directory=task_directory,
            repository_path=repository,
            target_revision="REQREV-000001",
        )
    monkeypatch.setattr(
        rar,
        "activate_requirement_revision",
        real_activate,
    )

    # Intent survived; authority untouched; replay converges.
    records = load_requirement_authority_repair_records(
        task_directory
    )
    assert len(records) == 1
    from long_agent_orchestrator.audit_runtime import (
        ActiveRequirementRevisionError,
        load_active_requirement_revision,
    )

    with pytest.raises(ActiveRequirementRevisionError):
        load_active_requirement_revision(
            task_directory=task_directory,
        )

    result = repair_requirement_authority(
        state=load_autonomous_state(task_directory),
        task_directory=task_directory,
        repository_path=repository,
        target_revision="REQREV-000001",
    )
    assert result.record.action == "pointer_rebuilt"
    assert len(
        load_requirement_authority_repair_records(
            task_directory
        )
    ) == 1


def test_r4_crash_after_activation_resumes_healthy(
    tmp_path: Path, monkeypatch
) -> None:
    """Crash after the pointer activation converges via the door."""

    repository, task_directory = _r4_fixture(tmp_path)

    real_activate = rar.activate_requirement_revision

    def crashing_activate(**kwargs):
        real_activate(**kwargs)
        raise _Crash("injected")

    monkeypatch.setattr(
        rar,
        "activate_requirement_revision",
        crashing_activate,
    )
    with pytest.raises(_Crash):
        repair_requirement_authority(
            state=load_autonomous_state(task_directory),
            task_directory=task_directory,
            repository_path=repository,
            target_revision="REQREV-000001",
        )
    monkeypatch.setattr(
        rar,
        "activate_requirement_revision",
        real_activate,
    )

    # The authority is now healthy but the state mirror never
    # converged: the resume door completes the SAME transaction
    # instead of refusing.
    result = repair_requirement_authority(
        state=load_autonomous_state(task_directory),
        task_directory=task_directory,
        repository_path=repository,
        target_revision="REQREV-000001",
    )
    assert result.record.action == "pointer_rebuilt"
    assert len(
        load_requirement_authority_repair_records(
            task_directory
        )
    ) == 1
    persisted = load_autonomous_state(task_directory)
    assert persisted.status == "paused"
    assert persisted.failure_kind is None


def test_r4_new_revision_crash_after_freeze_reuses_revision(
    tmp_path: Path, monkeypatch
) -> None:
    """Crash after the freeze reuses the frozen revision by content."""

    repository, task_directory = _r4_fixture(tmp_path)
    from long_agent_orchestrator.audit_runtime import (
        active_requirement_revision_path,
    )

    active_requirement_revision_path(
        task_directory
    ).unlink()
    (
        task_directory / "requirements" / "REQREV-000001"
    ).rename(tmp_path / "quarantined-f4")

    real_create = rar.create_requirement_revision

    def crashing_create(**kwargs):
        real_create(**kwargs)
        raise _Crash("injected")

    monkeypatch.setattr(
        rar,
        "create_requirement_revision",
        crashing_create,
    )
    with pytest.raises(_Crash):
        repair_requirement_authority(
            state=load_autonomous_state(task_directory),
            task_directory=task_directory,
            repository_path=repository,
            requirement_paths=(Path("docs/requirements.md"),),
            approve_new_revision=True,
        )
    monkeypatch.setattr(
        rar,
        "create_requirement_revision",
        real_create,
    )

    result = repair_requirement_authority(
        state=load_autonomous_state(task_directory),
        task_directory=task_directory,
        repository_path=repository,
        requirement_paths=(Path("docs/requirements.md"),),
        approve_new_revision=True,
    )
    assert result.record.action == "new_revision_frozen"
    # Exactly one frozen revision exists — the crash did not
    # duplicate the freeze — and one audit transaction covers both
    # invocations.
    revisions = sorted(
        path.name
        for path in (
            task_directory / "requirements"
        ).glob("REQREV-*")
    )
    assert revisions == ["REQREV-000001"]
    records = load_requirement_authority_repair_records(
        task_directory
    )
    assert len(records) == 1
    journal = json.loads(
        (
            task_directory
            / "requirement-authority-repair-history"
            / f"{records[0].record_id}.journal.json"
        ).read_text(encoding="utf-8")
    )
    assert journal["phase"] == "converged"
    assert journal["revision_id"] == "REQREV-000001"
    persisted = load_autonomous_state(task_directory)
    assert persisted.status == "paused"


# Deterministic identity: no timestamp-only record ids anywhere.


def test_transaction_ids_are_content_addressed() -> None:
    from long_agent_orchestrator.plan_recovery import (
        _record_id as plan_record_id,
    )

    first = plan_record_id(
        task_id=TASK_ID,
        operation="recover_plan",
        outcome="recovered",
        authority_facts=("a", "b"),
    )
    second = plan_record_id(
        task_id=TASK_ID,
        operation="recover_plan",
        outcome="recovered",
        authority_facts=("a", "b"),
    )
    different = plan_record_id(
        task_id=TASK_ID,
        operation="recover_plan",
        outcome="recovered",
        authority_facts=("a", "c"),
    )
    assert first == second
    assert first != different

    from long_agent_orchestrator.requirement_authority_repair import (
        _record_id as authority_record_id,
    )

    assert authority_record_id(
        task_id=TASK_ID,
        damage="pointer_invalid",
        action="pointer_rebuilt",
        target="REQREV-000001",
        damage_detail="d",
    ) == authority_record_id(
        task_id=TASK_ID,
        damage="pointer_invalid",
        action="pointer_rebuilt",
        target="REQREV-000001",
        damage_detail="d",
    )


# ── R2: crash at each durable mid-transaction write ───────────────


def _r2_terminal_result_fixture(
    tmp_path: Path,
    name: str,
) -> tuple[Path, Path]:
    """A trusted terminal result that was never applied."""

    repository, task_directory = _r2_fixture(
        tmp_path, name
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
    from long_agent_orchestrator.verification_recovery import (
        build_verification_recovery_identity,
        create_verification_recovery_episode,
        reserve_verification_recovery_attempt,
    )

    save_stage_result(
        repository,
        StageResultDocument(
            schema_version=1,
            stage_number=1,
            outcome="stage_complete",
            summary="Development completed.",
            verification=VerificationResult(
                passed=True,
                commands=[GOOD_COMMAND],
            ),
            human_request=None,
        ),
    )
    terminal = VerificationRunResult(
        schema_version=1,
        stage_id="stage-001",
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
    )
    save_verification_result(task_directory, terminal)
    transient = VerificationRunResult(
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
                command=GOOD_COMMAND,
                executed_command=GOOD_COMMAND,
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
    identity = build_verification_recovery_identity(
        task_id=TASK_ID,
        plan_revision=1,
        stage_id="stage-001",
        development_attempt=1,
        commands=[GOOD_COMMAND],
        source_result=transient,
    )
    episode = create_verification_recovery_episode(
        task_directory=task_directory,
        identity=identity,
        source_result=transient,
        commands=[GOOD_COMMAND],
        stage_result_kind="stage_complete",
    )
    reserve_verification_recovery_attempt(
        task_directory=task_directory,
        episode_id=episode.episode_id,
    )
    state = load_autonomous_state(task_directory)
    state.verification_recovery_episode_id = (
        episode.episode_id
    )
    save_autonomous_state(state, task_directory)
    return repository, task_directory


def test_r2_crash_after_ledger_write_resumes_single_record(
    tmp_path: Path, monkeypatch
) -> None:
    repository, task_directory = (
        _r2_terminal_result_fixture(
            tmp_path, "ledger-crash"
        )
    )

    real_record = vrr.record_verification_recovery_result

    def crashing_record(**kwargs):
        real_record(**kwargs)
        raise _Crash("injected")

    monkeypatch.setattr(
        vrr,
        "record_verification_recovery_result",
        crashing_record,
    )
    with pytest.raises(_Crash):
        repair_verification_recovery_state(
            state=load_autonomous_state(task_directory),
            task_directory=task_directory,
            repository_path=repository,
        )
    monkeypatch.setattr(
        vrr,
        "record_verification_recovery_result",
        real_record,
    )

    records = load_verification_recovery_repair_records(
        task_directory
    )
    assert len(records) == 1

    # Replay resumes the SAME transaction; the ledger retry is
    # rejected as historical (append-only), and convergence completes
    # without a second audit record or any verification execution.
    result = repair_verification_recovery_state(
        state=load_autonomous_state(task_directory),
        task_directory=task_directory,
        repository_path=repository,
    )
    assert result.choice_required is False
    assert result.record.repair_id == records[0].repair_id
    from long_agent_orchestrator.verification_recovery import (
        load_verification_recovery_episode,
    )

    episode = load_verification_recovery_episode(
        task_directory,
        records[0].pointer_episode_id,
    )
    assert len(episode.attempts) == 1
    assert episode.attempts[-1].outcome != "running"
    plan_after = load_autonomous_plan(repository)
    assert plan_after.stages[0].status == "completed"
    persisted = load_autonomous_state(task_directory)
    assert persisted.status == "paused"
    assert len(
        load_verification_recovery_repair_records(
            task_directory
        )
    ) == 1


def test_r2_stale_crash_after_result_persist_never_reruns(
    tmp_path: Path, monkeypatch
) -> None:
    repository, task_directory = _r2_fixture(
        tmp_path, "stale-crash"
    )
    from long_agent_orchestrator.stage_result import (
        StageResultDocument,
        VerificationResult,
        save_stage_result,
    )
    from long_agent_orchestrator.verification import (
        VerificationCommandResult,
        VerificationRunResult,
    )
    from long_agent_orchestrator.verification_recovery import (
        build_verification_recovery_identity,
        create_verification_recovery_episode,
    )

    save_stage_result(
        repository,
        StageResultDocument(
            schema_version=1,
            stage_number=1,
            outcome="stage_complete",
            summary="Development completed.",
            verification=VerificationResult(
                passed=True,
                commands=[GOOD_COMMAND],
            ),
            human_request=None,
        ),
    )
    transient = VerificationRunResult(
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
                command=GOOD_COMMAND,
                executed_command=GOOD_COMMAND,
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
    identity = build_verification_recovery_identity(
        task_id=TASK_ID,
        plan_revision=1,
        stage_id="stage-001",
        development_attempt=1,
        commands=[GOOD_COMMAND],
        source_result=transient,
    )
    episode = create_verification_recovery_episode(
        task_directory=task_directory,
        identity=identity,
        source_result=transient,
        commands=[GOOD_COMMAND],
        stage_result_kind="stage_complete",
    )
    plan = _plan()
    plan.revision = 2
    save_autonomous_plan(repository, plan)
    state = load_autonomous_state(task_directory)
    state.plan_revision = 2
    state.verification_recovery_episode_id = (
        episode.episode_id
    )
    save_autonomous_state(state, task_directory)

    executions = 0
    real_run = vrr.run_verification_commands

    def counting_run(**kwargs):
        nonlocal executions
        executions += 1
        return real_run(**kwargs)

    real_save = vrr.save_verification_result

    def crashing_save(task_dir, result):
        real_save(task_dir, result)
        raise _Crash("injected")

    monkeypatch.setattr(
        vrr, "run_verification_commands", counting_run
    )
    monkeypatch.setattr(
        vrr,
        "save_verification_result",
        crashing_save,
    )
    with pytest.raises(_Crash):
        repair_verification_recovery_state(
            state=load_autonomous_state(task_directory),
            task_directory=task_directory,
            repository_path=repository,
        )
    monkeypatch.setattr(
        vrr, "save_verification_result", real_save
    )

    # The execution's result is durable; replay reclassifies to the
    # trusted-result path and applies that durable result without
    # executing the provider command again.
    result = repair_verification_recovery_state(
        state=load_autonomous_state(task_directory),
        task_directory=task_directory,
        repository_path=repository,
    )
    assert result.choice_required is False
    assert executions == 1
    plan_after = load_autonomous_plan(repository)
    assert plan_after.stages[0].status == "completed"
    persisted = load_autonomous_state(task_directory)
    assert persisted.status == "paused"
    assert len(
        load_verification_recovery_repair_records(
            task_directory
        )
    ) == 1


# ── R3 reconcile: crash after the restore write; stranded routing ─


def _reconcile_restore_fixture(
    tmp_path: Path,
) -> tuple[Path, Path]:
    from datetime import UTC, datetime

    from long_agent_orchestrator.plan_revision import (
        PlanRevisionRequest,
    )
    from long_agent_orchestrator.plan_revision_audit import (
        PlanRevisionAuditRecord,
        plan_revision_audit_path,
    )

    repository = tmp_path / "repo-restore"
    repository.mkdir()
    task_directory = tmp_path / "task-restore"
    task_directory.mkdir()

    current = _plan()
    resulting = _plan(
        [
            AutonomousPlanStage.model_validate(
                {
                    "stage_id": "stage-001",
                    "title": "Stage",
                    "objective": "Do the work.",
                    "dependencies": [],
                    "acceptance_criteria": ["Checks."],
                    "verification_commands": [GOOD_COMMAND],
                    "status": "completed",
                    "attempts": 1,
                    "completed_stage_number": 1,
                }
            )
        ]
    )
    resulting.revision = 2
    save_autonomous_plan(repository, current)

    proposed = resulting.model_copy(deep=True)
    for stage in proposed.stages:
        stage.status = "pending"
        stage.attempts = 0
        stage.completed_stage_number = None
        stage.last_summary = None
    request = PlanRevisionRequest(
        request_id="revision-001",
        task_id=TASK_ID,
        base_revision=current.revision,
        requested_by_stage_id="stage-001",
        created_at=datetime(2026, 8, 28, tzinfo=UTC),
        summary="Revise.",
        rationale="Rationale.",
        change_types=["stage_structure"],
        proposed_plan=proposed,
    )
    audit = PlanRevisionAuditRecord(
        request_id="revision-001",
        task_id=TASK_ID,
        decision="approve",
        resolved_at=datetime(2026, 8, 28, tzinfo=UTC),
        human_message="approve",
        current_plan=current,
        request=request,
        resulting_plan=resulting,
    )
    target = plan_revision_audit_path(
        task_directory,
        audit.request_id,
    )
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(
        json.dumps(
            audit.model_dump(mode="json"),
            ensure_ascii=False,
            indent=2,
            default=str,
        )
        + "\n",
        encoding="utf-8",
    )

    state = AutonomousState.model_validate(
        {
            "task_id": TASK_ID,
            "repository_path": str(repository),
            "task_description": "d",
            "base_commit": "abc123",
            "status": "blocked",
            "failure_kind": "plan_incomplete",
            "last_stage_result": "plan_incomplete",
            "plan_required": True,
            "plan_revision": 2,
            "current_plan_stage_id": "stage-001",
            "stage_count": 1,
        }
    )
    save_autonomous_state(state, task_directory)
    return repository, task_directory


def test_reconcile_crash_after_restore_resumes_single_record(
    tmp_path: Path, monkeypatch
) -> None:
    repository, task_directory = (
        _reconcile_restore_fixture(tmp_path)
    )

    writes = 0
    real_save = pr.save_autonomous_plan

    def crashing_save(repo, plan_arg):
        nonlocal writes
        writes += 1
        result = real_save(repo, plan_arg)
        if writes == 1:
            raise _Crash("injected")
        return result

    monkeypatch.setattr(
        pr, "save_autonomous_plan", crashing_save
    )
    with pytest.raises(_Crash):
        reconcile_plan_state(
            state=load_autonomous_state(task_directory),
            task_directory=task_directory,
            repository_path=repository,
        )
    monkeypatch.setattr(
        pr, "save_autonomous_plan", real_save
    )

    # The restored PLAN write survived; replay resumes the SAME
    # transaction and completes the state mirror without a second
    # audit record.
    result = reconcile_plan_state(
        state=load_autonomous_state(task_directory),
        task_directory=task_directory,
        repository_path=repository,
    )
    assert result.choice_required is False
    records = [
        path
        for path in (
            task_directory / "plan-recovery-history"
        ).glob("*.json")
        if not path.name.endswith(".journal.json")
    ]
    assert len(records) == 1
    persisted = load_autonomous_state(task_directory)
    assert persisted.status == "paused"
    assert persisted.plan_revision == 2
    assert persisted.completed_plan_stages == 1
    assert persisted.last_stage_result == "plan_exhausted"
    journal = json.loads(
        (
            task_directory
            / "plan-recovery-history"
            / f"{records[0].stem}.journal.json"
        ).read_text(encoding="utf-8")
    )
    assert journal["phase"] == "converged"


def test_reconcile_stranded_routing_converges(
    tmp_path: Path,
) -> None:
    """Mirrors may agree while routing facts strand the state."""

    repository = tmp_path / "repo-stranded"
    repository.mkdir()
    task_directory = tmp_path / "task-stranded"
    task_directory.mkdir()

    save_autonomous_plan(repository, _plan())
    state = AutonomousState.model_validate(
        {
            "task_id": TASK_ID,
            "repository_path": str(repository),
            "task_description": "d",
            "base_commit": "abc123",
            "status": "blocked",
            "failure_kind": "plan_incomplete",
            "last_stage_result": "plan_incomplete",
            "plan_required": True,
            "plan_revision": 1,
            "current_plan_stage_id": "stage-001",
            "stage_count": 1,
        }
    )
    save_autonomous_state(state, task_directory)

    result = reconcile_plan_state(
        state=load_autonomous_state(task_directory),
        task_directory=task_directory,
        repository_path=repository,
    )
    assert result.choice_required is False
    persisted = load_autonomous_state(task_directory)
    assert persisted.status == "paused"
    assert persisted.failure_kind is None
    assert persisted.handoff_ready is True
    assert persisted.last_stage_result == "stage_complete"


def test_recover_plan_rejects_choice_after_mutation_shape() -> None:
    """recover_plan's choice branch performs no authority write."""

    # choice_required outcomes only ever write the choice artifact
    # and the intent record — asserted structurally by the module's
    # single save_autonomous_plan call living after the choice gate.
    import inspect

    source = inspect.getsource(recover_plan)
    choice_index = source.index("choice_required=True")
    save_index = source.index("save_autonomous_plan")
    assert choice_index < save_index


# ── C4: atomic journal replacement for R2/R3/R4 ───────────────────


def _journal_replace_crash(
    monkeypatch,
    *,
    crash_call: int,
    before_replace: bool,
) -> None:
    """Crash exactly at a journal's ``os.replace`` boundary.

    The injection patches ``os.replace`` itself and filters by the
    destination journal path, so the temp file is already written
    and fsynced when the crash fires. ``before_replace`` never
    reaches the real replace (the prior valid phase survives and the
    temp is cleaned up by the writer); otherwise the real replace
    runs first and the crash exposes the new valid phase.
    """

    import os

    real_replace = os.replace
    calls = {"n": 0}

    def wrapper(src, dst):
        if not str(dst).endswith(".journal.json"):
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


def _stale_episode_fixture(
    tmp_path: Path,
    name: str,
) -> tuple[Path, Path]:
    """An escalated task pointing at a stale recovery episode."""

    repository, task_directory = _r2_fixture(
        tmp_path, name
    )
    from long_agent_orchestrator.stage_result import (
        StageResultDocument,
        VerificationResult,
        save_stage_result,
    )
    from long_agent_orchestrator.verification import (
        VerificationCommandResult,
        VerificationRunResult,
    )
    from long_agent_orchestrator.verification_recovery import (
        build_verification_recovery_identity,
        create_verification_recovery_episode,
    )

    save_stage_result(
        repository,
        StageResultDocument(
            schema_version=1,
            stage_number=1,
            outcome="stage_complete",
            summary="Development completed.",
            verification=VerificationResult(
                passed=True,
                commands=[GOOD_COMMAND],
            ),
            human_request=None,
        ),
    )
    transient = VerificationRunResult(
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
                command=GOOD_COMMAND,
                executed_command=GOOD_COMMAND,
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
    identity = build_verification_recovery_identity(
        task_id=TASK_ID,
        plan_revision=1,
        stage_id="stage-001",
        development_attempt=1,
        commands=[GOOD_COMMAND],
        source_result=transient,
    )
    episode = create_verification_recovery_episode(
        task_directory=task_directory,
        identity=identity,
        source_result=transient,
        commands=[GOOD_COMMAND],
        stage_result_kind="stage_complete",
    )
    plan = _plan()
    plan.revision = 2
    save_autonomous_plan(repository, plan)
    state = load_autonomous_state(task_directory)
    state.plan_revision = 2
    state.verification_recovery_episode_id = (
        episode.episode_id
    )
    save_autonomous_state(state, task_directory)
    return repository, task_directory


def test_r2_journal_advance_crash_after_replace(
    tmp_path: Path, monkeypatch
) -> None:
    """R2: the new phase is exposed; replay applies, never re-runs."""

    repository, task_directory = _stale_episode_fixture(
        tmp_path, "journal-stale"
    )

    executions = 0
    real_run = vrr.run_verification_commands

    def counting_run(**kwargs):
        nonlocal executions
        executions += 1
        return real_run(**kwargs)

    monkeypatch.setattr(
        vrr, "run_verification_commands", counting_run
    )
    # Journal writes: 1 = intent, 2 = verification_persisted.
    _journal_replace_crash(
        monkeypatch,
        crash_call=2,
        before_replace=False,
    )
    with pytest.raises(_Crash):
        repair_verification_recovery_state(
            state=load_autonomous_state(task_directory),
            task_directory=task_directory,
            repository_path=repository,
        )
    monkeypatch.undo()

    journal_path = next(
        (
            task_directory
            / "verification-recovery-repairs"
        ).glob("*.journal.json")
    )
    assert json.loads(
        journal_path.read_text(encoding="utf-8")
    )["phase"] == ("verification_persisted")

    result = repair_verification_recovery_state(
        state=load_autonomous_state(task_directory),
        task_directory=task_directory,
        repository_path=repository,
    )
    assert result.choice_required is False
    # The durable result is applied without a second provider
    # execution beyond the permitted at-least-once retry.
    assert executions == 1
    plan_after = load_autonomous_plan(repository)
    assert plan_after.stages[0].status == "completed"
    persisted = load_autonomous_state(task_directory)
    assert persisted.status == "paused"
    assert len(
        load_verification_recovery_repair_records(
            task_directory
        )
    ) == 1


def test_reconcile_journal_intent_crash_after_replace(
    tmp_path: Path, monkeypatch
) -> None:
    """R3: the initial intent phase is exposed; replay converges."""

    repository, task_directory = (
        _reconcile_restore_fixture(tmp_path)
    )

    _journal_replace_crash(
        monkeypatch,
        crash_call=1,
        before_replace=False,
    )
    with pytest.raises(_Crash):
        reconcile_plan_state(
            state=load_autonomous_state(task_directory),
            task_directory=task_directory,
            repository_path=repository,
        )
    monkeypatch.undo()

    journal_files = [
        path
        for path in (
            task_directory / "plan-recovery-history"
        ).glob("*.journal.json")
    ]
    assert len(journal_files) == 1
    assert json.loads(
        journal_files[0].read_text(encoding="utf-8")
    )["phase"] == ("intent")

    result = reconcile_plan_state(
        state=load_autonomous_state(task_directory),
        task_directory=task_directory,
        repository_path=repository,
    )
    assert result.choice_required is False
    records = [
        path
        for path in (
            task_directory / "plan-recovery-history"
        ).glob("*.json")
        if not path.name.endswith(".journal.json")
    ]
    assert len(records) == 1
    persisted = load_autonomous_state(task_directory)
    assert persisted.status == "paused"
    assert persisted.completed_plan_stages == 1
    assert json.loads(
        journal_files[0].read_text(encoding="utf-8")
    )["phase"] == ("converged")


def test_reconcile_journal_phase_crash_before_replace(
    tmp_path: Path, monkeypatch
) -> None:
    """R3: the prior valid phase survives a torn replace window."""

    repository, task_directory = (
        _reconcile_restore_fixture(tmp_path)
    )

    # Journal writes: 1 = intent, 2 = plan-restored. The PLAN write
    # already happened when the journal advance dies at the replace
    # boundary, so the journal still shows the valid prior phase and
    # the writer cleaned up its temp file.
    _journal_replace_crash(
        monkeypatch,
        crash_call=2,
        before_replace=True,
    )
    with pytest.raises(_Crash):
        reconcile_plan_state(
            state=load_autonomous_state(task_directory),
            task_directory=task_directory,
            repository_path=repository,
        )
    monkeypatch.undo()

    journal_files = [
        path
        for path in (
            task_directory / "plan-recovery-history"
        ).glob("*.journal.json")
    ]
    assert len(journal_files) == 1
    assert json.loads(
        journal_files[0].read_text(encoding="utf-8")
    )["phase"] == ("intent")
    # The crash fired at the replace boundary: the temp file was
    # written and fsynced, then cleaned up by the writer.
    assert (
        list(
            (
                task_directory
                / "plan-recovery-history"
            ).glob(".*.tmp")
        )
        == []
    )
    assert (
        load_autonomous_plan(repository).revision == 2
    )

    result = reconcile_plan_state(
        state=load_autonomous_state(task_directory),
        task_directory=task_directory,
        repository_path=repository,
    )
    assert result.choice_required is False
    records = [
        path
        for path in (
            task_directory / "plan-recovery-history"
        ).glob("*.json")
        if not path.name.endswith(".journal.json")
    ]
    assert len(records) == 1
    persisted = load_autonomous_state(task_directory)
    assert persisted.status == "paused"
    assert persisted.plan_revision == 2


def test_r4_journal_activated_crash_before_replace(
    tmp_path: Path, monkeypatch
) -> None:
    """R4: the prior phase survives; the resume door converges."""

    repository, task_directory = _r4_fixture(tmp_path)

    # Journal writes: 1 = intent, 2 = activated, 3 = converged. The
    # pointer activation is durable when the journal advance to
    # "activated" dies at the replace boundary.
    _journal_replace_crash(
        monkeypatch,
        crash_call=2,
        before_replace=True,
    )
    with pytest.raises(_Crash):
        repair_requirement_authority(
            state=load_autonomous_state(task_directory),
            task_directory=task_directory,
            repository_path=repository,
            target_revision="REQREV-000001",
        )
    monkeypatch.undo()

    journal_files = [
        path
        for path in (
            task_directory
            / "requirement-authority-repair-history"
        ).glob("*.journal.json")
    ]
    assert len(journal_files) == 1
    assert json.loads(
        journal_files[0].read_text(encoding="utf-8")
    )["phase"] == ("intent")

    result = repair_requirement_authority(
        state=load_autonomous_state(task_directory),
        task_directory=task_directory,
        repository_path=repository,
        target_revision="REQREV-000001",
    )
    assert result.record.action == "pointer_rebuilt"
    assert len(
        load_requirement_authority_repair_records(
            task_directory
        )
    ) == 1
    assert json.loads(
        journal_files[0].read_text(encoding="utf-8")
    )["phase"] == ("converged")
    persisted = load_autonomous_state(task_directory)
    assert persisted.status == "paused"
