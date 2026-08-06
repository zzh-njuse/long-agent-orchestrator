"""Controller-owned Project Snapshot persistence.

A Project Snapshot identifies the exact auditable Git worktree state seen by
the Task Auditor.

The snapshot includes:

- current HEAD identity;
- existing tracked worktree files;
- untracked, non-ignored files;
- the centralized Audit Product View exclusion policy (Development and
  Controller control-plane artifacts never enter the auditable surface).

Regular files are fingerprinted from exact bytes. Symlinks are fingerprinted
from their link-target bytes and never by following the target.

Snapshot manifests contain structural metadata only. Product file contents are
not copied into task runtime storage.
"""

from __future__ import annotations

import hashlib
import os
import re
import stat
import subprocess
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path, PurePosixPath
from typing import Literal, Protocol

from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    ValidationError,
    model_validator,
)

from long_agent_orchestrator.audit_product_view_exclusion import (
    is_excluded_audit_product_view_path,
    is_excluded_audit_product_view_symlink,
)
from long_agent_orchestrator.runtime_json import (
    RuntimeJsonError,
    atomic_write_json,
    load_json_object,
)

SCHEMA_VERSION = 1

_SNAPSHOT_DOMAIN = (
    b"long-agent-orchestrator.project-snapshot.v1\x00"
)
_SNAPSHOTS_DIR = (
    Path("audit")
    / "snapshots"
)
_SNAPSHOT_RE = re.compile(
    r"^SNAP-(?P<number>[0-9]{6})$"
)
_SHA256_PATTERN = r"^sha256:[0-9a-f]{64}$"

# Development and Controller control-plane artifacts must never become part
# of the auditable product snapshot even if Git reports them. The exact
# excluded path sequences are defined once in the centralized Audit Product
# View exclusion policy.

ProjectFileKind = Literal[
    "file",
    "symlink",
]


class ProjectSnapshotError(ValueError):
    """Base error for Project Snapshot operations."""


class ProjectSnapshotGitError(ProjectSnapshotError):
    """Git cannot provide the required repository state."""


class ProjectSnapshotPathError(ProjectSnapshotError):
    """A discovered repository path is invalid or unsupported."""


class ProjectSnapshotManifestError(ProjectSnapshotError):
    """A persisted Project Snapshot manifest is invalid."""


class _HashLike(Protocol):
    def update(
        self,
        data: bytes,
        /,
    ) -> None:
        ...


class ProjectSnapshotFile(BaseModel):
    """One structural entry in a Project Snapshot manifest."""

    model_config = ConfigDict(extra="forbid")

    path: str = Field(min_length=1)
    kind: ProjectFileKind
    size: int = Field(ge=0)
    fingerprint: str = Field(
        pattern=_SHA256_PATTERN,
    )


class ProjectSnapshotManifest(BaseModel):
    """Strict immutable Project Snapshot record."""

    model_config = ConfigDict(extra="forbid")

    schema_version: int = SCHEMA_VERSION
    project_snapshot_id: str = Field(
        pattern=r"^SNAP-[0-9]{6}$",
    )
    created_at: str = Field(min_length=1)
    head_commit: str = Field(
        pattern=r"^[0-9a-f]{40,64}$",
    )
    fingerprint: str = Field(
        pattern=_SHA256_PATTERN,
    )
    files: list[ProjectSnapshotFile] = Field(
        default_factory=list,
    )

    @model_validator(mode="after")
    def _validate_manifest(
        self,
    ) -> ProjectSnapshotManifest:
        if self.schema_version != SCHEMA_VERSION:
            raise ValueError(
                f"schema_version must be {SCHEMA_VERSION}"
            )

        try:
            created = datetime.fromisoformat(
                self.created_at
            )
        except ValueError as exc:
            raise ValueError(
                "created_at must be a valid ISO-8601 datetime"
            ) from exc

        if created.tzinfo is None:
            raise ValueError(
                "created_at must include timezone information"
            )

        paths = [
            entry.path
            for entry in self.files
        ]

        if paths != sorted(paths):
            raise ValueError(
                "snapshot files must be sorted by path"
            )

        if len(paths) != len(set(paths)):
            raise ValueError(
                "snapshot contains duplicate paths"
            )

        for entry in self.files:
            _validate_manifest_path(
                entry.path
            )

        expected = _snapshot_fingerprint(
            head_commit=self.head_commit,
            files=self.files,
        )

        if expected != self.fingerprint:
            raise ValueError(
                "snapshot fingerprint does not match "
                "HEAD and file manifest"
            )

        return self


