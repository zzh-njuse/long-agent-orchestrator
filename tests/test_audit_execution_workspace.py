"""Tests for disposable Task-Audit execution Snapshot materialization."""

from __future__ import annotations

import os
import subprocess
from pathlib import Path

import pytest

import long_agent_orchestrator.audit_execution_workspace as workspace_module
from long_agent_orchestrator.audit_execution_workspace import (
    AuditExecutionWorkspacePathError,
    AuditExecutionWorkspaceSymlinkError,
    audit_execution_workspace_path,
    materialize_audit_execution_workspace,
)
from long_agent_orchestrator.audit_snapshot_guard import (
    AuditSnapshotDriftError,
)
from long_agent_orchestrator.project_snapshot import (
    ProjectSnapshotManifest,
    create_project_snapshot,
)


def _git(
    repository: Path,
    *arguments: str,
) -> str:
    completed = subprocess.run(
        [
            "git",
            "-C",
            str(repository),
            *arguments,
        ],
        text=True,
        capture_output=True,
        check=True,
    )

    return completed.stdout.strip()


def _make_repo(
    tmp_path: Path,
) -> Path:
    repository = tmp_path / "repo"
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
        "tests@example.com",
    )
    _git(
        repository,
        "config",
        "user.name",
        "Tests",
    )

    (repository / "app.txt").write_text(
        "committed\n",
        encoding="utf-8",
    )

    _git(
        repository,
        "add",
        "app.txt",
    )
    _git(
        repository,
        "commit",
        "-q",
        "-m",
        "initial",
    )

    return repository


def _install_snapshot_guard(
    monkeypatch: pytest.MonkeyPatch,
    snapshot: ProjectSnapshotManifest,
) -> None:
    def current_snapshot(
        **_: object,
    ) -> ProjectSnapshotManifest:
        return snapshot

    monkeypatch.setattr(
        workspace_module,
        "assert_audit_cycle_snapshot_current",
        current_snapshot,
    )


def _prepare_cycle(
    task: Path,
    audit_cycle: int = 1,
) -> None:
    (task / "audit" / f"cycle-{audit_cycle:03d}").mkdir(parents=True)


