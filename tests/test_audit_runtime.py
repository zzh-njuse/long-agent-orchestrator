"""Tests for Controller-owned Task Audit runtime bootstrap."""

import json
import subprocess
from pathlib import Path

import pytest

from long_agent_orchestrator.audit_runtime import (
    ActiveRequirementRevisionError,
    AuditContextError,
    activate_requirement_revision,
    active_requirement_revision_path,
    audit_context_path,
    audit_cycle_directory,
    bootstrap_audit_runtime,
    create_audit_context,
    load_active_requirement_revision,
    load_audit_context,
)
from long_agent_orchestrator.project_snapshot import (
    load_project_snapshot,
)
from long_agent_orchestrator.requirement_revision import (
    RequirementRevisionIntegrityError,
    create_requirement_revision,
)
from long_agent_orchestrator.requirement_state import (
    load_requirement_state,
)


def _git(
    repository: Path,
    *args: str,
) -> str:
    result = subprocess.run(
        [
            "git",
            "-C",
            str(repository),
            *args,
        ],
        check=True,
        capture_output=True,
        text=True,
    )

    return result.stdout.strip()


def _make_repo(
    tmp_path: Path,
) -> Path:
    repo = tmp_path / "repo"
    repo.mkdir()

    _git(
        repo,
        "init",
        "-q",
    )
    _git(
        repo,
        "config",
        "user.email",
        "test@example.com",
    )
    _git(
        repo,
        "config",
        "user.name",
        "Test User",
    )

    (repo / "README.md").write_text(
        "# test\n",
        encoding="utf-8",
    )

    _git(
        repo,
        "add",
        "README.md",
    )
    _git(
        repo,
        "commit",
        "-q",
        "-m",
        "initial",
    )

    return repo


def _requirement_text(
    requirement_id: str = "REQ-AUTO",
    *,
    verification: str = "auto",
    required: str = "yes",
) -> str:
    return f"""\
# Authoritative Requirements

## Functional Requirements

### {requirement_id} — Example

Required: {required}
Verification: {verification}

Requirement:
Perform the required behavior.

Acceptance:
- The behavior is externally observable.

Failure Behavior:
- The operation fails safely.
"""


def _create_revision(
    *,
    repo: Path,
    task: Path,
    requirement_id: str = "REQ-AUTO",
    verification: str = "auto",
):
    source = (
        repo
        / f"{requirement_id}.md"
    )

    source.write_text(
        _requirement_text(
            requirement_id,
            verification=verification,
        ),
        encoding="utf-8",
    )

    return create_requirement_revision(
        repository_path=repo,
        task_directory=task,
        source_paths=[source],
    )


def test_active_pointer_path_uses_requirements_root(
    tmp_path: Path,
) -> None:
    assert active_requirement_revision_path(
        tmp_path / "task"
    ) == (
        tmp_path
        / "task"
        / "requirements"
        / "active.json"
    )


def test_activate_and_load_requirement_revision(
    tmp_path: Path,
) -> None:
    repo = _make_repo(tmp_path)
    task = tmp_path / "task"

    revision = _create_revision(
        repo=repo,
        task=task,
    )

    pointer = activate_requirement_revision(
        task_directory=task,
        requirement_revision_id=(
            revision.requirement_revision_id
        ),
    )

    assert (
        pointer.requirement_revision_id
        == "REQREV-000001"
    )

    loaded = load_active_requirement_revision(
        task_directory=task
    )

    assert loaded is not None

    loaded_pointer, loaded_manifest = loaded

    assert loaded_pointer == pointer
    assert (
        loaded_manifest.requirement_revision_id
        == "REQREV-000001"
    )


def test_missing_active_pointer_is_legacy_none(
    tmp_path: Path,
) -> None:
    assert (
        load_active_requirement_revision(
            task_directory=(
                tmp_path / "task"
            )
        )
        is None
    )


def test_active_pointer_rejects_unknown_field(
    tmp_path: Path,
) -> None:
    task = tmp_path / "task"
    path = active_requirement_revision_path(
        task
    )
    path.parent.mkdir(
        parents=True,
    )

    path.write_text(
        json.dumps(
            {
                "schema_version": 1,
                "requirement_revision_id": (
                    "REQREV-000001"
                ),
                "activated_at": (
                    "2026-08-03T08:00:00+00:00"
                ),
                "unexpected": True,
            }
        ),
        encoding="utf-8",
    )

    with pytest.raises(
        ActiveRequirementRevisionError,
        match="unexpected",
    ):
        load_active_requirement_revision(
            task_directory=task
        )


