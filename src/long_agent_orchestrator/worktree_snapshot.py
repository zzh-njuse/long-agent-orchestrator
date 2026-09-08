"""Content-sensitive, read-only Git worktree snapshots.

Planning-only model calls are restricted to read-only tools, but the
Controller still verifies that the repository did not change across the
invocation. Git porcelain alone is insufficient for that proof: editing a
file that was already modified (or an existing untracked file) can leave the
porcelain entry byte-identical. This module binds the snapshot to the actual
contents of every tracked and non-ignored untracked path, plus the index.
"""

from __future__ import annotations

import hashlib
import os
import stat
import subprocess
from dataclasses import dataclass
from pathlib import Path
from typing import Protocol

_HASH_CHUNK_BYTES = 1024 * 1024
_GIT_TIMEOUT_SECONDS = 30


class _Digest(Protocol):
    def update(self, data: bytes, /) -> object: ...

    def hexdigest(self) -> str: ...


class WorktreeSnapshotError(RuntimeError):
    """Git state could not be captured safely."""


@dataclass(frozen=True, slots=True)
class WorktreeSnapshot:
    """Stable identity of relevant repository and index contents."""

    head: str
    porcelain_digest: str
    index_digest: str
    content_digest: str
    path_count: int


def _run_git(repository_path: Path, *arguments: str) -> bytes:
    try:
        completed = subprocess.run(
            ["git", *arguments],
            cwd=repository_path,
            check=False,
            capture_output=True,
            timeout=_GIT_TIMEOUT_SECONDS,
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise WorktreeSnapshotError(
            "git " + " ".join(arguments) + f" failed: {exc}"
        ) from exc

    if completed.returncode != 0:
        detail = (
            completed.stderr.decode(errors="replace").strip()
            or completed.stdout.decode(errors="replace").strip()
            or f"exit code {completed.returncode}"
        )
        raise WorktreeSnapshotError(
            "git " + " ".join(arguments) + f" failed: {detail}"
        )
    return completed.stdout


def _hash_path(
    digest: _Digest,
    repository_path: Path,
    relative_path_bytes: bytes,
) -> None:
    """Add one path identity, mode and content to ``digest``."""

    relative_path = Path(os.fsdecode(relative_path_bytes))
    target = repository_path / relative_path

    digest.update(len(relative_path_bytes).to_bytes(8, "big"))
    digest.update(relative_path_bytes)

    try:
        metadata = target.lstat()
    except FileNotFoundError:
        digest.update(b"missing\0")
        return
    except OSError as exc:
        raise WorktreeSnapshotError(
            f"cannot inspect worktree path {relative_path!s}: {exc}"
        ) from exc

    file_type = stat.S_IFMT(metadata.st_mode)
    executable = metadata.st_mode & 0o111
    digest.update(f"{file_type:o}:{executable:o}\0".encode())

    if stat.S_ISLNK(metadata.st_mode):
        try:
            link_target = os.fsencode(os.readlink(target))
        except OSError as exc:
            raise WorktreeSnapshotError(
                f"cannot read worktree symlink {relative_path!s}: {exc}"
            ) from exc
        digest.update(link_target)
        return

    if stat.S_ISREG(metadata.st_mode):
        try:
            with target.open("rb") as handle:
                while chunk := handle.read(_HASH_CHUNK_BYTES):
                    digest.update(chunk)
        except OSError as exc:
            raise WorktreeSnapshotError(
                f"cannot read worktree path {relative_path!s}: {exc}"
            ) from exc
        return

    digest.update(b"non-regular\0")


def capture_worktree_snapshot(repository_path: Path) -> WorktreeSnapshot:
    """Capture a content-sensitive snapshot without repository mutation."""

    head = _run_git(repository_path, "rev-parse", "HEAD").decode(
        errors="replace"
    ).strip()
    porcelain = _run_git(
        repository_path,
        "status",
        "--porcelain=v1",
        "-z",
        "--untracked-files=all",
    )
    staged_diff = _run_git(
        repository_path,
        "diff",
        "--cached",
        "--binary",
        "--no-ext-diff",
        "--full-index",
        "--",
    )
    listed = _run_git(
        repository_path,
        "ls-files",
        "-co",
        "--exclude-standard",
        "-z",
    )

    paths = sorted({item for item in listed.split(b"\0") if item})
    content = hashlib.sha256()
    for relative_path_bytes in paths:
        _hash_path(content, repository_path, relative_path_bytes)

    return WorktreeSnapshot(
        head=head,
        porcelain_digest=hashlib.sha256(porcelain).hexdigest(),
        index_digest=hashlib.sha256(staged_diff).hexdigest(),
        content_digest=content.hexdigest(),
        path_count=len(paths),
    )


__all__ = [
    "WorktreeSnapshot",
    "WorktreeSnapshotError",
    "capture_worktree_snapshot",
]
