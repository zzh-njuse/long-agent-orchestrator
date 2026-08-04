"""Resolve whether vNext Task Audit should resume or bootstrap a cycle.

The autonomous completion seam may be entered repeatedly after interruption or
resume.

It must not blindly call ``bootstrap_audit_runtime()`` on every entry because
that would allocate a new Project Snapshot and Audit Cycle and bypass durable
Phase B recovery state.

Resolution policy:

    no active Requirement Revision
        -> legacy

    no existing Audit Cycle
        -> bootstrap

    latest Audit Cycle uses a different Requirement Revision
        -> bootstrap

    latest Audit Cycle uses the active Requirement Revision
        + live repository still matches its Project Snapshot
        + current Requirement State matches the same identity
        -> resume

    latest Audit Cycle uses the active Requirement Revision
        + live repository has changed
        -> bootstrap a fresh Audit Cycle

Malformed or identity-inconsistent current audit state fails closed rather than
silently falling back to an older cycle.

This layer invokes no model and grants no completion authority.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from pathlib import Path
from typing import Literal

from long_agent_orchestrator.audit_runtime import (
    AuditRuntimeBootstrapResult,
    bootstrap_audit_runtime,
    load_active_requirement_revision,
    load_audit_context,
)
from long_agent_orchestrator.audit_snapshot_guard import (
    AuditSnapshotDriftError,
    assert_audit_cycle_snapshot_current,
)
from long_agent_orchestrator.requirement_state import (
    load_requirement_state,
    requirement_state_matches_context,
)

AuditCycleResolutionMode = Literal[
    "legacy",
    "resumed",
    "bootstrapped",
]

_CYCLE_DIRECTORY_RE = re.compile(
    r"^cycle-(?P<number>[0-9]+)$"
)


class AuditCycleResolutionError(
    RuntimeError
):
    """Base error for vNext Audit Cycle resolution."""


class AuditCycleResolutionStateError(
    AuditCycleResolutionError
):
    """Existing current audit state is internally inconsistent."""


@dataclass(
    frozen=True,
    slots=True,
)
class AuditCycleResolution:
    """Resolved autonomous Task Audit entry identity."""

    mode: AuditCycleResolutionMode

    audit_cycle: int | None

    requirement_revision_id: str | None

    project_snapshot_id: str | None

    bootstrap: (
        AuditRuntimeBootstrapResult
        | None
    )

    @property
    def is_vnext(
        self,
    ) -> bool:
        return (
            self.mode
            != "legacy"
        )

    @property
    def resumed(
        self,
    ) -> bool:
        return (
            self.mode
            == "resumed"
        )


def _existing_audit_cycles(
    task_directory: Path,
) -> tuple[
    int,
    ...
]:
    root = (
        task_directory
        / "audit"
    )

    if not root.exists():
        return ()

    if not root.is_dir():
        raise AuditCycleResolutionStateError(
            "audit root exists but is not "
            f"a directory: {root}"
        )

    cycles: list[
        int
    ] = []

    for child in (
        root.iterdir()
    ):
        if not child.is_dir():
            continue

        match = (
            _CYCLE_DIRECTORY_RE
            .fullmatch(
                child.name
            )
        )

        if match is None:
            continue

        cycle = int(
            match.group(
                "number"
            )
        )

        if (
            cycle <= 0
            or child.name
            != f"cycle-{cycle:03d}"
        ):
            raise AuditCycleResolutionStateError(
                "invalid Audit Cycle directory "
                f"name: {child.name}"
            )

        cycles.append(
            cycle
        )

    return tuple(
        sorted(
            set(
                cycles
            )
        )
    )


def _bootstrap(
    *,
    repository_path: Path,
    task_directory: Path,
) -> AuditCycleResolution:
    bootstrap = (
        bootstrap_audit_runtime(
            repository_path=(
                repository_path
            ),
            task_directory=(
                task_directory
            ),
        )
    )

    if bootstrap is None:
        raise AuditCycleResolutionStateError(
            "active Requirement Revision "
            "disappeared while bootstrapping "
            "vNext Audit Cycle"
        )

    return AuditCycleResolution(
        mode="bootstrapped",
        audit_cycle=(
            bootstrap
            .audit_context
            .audit_cycle
        ),
        requirement_revision_id=(
            bootstrap
            .audit_context
            .requirement_revision_id
        ),
        project_snapshot_id=(
            bootstrap
            .audit_context
            .project_snapshot_id
        ),
        bootstrap=bootstrap,
    )


def resolve_vnext_audit_cycle(
    *,
    repository_path: Path,
    task_directory: Path,
) -> AuditCycleResolution:
    """Resolve legacy, resume, or fresh-bootstrap Task Audit entry.

    The surrounding autonomous Controller lock must remain held while this
    function is used by the runtime integration path.
    """

    active = (
        load_active_requirement_revision(
            task_directory=(
                task_directory
            )
        )
    )

    if active is None:
        return AuditCycleResolution(
            mode="legacy",
            audit_cycle=None,
            requirement_revision_id=None,
            project_snapshot_id=None,
            bootstrap=None,
        )

    (
        active_pointer,
        _active_manifest,
    ) = active

    cycles = (
        _existing_audit_cycles(
            task_directory
        )
    )

    if not cycles:
        return _bootstrap(
            repository_path=(
                repository_path
            ),
            task_directory=(
                task_directory
            ),
        )

    latest_cycle = (
        cycles[
            -1
        ]
    )

    context = (
        load_audit_context(
            task_directory=(
                task_directory
            ),
            audit_cycle=(
                latest_cycle
            ),
        )
    )

    if (
        context
        .requirement_revision_id
        != active_pointer
        .requirement_revision_id
    ):
        return _bootstrap(
            repository_path=(
                repository_path
            ),
            task_directory=(
                task_directory
            ),
        )

    try:
        snapshot = (
            assert_audit_cycle_snapshot_current(
                repository_path=(
                    repository_path
                ),
                task_directory=(
                    task_directory
                ),
                audit_cycle=(
                    latest_cycle
                ),
            )
        )
    except AuditSnapshotDriftError:
        return _bootstrap(
            repository_path=(
                repository_path
            ),
            task_directory=(
                task_directory
            ),
        )

    if (
        snapshot
        .project_snapshot_id
        != context
        .project_snapshot_id
    ):
        raise AuditCycleResolutionStateError(
            "snapshot guard identity does "
            "not match latest Audit Context"
        )

    state = (
        load_requirement_state(
            task_directory=(
                task_directory
            )
        )
    )

    if not requirement_state_matches_context(
        state=state,
        requirement_revision_id=(
            context
            .requirement_revision_id
        ),
        project_snapshot_id=(
            context
            .project_snapshot_id
        ),
        audit_cycle=(
            latest_cycle
        ),
    ):
        raise AuditCycleResolutionStateError(
            "current Requirement State does "
            "not match resumable Audit Cycle"
        )

    return AuditCycleResolution(
        mode="resumed",
        audit_cycle=(
            latest_cycle
        ),
        requirement_revision_id=(
            context
            .requirement_revision_id
        ),
        project_snapshot_id=(
            context
            .project_snapshot_id
        ),
        bootstrap=None,
    )