def test_materialization_copies_snapshot_without_file_aliases(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    repository = _make_repo(tmp_path)
    task = tmp_path / "task"

    (repository / "app.txt").write_text(
        "modified worktree\n",
        encoding="utf-8",
    )

    (repository / "new.txt").write_text(
        "untracked\n",
        encoding="utf-8",
    )

    (repository / ".gitignore").write_text(
        "cache/\n",
        encoding="utf-8",
    )

    cache = repository / "cache"
    cache.mkdir()
    (cache / "generated.bin").write_bytes(b"ignored")

    snapshot = create_project_snapshot(
        repository_path=(repository),
        task_directory=task,
    )

    _prepare_cycle(task)
    _install_snapshot_guard(
        monkeypatch,
        snapshot,
    )

    materialized = materialize_audit_execution_workspace(
        task_directory=task,
        repository_path=(repository),
        audit_cycle=1,
    )

    assert materialized.project_snapshot_id == snapshot.project_snapshot_id
    assert materialized.project_fingerprint == snapshot.fingerprint

    workspace = materialized.path

    assert (workspace / "app.txt").read_text(encoding="utf-8") == "modified worktree\n"

    assert (workspace / "new.txt").read_text(encoding="utf-8") == "untracked\n"

    assert not (workspace / "cache" / "generated.bin").exists()

    assert not (workspace / ".git").exists()

    source_stat = (repository / "app.txt").stat()

    copied_stat = (workspace / "app.txt").stat()

    assert (
        source_stat.st_dev,
        source_stat.st_ino,
    ) != (
        copied_stat.st_dev,
        copied_stat.st_ino,
    )

    (workspace / "app.txt").write_text(
        "execution mutation\n",
        encoding="utf-8",
    )

    assert (repository / "app.txt").read_text(encoding="utf-8") == "modified worktree\n"


def test_internal_relative_symlink_is_preserved_inside_workspace(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    repository = _make_repo(tmp_path)
    task = tmp_path / "task"

    link = repository / "app-link"
    link.symlink_to("app.txt")

    snapshot = create_project_snapshot(
        repository_path=(repository),
        task_directory=task,
    )

    _prepare_cycle(task)
    _install_snapshot_guard(
        monkeypatch,
        snapshot,
    )

    materialized = materialize_audit_execution_workspace(
        task_directory=task,
        repository_path=(repository),
        audit_cycle=1,
    )

    copied_link = materialized.path / "app-link"

    assert copied_link.is_symlink()
    assert os.readlink(copied_link) == "app.txt"
    assert copied_link.resolve() == (materialized.path / "app.txt").resolve()


def test_escaping_symlink_is_rejected_and_partial_copy_is_cleaned(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    repository = _make_repo(tmp_path)
    task = tmp_path / "task"

    outside = tmp_path / "outside.txt"
    outside.write_text(
        "outside\n",
        encoding="utf-8",
    )

    (repository / "external-link").symlink_to("../outside.txt")

    snapshot = create_project_snapshot(
        repository_path=(repository),
        task_directory=task,
    )

    _prepare_cycle(task)
    _install_snapshot_guard(
        monkeypatch,
        snapshot,
    )

    with pytest.raises(
        AuditExecutionWorkspaceSymlinkError,
        match="escaping",
    ):
        materialize_audit_execution_workspace(
            task_directory=task,
            repository_path=(repository),
            audit_cycle=1,
        )

    workspace = audit_execution_workspace_path(
        task,
        1,
    )

    assert workspace.is_dir()
    assert not any(workspace.iterdir())


def test_absolute_symlink_is_rejected(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    repository = _make_repo(tmp_path)
    task = tmp_path / "task"

    outside = tmp_path / "absolute-outside.txt"
    outside.write_text(
        "outside\n",
        encoding="utf-8",
    )

    (repository / "absolute-link").symlink_to(outside)

    snapshot = create_project_snapshot(
        repository_path=(repository),
        task_directory=task,
    )

    _prepare_cycle(task)
    _install_snapshot_guard(
        monkeypatch,
        snapshot,
    )

    with pytest.raises(
        AuditExecutionWorkspaceSymlinkError,
    ):
        materialize_audit_execution_workspace(
            task_directory=task,
            repository_path=(repository),
            audit_cycle=1,
        )


def test_existing_workspace_contents_fail_closed(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    repository = _make_repo(tmp_path)
    task = tmp_path / "task"

    snapshot = create_project_snapshot(
        repository_path=(repository),
        task_directory=task,
    )

    _prepare_cycle(task)
    _install_snapshot_guard(
        monkeypatch,
        snapshot,
    )

    workspace = audit_execution_workspace_path(
        task,
        1,
    )
    workspace.mkdir()
    (workspace / "unexpected.txt").write_text(
        "existing\n",
        encoding="utf-8",
    )

    with pytest.raises(
        AuditExecutionWorkspacePathError,
        match="must be empty",
    ):
        materialize_audit_execution_workspace(
            task_directory=task,
            repository_path=(repository),
            audit_cycle=1,
        )


def test_snapshot_drift_after_copy_invalidates_workspace(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    repository = _make_repo(tmp_path)
    task = tmp_path / "task"

    snapshot = create_project_snapshot(
        repository_path=(repository),
        task_directory=task,
    )

    _prepare_cycle(task)

    calls = 0

    def changing_guard(
        **_: object,
    ) -> ProjectSnapshotManifest:
        nonlocal calls
        calls += 1

        if calls == 1:
            return snapshot

        raise AuditSnapshotDriftError(
            project_snapshot_id=(snapshot.project_snapshot_id),
            expected_fingerprint=(snapshot.fingerprint),
            actual_fingerprint=("sha256:" + "0" * 64),
        )

    monkeypatch.setattr(
        workspace_module,
        "assert_audit_cycle_snapshot_current",
        changing_guard,
    )

    with pytest.raises(
        AuditSnapshotDriftError,
    ):
        materialize_audit_execution_workspace(
            task_directory=task,
            repository_path=(repository),
            audit_cycle=1,
        )

    workspace = audit_execution_workspace_path(
        task,
        1,
    )

    assert workspace.is_dir()
    assert not any(workspace.iterdir())