def test_active_pointer_rejects_timezone_free_timestamp(
    tmp_path: Path,
) -> None:
    task = tmp_path / "task"
    path = active_requirement_revision_path(
        task
    )
    path.parent.mkdir(
        parents=True,
    )

    path.write_text(
        json.dumps(
            {
                "schema_version": 1,
                "requirement_revision_id": (
                    "REQREV-000001"
                ),
                "activated_at": (
                    "2026-08-03T08:00:00"
                ),
            }
        ),
        encoding="utf-8",
    )

    with pytest.raises(
        ActiveRequirementRevisionError,
        match="timezone",
    ):
        load_active_requirement_revision(
            task_directory=task
        )


def test_active_pointer_requires_real_integral_revision(
    tmp_path: Path,
) -> None:
    task = tmp_path / "task"
    path = active_requirement_revision_path(
        task
    )
    path.parent.mkdir(
        parents=True,
    )

    path.write_text(
        json.dumps(
            {
                "schema_version": 1,
                "requirement_revision_id": (
                    "REQREV-000001"
                ),
                "activated_at": (
                    "2026-08-03T08:00:00+00:00"
                ),
            }
        ),
        encoding="utf-8",
    )

    with pytest.raises(
        RequirementRevisionIntegrityError,
    ):
        load_active_requirement_revision(
            task_directory=task
        )


def test_newer_revision_does_not_change_active_pointer(
    tmp_path: Path,
) -> None:
    repo = _make_repo(tmp_path)
    task = tmp_path / "task"

    first = _create_revision(
        repo=repo,
        task=task,
        requirement_id="REQ-FIRST",
    )

    activate_requirement_revision(
        task_directory=task,
        requirement_revision_id=(
            first.requirement_revision_id
        ),
    )

    second = _create_revision(
        repo=repo,
        task=task,
        requirement_id="REQ-SECOND",
    )

    assert (
        second.requirement_revision_id
        == "REQREV-000002"
    )

    active = load_active_requirement_revision(
        task_directory=task
    )

    assert active is not None
    pointer, _ = active

    assert (
        pointer.requirement_revision_id
        == "REQREV-000001"
    )


def test_explicit_reactivation_changes_pointer(
    tmp_path: Path,
) -> None:
    repo = _make_repo(tmp_path)
    task = tmp_path / "task"

    first = _create_revision(
        repo=repo,
        task=task,
        requirement_id="REQ-FIRST",
    )
    second = _create_revision(
        repo=repo,
        task=task,
        requirement_id="REQ-SECOND",
    )

    activate_requirement_revision(
        task_directory=task,
        requirement_revision_id=(
            first.requirement_revision_id
        ),
    )

    activate_requirement_revision(
        task_directory=task,
        requirement_revision_id=(
            second.requirement_revision_id
        ),
    )

    active = load_active_requirement_revision(
        task_directory=task
    )

    assert active is not None
    pointer, _ = active

    assert (
        pointer.requirement_revision_id
        == "REQREV-000002"
    )


def test_audit_cycle_and_context_paths(
    tmp_path: Path,
) -> None:
    task = tmp_path / "task"

    assert audit_cycle_directory(
        task,
        7,
    ) == (
        task
        / "audit"
        / "cycle-007"
    )

    assert audit_context_path(
        task,
        7,
    ) == (
        task
        / "audit"
        / "cycle-007"
        / "audit-context.json"
    )


def test_create_and_load_audit_context_round_trip(
    tmp_path: Path,
) -> None:
    task = tmp_path / "task"

    created = create_audit_context(
        task_directory=task,
        audit_cycle=1,
        requirement_revision_id=(
            "REQREV-000001"
        ),
        project_snapshot_id=(
            "SNAP-000001"
        ),
    )

    loaded = load_audit_context(
        task_directory=task,
        audit_cycle=1,
    )

    assert loaded == created


def test_audit_context_is_immutable(
    tmp_path: Path,
) -> None:
    task = tmp_path / "task"

    create_audit_context(
        task_directory=task,
        audit_cycle=1,
        requirement_revision_id=(
            "REQREV-000001"
        ),
        project_snapshot_id=(
            "SNAP-000001"
        ),
    )

    with pytest.raises(
        AuditContextError,
        match="immutable",
    ):
        create_audit_context(
            task_directory=task,
            audit_cycle=1,
            requirement_revision_id=(
                "REQREV-000001"
            ),
            project_snapshot_id=(
                "SNAP-000002"
            ),
        )


