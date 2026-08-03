"""Task Audit Project Snapshot stability guard tests."""

from __future__ import annotations

import subprocess
from pathlib import Path

import pytest

from long_agent_orchestrator.audit_runtime import (
    create_audit_context,
)
from long_agent_orchestrator.audit_snapshot_guard import (
    AuditSnapshotDriftError,
    assert_audit_cycle_snapshot_current,
)
from long_agent_orchestrator.project_snapshot import (
    create_project_snapshot,
)


def _git(
    repository: Path,
    *arguments: str,
) -> None:
    subprocess.run(
        [
            "git",
            "-C",
            str(repository),
            *arguments,
        ],
        check=True,
        capture_output=True,
        text=True,
    )


def _setup_cycle(
    tmp_path: Path,
) -> tuple[
    Path,
    Path,
]:
    repository = (
        tmp_path
        / "repository"
    )
    repository.mkdir()

    _git(
        repository,
        "init",
        "-q",
    )
    _git(
        repository,
        "config",
        "user.email",
        "audit@example.invalid",
    )
    _git(
        repository,
        "config",
        "user.name",
        "Audit Test",
    )

    tracked = (
        repository
        / "product.txt"
    )
    tracked.write_text(
        "baseline\n",
        encoding="utf-8",
    )

    ignore = (
        repository
        / ".gitignore"
    )
    ignore.write_text(
        "cache/\n",
        encoding="utf-8",
    )

    _git(
        repository,
        "add",
        ".",
    )
    _git(
        repository,
        "commit",
        "-q",
        "-m",
        "baseline",
    )

    task = (
        tmp_path
        / "task"
    )

    snapshot = (
        create_project_snapshot(
            repository_path=repository,
            task_directory=task,
        )
    )

    create_audit_context(
        task_directory=task,
        audit_cycle=1,
        requirement_revision_id=(
            "REQREV-000001"
        ),
        project_snapshot_id=(
            snapshot
            .project_snapshot_id
        ),
    )

    return (
        repository,
        task,
    )


def test_current_snapshot_matches_immediately(
    tmp_path: Path,
) -> None:
    repository, task = (
        _setup_cycle(
            tmp_path
        )
    )

    snapshot = (
        assert_audit_cycle_snapshot_current(
            repository_path=repository,
            task_directory=task,
            audit_cycle=1,
        )
    )

    assert (
        snapshot.project_snapshot_id
        == "SNAP-000001"
    )


def test_tracked_edit_is_snapshot_drift(
    tmp_path: Path,
) -> None:
    repository, task = (
        _setup_cycle(
            tmp_path
        )
    )

    (
        repository
        / "product.txt"
    ).write_text(
        "changed\n",
        encoding="utf-8",
    )

    with pytest.raises(
        AuditSnapshotDriftError,
        match="SNAP-000001",
    ):
        assert_audit_cycle_snapshot_current(
            repository_path=repository,
            task_directory=task,
            audit_cycle=1,
        )


def test_nonignored_untracked_file_is_snapshot_drift(
    tmp_path: Path,
) -> None:
    repository, task = (
        _setup_cycle(
            tmp_path
        )
    )

    (
        repository
        / "new-product-file.txt"
    ).write_text(
        "new\n",
        encoding="utf-8",
    )

    with pytest.raises(
        AuditSnapshotDriftError,
    ):
        assert_audit_cycle_snapshot_current(
            repository_path=repository,
            task_directory=task,
            audit_cycle=1,
        )


def test_ignored_runtime_artifact_does_not_change_snapshot(
    tmp_path: Path,
) -> None:
    repository, task = (
        _setup_cycle(
            tmp_path
        )
    )

    cache = (
        repository
        / "cache"
    )
    cache.mkdir()

    (
        cache
        / "runtime.tmp"
    ).write_text(
        "generated\n",
        encoding="utf-8",
    )

    snapshot = (
        assert_audit_cycle_snapshot_current(
            repository_path=repository,
            task_directory=task,
            audit_cycle=1,
        )
    )

    assert (
        snapshot.project_snapshot_id
        == "SNAP-000001"
    )


def test_new_commit_is_snapshot_drift(
    tmp_path: Path,
) -> None:
    repository, task = (
        _setup_cycle(
            tmp_path
        )
    )

    (
        repository
        / "product.txt"
    ).write_text(
        "new commit\n",
        encoding="utf-8",
    )

    _git(
        repository,
        "add",
        "product.txt",
    )
    _git(
        repository,
        "commit",
        "-q",
        "-m",
        "change",
    )

    with pytest.raises(
        AuditSnapshotDriftError,
    ):
        assert_audit_cycle_snapshot_current(
            repository_path=repository,
            task_directory=task,
            audit_cycle=1,
        )


def test_reverting_content_restores_snapshot_match(
    tmp_path: Path,
) -> None:
    repository, task = (
        _setup_cycle(
            tmp_path
        )
    )

    path = (
        repository
        / "product.txt"
    )

    path.write_text(
        "temporary change\n",
        encoding="utf-8",
    )

    with pytest.raises(
        AuditSnapshotDriftError,
    ):
        assert_audit_cycle_snapshot_current(
            repository_path=repository,
            task_directory=task,
            audit_cycle=1,
        )

    path.write_text(
        "baseline\n",
        encoding="utf-8",
    )

    snapshot = (
        assert_audit_cycle_snapshot_current(
            repository_path=repository,
            task_directory=task,
            audit_cycle=1,
        )
    )

    assert (
        snapshot.project_snapshot_id
        == "SNAP-000001"
    )
