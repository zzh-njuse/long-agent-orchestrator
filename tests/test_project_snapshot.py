"""Tests for Controller-owned Project Snapshots."""

import json
import os
import subprocess
from pathlib import Path

import pytest

from long_agent_orchestrator.project_snapshot import (
    ProjectSnapshotGitError,
    ProjectSnapshotManifestError,
    create_project_snapshot,
    current_project_fingerprint,
    load_project_snapshot,
    project_snapshot_path,
)


def _git(
    repo: Path,
    *args: str,
) -> str:
    completed = subprocess.run(
        [
            "git",
            "-C",
            str(repo),
            *args,
        ],
        text=True,
        capture_output=True,
        check=True,
    )
    return completed.stdout.strip()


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
        "tests@example.com",
    )
    _git(
        repo,
        "config",
        "user.name",
        "Tests",
    )

    (repo / "app.txt").write_text(
        "version one\n",
        encoding="utf-8",
    )

    _git(
        repo,
        "add",
        "app.txt",
    )
    _git(
        repo,
        "commit",
        "-q",
        "-m",
        "initial",
    )

    return repo


def _file_entry(
    snapshot,
    path: str,
):
    return next(
        item
        for item in snapshot.files
        if item.path == path
    )


def test_create_snapshot_persists_structural_manifest(
    tmp_path: Path,
) -> None:
    repo = _make_repo(tmp_path)
    task = tmp_path / "task"

    snapshot = create_project_snapshot(
        repository_path=repo,
        task_directory=task,
    )

    assert (
        snapshot.project_snapshot_id
        == "SNAP-000001"
    )
    assert snapshot.head_commit == _git(
        repo,
        "rev-parse",
        "HEAD",
    )

    assert [
        item.path
        for item in snapshot.files
    ] == [
        "app.txt",
    ]

    entry = snapshot.files[0]

    assert entry.kind == "file"
    assert entry.size == len(
        b"version one\n"
    )
    assert entry.fingerprint.startswith(
        "sha256:"
    )

    path = project_snapshot_path(
        task,
        "SNAP-000001",
    )

    payload = json.loads(
        path.read_text(
            encoding="utf-8"
        )
    )

    assert set(payload) == {
        "schema_version",
        "project_snapshot_id",
        "created_at",
        "head_commit",
        "fingerprint",
        "files",
    }

    serialized = json.dumps(
        payload,
        ensure_ascii=False,
    )

    assert "version one" not in serialized


def test_load_snapshot_round_trip(
    tmp_path: Path,
) -> None:
    repo = _make_repo(tmp_path)
    task = tmp_path / "task"

    created = create_project_snapshot(
        repository_path=repo,
        task_directory=task,
    )

    loaded = load_project_snapshot(
        task_directory=task,
        project_snapshot_id=(
            "SNAP-000001"
        ),
    )

    assert loaded == created


def test_same_worktree_has_same_fingerprint_but_new_snapshot_id(
    tmp_path: Path,
) -> None:
    repo = _make_repo(tmp_path)
    task = tmp_path / "task"

    first = create_project_snapshot(
        repository_path=repo,
        task_directory=task,
    )
    second = create_project_snapshot(
        repository_path=repo,
        task_directory=task,
    )

    assert (
        first.project_snapshot_id
        == "SNAP-000001"
    )
    assert (
        second.project_snapshot_id
        == "SNAP-000002"
    )
    assert (
        first.fingerprint
        == second.fingerprint
    )


def test_unstaged_tracked_change_changes_fingerprint(
    tmp_path: Path,
) -> None:
    repo = _make_repo(tmp_path)

    before = current_project_fingerprint(
        repo
    )

    (repo / "app.txt").write_text(
        "unstaged change\n",
        encoding="utf-8",
    )

    after = current_project_fingerprint(
        repo
    )

    assert before != after


def test_staged_change_changes_fingerprint(
    tmp_path: Path,
) -> None:
    repo = _make_repo(tmp_path)

    before = current_project_fingerprint(
        repo
    )

    (repo / "app.txt").write_text(
        "staged change\n",
        encoding="utf-8",
    )
    _git(
        repo,
        "add",
        "app.txt",
    )

    after = current_project_fingerprint(
        repo
    )

    assert before != after


