"""R4: repair of a corrupt Requirement authority.

Ordinary drift stays on the requirement-revision path; this suite
pins the explicit blocked(requirement_revision_invalid) repair:
pointer rebuild / rollback from a validated frozen revision, complete
new frozen revision when nothing survives, evidence preservation of
the damaged authority, PLAN compatibility checking (never a gate),
and fail-closed gates. Requirement truth is never inferred from
product code, model prose, PLAN, or a partial manifest.
"""

from __future__ import annotations

import json
import subprocess
from pathlib import Path

import pytest

from long_agent_orchestrator.audit_runtime import (
    load_active_requirement_revision,
)
from long_agent_orchestrator.autonomous_state import (
    AutonomousState,
    load_autonomous_state,
    save_autonomous_state,
)
from long_agent_orchestrator.requirement_authority_repair import (
    AuthorityDiagnosis,
    RequirementAuthorityRepairError,
    diagnose_requirement_authority,
    load_requirement_authority_repair_records,
    repair_requirement_authority,
)
from long_agent_orchestrator.requirement_bootstrap import (
    bootstrap_authoritative_requirement_revision,
)

TASK_ID = "authority-repair"

_REQUIREMENT_MARKDOWN = """\
### REQ-EX-001 — Example

Required: yes
Verification: auto

Requirement:
Perform the behavior.

Acceptance:
- The behavior is observable.

Verification Constraints:
- Exercise the real runtime path.
"""


def _git_repository(tmp_path: Path) -> Path:
    repository = tmp_path / "repo"
    (repository / "docs").mkdir(parents=True)
    (repository / "docs" / "requirements.md").write_text(
        _REQUIREMENT_MARKDOWN,
        encoding="utf-8",
    )
    subprocess.run(
        ["git", "init", "-q"],
        cwd=repository,
        check=True,
    )
    subprocess.run(
        ["git", "add", "-A"],
        cwd=repository,
        check=True,
    )
    subprocess.run(
        [
            "git",
            "-c",
            "user.email=fixture@example.invalid",
            "-c",
            "user.name=fixture",
            "commit",
            "-q",
            "-m",
            "fixture",
        ],
        cwd=repository,
        check=True,
    )
    return repository


def _task_directory(
    tmp_path: Path,
    repository: Path,
) -> Path:
    task_directory = tmp_path / "task"
    task_directory.mkdir()
    bootstrap_authoritative_requirement_revision(
        repository_path=repository,
        task_directory=task_directory,
        requirement_paths=[Path("docs/requirements.md")],
    )
    return task_directory


def _state(repository: Path) -> AutonomousState:
    return AutonomousState.model_validate(
        {
            "task_id": TASK_ID,
            "repository_path": str(repository),
            "task_description": "Authority repair task.",
            "base_commit": "abc123",
            "status": "blocked",
            "handoff_ready": False,
            "failure_kind": "requirement_revision_invalid",
            "last_stage_result": (
                "requirement_revision_invalid"
            ),
            "plan_required": True,
            "plan_revision": 1,
        }
    )


def test_diagnosis_classifies_pointer_damage(tmp_path: Path) -> None:
    repository = _git_repository(tmp_path)
    task_directory = _task_directory(tmp_path, repository)

    diagnosis = diagnose_requirement_authority(task_directory)
    assert isinstance(diagnosis, AuthorityDiagnosis)
    assert diagnosis.damage == "authority_healthy"

    from long_agent_orchestrator.audit_runtime import (
        active_requirement_revision_path,
    )

    active_requirement_revision_path(task_directory).unlink()
    diagnosis = diagnose_requirement_authority(task_directory)
    assert diagnosis.damage == "pointer_missing"
    assert diagnosis.validated_revisions == (
        "REQREV-000001",
    )

    active_requirement_revision_path(task_directory).write_text(
        "{corrupt",
        encoding="utf-8",
    )
    diagnosis = diagnose_requirement_authority(task_directory)
    assert diagnosis.damage == "pointer_invalid"


def test_pointer_rebuild_preserves_evidence_and_restores(
    tmp_path: Path,
) -> None:
    repository = _git_repository(tmp_path)
    task_directory = _task_directory(tmp_path, repository)

    from long_agent_orchestrator.audit_runtime import (
        active_requirement_revision_path,
    )

    damaged_bytes = b"{corrupt pointer"
    active_requirement_revision_path(task_directory).write_bytes(
        damaged_bytes
    )

    state = _state(repository)
    save_autonomous_state(state, task_directory)

    # An unvalidated target is rejected.
    with pytest.raises(
        RequirementAuthorityRepairError,
        match="not a validated frozen revision",
    ):
        repair_requirement_authority(
            state=state,
            task_directory=task_directory,
            repository_path=repository,
            target_revision="REQREV-000099",
        )

    result = repair_requirement_authority(
        state=state,
        task_directory=task_directory,
        repository_path=repository,
        target_revision="REQREV-000001",
    )
    assert result.record.action == "pointer_rebuilt"
    assert (
        result.record.target_requirement_revision_id
        == "REQREV-000001"
    )

    # The damaged pointer bytes survive as evidence.
    evidence = list(
        (task_directory / "requirement-authority-repair-history")
        .glob("damaged-active-*.json")
    )
    assert evidence
    assert evidence[0].read_bytes() == damaged_bytes

    # The active pointer now resolves with integrity.
    active = load_active_requirement_revision(
        task_directory=task_directory,
    )
    assert active is not None
    assert active[0].requirement_revision_id == (
        "REQREV-000001"
    )

    # Routing is restored and the source guard passes.
    persisted = load_autonomous_state(task_directory)
    assert persisted.status == "paused"

    records = (
        load_requirement_authority_repair_records(
            task_directory
        )
    )
    assert len(records) == 1


