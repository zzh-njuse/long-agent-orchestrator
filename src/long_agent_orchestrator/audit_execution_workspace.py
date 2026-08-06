"""Disposable Project Snapshot materialization for Task Audit execution.

This module creates a byte-independent execution copy of the Project Snapshot.

It deliberately does not execute commands and does not claim to be an operating
system sandbox. Its responsibility is narrower:

- materialize only files represented by the current Project Snapshot;
- fail closed if the Snapshot violates the centralized Audit Product View
  exclusion policy (Development/Controller control-plane artifacts);
- never hardlink ordinary product files into the execution workspace;
- preserve safe repository-internal relative symlinks;
- reject symlinks that could escape the disposable workspace;
- prove the materialized file set matches the frozen Snapshot manifest;
- require the authoritative product repository to match the same Snapshot
  before and after materialization.

Ignored dependency caches, Git metadata, and execution-environment provisioning
are separate concerns.
"""

from __future__ import annotations

import hashlib
import os
import shutil
import stat
from dataclasses import dataclass
from pathlib import Path, PurePosixPath

from long_agent_orchestrator.audit_product_view_exclusion import (
    is_excluded_audit_product_view_path,
    is_excluded_audit_product_view_symlink,
)
from long_agent_orchestrator.audit_runtime import (
    audit_cycle_directory,
)
from long_agent_orchestrator.audit_snapshot_guard import (
    assert_audit_cycle_snapshot_current,
)
from long_agent_orchestrator.project_snapshot import (
    ProjectSnapshotFile,
    ProjectSnapshotManifest,
)

_EXECUTION_WORKSPACE_DIRECTORY = "phase-b-execution-workspace"


class AuditExecutionWorkspaceError(RuntimeError):
    """Base error for disposable audit execution materialization."""


class AuditExecutionWorkspacePathError(AuditExecutionWorkspaceError):
    """The execution workspace cannot satisfy path-isolation rules."""


class AuditExecutionWorkspaceIntegrityError(AuditExecutionWorkspaceError):
    """The materialized workspace does not match the bound Snapshot."""


class AuditExecutionWorkspaceSymlinkError(AuditExecutionWorkspaceError):
    """A Snapshot symlink cannot be safely represented for execution."""


@dataclass(
    frozen=True,
    slots=True,
)
class AuditExecutionWorkspace:
    """One verified disposable materialization of a Project Snapshot."""

    audit_cycle: int
    project_snapshot_id: str
    project_fingerprint: str
    path: Path
    file_count: int


def audit_execution_workspace_path(
    task_directory: Path,
    audit_cycle: int,
) -> Path:
    """Return the fixed disposable execution-workspace path for one cycle."""
    return (
        audit_cycle_directory(
            task_directory,
            audit_cycle,
        )
        / _EXECUTION_WORKSPACE_DIRECTORY
    )


def _is_within(
    path: Path,
    parent: Path,
) -> bool:
    try:
        path.relative_to(parent)
    except ValueError:
        return False

    return True


def _prepare_empty_workspace(
    *,
    task_directory: Path,
    repository_path: Path,
    audit_cycle: int,
) -> tuple[
    Path,
    Path,
]:
    cycle_directory = audit_cycle_directory(
        task_directory,
        audit_cycle,
    )

    try:
        cycle_resolved = cycle_directory.resolve(strict=True)
    except FileNotFoundError as exc:
        raise AuditExecutionWorkspacePathError(
            f"audit cycle directory does not exist: {cycle_directory}"
        ) from exc

    try:
        repository_resolved = repository_path.resolve(strict=True)
    except FileNotFoundError as exc:
        raise AuditExecutionWorkspacePathError(
            f"product repository does not exist: {repository_path}"
        ) from exc

    if not repository_resolved.is_dir():
        raise AuditExecutionWorkspacePathError(
            f"product repository is not a directory: {repository_resolved}"
        )

    workspace = cycle_directory / _EXECUTION_WORKSPACE_DIRECTORY

    if workspace.is_symlink():
        raise AuditExecutionWorkspacePathError(
            f"audit execution workspace must not be a symlink: {workspace}"
        )

    try:
        workspace.mkdir(exist_ok=True)
    except OSError as exc:
        raise AuditExecutionWorkspacePathError(
            f"unable to create audit execution workspace: {workspace}"
        ) from exc

    try:
        workspace_resolved = workspace.resolve(strict=True)
    except FileNotFoundError as exc:
        raise AuditExecutionWorkspacePathError(
            "audit execution workspace disappeared during validation"
        ) from exc

    if not workspace_resolved.is_dir():
        raise AuditExecutionWorkspacePathError(
            f"audit execution workspace is not a directory: {workspace_resolved}"
        )

    if not _is_within(
        workspace_resolved,
        cycle_resolved,
    ):
        raise AuditExecutionWorkspacePathError(
            "audit execution workspace escapes the audit cycle directory"
        )

    if _is_within(
        workspace_resolved,
        repository_resolved,
    ) or _is_within(
        repository_resolved,
        workspace_resolved,
    ):
        raise AuditExecutionWorkspacePathError(
            "audit execution workspace and product repository must not overlap"
        )

    try:
        has_contents = any(workspace_resolved.iterdir())
    except OSError as exc:
        raise AuditExecutionWorkspacePathError(
            "unable to inspect audit execution workspace"
        ) from exc

    if has_contents:
        raise AuditExecutionWorkspacePathError(
            "audit execution workspace must be empty before materialization"
        )

    return (
        repository_resolved,
        workspace_resolved,
    )