def test_untracked_nonignored_file_is_included(
    tmp_path: Path,
) -> None:
    repo = _make_repo(tmp_path)
    task = tmp_path / "task"

    (repo / "new.txt").write_text(
        "new file\n",
        encoding="utf-8",
    )

    snapshot = create_project_snapshot(
        repository_path=repo,
        task_directory=task,
    )

    assert [
        item.path
        for item in snapshot.files
    ] == [
        "app.txt",
        "new.txt",
    ]


def test_gitignored_untracked_file_is_excluded(
    tmp_path: Path,
) -> None:
    repo = _make_repo(tmp_path)
    task = tmp_path / "task"

    (repo / ".gitignore").write_text(
        "cache/\n",
        encoding="utf-8",
    )
    (repo / "cache").mkdir()
    (repo / "cache" / "generated.bin").write_bytes(
        b"generated"
    )

    snapshot = create_project_snapshot(
        repository_path=repo,
        task_directory=task,
    )

    paths = {
        item.path
        for item in snapshot.files
    }

    assert "cache/generated.bin" not in paths
    assert ".gitignore" in paths


def test_agent_directory_is_excluded_even_when_tracked(
    tmp_path: Path,
) -> None:
    repo = _make_repo(tmp_path)
    task = tmp_path / "task"

    agent = repo / ".agent"
    agent.mkdir()
    (agent / "runtime.json").write_text(
        '{"runtime": true}\n',
        encoding="utf-8",
    )

    _git(
        repo,
        "add",
        ".agent/runtime.json",
    )
    _git(
        repo,
        "commit",
        "-q",
        "-m",
        "track operational artifact",
    )

    snapshot = create_project_snapshot(
        repository_path=repo,
        task_directory=task,
    )

    assert all(
        not item.path.startswith(
            ".agent/"
        )
        for item in snapshot.files
    )


def test_deleted_tracked_file_changes_snapshot_and_is_absent(
    tmp_path: Path,
) -> None:
    repo = _make_repo(tmp_path)
    task = tmp_path / "task"

    before = create_project_snapshot(
        repository_path=repo,
        task_directory=task,
    )

    (repo / "app.txt").unlink()

    after = create_project_snapshot(
        repository_path=repo,
        task_directory=task,
    )

    assert (
        before.fingerprint
        != after.fingerprint
    )
    assert all(
        item.path != "app.txt"
        for item in after.files
    )


def test_empty_commit_changes_snapshot_fingerprint(
    tmp_path: Path,
) -> None:
    repo = _make_repo(tmp_path)
    task = tmp_path / "task"

    before = create_project_snapshot(
        repository_path=repo,
        task_directory=task,
    )

    _git(
        repo,
        "commit",
        "--allow-empty",
        "-q",
        "-m",
        "new head",
    )

    after = create_project_snapshot(
        repository_path=repo,
        task_directory=task,
    )

    assert (
        before.head_commit
        != after.head_commit
    )
    assert (
        before.fingerprint
        != after.fingerprint
    )


def test_external_symlink_hashes_link_target_not_target_contents(
    tmp_path: Path,
) -> None:
    repo = _make_repo(tmp_path)
    task = tmp_path / "task"

    outside = tmp_path / "outside.txt"
    outside.write_text(
        "outside version one\n",
        encoding="utf-8",
    )

    link = repo / "external-link"
    link.symlink_to(outside)

    first = create_project_snapshot(
        repository_path=repo,
        task_directory=task,
    )

    entry = _file_entry(
        first,
        "external-link",
    )

    assert entry.kind == "symlink"
    assert entry.size == len(
        os.fsencode(
            os.readlink(link)
        )
    )

    outside.write_text(
        "outside version two\n",
        encoding="utf-8",
    )

    second = create_project_snapshot(
        repository_path=repo,
        task_directory=task,
    )

    assert (
        first.fingerprint
        == second.fingerprint
    )

    second_outside = (
        tmp_path
        / "outside-2.txt"
    )
    second_outside.write_text(
        "whatever\n",
        encoding="utf-8",
    )

    link.unlink()
    link.symlink_to(second_outside)

    third = create_project_snapshot(
        repository_path=repo,
        task_directory=task,
    )

    assert (
        second.fingerprint
        != third.fingerprint
    )