def test_audit_context_rejects_unknown_field(
    tmp_path: Path,
) -> None:
    task = tmp_path / "task"

    create_audit_context(
        task_directory=task,
        audit_cycle=1,
        requirement_revision_id=(
            "REQREV-000001"
        ),
        project_snapshot_id=(
            "SNAP-000001"
        ),
    )

    path = audit_context_path(
        task,
        1,
    )

    payload = json.loads(
        path.read_text(
            encoding="utf-8"
        )
    )
    payload["verdict"] = "verified"

    path.write_text(
        json.dumps(
            payload,
            indent=2,
        )
        + "\n",
        encoding="utf-8",
    )

    with pytest.raises(
        AuditContextError,
        match="verdict",
    ):
        load_audit_context(
            task_directory=task,
            audit_cycle=1,
        )


def test_audit_context_cycle_must_match_storage(
    tmp_path: Path,
) -> None:
    task = tmp_path / "task"

    create_audit_context(
        task_directory=task,
        audit_cycle=1,
        requirement_revision_id=(
            "REQREV-000001"
        ),
        project_snapshot_id=(
            "SNAP-000001"
        ),
    )

    path = audit_context_path(
        task,
        1,
    )

    payload = json.loads(
        path.read_text(
            encoding="utf-8"
        )
    )
    payload["audit_cycle"] = 2

    path.write_text(
        json.dumps(
            payload,
            indent=2,
        )
        + "\n",
        encoding="utf-8",
    )

    with pytest.raises(
        AuditContextError,
        match="audit_cycle",
    ):
        load_audit_context(
            task_directory=task,
            audit_cycle=1,
        )


def test_bootstrap_without_active_revision_is_noop(
    tmp_path: Path,
) -> None:
    repo = _make_repo(tmp_path)
    task = tmp_path / "task"

    result = bootstrap_audit_runtime(
        repository_path=repo,
        task_directory=task,
    )

    assert result is None
    assert not (
        task
        / "audit"
    ).exists()


def test_bootstrap_creates_bound_runtime_artifacts(
    tmp_path: Path,
) -> None:
    repo = _make_repo(tmp_path)
    task = tmp_path / "task"

    revision = _create_revision(
        repo=repo,
        task=task,
    )

    activate_requirement_revision(
        task_directory=task,
        requirement_revision_id=(
            revision.requirement_revision_id
        ),
    )

    result = bootstrap_audit_runtime(
        repository_path=repo,
        task_directory=task,
    )

    assert result is not None

    assert (
        result.active_revision
        .requirement_revision_id
        == "REQREV-000001"
    )
    assert (
        result.project_snapshot
        .project_snapshot_id
        == "SNAP-000001"
    )
    assert (
        result.audit_context
        .audit_cycle
        == 1
    )

    assert (
        result.audit_context
        .requirement_revision_id
        == "REQREV-000001"
    )
    assert (
        result.audit_context
        .project_snapshot_id
        == "SNAP-000001"
    )

    assert (
        result.requirement_state
        .requirement_revision_id
        == "REQREV-000001"
    )
    assert (
        result.requirement_state
        .project_snapshot_id
        == "SNAP-000001"
    )
    assert (
        result.requirement_state
        .audit_cycle
        == 1
    )

    assert (
        result.requirement_state
        .requirements[
            "REQ-AUTO"
        ]
        .automated_status
        == "pending"
    )


def test_bootstrap_artifacts_load_independently(
    tmp_path: Path,
) -> None:
    repo = _make_repo(tmp_path)
    task = tmp_path / "task"

    revision = _create_revision(
        repo=repo,
        task=task,
    )

    activate_requirement_revision(
        task_directory=task,
        requirement_revision_id=(
            revision.requirement_revision_id
        ),
    )

    result = bootstrap_audit_runtime(
        repository_path=repo,
        task_directory=task,
    )

    assert result is not None

    snapshot = load_project_snapshot(
        task_directory=task,
        project_snapshot_id=(
            result.project_snapshot
            .project_snapshot_id
        ),
    )
    context = load_audit_context(
        task_directory=task,
        audit_cycle=1,
    )
    state = load_requirement_state(
        task_directory=task
    )

    assert (
        snapshot.project_snapshot_id
        == context.project_snapshot_id
        == state.project_snapshot_id
    )
    assert (
        context.requirement_revision_id
        == state.requirement_revision_id
        == "REQREV-000001"
    )
    assert (
        context.audit_cycle
        == state.audit_cycle
        == 1
    )