def _clear_workspace(
    workspace: Path,
) -> None:
    """Best-effort cleanup of a Controller-owned failed materialization."""
    if workspace.is_symlink():
        return

    try:
        children = tuple(workspace.iterdir())
    except OSError:
        return

    for child in children:
        try:
            if child.is_symlink() or child.is_file():
                child.unlink()
            elif child.is_dir():
                shutil.rmtree(child)
        except OSError:
            # Cleanup is non-authoritative. The next preparation will fail
            # closed if residual contents remain.
            pass


def _entry_paths(
    root: Path,
    relative_path: str,
) -> tuple[
    Path,
    Path,
]:
    pure = PurePosixPath(relative_path)

    absolute = root.joinpath(*pure.parts)

    return (
        absolute,
        absolute.parent,
    )


def _ensure_destination_parent(
    *,
    workspace: Path,
    relative_path: str,
) -> Path:
    destination, parent = _entry_paths(
        workspace,
        relative_path,
    )

    parent.mkdir(
        parents=True,
        exist_ok=True,
    )

    parent_resolved = parent.resolve(strict=True)

    if not _is_within(
        parent_resolved,
        workspace,
    ):
        raise AuditExecutionWorkspacePathError(
            f"materialized path parent escapes execution workspace: {relative_path}"
        )

    if destination.exists() or destination.is_symlink():
        raise AuditExecutionWorkspaceIntegrityError(
            f"materialization target already exists: {relative_path}"
        )

    return destination


def _source_entry_path(
    *,
    repository: Path,
    entry: ProjectSnapshotFile,
) -> Path:
    source, parent = _entry_paths(
        repository,
        entry.path,
    )

    try:
        parent_resolved = parent.resolve(strict=True)
    except FileNotFoundError as exc:
        raise AuditExecutionWorkspaceIntegrityError(
            f"Snapshot source parent disappeared: {entry.path}"
        ) from exc

    if not _is_within(
        parent_resolved,
        repository,
    ):
        raise AuditExecutionWorkspaceIntegrityError(
            f"Snapshot source parent escapes product repository: {entry.path}"
        )

    return source


def _copy_regular_file(
    *,
    source: Path,
    destination: Path,
    entry: ProjectSnapshotFile,
    repository: Path,
) -> None:
    try:
        source_resolved = source.resolve(strict=True)
    except FileNotFoundError as exc:
        raise AuditExecutionWorkspaceIntegrityError(
            f"Snapshot regular file disappeared: {entry.path}"
        ) from exc

    if not _is_within(
        source_resolved,
        repository,
    ):
        raise AuditExecutionWorkspaceIntegrityError(
            f"Snapshot regular file resolves outside the product repository: {entry.path}"
        )

    digest = hashlib.sha256()
    copied_size = 0

    try:
        with source.open("rb") as source_handle:
            before = os.fstat(source_handle.fileno())

            if not stat.S_ISREG(before.st_mode):
                raise AuditExecutionWorkspaceIntegrityError(
                    f"Snapshot file type changed before copy: {entry.path}"
                )

            with destination.open("xb") as destination_handle:
                while True:
                    chunk = source_handle.read(1024 * 1024)

                    if not chunk:
                        break

                    destination_handle.write(chunk)
                    digest.update(chunk)
                    copied_size += len(chunk)

                destination_handle.flush()
                os.fsync(destination_handle.fileno())

            after = os.fstat(source_handle.fileno())
    except FileNotFoundError as exc:
        raise AuditExecutionWorkspaceIntegrityError(
            f"Snapshot regular file changed during copy: {entry.path}"
        ) from exc

    before_identity = (
        before.st_dev,
        before.st_ino,
        before.st_size,
        before.st_mtime_ns,
        before.st_ctime_ns,
    )

    after_identity = (
        after.st_dev,
        after.st_ino,
        after.st_size,
        after.st_mtime_ns,
        after.st_ctime_ns,
    )

    if before_identity != after_identity:
        raise AuditExecutionWorkspaceIntegrityError(
            f"Snapshot regular file changed during copy: {entry.path}"
        )

    fingerprint = "sha256:" + digest.hexdigest()

    if copied_size != entry.size or fingerprint != entry.fingerprint:
        raise AuditExecutionWorkspaceIntegrityError(
            f"copied regular file does not match Project Snapshot: {entry.path}"
        )

    # Preserve current executable/read mode for practical execution fidelity.
    # Project Snapshot v0.1 does not yet fingerprint POSIX mode bits.
    destination.chmod(stat.S_IMODE(before.st_mode))

    destination_stat = destination.lstat()

    if destination_stat.st_dev == before.st_dev and destination_stat.st_ino == before.st_ino:
        raise AuditExecutionWorkspaceIntegrityError(
            f"regular file unexpectedly aliases the authoritative product file: {entry.path}"
        )