def test_manifest_unknown_field_is_rejected(
    tmp_path: Path,
) -> None:
    repo = _make_repo(tmp_path)
    task = tmp_path / "task"

    create_project_snapshot(
        repository_path=repo,
        task_directory=task,
    )

    path = project_snapshot_path(
        task,
        "SNAP-000001",
    )

    payload = json.loads(
        path.read_text(
            encoding="utf-8"
        )
    )
    payload["unexpected"] = True

    path.write_text(
        json.dumps(
            payload,
            indent=2,
        )
        + "\n",
        encoding="utf-8",
    )

    with pytest.raises(
        ProjectSnapshotManifestError,
        match="unexpected",
    ):
        load_project_snapshot(
            task_directory=task,
            project_snapshot_id=(
                "SNAP-000001"
            ),
        )


def test_manifest_file_unknown_field_is_rejected(
    tmp_path: Path,
) -> None:
    repo = _make_repo(tmp_path)
    task = tmp_path / "task"

    create_project_snapshot(
        repository_path=repo,
        task_directory=task,
    )

    path = project_snapshot_path(
        task,
        "SNAP-000001",
    )

    payload = json.loads(
        path.read_text(
            encoding="utf-8"
        )
    )
    payload["files"][0][
        "unexpected"
    ] = True

    path.write_text(
        json.dumps(
            payload,
            indent=2,
        )
        + "\n",
        encoding="utf-8",
    )

    with pytest.raises(
        ProjectSnapshotManifestError,
        match="unexpected",
    ):
        load_project_snapshot(
            task_directory=task,
            project_snapshot_id=(
                "SNAP-000001"
            ),
        )


def test_manifest_fingerprint_tampering_is_rejected(
    tmp_path: Path,
) -> None:
    repo = _make_repo(tmp_path)
    task = tmp_path / "task"

    create_project_snapshot(
        repository_path=repo,
        task_directory=task,
    )

    path = project_snapshot_path(
        task,
        "SNAP-000001",
    )

    payload = json.loads(
        path.read_text(
            encoding="utf-8"
        )
    )
    payload["fingerprint"] = (
        "sha256:"
        + "0" * 64
    )

    path.write_text(
        json.dumps(
            payload,
            indent=2,
        )
        + "\n",
        encoding="utf-8",
    )

    with pytest.raises(
        ProjectSnapshotManifestError,
        match="fingerprint",
    ):
        load_project_snapshot(
            task_directory=task,
            project_snapshot_id=(
                "SNAP-000001"
            ),
        )


def test_repository_path_must_be_git_root(
    tmp_path: Path,
) -> None:
    repo = _make_repo(tmp_path)
    child = repo / "src"
    child.mkdir()

    with pytest.raises(
        ProjectSnapshotGitError,
        match="worktree root",
    ):
        current_project_fingerprint(
            child
        )


def test_non_git_directory_is_rejected(
    tmp_path: Path,
) -> None:
    directory = tmp_path / "not-git"
    directory.mkdir()

    with pytest.raises(
        ProjectSnapshotGitError,
        match="Git command failed",
    ):
        current_project_fingerprint(
            directory
        )


def test_regular_files_do_not_require_path_read_bytes(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    repo = _make_repo(tmp_path)
    task = tmp_path / "task"

    large = repo / "large.bin"
    large.write_bytes(
        b"x" * (2 * 1024 * 1024 + 17)
    )

    def forbidden_read_bytes(
        self: Path,
    ) -> bytes:
        raise AssertionError(
            "Project Snapshot regular files "
            "must be hashed by streaming"
        )

    monkeypatch.setattr(
        Path,
        "read_bytes",
        forbidden_read_bytes,
    )

    snapshot = create_project_snapshot(
        repository_path=repo,
        task_directory=task,
    )

    entry = _file_entry(
        snapshot,
        "large.bin",
    )

    assert entry.kind == "file"
    assert entry.size == (
        2 * 1024 * 1024 + 17
    )


def test_head_change_during_capture_is_rejected(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import long_agent_orchestrator.project_snapshot as snapshot_module

    repo = _make_repo(tmp_path)

    real_head_commit = (
        snapshot_module._head_commit
    )
    calls = 0

    def changing_head(
        repository_root: Path,
    ) -> str:
        nonlocal calls
        calls += 1

        actual = real_head_commit(
            repository_root
        )

        if calls == 1:
            return actual

        return (
            "0" * len(actual)
        )

    monkeypatch.setattr(
        snapshot_module,
        "_head_commit",
        changing_head,
    )

    with pytest.raises(
        ProjectSnapshotGitError,
        match="HEAD changed",
    ):
        current_project_fingerprint(
            repo
        )