@dataclass(frozen=True, slots=True)
class _RepositoryState:
    head_commit: str
    files: tuple[
        ProjectSnapshotFile,
        ...,
    ]
    fingerprint: str


def project_snapshots_root(
    task_directory: Path,
) -> Path:
    """Return the task-local Project Snapshot directory."""

    return (
        task_directory
        / _SNAPSHOTS_DIR
    )


def project_snapshot_path(
    task_directory: Path,
    project_snapshot_id: str,
) -> Path:
    """Return one persisted Project Snapshot JSON path."""

    if _SNAPSHOT_RE.fullmatch(
        project_snapshot_id
    ) is None:
        raise ValueError(
            "project_snapshot_id must use "
            "SNAP-000001 format"
        )

    return (
        project_snapshots_root(
            task_directory
        )
        / f"{project_snapshot_id}.json"
    )


def _sha256_bytes(
    content: bytes,
) -> str:
    return (
        "sha256:"
        + hashlib.sha256(
            content
        ).hexdigest()
    )


def _update_framed_bytes(
    digest: _HashLike,
    content: bytes,
) -> None:
    digest.update(
        len(content).to_bytes(
            8,
            byteorder="big",
            signed=False,
        )
    )
    digest.update(content)


def _snapshot_fingerprint(
    *,
    head_commit: str,
    files: list[ProjectSnapshotFile]
    | tuple[ProjectSnapshotFile, ...],
) -> str:
    """Calculate the deterministic Project Snapshot content fingerprint."""

    digest = hashlib.sha256()
    digest.update(
        _SNAPSHOT_DOMAIN
    )

    _update_framed_bytes(
        digest,
        head_commit.encode(
            "ascii"
        ),
    )

    ordered = sorted(
        files,
        key=lambda item: item.path,
    )

    digest.update(
        len(ordered).to_bytes(
            8,
            byteorder="big",
            signed=False,
        )
    )

    for entry in ordered:
        _update_framed_bytes(
            digest,
            entry.path.encode(
                "utf-8"
            ),
        )
        _update_framed_bytes(
            digest,
            entry.kind.encode(
                "ascii"
            ),
        )
        digest.update(
            entry.size.to_bytes(
                8,
                byteorder="big",
                signed=False,
            )
        )
        _update_framed_bytes(
            digest,
            entry.fingerprint.encode(
                "ascii"
            ),
        )

    return (
        "sha256:"
        + digest.hexdigest()
    )


def _run_git(
    repository_root: Path,
    *arguments: str,
) -> bytes:
    completed = subprocess.run(
        [
            "git",
            "-C",
            str(repository_root),
            *arguments,
        ],
        capture_output=True,
        check=False,
    )

    if completed.returncode != 0:
        stderr = completed.stderr.decode(
            "utf-8",
            errors="replace",
        ).strip()

        raise ProjectSnapshotGitError(
            "Git command failed: "
            f"git {' '.join(arguments)}"
            + (
                f": {stderr}"
                if stderr
                else ""
            )
        )

    return completed.stdout


def _repository_root(
    repository_path: Path,
) -> Path:
    try:
        requested = repository_path.resolve(
            strict=True
        )
    except FileNotFoundError as exc:
        raise ProjectSnapshotGitError(
            f"repository does not exist: "
            f"{repository_path}"
        ) from exc

    if not requested.is_dir():
        raise ProjectSnapshotGitError(
            "repository path is not a directory: "
            f"{repository_path}"
        )

    raw_root = _run_git(
        requested,
        "rev-parse",
        "--show-toplevel",
    )

    try:
        root_text = raw_root.decode(
            "utf-8"
        ).strip()
    except UnicodeDecodeError as exc:
        raise ProjectSnapshotGitError(
            "Git repository root is not valid UTF-8"
        ) from exc

    root = Path(root_text).resolve(
        strict=True
    )

    if root != requested:
        raise ProjectSnapshotGitError(
            "repository_path must be the Git "
            f"worktree root: expected {root}, "
            f"got {requested}"
        )

    return root


def _head_commit(
    repository_root: Path,
) -> str:
    raw = _run_git(
        repository_root,
        "rev-parse",
        "--verify",
        "HEAD",
    )

    try:
        value = raw.decode(
            "ascii"
        ).strip()
    except UnicodeDecodeError as exc:
        raise ProjectSnapshotGitError(
            "Git HEAD identity is not ASCII"
        ) from exc

    if re.fullmatch(
        r"[0-9a-f]{40,64}",
        value,
    ) is None:
        raise ProjectSnapshotGitError(
            f"unexpected Git HEAD identity: "
            f"{value!r}"
        )

    return value


