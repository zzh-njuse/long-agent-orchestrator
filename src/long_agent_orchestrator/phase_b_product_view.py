"""Snapshot-only product view for independent Task Audit Phase B inspection.

Phase B must inspect the frozen auditable product rather than the live product
repository or Development-control state.

This module deliberately reuses the already-verified disposable Project
Snapshot materializer. The verified materialization is moved atomically from
the controlled-execution workspace name to a separate inspection-view name.

This gives inspection and controlled execution independent lifecycle paths:

    phase-b-product-view
        read-only Auditor inspection lifecycle

    phase-b-execution-workspace
        controlled execution / crash-recovery lifecycle

This module does not invoke the Task Auditor and does not execute commands.
"""

from __future__ import annotations

import shutil
from dataclasses import dataclass
from pathlib import Path

from long_agent_orchestrator.audit_execution_workspace import (
    audit_execution_workspace_path,
    materialize_audit_execution_workspace,
)
from long_agent_orchestrator.audit_runtime import (
    audit_cycle_directory,
)

_PRODUCT_VIEW_DIRECTORY = (
    "phase-b-product-view"
)


class PhaseBProductViewError(
    RuntimeError
):
    """Base error for Phase B snapshot-only product views."""


class PhaseBProductViewPathError(
    PhaseBProductViewError
):
    """The product-view filesystem boundary is unsafe or conflicting."""


@dataclass(
    frozen=True,
    slots=True,
)
class PhaseBProductView:
    """One verified snapshot-only product inspection view."""

    audit_cycle: int
    project_snapshot_id: str
    project_fingerprint: str
    path: Path
    file_count: int


def phase_b_product_view_path(
    task_directory: Path,
    audit_cycle: int,
) -> Path:
    """Return the fixed Phase B inspection-view path for one Audit Cycle."""
    return (
        audit_cycle_directory(
            task_directory,
            audit_cycle,
        )
        / _PRODUCT_VIEW_DIRECTORY
    )


def _remove_directory(
    path: Path,
) -> None:
    """Remove one trusted Controller-owned directory without following links."""
    if path.is_symlink():
        raise PhaseBProductViewPathError(
            "Phase B product view must not "
            "be a symlink"
        )

    if not path.exists():
        return

    if not path.is_dir():
        raise PhaseBProductViewPathError(
            "Phase B product view path is "
            "not a directory"
        )

    try:
        shutil.rmtree(
            path
        )
    except OSError as exc:
        raise PhaseBProductViewPathError(
            "unable to remove Phase B "
            "product view"
        ) from exc


def materialize_phase_b_product_view(
    *,
    task_directory: Path,
    repository_path: Path,
    audit_cycle: int,
) -> PhaseBProductView:
    """Create one verified snapshot-only product view.

    The existing controlled-execution materializer performs all authoritative
    Snapshot copying and verification.

    After successful verification, the Controller-owned directory is renamed
    inside the same Audit Cycle directory. No product bytes are recopied.

    The controlled-execution workspace path is therefore free again before this
    function returns.
    """
    target = phase_b_product_view_path(
        task_directory,
        audit_cycle,
    )

    if (
        target.exists()
        or target.is_symlink()
    ):
        raise PhaseBProductViewPathError(
            "Phase B product view must not "
            "already exist before fresh "
            "materialization"
        )

    materialized = (
        materialize_audit_execution_workspace(
            task_directory=(
                task_directory
            ),
            repository_path=(
                repository_path
            ),
            audit_cycle=audit_cycle,
        )
    )

    source = materialized.path

    expected_source = (
        audit_execution_workspace_path(
            task_directory,
            audit_cycle,
        )
    )

    try:
        source_resolved = (
            source.resolve(
                strict=True
            )
        )

        expected_source_resolved = (
            expected_source.resolve(
                strict=True
            )
        )
    except FileNotFoundError as exc:
        raise PhaseBProductViewPathError(
            "verified Snapshot workspace "
            "disappeared before product-view "
            "publication"
        ) from exc

    if (
        source_resolved
        != expected_source_resolved
    ):
        raise PhaseBProductViewPathError(
            "verified Snapshot workspace "
            "identity does not match the "
            "controlled-execution workspace"
        )

    if source_resolved.is_symlink():
        raise PhaseBProductViewPathError(
            "verified Snapshot workspace "
            "must not be a symlink"
        )

    try:
        source_resolved.rename(
            target
        )
    except OSError as exc:
        try:
            _remove_directory(
                source_resolved
            )
        except PhaseBProductViewPathError:
            pass

        raise PhaseBProductViewPathError(
            "unable to publish Phase B "
            "snapshot-only product view"
        ) from exc

    try:
        target_resolved = (
            target.resolve(
                strict=True
            )
        )
    except FileNotFoundError as exc:
        raise PhaseBProductViewPathError(
            "Phase B product view disappeared "
            "after publication"
        ) from exc

    if (
        target_resolved.is_symlink()
        or not target_resolved.is_dir()
    ):
        try:
            _remove_directory(
                target
            )
        except PhaseBProductViewPathError:
            pass

        raise PhaseBProductViewPathError(
            "published Phase B product view "
            "is not a safe directory"
        )

    if (
        expected_source.exists()
        or expected_source.is_symlink()
    ):
        try:
            _remove_directory(
                target_resolved
            )
        except PhaseBProductViewPathError:
            pass

        raise PhaseBProductViewPathError(
            "controlled-execution workspace "
            "was not released after "
            "product-view publication"
        )

    return PhaseBProductView(
        audit_cycle=audit_cycle,
        project_snapshot_id=(
            materialized
            .project_snapshot_id
        ),
        project_fingerprint=(
            materialized
            .project_fingerprint
        ),
        path=target_resolved,
        file_count=(
            materialized.file_count
        ),
    )


def cleanup_phase_b_product_view(
    *,
    task_directory: Path,
    view: PhaseBProductView,
) -> None:
    """Remove exactly one Controller-owned Phase B product view."""
    expected = (
        phase_b_product_view_path(
            task_directory,
            view.audit_cycle,
        )
    )

    try:
        expected_resolved = (
            expected.resolve(
                strict=False
            )
        )
    except OSError as exc:
        raise PhaseBProductViewPathError(
            "unable to resolve expected "
            "Phase B product-view path"
        ) from exc

    if (
        view.path
        != expected_resolved
    ):
        raise PhaseBProductViewPathError(
            "Phase B product-view identity "
            "does not match its Audit Cycle"
        )

    _remove_directory(
        expected
    )
