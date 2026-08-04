"""Phase B isolated product-access boundary tests."""

from __future__ import annotations

import subprocess
from pathlib import Path

import pytest

from long_agent_orchestrator.audit_runtime import (
    create_audit_context,
)
from long_agent_orchestrator.audit_snapshot_guard import (
    AuditSnapshotDriftError,
)
from long_agent_orchestrator.phase_b_access_boundary import (
    PhaseBWorkspaceError,
    build_phase_b_invocation_profile,
    phase_b_workspace_path,
    prepare_phase_b_workspace,
)
from long_agent_orchestrator.project_snapshot import (
    create_project_snapshot,
)


def _git(
    repository: Path,
    *arguments: str,
) -> None:
    subprocess.run(
        [
            "git",
            "-C",
            str(repository),
            *arguments,
        ],
        check=True,
        capture_output=True,
        text=True,
    )


def _setup_cycle(
    tmp_path: Path,
    *,
    task_inside_repository: bool = False,
) -> tuple[
    Path,
    Path,
]:
    repository = (
        tmp_path
        / "repository"
    )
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
        "audit@example.invalid",
    )
    _git(
        repository,
        "config",
        "user.name",
        "Audit Test",
    )

    (
        repository
        / "product.txt"
    ).write_text(
        "baseline\n",
        encoding="utf-8",
    )

    agent_directory = (
        repository / ".agent"
    )
    agent_directory.mkdir()

    (
        agent_directory
        / "HANDOFF.md"
    ).write_text(
        "development-only history\n",
        encoding="utf-8",
    )

    _git(
        repository,
        "add",
        ".",
    )
    _git(
        repository,
        "commit",
        "-q",
        "-m",
        "baseline",
    )

    task = (
        repository
        / "controller-state"
        if task_inside_repository
        else tmp_path
        / "task"
    )

    snapshot = (
        create_project_snapshot(
            repository_path=repository,
            task_directory=task,
        )
    )

    create_audit_context(
        task_directory=task,
        audit_cycle=1,
        requirement_revision_id=(
            "REQREV-000001"
        ),
        project_snapshot_id=(
            snapshot
            .project_snapshot_id
        ),
    )

    return (
        repository,
        task,
    )


def test_phase_b_profile_is_isolated_and_inspection_only(
    tmp_path: Path,
) -> None:
    repository, task = (
        _setup_cycle(
            tmp_path
        )
    )

    profile = (
        build_phase_b_invocation_profile(
            task_directory=task,
            repository_path=repository,
            audit_cycle=1,
        )
    )

    assert (
        profile.audit_cycle
        == 1
    )
    assert (
        profile.project_snapshot_id
        == "SNAP-000001"
    )
    assert profile.safe_mode is True
    assert (
        profile.additional_directories
        == (
            profile.product_view.path,
        )
    )

    assert (
        repository.resolve()
        not in profile.additional_directories
    )

    assert (
        profile.product_view.path
        != repository.resolve()
    )

    assert (
        profile.product_view
        .project_snapshot_id
        == "SNAP-000001"
    )

    assert not (
        profile.product_view.path
        / ".agent"
    ).exists()

    assert not (
        profile.product_view.path
        / ".git"
    ).exists()
    assert (
        profile.working_directory
        == (
            phase_b_workspace_path(
                task,
                1,
            ).resolve()
        )
    )
    assert (
        profile.allowed_tools
        == (
            "Read",
            "Glob",
            "Grep",
        )
    )
    assert (
        profile.available_tools
        == (
            "Read",
            "Glob",
            "Grep",
        )
    )
    assert (
        profile
        .include_environment_capabilities
        is False
    )

    forbidden = {
        "Bash",
        "Write",
        "Edit",
    }

    assert forbidden.isdisjoint(
        profile.available_tools
    )


def test_phase_b_workspace_must_start_empty(
    tmp_path: Path,
) -> None:
    repository, task = (
        _setup_cycle(
            tmp_path
        )
    )

    workspace = (
        phase_b_workspace_path(
            task,
            1,
        )
    )
    workspace.mkdir()

    (
        workspace
        / "leftover.txt"
    ).write_text(
        "old audit artifact\n",
        encoding="utf-8",
    )

    with pytest.raises(
        PhaseBWorkspaceError,
        match="must be empty",
    ):
        prepare_phase_b_workspace(
            task_directory=task,
            repository_path=repository,
            audit_cycle=1,
        )


def test_phase_b_workspace_rejects_repository_overlap(
    tmp_path: Path,
) -> None:
    repository, task = (
        _setup_cycle(
            tmp_path,
            task_inside_repository=True,
        )
    )

    with pytest.raises(
        PhaseBWorkspaceError,
        match="must not overlap",
    ):
        prepare_phase_b_workspace(
            task_directory=task,
            repository_path=repository,
            audit_cycle=1,
        )


def test_phase_b_workspace_rejects_symlink(
    tmp_path: Path,
) -> None:
    repository, task = (
        _setup_cycle(
            tmp_path
        )
    )

    target = (
        tmp_path
        / "outside"
    )
    target.mkdir()

    workspace = (
        phase_b_workspace_path(
            task,
            1,
        )
    )

    workspace.symlink_to(
        target,
        target_is_directory=True,
    )

    with pytest.raises(
        PhaseBWorkspaceError,
        match="must not be a symlink",
    ):
        prepare_phase_b_workspace(
            task_directory=task,
            repository_path=repository,
            audit_cycle=1,
        )


def test_phase_b_profile_fails_closed_on_snapshot_drift(
    tmp_path: Path,
) -> None:
    repository, task = (
        _setup_cycle(
            tmp_path
        )
    )

    (
        repository
        / "product.txt"
    ).write_text(
        "changed after snapshot\n",
        encoding="utf-8",
    )

    with pytest.raises(
        AuditSnapshotDriftError,
    ):
        build_phase_b_invocation_profile(
            task_directory=task,
            repository_path=repository,
            audit_cycle=1,
        )


def test_phase_b_workspace_does_not_modify_product_snapshot(
    tmp_path: Path,
) -> None:
    repository, task = (
        _setup_cycle(
            tmp_path
        )
    )

    first = (
        build_phase_b_invocation_profile(
            task_directory=task,
            repository_path=repository,
            audit_cycle=1,
        )
    )

    assert (
        first.project_snapshot_id
        == "SNAP-000001"
    )