def _decode_git_paths(
    raw: bytes,
) -> list[str]:
    if not raw:
        return []

    result: list[str] = []

    for item in raw.split(b"\x00"):
        if not item:
            continue

        try:
            path = item.decode(
                "utf-8"
            )
        except UnicodeDecodeError as exc:
            raise ProjectSnapshotPathError(
                "Git reported a path that is not "
                "valid UTF-8"
            ) from exc

        _validate_manifest_path(
            path
        )
        result.append(path)

    return result


def _validate_manifest_path(
    path: str,
) -> None:
    if "\\" in path:
        raise ValueError(
            "snapshot path must use POSIX separators"
        )

    pure = PurePosixPath(path)

    if pure.is_absolute():
        raise ValueError(
            "snapshot path must be repository-relative"
        )

    if (
        not pure.parts
        or pure.as_posix() == "."
        or ".." in pure.parts
        or pure.as_posix() != path
    ):
        raise ValueError(
            f"snapshot path is not canonical: "
            f"{path!r}"
        )


def _symlink_target_text(
    absolute: Path,
    path: str,
) -> str:
    try:
        return os.readlink(
            absolute
        )
    except OSError as exc:
        raise ProjectSnapshotPathError(
            "cannot read symlink target for "
            f"exclusion classification: {path}: {exc}"
        ) from exc


def _discover_paths(
    repository_root: Path,
) -> tuple[
    set[str],
    set[str],
]:
    tracked = set(
        _decode_git_paths(
            _run_git(
                repository_root,
                "ls-files",
                "-z",
            )
        )
    )

    untracked = set(
        _decode_git_paths(
            _run_git(
                repository_root,
                "ls-files",
                "--others",
                "--exclude-standard",
                "-z",
            )
        )
    )

    duplicates = (
        tracked
        & untracked
    )

    if duplicates:
        raise ProjectSnapshotPathError(
            "Git reported paths as both tracked "
            "and untracked: "
            + ", ".join(
                sorted(duplicates)
            )
        )

    return tracked, untracked


def _snapshot_entry(
    *,
    repository_root: Path,
    path: str,
    may_be_deleted: bool,
) -> ProjectSnapshotFile | None:
    absolute = (
        repository_root
        / Path(path)
    )

    try:
        metadata = absolute.lstat()
    except FileNotFoundError:
        if may_be_deleted:
            # A tracked path absent from the worktree represents a deletion.
            # Its absence from the current-file manifest changes the snapshot.
            return None

        raise ProjectSnapshotPathError(
            "untracked path disappeared during "
            f"snapshot capture: {path}"
        ) from None

    mode = metadata.st_mode

    if stat.S_ISREG(mode):
        digest = hashlib.sha256()
        size = 0

        try:
            with absolute.open("rb") as handle:
                before = os.fstat(
                    handle.fileno()
                )

                if not stat.S_ISREG(
                    before.st_mode
                ):
                    raise ProjectSnapshotPathError(
                        "file type changed while capturing "
                        f"snapshot: {path}"
                    )

                while True:
                    chunk = handle.read(
                        1024 * 1024
                    )

                    if not chunk:
                        break

                    digest.update(chunk)
                    size += len(chunk)

                after = os.fstat(
                    handle.fileno()
                )
        except FileNotFoundError as exc:
            raise ProjectSnapshotPathError(
                "file changed while capturing "
                f"snapshot: {path}"
            ) from exc

        stable_fields_before = (
            before.st_dev,
            before.st_ino,
            before.st_size,
            before.st_mtime_ns,
            before.st_ctime_ns,
        )
        stable_fields_after = (
            after.st_dev,
            after.st_ino,
            after.st_size,
            after.st_mtime_ns,
            after.st_ctime_ns,
        )

        if (
            stable_fields_before
            != stable_fields_after
            or size != after.st_size
        ):
            raise ProjectSnapshotPathError(
                "file changed while capturing "
                f"snapshot: {path}"
            )

        return ProjectSnapshotFile(
            path=path,
            kind="file",
            size=size,
            fingerprint=(
                "sha256:"
                + digest.hexdigest()
            ),
        )

    if stat.S_ISLNK(mode):
        try:
            target = os.readlink(
                absolute
            )
        except OSError as exc:
            raise ProjectSnapshotPathError(
                "cannot read symlink target: "
                f"{path}: {exc}"
            ) from exc

        target_bytes = os.fsencode(
            target
        )

        return ProjectSnapshotFile(
            path=path,
            kind="symlink",
            size=len(target_bytes),
            fingerprint=_sha256_bytes(
                target_bytes
            ),
        )

    raise ProjectSnapshotPathError(
        "unsupported filesystem object in "
        f"project snapshot: {path}"
    )