def _symlink_target_is_safe(
    *,
    destination: Path,
    workspace: Path,
    target: str,
) -> bool:
    if os.path.isabs(target):
        return False

    candidate = destination.parent / target

    try:
        candidate_resolved = candidate.resolve(strict=False)
    except OSError:
        return False

    return _is_within(
        candidate_resolved,
        workspace,
    )


def _copy_symlink(
    *,
    source: Path,
    destination: Path,
    entry: ProjectSnapshotFile,
    workspace: Path,
) -> None:
    try:
        metadata = source.lstat()
    except FileNotFoundError as exc:
        raise AuditExecutionWorkspaceIntegrityError(
            f"Snapshot symlink disappeared: {entry.path}"
        ) from exc

    if not stat.S_ISLNK(metadata.st_mode):
        raise AuditExecutionWorkspaceIntegrityError(f"Snapshot symlink type changed: {entry.path}")

    try:
        target = os.readlink(source)
    except OSError as exc:
        raise AuditExecutionWorkspaceIntegrityError(
            f"cannot read Snapshot symlink: {entry.path}"
        ) from exc

    target_bytes = os.fsencode(target)

    fingerprint = "sha256:" + hashlib.sha256(target_bytes).hexdigest()

    if len(target_bytes) != entry.size or fingerprint != entry.fingerprint:
        raise AuditExecutionWorkspaceIntegrityError(
            f"symlink does not match Project Snapshot: {entry.path}"
        )

    if is_excluded_audit_product_view_symlink(
        path=entry.path,
        target=target,
    ):
        raise AuditExecutionWorkspacePathError(
            "Snapshot symlink target violates the Audit Product View "
            f"exclusion policy: {entry.path} -> {target}"
        )

    if not _symlink_target_is_safe(
        destination=destination,
        workspace=workspace,
        target=target,
    ):
        raise AuditExecutionWorkspaceSymlinkError(
            "Snapshot symlink cannot be represented "
            "without escaping the disposable execution "
            f"workspace: {entry.path} -> {target}"
        )

    destination.symlink_to(target)


def _hash_file(
    path: Path,
) -> tuple[
    int,
    str,
]:
    digest = hashlib.sha256()
    size = 0

    with path.open("rb") as handle:
        while True:
            chunk = handle.read(1024 * 1024)

            if not chunk:
                break

            digest.update(chunk)
            size += len(chunk)

    return (
        size,
        "sha256:" + digest.hexdigest(),
    )


def _workspace_leaf_paths(
    workspace: Path,
) -> set[str]:
    leaves: set[str] = set()

    for root_text, directories, files in os.walk(
        workspace,
        followlinks=False,
    ):
        root = Path(root_text)

        for directory in tuple(directories):
            candidate = root / directory

            if candidate.is_symlink():
                leaves.add(candidate.relative_to(workspace).as_posix())
                directories.remove(directory)

        for filename in files:
            candidate = root / filename

            metadata = candidate.lstat()

            if not (stat.S_ISREG(metadata.st_mode) or stat.S_ISLNK(metadata.st_mode)):
                raise AuditExecutionWorkspaceIntegrityError(
                    "unsupported filesystem object appeared "
                    "in execution workspace: "
                    f"{candidate.relative_to(workspace)}"
                )

            leaves.add(candidate.relative_to(workspace).as_posix())

    return leaves


