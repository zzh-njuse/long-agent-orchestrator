"""C1: one request-aware PLAN recovery admission path.

Status projection, CLI gating, and ``recover_plan`` evaluate every
recovery source through the same read-only service: strict
schema/task binding plus canonical no-execution verification
preflight for the snapshot, immutable prior revisions, and an
optional human candidate (which additionally requires explicit
approval and the strict provable-history rules). A sole
forbidden-command source is never advertised and never applied, and
a valid ``--plan-file ... --approve`` request reaches the service
even when the no-candidate projection sees no mechanical source.
"""

from __future__ import annotations

import hashlib
import json
import subprocess
from datetime import UTC, datetime
from pathlib import Path

import pytest

from long_agent_orchestrator.autonomous_plan import (
    AutonomousPlanDocument,
    AutonomousPlanStage,
    autonomous_plan_path,
    load_autonomous_plan,
    save_plan_runtime_snapshot,
)
from long_agent_orchestrator.autonomous_state import (
    AutonomousState,
    load_autonomous_state,
    save_autonomous_state,
)
from long_agent_orchestrator.cli import main
from long_agent_orchestrator.plan_recovery import (
    PlanRecoveryError,
    recover_plan,
)
from long_agent_orchestrator.plan_revision import (
    PlanRevisionRequest,
)
from long_agent_orchestrator.plan_revision_audit import (
    PlanRevisionAuditRecord,
    plan_revision_audit_path,
)
from long_agent_orchestrator.recovery_action_eligibility import (
    evaluate_recovery_actions_deep,
)

TASK_ID = "c1-request-admission"
GOOD_COMMAND = "uv run pytest -q"
PIPE_COMMAND = "grep -n x f | tail -1"


def _stage(
    *,
    command: str = GOOD_COMMAND,
    status: str = "pending",
    attempts: int = 0,
) -> AutonomousPlanStage:
    return AutonomousPlanStage.model_validate(
        {
            "stage_id": "stage-001",
            "title": "Stage",
            "objective": "Do the work.",
            "dependencies": [],
            "acceptance_criteria": ["Checks."],
            "verification_commands": [command],
            "status": status,
            "attempts": attempts,
        }
    )


def _plan(
    *,
    command: str = GOOD_COMMAND,
    revision: int = 1,
) -> AutonomousPlanDocument:
    return AutonomousPlanDocument(
        task_id=TASK_ID,
        objective="C1 fixture",
        revision=revision,
        stages=[_stage(command=command)],
    )


def _git_repo(tmp_path: Path, name: str) -> Path:
    repository = tmp_path / name
    repository.mkdir()
    subprocess.run(
        ["git", "init", "-q"],
        cwd=repository,
        check=True,
    )
    subprocess.run(
        [
            "git",
            "-c",
            "user.email=c1@example.invalid",
            "-c",
            "user.name=c1",
            "commit",
            "-q",
            "--allow-empty",
            "-m",
            "c1",
        ],
        cwd=repository,
        check=True,
    )
    return repository


def _blocked_state(
    repository: Path,
    task_directory: Path,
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
        }
    )
    save_autonomous_state(state, task_directory)
    return state


def _candidate_file(
    tmp_path: Path,
    plan: AutonomousPlanDocument,
) -> Path:
    path = tmp_path / "candidate-c1.json"
    path.write_text(
        json.dumps(plan.model_dump(mode="json")),
        encoding="utf-8",
    )
    return path