def test_broken_active_revision_rolls_back_to_validated(
    tmp_path: Path,
) -> None:
    repository = _git_repository(tmp_path)
    task_directory = _task_directory(tmp_path, repository)

    # Corrupt the frozen bytes of the active revision.
    frozen = (
        task_directory
        / "requirements"
        / "REQREV-000001"
        / "files"
        / "docs"
        / "requirements.md"
    )
    frozen.write_text("tampered bytes", encoding="utf-8")

    diagnosis = diagnose_requirement_authority(task_directory)
    assert diagnosis.damage == "revision_broken"
    # The damaged revision is not a validated candidate.
    assert diagnosis.validated_revisions == ()

    # Freeze a second valid revision from the intact repository
    # sources, then rebuild the pointer to it.
    from long_agent_orchestrator.requirement_revision import (
        create_requirement_revision,
    )

    manifest = create_requirement_revision(
        repository_path=repository,
        task_directory=task_directory,
        requirement_paths=[Path("docs/requirements.md")],
    )
    diagnosis = diagnose_requirement_authority(task_directory)
    assert diagnosis.validated_revisions == (
        "REQREV-000002",
    )

    state = _state(repository)
    save_autonomous_state(state, task_directory)

    result = repair_requirement_authority(
        state=state,
        task_directory=task_directory,
        repository_path=repository,
        target_revision=manifest.requirement_revision_id,
    )
    assert result.record.action == "pointer_rebuilt"
    active = load_active_requirement_revision(
        task_directory=task_directory,
    )
    assert active is not None
    assert active[0].requirement_revision_id == (
        manifest.requirement_revision_id
    )
    # The tampered revision directory is preserved, not deleted.
    assert frozen.exists()


def test_new_revision_when_nothing_survives(tmp_path: Path) -> None:
    repository = _git_repository(tmp_path)
    task_directory = _task_directory(tmp_path, repository)

    from long_agent_orchestrator.audit_runtime import (
        active_requirement_revision_path,
    )

    # Destroy every frozen revision and the pointer.
    active_requirement_revision_path(task_directory).unlink()
    revision_dir = (
        task_directory / "requirements" / "REQREV-000001"
    )
    revision_dir.rename(tmp_path / "quarantined")

    diagnosis = diagnose_requirement_authority(task_directory)
    assert diagnosis.damage == "pointer_missing"
    assert diagnosis.validated_revisions == ()

    state = _state(repository)
    save_autonomous_state(state, task_directory)

    # A new revision requires explicit approval.
    with pytest.raises(
        RequirementAuthorityRepairError,
        match="--approve",
    ):
        repair_requirement_authority(
            state=state,
            task_directory=task_directory,
            repository_path=repository,
            requirement_paths=(
                Path("docs/requirements.md"),
            ),
        )

    result = repair_requirement_authority(
        state=state,
        task_directory=task_directory,
        repository_path=repository,
        requirement_paths=(
            Path("docs/requirements.md"),
        ),
        approve_new_revision=True,
    )
    assert result.record.action == "new_revision_frozen"
    # F4: the immutable intent record binds the exact human source
    # set (the created revision id cannot be known before the freeze
    # it authorizes); the journal and the active pointer carry it.
    assert (
        result.record.target_requirement_revision_id is None
    )
    assert result.record.compatibility_facts[0].startswith(
        "human source set sha256: "
    )
    journal_path = (
        task_directory
        / "requirement-authority-repair-history"
        / f"{result.record.record_id}.journal.json"
    )
    journal = json.loads(
        journal_path.read_text(encoding="utf-8")
    )
    assert journal["phase"] == "converged"
    assert (
        journal["revision_id"] == "REQREV-000001"
    )
    active = load_active_requirement_revision(
        task_directory=task_directory,
    )
    assert active is not None
    assert active[0].requirement_revision_id == (
        "REQREV-000001"
    )


def test_gate_rejects_unrelated_states(tmp_path: Path) -> None:
    repository = _git_repository(tmp_path)
    task_directory = _task_directory(tmp_path, repository)

    state = _state(repository)
    state.status = "paused"
    state.failure_kind = None
    save_autonomous_state(state, task_directory)

    with pytest.raises(
        RequirementAuthorityRepairError,
        match="requirement_revision_invalid",
    ):
        repair_requirement_authority(
            state=state,
            task_directory=task_directory,
            repository_path=repository,
        )

    # A healthy authority cannot be "repaired".
    blocked = _state(repository)
    save_autonomous_state(blocked, task_directory)
    with pytest.raises(
        RequirementAuthorityRepairError,
        match="another cause",
    ):
        repair_requirement_authority(
            state=blocked,
            task_directory=task_directory,
            repository_path=repository,
        )

    # Diagnosis-only mode still records the damage.
    from long_agent_orchestrator.audit_runtime import (
        active_requirement_revision_path,
    )

    active_requirement_revision_path(task_directory).unlink()
    result = repair_requirement_authority(
        state=blocked,
        task_directory=task_directory,
        repository_path=repository,
    )
    assert result.record.action == "diagnosed_only"
    assert "REQREV-000001" in result.detail
    assert json.loads(
        (
            task_directory
            / "requirement-authority-repair-history"
            / f"{result.record.record_id}.json"
        ).read_text(encoding="utf-8")
    )["damage"] == "pointer_missing"
