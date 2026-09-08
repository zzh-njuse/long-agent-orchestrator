"""Content-sensitive read-only worktree snapshot regression tests."""

from __future__ import annotations

import subprocess
from pathlib import Path

from long_agent_orchestrator.worktree_snapshot import (
    capture_worktree_snapshot,
)


def _git(repository: Path, *arguments: str) -> str:
    completed = subprocess.run(
        ["git", *arguments],
        cwd=repository,
        check=True,
        capture_output=True,
        text=True,
    )
    return completed.stdout


def _repository(tmp_path: Path) -> Path:
    repository = tmp_path / "repo"
    repository.mkdir()
    _git(repository, "init", "-q")
    _git(repository, "config", "user.email", "test@example.com")
    _git(repository, "config", "user.name", "Test")
    (repository / "tracked.txt").write_text(
        "committed\n",
        encoding="utf-8",
    )
    _git(repository, "add", "tracked.txt")
    _git(repository, "commit", "-qm", "foundation")
    return repository


def test_rewriting_already_modified_tracked_file_changes_snapshot(
    tmp_path: Path,
) -> None:
    repository = _repository(tmp_path)
    tracked = repository / "tracked.txt"
    tracked.write_text("first edit\n", encoding="utf-8")

    before = capture_worktree_snapshot(repository)
    porcelain_before = _git(repository, "status", "--porcelain=v1")
    tracked.write_text("second edit\n", encoding="utf-8")
    after = capture_worktree_snapshot(repository)

    assert _git(repository, "status", "--porcelain=v1") == porcelain_before
    assert after != before
    assert after.content_digest != before.content_digest
    assert after.porcelain_digest == before.porcelain_digest


def test_rewriting_existing_untracked_file_changes_snapshot(
    tmp_path: Path,
) -> None:
    repository = _repository(tmp_path)
    untracked = repository / "untracked.txt"
    untracked.write_text("first version\n", encoding="utf-8")

    before = capture_worktree_snapshot(repository)
    porcelain_before = _git(repository, "status", "--porcelain=v1")
    untracked.write_text("replacement version\n", encoding="utf-8")
    after = capture_worktree_snapshot(repository)

    assert _git(repository, "status", "--porcelain=v1") == porcelain_before
    assert after != before
    assert after.content_digest != before.content_digest
    assert after.porcelain_digest == before.porcelain_digest