def _verify_workspace_entry(
    *,
    workspace: Path,
    entry: ProjectSnapshotFile,
) -> None:
    candidate, _ = _entry_paths(
        workspace,
        entry.path,
    )

    try:
        metadata = candidate.lstat()
    except FileNotFoundError as exc:
        raise AuditExecutionWorkspaceIntegrityError(
            f"materialized Snapshot entry is missing: {entry.path}"
        ) from exc

    if entry.kind == "file":
        if not stat.S_ISREG(metadata.st_mode):
            raise AuditExecutionWorkspaceIntegrityError(
                f"materialized Snapshot entry has wrong type: {entry.path}"
            )

        size, fingerprint = _hash_file(candidate)

    else:
        if not stat.S_ISLNK(metadata.st_mode):
            raise AuditExecutionWorkspaceIntegrityError(
                f"materialized Snapshot entry has wrong type: {entry.path}"
            )

        target = os.readlink(candidate)

        if not _symlink_target_is_safe(
            destination=candidate,
            workspace=workspace,
            target=target,
        ):
            raise AuditExecutionWorkspaceSymlinkError(
                f"materialized symlink escapes execution workspace: {entry.path}"
            )

        target_bytes = os.fsencode(target)
        size = len(target_bytes)
        fingerprint = "sha256:" + hashlib.sha256(target_bytes).hexdigest()

    if size != entry.size or fingerprint != entry.fingerprint:
        raise AuditExecutionWorkspaceIntegrityError(
            f"materialized entry does not match Project Snapshot: {entry.path}"
        )


def _verify_workspace_matches_snapshot(
    *,
    workspace: Path,
    snapshot: ProjectSnapshotManifest,
) -> None:
    expected_paths = {entry.path for entry in snapshot.files}

    actual_paths = _workspace_leaf_paths(workspace)

    if actual_paths != expected_paths:
        missing = sorted(expected_paths - actual_paths)
        extra = sorted(actual_paths - expected_paths)

        raise AuditExecutionWorkspaceIntegrityError(
            "execution workspace file set does not match "
            "Project Snapshot; "
            f"missing={missing}, extra={extra}"
        )

    for entry in snapshot.files:
        _verify_workspace_entry(
            workspace=workspace,
            entry=entry,
        )


def materialize_audit_execution_workspace(
    *,
    task_directory: Path,
    repository_path: Path,
    audit_cycle: int,
) -> AuditExecutionWorkspace:
    """Materialize and verify one byte-independent Snapshot execution copy.

    This function does not execute commands.

    The caller must still apply an execution policy or operating-system sandbox
    before treating arbitrary child processes as unable to access paths outside
    this workspace.
    """
    snapshot_before = assert_audit_cycle_snapshot_current(
        repository_path=(repository_path),
        task_directory=(task_directory),
        audit_cycle=audit_cycle,
    )

    repository, workspace = _prepare_empty_workspace(
        task_directory=(task_directory),
        repository_path=(repository_path),
        audit_cycle=audit_cycle,
    )

    try:
        for entry in snapshot_before.files:
            # Defense in depth: the centralized Audit Product View exclusion
            # policy is already enforced during snapshot capture. A manifest
            # that still names excluded control-plane content is never
            # materialized into an Auditor-facing workspace.
            if is_excluded_audit_product_view_path(
                entry.path
            ):
                raise AuditExecutionWorkspacePathError(
                    "Project Snapshot entry violates the Audit Product "
                    f"View exclusion policy: {entry.path}"
                )

            source = _source_entry_path(
                repository=repository,
                entry=entry,
            )

            destination = _ensure_destination_parent(
                workspace=workspace,
                relative_path=(entry.path),
            )

            if entry.kind == "file":
                _copy_regular_file(
                    source=source,
                    destination=destination,
                    entry=entry,
                    repository=repository,
                )
            else:
                _copy_symlink(
                    source=source,
                    destination=destination,
                    entry=entry,
                    workspace=workspace,
                )

        _verify_workspace_matches_snapshot(
            workspace=workspace,
            snapshot=snapshot_before,
        )

        snapshot_after = assert_audit_cycle_snapshot_current(
            repository_path=(repository),
            task_directory=(task_directory),
            audit_cycle=audit_cycle,
        )

        if (
            snapshot_after.project_snapshot_id != snapshot_before.project_snapshot_id
            or snapshot_after.fingerprint != snapshot_before.fingerprint
        ):
            raise AuditExecutionWorkspaceIntegrityError(
                "Project Snapshot identity changed during execution-workspace materialization"
            )

    except Exception:
        _clear_workspace(workspace)
        raise

    return AuditExecutionWorkspace(
        audit_cycle=audit_cycle,
        project_snapshot_id=(snapshot_before.project_snapshot_id),
        project_fingerprint=(snapshot_before.fingerprint),
        path=workspace,
        file_count=len(snapshot_before.files),
    )