def _capture_repository_state(
    repository_path: Path,
) -> _RepositoryState:
    root = _repository_root(
        repository_path
    )
    head = _head_commit(root)

    tracked, untracked = (
        _discover_paths(root)
    )

    entries: list[
        ProjectSnapshotFile
    ] = []

    for path in sorted(
        tracked | untracked
    ):
        if (
            is_excluded_audit_product_view_path(
                path
            )
        ):
            continue

        entry = _snapshot_entry(
            repository_root=root,
            path=path,
            may_be_deleted=(
                path in tracked
            ),
        )

        if entry is None:
            continue

        if entry.kind == "symlink":
            # A link whose target lands inside the excluded control plane
            # would expose hidden control artifacts, so it never enters the
            # auditable product surface either.
            target = _symlink_target_text(
                root / Path(path),
                path,
            )

            if (
                is_excluded_audit_product_view_symlink(
                    path=path,
                    target=target,
                )
            ):
                continue

        entries.append(entry)

    ending_head = _head_commit(root)

    if ending_head != head:
        raise ProjectSnapshotGitError(
            "Git HEAD changed while capturing "
            "the Project Snapshot"
        )

    fingerprint = _snapshot_fingerprint(
        head_commit=head,
        files=entries,
    )

    return _RepositoryState(
        head_commit=head,
        files=tuple(entries),
        fingerprint=fingerprint,
    )

def _next_snapshot_id(
    task_directory: Path,
) -> str:
    root = project_snapshots_root(
        task_directory
    )

    if not root.exists():
        return "SNAP-000001"

    highest = 0

    for child in root.iterdir():
        if not child.is_file():
            continue

        match = re.fullmatch(
            r"SNAP-(?P<number>[0-9]{6})\.json",
            child.name,
        )

        if match is None:
            continue

        highest = max(
            highest,
            int(match.group("number")),
        )

    next_number = highest + 1

    if next_number > 999999:
        raise ProjectSnapshotError(
            "Project Snapshot ID space exhausted"
        )

    return f"SNAP-{next_number:06d}"


def create_project_snapshot(
    *,
    repository_path: Path,
    task_directory: Path,
) -> ProjectSnapshotManifest:
    """Capture and persist one immutable Project Snapshot."""

    state = _capture_repository_state(
        repository_path
    )

    snapshot_id = _next_snapshot_id(
        task_directory
    )

    manifest = ProjectSnapshotManifest(
        schema_version=SCHEMA_VERSION,
        project_snapshot_id=snapshot_id,
        created_at=datetime.now(
            UTC
        ).isoformat(),
        head_commit=state.head_commit,
        fingerprint=state.fingerprint,
        files=list(state.files),
    )

    target = project_snapshot_path(
        task_directory,
        snapshot_id,
    )

    if target.exists():
        raise ProjectSnapshotError(
            f"Project Snapshot already exists: "
            f"{target}"
        )

    atomic_write_json(
        target,
        manifest.model_dump(
            mode="json"
        ),
    )

    return manifest


def load_project_snapshot(
    *,
    task_directory: Path,
    project_snapshot_id: str,
) -> ProjectSnapshotManifest:
    """Load and strictly validate one persisted Project Snapshot."""

    path = project_snapshot_path(
        task_directory,
        project_snapshot_id,
    )

    try:
        payload = load_json_object(
            path
        )
    except RuntimeJsonError as exc:
        raise ProjectSnapshotManifestError(
            str(exc)
        ) from exc

    try:
        manifest = (
            ProjectSnapshotManifest
            .model_validate(payload)
        )
    except ValidationError as exc:
        raise ProjectSnapshotManifestError(
            str(exc)
        ) from exc

    if (
        manifest.project_snapshot_id
        != project_snapshot_id
    ):
        raise ProjectSnapshotManifestError(
            "manifest project_snapshot_id "
            "does not match requested snapshot"
        )

    return manifest


def current_project_fingerprint(
    repository_path: Path,
) -> str:
    """Return the current auditable worktree fingerprint without persisting."""

    return _capture_repository_state(
        repository_path
    ).fingerprint