def _write_prior_revision_audit(
    task_directory: Path,
    resulting: AutonomousPlanDocument,
) -> None:
    current = resulting.model_copy(deep=True)
    current.revision = resulting.revision - 1
    proposed = resulting.model_copy(deep=True)
    for stage in proposed.stages:
        stage.status = "pending"
        stage.attempts = 0
        stage.completed_stage_number = None
        stage.last_summary = None
    request = PlanRevisionRequest(
        request_id="revision-c1",
        task_id=TASK_ID,
        base_revision=current.revision,
        requested_by_stage_id="stage-001",
        created_at=datetime(2026, 8, 28, tzinfo=UTC),
        summary="s",
        rationale="r",
        change_types=["stage_structure"],
        proposed_plan=proposed,
    )
    record = PlanRevisionAuditRecord(
        request_id="revision-c1",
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


def test_forbidden_snapshot_sole_source_never_advertised_or_applied(
    tmp_path: Path,
) -> None:
    repository = _git_repo(tmp_path, "repo-snap")
    task_directory = tmp_path / "task-snap"
    task_directory.mkdir()

    save_plan_runtime_snapshot(
        task_directory,
        _plan(command=PIPE_COMMAND),
    )
    _blocked_state(repository, task_directory)
    assert not autonomous_plan_path(repository).exists()

    projection = evaluate_recovery_actions_deep(
        state=load_autonomous_state(task_directory),
        task_directory=task_directory,
        repository_path=repository,
    )
    assert "recover-plan" not in (
        projection.admissible_actions
    )
    assert any(
        "fails canonical verification admission" in reason
        for reason in projection.rejection_reasons(
            "recover-plan"
        )
    )

    result = recover_plan(
        state=load_autonomous_state(task_directory),
        task_directory=task_directory,
        repository_path=repository,
    )
    assert result.choice_required is True
    assert not autonomous_plan_path(repository).exists()


def test_forbidden_prior_revision_sole_source_rejected(
    tmp_path: Path,
) -> None:
    repository = _git_repo(tmp_path, "repo-prior")
    task_directory = tmp_path / "task-prior"
    task_directory.mkdir()

    _write_prior_revision_audit(
        task_directory,
        _plan(command=PIPE_COMMAND, revision=2),
    )
    _blocked_state(repository, task_directory)

    projection = evaluate_recovery_actions_deep(
        state=load_autonomous_state(task_directory),
        task_directory=task_directory,
        repository_path=repository,
    )
    assert "recover-plan" not in (
        projection.admissible_actions
    )
    assert any(
        "fails canonical verification admission" in reason
        for reason in projection.rejection_reasons(
            "recover-plan"
        )
    )

    result = recover_plan(
        state=load_autonomous_state(task_directory),
        task_directory=task_directory,
        repository_path=repository,
    )
    assert result.choice_required is True
    assert not autonomous_plan_path(repository).exists()


def _cli_fixture(
    tmp_path: Path,
) -> tuple[Path, Path, Path]:
    repository = _git_repo(tmp_path, "repo-cli")
    state_root = tmp_path / "state"
    task_id = "task-c1-cli"
    slug = "task-c1-cli"
    digest = hashlib.sha256(
        task_id.encode("utf-8")
    ).hexdigest()[:12]
    task_directory = (
        state_root / "tasks" / f"{slug}-{digest}"
    )
    task_directory.mkdir(parents=True)
    _blocked_state(repository, task_directory)
    return repository, state_root, task_directory


def test_valid_approved_candidate_reaches_service_through_cli(
    tmp_path: Path,
) -> None:
    repository, state_root, task_directory = (
        _cli_fixture(tmp_path)
    )
    candidate = _candidate_file(
        tmp_path,
        _plan(command=GOOD_COMMAND),
    )

    exit_code = main(
        [
            "autonomous-recover-plan",
            "--task-id",
            "task-c1-cli",
            "--state-root",
            str(state_root),
            "--plan-file",
            str(candidate),
            "--approve",
        ]
    )
    # 2 is the CLI rejection code; a recovered-then-paused task
    # reports the autonomous paused outcome instead.
    assert exit_code != 2
    recovered = load_autonomous_plan(repository)
    assert recovered.task_id == TASK_ID
    persisted = load_autonomous_state(task_directory)
    assert persisted.status == "paused"


def test_candidate_without_approval_rejected_shared_reason(
    tmp_path: Path,
    capsys,
) -> None:
    repository, state_root, task_directory = (
        _cli_fixture(tmp_path)
    )
    candidate = _candidate_file(
        tmp_path,
        _plan(command=GOOD_COMMAND),
    )
    state_bytes = (
        task_directory / "autonomous-state.json"
    ).read_bytes()

    exit_code = main(
        [
            "autonomous-recover-plan",
            "--task-id",
            "task-c1-cli",
            "--state-root",
            str(state_root),
            "--plan-file",
            str(candidate),
        ]
    )
    assert exit_code == 2
    # The shared service reason — not the projection's generic
    # no-source text — explains the rejection.
    assert "requires explicit --approve" in capsys.readouterr().err
    assert not autonomous_plan_path(repository).exists()
    assert (
        task_directory / "autonomous-state.json"
    ).read_bytes() == state_bytes


def test_corrupt_ledger_fails_closed_preserving_bytes(
    tmp_path: Path,
    capsys,
) -> None:
    """C2: invalid history never becomes empty attempt bounds."""

    repository, state_root, task_directory = (
        _cli_fixture(tmp_path)
    )
    # A corrupt ledger that once proved development_attempt 2 for
    # stage-001; the approved candidate's attempts sit below that
    # intended bound and must not slip through as "no bounds".
    ledger_path = (
        task_directory / "verification-recovery.json"
    )
    ledger_path.write_text(
        "{corrupt-ledger",
        encoding="utf-8",
    )
    candidate = _candidate_file(
        tmp_path,
        _plan(),
    )
    state_bytes = (
        task_directory / "autonomous-state.json"
    ).read_bytes()
    ledger_bytes = ledger_path.read_bytes()

    exit_code = main(
        [
            "autonomous-recover-plan",
            "--task-id",
            "task-c1-cli",
            "--state-root",
            str(state_root),
            "--plan-file",
            str(candidate),
            "--approve",
        ]
    )
    assert exit_code == 2
    assert "ledger is unreadable" in capsys.readouterr().err
    # Byte-for-byte non-mutation: PLAN, state, ledger, and audit.
    assert not autonomous_plan_path(repository).exists()
    assert (
        task_directory / "autonomous-state.json"
    ).read_bytes() == state_bytes
    assert ledger_path.read_bytes() == ledger_bytes
    history = task_directory / "plan-recovery-history"
    assert not history.exists() or not any(
        path.name.endswith(".json")
        for path in history.glob("*.json")
        if not path.name.endswith(".journal.json")
    )

    # The service-level verdict carries the same typed rejection.
    from long_agent_orchestrator.plan_recovery import (
        evaluate_plan_recovery_sources,
    )

    admission = evaluate_plan_recovery_sources(
        state=load_autonomous_state(task_directory),
        task_directory=task_directory,
        repository_path=repository,
        candidate_path=candidate,
        approve_candidate=True,
    )
    assert admission.admitted is None
    assert admission.invalid_history is not None
    with pytest.raises(PlanRecoveryError) as raised:
        recover_plan(
            state=load_autonomous_state(task_directory),
            task_directory=task_directory,
            repository_path=repository,
            candidate_path=candidate,
            approve_candidate=True,
        )
    assert "ledger is unreadable" in str(raised.value)
    assert not autonomous_plan_path(repository).exists()


def test_invalid_candidate_rejected_before_authority_mutation(
    tmp_path: Path,
    capsys,
) -> None:
    repository, state_root, task_directory = (
        _cli_fixture(tmp_path)
    )
    candidate = _candidate_file(
        tmp_path,
        _plan(command=PIPE_COMMAND),
    )
    state_bytes = (
        task_directory / "autonomous-state.json"
    ).read_bytes()

    exit_code = main(
        [
            "autonomous-recover-plan",
            "--task-id",
            "task-c1-cli",
            "--state-root",
            str(state_root),
            "--plan-file",
            str(candidate),
            "--approve",
        ]
    )
    assert exit_code == 2
    assert "fails canonical verification admission" in (
        capsys.readouterr().err
    )
    assert not autonomous_plan_path(repository).exists()
    assert (
        task_directory / "autonomous-state.json"
    ).read_bytes() == state_bytes

    # The service-level rejection carries the shared reason.
    with pytest.raises(PlanRecoveryError) as raised:
        recover_plan(
            state=load_autonomous_state(task_directory),
            task_directory=task_directory,
            repository_path=repository,
            candidate_path=candidate,
            approve_candidate=True,
        )
    assert "fails canonical verification admission" in str(
        raised.value
    )
    assert not autonomous_plan_path(repository).exists()
