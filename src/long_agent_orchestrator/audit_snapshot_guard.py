"""Project Snapshot stability guard for independent Task Audit execution.

Project Snapshot manifests identify exact auditable Git worktree content, but
they do not materialize a frozen filesystem copy.

Phase B therefore treats the active snapshot as a stability contract:

    audit context
        -> immutable Project Snapshot manifest
        -> current repository fingerprint
        -> exact equality required

This module performs only that mechanical comparison.

It does not:
- acquire the task-level autonomous lock;
- invoke the Auditor;
- create Evidence;
- persist Check Results;
- interpret repository drift as a product defect.

Callers must re-check the guard at the protocol boundaries where snapshot-bound
audit output is accepted.
"""

from __future__ import annotations

from pathlib import Path

from long_agent_orchestrator.audit_runtime import (
    load_audit_context,
)
from long_agent_orchestrator.project_snapshot import (
    ProjectSnapshotManifest,
    current_project_fingerprint,
    load_project_snapshot,
)


class AuditSnapshotGuardError(
    RuntimeError
):
    """Base error for Audit Snapshot stability enforcement."""


class AuditSnapshotDriftError(
    AuditSnapshotGuardError
):
    """The current product worktree no longer matches the bound snapshot."""

    def __init__(
        self,
        *,
        project_snapshot_id: str,
        expected_fingerprint: str,
        actual_fingerprint: str,
    ) -> None:
        self.project_snapshot_id = (
            project_snapshot_id
        )
        self.expected_fingerprint = (
            expected_fingerprint
        )
        self.actual_fingerprint = (
            actual_fingerprint
        )

        super().__init__(
            "Project Snapshot drift detected for "
            f"{project_snapshot_id}: "
            f"expected {expected_fingerprint}, "
            f"got {actual_fingerprint}"
        )


def assert_audit_cycle_snapshot_current(
    *,
    repository_path: Path,
    task_directory: Path,
    audit_cycle: int,
) -> ProjectSnapshotManifest:
    """Fail closed unless the live repo still matches this Audit Cycle snapshot.

    The returned manifest is the immutable Controller-owned snapshot record that
    was successfully matched.

    This is intentionally a point-in-time assertion. Phase B must call it at
    multiple acceptance boundaries rather than assuming one successful check
    grants stability for the rest of an invocation.
    """
    context = load_audit_context(
        task_directory=task_directory,
        audit_cycle=audit_cycle,
    )

    snapshot = load_project_snapshot(
        task_directory=task_directory,
        project_snapshot_id=(
            context.project_snapshot_id
        ),
    )

    actual_fingerprint = (
        current_project_fingerprint(
            repository_path
        )
    )

    if (
        actual_fingerprint
        != snapshot.fingerprint
    ):
        raise AuditSnapshotDriftError(
            project_snapshot_id=(
                snapshot
                .project_snapshot_id
            ),
            expected_fingerprint=(
                snapshot.fingerprint
            ),
            actual_fingerprint=(
                actual_fingerprint
            ),
        )

    return snapshot
