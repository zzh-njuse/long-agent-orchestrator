"""Controller-owned access boundary for Task Audit Phase B.

Phase B must inspect the product independently without becoming another
Development session.

The boundary combines:

- a Controller-owned cwd outside the product repository;
- Claude Code safe mode;
- explicit product access through --add-dir;
- a deliberately small inspection-only built-in tool surface;
- a Project Snapshot stability assertion.

This module does not invoke Claude and does not execute product commands.
Runtime execution capabilities are added separately after the isolation
boundary is stable.
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

from long_agent_orchestrator.audit_runtime import (
    audit_cycle_directory,
)
from long_agent_orchestrator.phase_b_product_view import (
    PhaseBProductView,
    materialize_phase_b_product_view,
)

_PHASE_B_WORKSPACE_DIRECTORY = (
    "phase-b-workspace"
)

_PHASE_B_INSPECTION_TOOLS = (
    "Read",
    "Glob",
    "Grep",
)


class PhaseBAccessBoundaryError(
    RuntimeError
):
    """Base error for Phase B access-boundary preparation."""


class PhaseBWorkspaceError(
    PhaseBAccessBoundaryError
):
    """The Phase B cwd cannot satisfy isolation requirements."""


@dataclass(
    frozen=True,
    slots=True,
)
class PhaseBInvocationProfile:
    """Mechanically fixed invocation boundary for Phase B inspection."""

    audit_cycle: int
    project_snapshot_id: str
    working_directory: Path
    product_view: PhaseBProductView
    safe_mode: bool
    additional_directories: tuple[
        Path,
        ...
    ]
    permission_mode: str
    allowed_tools: tuple[
        str,
        ...
    ]
    available_tools: tuple[
        str,
        ...
    ]
    include_environment_capabilities: bool


def phase_b_workspace_path(
    task_directory: Path,
    audit_cycle: int,
) -> Path:
    """Return the Controller-owned Phase B workspace path."""
    return (
        audit_cycle_directory(
            task_directory,
            audit_cycle,
        )
        / _PHASE_B_WORKSPACE_DIRECTORY
    )


def _is_within(
    path: Path,
    parent: Path,
) -> bool:
    try:
        path.relative_to(
            parent
        )
    except ValueError:
        return False

    return True


def prepare_phase_b_workspace(
    *,
    task_directory: Path,
    repository_path: Path,
    audit_cycle: int,
) -> Path:
    """Create one empty Phase B cwd outside the product repository."""
    cycle_directory = (
        audit_cycle_directory(
            task_directory,
            audit_cycle,
        )
    )

    try:
        cycle_resolved = (
            cycle_directory.resolve(
                strict=True
            )
        )
    except FileNotFoundError as exc:
        raise PhaseBWorkspaceError(
            "audit cycle directory does not exist: "
            f"{cycle_directory}"
        ) from exc

    try:
        repository_resolved = (
            repository_path.resolve(
                strict=True
            )
        )
    except FileNotFoundError as exc:
        raise PhaseBWorkspaceError(
            "product repository does not exist: "
            f"{repository_path}"
        ) from exc

    if not repository_resolved.is_dir():
        raise PhaseBWorkspaceError(
            "product repository is not a directory: "
            f"{repository_resolved}"
        )

    workspace = (
        cycle_directory
        / _PHASE_B_WORKSPACE_DIRECTORY
    )

    if workspace.is_symlink():
        raise PhaseBWorkspaceError(
            "Phase B workspace must not be a symlink: "
            f"{workspace}"
        )

    try:
        workspace.mkdir(
            exist_ok=True
        )
    except OSError as exc:
        raise PhaseBWorkspaceError(
            "unable to create Phase B workspace: "
            f"{workspace}"
        ) from exc

    try:
        workspace_resolved = (
            workspace.resolve(
                strict=True
            )
        )
    except FileNotFoundError as exc:
        raise PhaseBWorkspaceError(
            "Phase B workspace disappeared "
            "during validation: "
            f"{workspace}"
        ) from exc

    if not workspace_resolved.is_dir():
        raise PhaseBWorkspaceError(
            "Phase B workspace is not a directory: "
            f"{workspace_resolved}"
        )

    if not _is_within(
        workspace_resolved,
        cycle_resolved,
    ):
        raise PhaseBWorkspaceError(
            "Phase B workspace escapes "
            "the audit cycle directory: "
            f"{workspace_resolved}"
        )

    if (
        _is_within(
            workspace_resolved,
            repository_resolved,
        )
        or _is_within(
            repository_resolved,
            workspace_resolved,
        )
    ):
        raise PhaseBWorkspaceError(
            "Phase B workspace and product "
            "repository must not overlap"
        )

    try:
        has_contents = any(
            workspace_resolved.iterdir()
        )
    except OSError as exc:
        raise PhaseBWorkspaceError(
            "unable to inspect Phase B workspace: "
            f"{workspace_resolved}"
        ) from exc

    if has_contents:
        raise PhaseBWorkspaceError(
            "Phase B workspace must be empty "
            "before a fresh audit invocation: "
            f"{workspace_resolved}"
        )

    return workspace_resolved


def build_phase_b_invocation_profile(
    *,
    task_directory: Path,
    repository_path: Path,
    audit_cycle: int,
) -> PhaseBInvocationProfile:
    """Build the fixed inspection-only Phase B invocation boundary.

    A verified snapshot-only product view is materialized after workspace
    preparation. The live product repository is used only as Controller input
    to that materialization and is not exposed through the invocation profile.

    The profile intentionally excludes Bash, Write, and Edit. Product command
    execution and audit-artifact persistence belong to later Controller-owned
    protocol layers.

    The returned product view has one-invocation lifetime. The caller that
    actually invokes Phase B must clean it up in a finally boundary.
    """
    workspace = (
        prepare_phase_b_workspace(
            task_directory=(
                task_directory
            ),
            repository_path=(
                repository_path
            ),
            audit_cycle=audit_cycle,
        )
    )

    product_view = (
        materialize_phase_b_product_view(
            task_directory=(
                task_directory
            ),
            repository_path=(
                repository_path
            ),
            audit_cycle=audit_cycle,
        )
    )

    return PhaseBInvocationProfile(
        audit_cycle=audit_cycle,
        project_snapshot_id=(
            product_view
            .project_snapshot_id
        ),
        working_directory=workspace,
        product_view=product_view,
        safe_mode=True,
        additional_directories=(
            product_view.path,
        ),
        permission_mode="default",
        allowed_tools=(
            _PHASE_B_INSPECTION_TOOLS
        ),
        available_tools=(
            _PHASE_B_INSPECTION_TOOLS
        ),
        include_environment_capabilities=False,
    )