def test_second_bootstrap_gets_fresh_snapshot_and_cycle(
    tmp_path: Path,
) -> None:
    repo = _make_repo(tmp_path)
    task = tmp_path / "task"

    revision = _create_revision(
        repo=repo,
        task=task,
    )

    activate_requirement_revision(
        task_directory=task,
        requirement_revision_id=(
            revision.requirement_revision_id
        ),
    )

    first = bootstrap_audit_runtime(
        repository_path=repo,
        task_directory=task,
    )
    second = bootstrap_audit_runtime(
        repository_path=repo,
        task_directory=task,
    )

    assert first is not None
    assert second is not None

    assert (
        first.project_snapshot
        .project_snapshot_id
        == "SNAP-000001"
    )
    assert (
        second.project_snapshot
        .project_snapshot_id
        == "SNAP-000002"
    )

    assert (
        first.project_snapshot
        .fingerprint
        == second.project_snapshot
        .fingerprint
    )

    assert (
        first.audit_context
        .audit_cycle
        == 1
    )
    assert (
        second.audit_context
        .audit_cycle
        == 2
    )

    current_state = load_requirement_state(
        task_directory=task
    )

    assert current_state.audit_cycle == 2
    assert (
        current_state.project_snapshot_id
        == "SNAP-000002"
    )


def test_existing_cycle_directory_advances_allocation(
    tmp_path: Path,
) -> None:
    repo = _make_repo(tmp_path)
    task = tmp_path / "task"

    revision = _create_revision(
        repo=repo,
        task=task,
    )

    activate_requirement_revision(
        task_directory=task,
        requirement_revision_id=(
            revision.requirement_revision_id
        ),
    )

    (
        task
        / "audit"
        / "cycle-007"
        / "evidence"
    ).mkdir(
        parents=True,
    )

    result = bootstrap_audit_runtime(
        repository_path=repo,
        task_directory=task,
    )

    assert result is not None
    assert (
        result.audit_context
        .audit_cycle
        == 8
    )


def test_bootstrap_uses_exact_active_revision(
    tmp_path: Path,
) -> None:
    repo = _make_repo(tmp_path)
    task = tmp_path / "task"

    first = _create_revision(
        repo=repo,
        task=task,
        requirement_id="REQ-FIRST",
    )
    _create_revision(
        repo=repo,
        task=task,
        requirement_id="REQ-SECOND",
    )

    activate_requirement_revision(
        task_directory=task,
        requirement_revision_id=(
            first.requirement_revision_id
        ),
    )

    result = bootstrap_audit_runtime(
        repository_path=repo,
        task_directory=task,
    )

    assert result is not None

    assert (
        result.audit_context
        .requirement_revision_id
        == "REQREV-000001"
    )

    assert set(
        result.requirement_state
        .requirements
    ) == {
        "REQ-FIRST",
    }


def test_bootstrap_never_writes_verdict_into_context(
    tmp_path: Path,
) -> None:
    repo = _make_repo(tmp_path)
    task = tmp_path / "task"

    revision = _create_revision(
        repo=repo,
        task=task,
    )

    activate_requirement_revision(
        task_directory=task,
        requirement_revision_id=(
            revision.requirement_revision_id
        ),
    )

    result = bootstrap_audit_runtime(
        repository_path=repo,
        task_directory=task,
    )

    assert result is not None

    payload = json.loads(
        audit_context_path(
            task,
            1,
        ).read_text(
            encoding="utf-8"
        )
    )

    assert set(payload) == {
        "schema_version",
        "audit_cycle",
        "requirement_revision_id",
        "project_snapshot_id",
        "created_at",
    }

def test_existing_revisions_without_active_pointer_do_not_bootstrap(
    tmp_path: Path,
) -> None:
    repo = _make_repo(tmp_path)
    task = tmp_path / "task"

    first = _create_revision(
        repo=repo,
        task=task,
        requirement_id="REQ-FIRST",
    )
    second = _create_revision(
        repo=repo,
        task=task,
        requirement_id="REQ-SECOND",
    )

    assert (
        first.requirement_revision_id
        == "REQREV-000001"
    )
    assert (
        second.requirement_revision_id
        == "REQREV-000002"
    )

    assert not (
        active_requirement_revision_path(
            task
        )
    ).exists()

    result = bootstrap_audit_runtime(
        repository_path=repo,
        task_directory=task,
    )

    assert result is None

    # Existing frozen revisions alone must never imply activation.
    assert not (
        task
        / "audit"
    ).exists()


def test_invalid_active_pointer_does_not_fall_back_to_legacy(
    tmp_path: Path,
) -> None:
    repo = _make_repo(tmp_path)
    task = tmp_path / "task"

    path = active_requirement_revision_path(
        task
    )
    path.parent.mkdir(
        parents=True,
    )

    path.write_text(
        json.dumps(
            {
                "schema_version": 1,
                "requirement_revision_id": (
                    "REQREV-000001"
                ),
                "activated_at": (
                    "not-a-datetime"
                ),
            }
        ),
        encoding="utf-8",
    )

    with pytest.raises(
        ActiveRequirementRevisionError,
    ):
        bootstrap_audit_runtime(
            repository_path=repo,
            task_directory=task,
        )

    assert not (
        task
        / "audit"
    ).exists()

