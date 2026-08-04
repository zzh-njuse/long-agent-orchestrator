"""Snapshot-only Phase B product-view tests."""

from __future__ import annotations

import subprocess
from pathlib import Path

import pytest

from long_agent_orchestrator.audit_execution_workspace import (
    audit_execution_workspace_path,
    materialize_audit_execution_workspace,
)
from long_agent_orchestrator.audit_runtime import (
    create_audit_context,
)
from long_agent_orchestrator.phase_b_product_view import (
    PhaseBProductViewPathError,
    cleanup_phase_b_product_view,
    materialize_phase_b_product_view,
    phase_b_product_view_path,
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
) -> tuple[
    Path,
    Path,
]:
    repository = (
        tmp_path / "repository"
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
        "auditable product\n",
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

    task_directory = (
        tmp_path / "task"
    )

    snapshot = (
        create_project_snapshot(
            repository_path=repository,
            task_directory=(
                task_directory
            ),
        )
    )

    create_audit_context(
        task_directory=(
            task_directory
        ),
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
        task_directory,
    )


def test_product_view_contains_snapshot_but_not_development_state(
    tmp_path: Path,
) -> None:
    repository, task = (
        _setup_cycle(
            tmp_path
        )
    )

    view = (
        materialize_phase_b_product_view(
            task_directory=task,
            repository_path=repository,
            audit_cycle=1,
        )
    )

    assert view.path == (
        phase_b_product_view_path(
            task,
            1,
        ).resolve()
    )

    assert (
        view.project_snapshot_id
        == "SNAP-000001"
    )

    assert (
        view.path
        / "product.txt"
    ).read_text(
        encoding="utf-8"
    ) == "auditable product\n"

    assert not (
        view.path / ".agent"
    ).exists()

    assert not (
        view.path / ".git"
    ).exists()

    assert not (
        audit_execution_workspace_path(
            task,
            1,
        )
    ).exists()


def test_product_view_is_byte_independent_from_live_repository(
    tmp_path: Path,
) -> None:
    repository, task = (
        _setup_cycle(
            tmp_path
        )
    )

    view = (
        materialize_phase_b_product_view(
            task_directory=task,
            repository_path=repository,
            audit_cycle=1,
        )
    )

    source = (
        repository
        / "product.txt"
    )

    copied = (
        view.path
        / "product.txt"
    )

    source_stat = source.stat()
    copied_stat = copied.stat()

    assert (
        source_stat.st_dev,
        source_stat.st_ino,
    ) != (
        copied_stat.st_dev,
        copied_stat.st_ino,
    )


def test_product_view_does_not_block_later_execution_materialization(
    tmp_path: Path,
) -> None:
    repository, task = (
        _setup_cycle(
            tmp_path
        )
    )

    view = (
        materialize_phase_b_product_view(
            task_directory=task,
            repository_path=repository,
            audit_cycle=1,
        )
    )

    execution_workspace = (
        materialize_audit_execution_workspace(
            task_directory=task,
            repository_path=repository,
            audit_cycle=1,
        )
    )

    assert (
        execution_workspace.path
        == (
            audit_execution_workspace_path(
                task,
                1,
            ).resolve()
        )
    )

    assert (
        execution_workspace.path
        != view.path
    )

    assert (
        execution_workspace
        .project_snapshot_id
        == view.project_snapshot_id
    )


def test_existing_product_view_fails_closed(
    tmp_path: Path,
) -> None:
    repository, task = (
        _setup_cycle(
            tmp_path
        )
    )

    target = (
        phase_b_product_view_path(
            task,
            1,
        )
    )
    target.mkdir()

    (
        target
        / "unexpected.txt"
    ).write_text(
        "residual inspection state\n",
        encoding="utf-8",
    )

    with pytest.raises(
        PhaseBProductViewPathError,
        match="must not already exist",
    ):
        materialize_phase_b_product_view(
            task_directory=task,
            repository_path=repository,
            audit_cycle=1,
        )

    assert (
        target
        / "unexpected.txt"
    ).exists()


def test_cleanup_removes_only_product_view(
    tmp_path: Path,
) -> None:
    repository, task = (
        _setup_cycle(
            tmp_path
        )
    )

    view = (
        materialize_phase_b_product_view(
            task_directory=task,
            repository_path=repository,
            audit_cycle=1,
        )
    )

    cleanup_phase_b_product_view(
        task_directory=task,
        view=view,
    )

    assert not view.path.exists()

    assert (
        repository
        / "product.txt"
    ).exists()
