"""vNext autonomous Audit Cycle resolution tests."""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace
from typing import cast

import pytest

import long_agent_orchestrator.audit_cycle_resolution as resolution
from long_agent_orchestrator.audit_cycle_resolution import (
    AuditCycleResolutionStateError,
    resolve_vnext_audit_cycle,
)
from long_agent_orchestrator.audit_runtime import (
    AuditRuntimeBootstrapResult,
)
from long_agent_orchestrator.audit_snapshot_guard import (
    AuditSnapshotDriftError,
)
from long_agent_orchestrator.requirement_state import (
    RequirementStateDocument,
)


def _active(
    revision: str = (
        "REQREV-000001"
    ),
) -> object:
    return (
        SimpleNamespace(
            requirement_revision_id=(
                revision
            )
        ),
        SimpleNamespace(),
    )


def _context(
    *,
    cycle: int = 1,
    revision: str = (
        "REQREV-000001"
    ),
    snapshot: str = (
        "SNAP-000001"
    ),
) -> object:
    return SimpleNamespace(
        audit_cycle=cycle,
        requirement_revision_id=(
            revision
        ),
        project_snapshot_id=(
            snapshot
        ),
    )


def _bootstrap_result(
    *,
    cycle: int,
    revision: str = (
        "REQREV-000001"
    ),
    snapshot: str = (
        "SNAP-000099"
    ),
) -> AuditRuntimeBootstrapResult:
    return cast(
        AuditRuntimeBootstrapResult,
        SimpleNamespace(
            audit_context=(
                _context(
                    cycle=cycle,
                    revision=revision,
                    snapshot=snapshot,
                )
            ),
            active_revision=(
                SimpleNamespace()
            ),
            project_snapshot=(
                SimpleNamespace(
                    project_snapshot_id=(
                        snapshot
                    )
                )
            ),
            requirement_state=(
                SimpleNamespace()
            ),
        ),
    )


def _state() -> RequirementStateDocument:
    return cast(
        RequirementStateDocument,
        SimpleNamespace(),
    )


def _cycle_directory(
    task_directory: Path,
    cycle: int,
) -> Path:
    path = (
        task_directory
        / "audit"
        / f"cycle-{cycle:03d}"
    )

    path.mkdir(
        parents=True,
        exist_ok=True,
    )

    return path


def test_no_active_revision_selects_legacy_without_bootstrap(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    monkeypatch.setattr(
        resolution,
        "load_active_requirement_revision",
        lambda **_: None,
    )

    bootstrap_called = False

    def bootstrap(
        **_: object,
    ) -> object:
        nonlocal bootstrap_called
        bootstrap_called = True
        return None

    monkeypatch.setattr(
        resolution,
        "bootstrap_audit_runtime",
        bootstrap,
    )

    result = (
        resolve_vnext_audit_cycle(
            repository_path=(
                tmp_path
                / "repo"
            ),
            task_directory=(
                tmp_path
                / "task"
            ),
        )
    )

    assert (
        result.mode
        == "legacy"
    )

    assert (
        result.is_vnext
        is False
    )

    assert (
        result.audit_cycle
        is None
    )

    assert (
        bootstrap_called
        is False
    )


def test_active_revision_without_cycles_bootstraps(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    task = (
        tmp_path
        / "task"
    )

    monkeypatch.setattr(
        resolution,
        "load_active_requirement_revision",
        lambda **_: _active(),
    )

    events: list[
        str
    ] = []

    def bootstrap(
        **_: object,
    ) -> AuditRuntimeBootstrapResult:
        events.append(
            "bootstrap"
        )

        return _bootstrap_result(
            cycle=1
        )

    monkeypatch.setattr(
        resolution,
        "bootstrap_audit_runtime",
        bootstrap,
    )

    result = (
        resolve_vnext_audit_cycle(
            repository_path=(
                tmp_path
                / "repo"
            ),
            task_directory=task,
        )
    )

    assert (
        result.mode
        == "bootstrapped"
    )

    assert (
        result.audit_cycle
        == 1
    )

    assert (
        result.requirement_revision_id
        == "REQREV-000001"
    )

    assert events == [
        "bootstrap",
    ]


def test_matching_latest_cycle_resumes(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    task = (
        tmp_path
        / "task"
    )

    _cycle_directory(
        task,
        1,
    )

    monkeypatch.setattr(
        resolution,
        "load_active_requirement_revision",
        lambda **_: _active(),
    )

    events: list[
        str
    ] = []

    monkeypatch.setattr(
        resolution,
        "load_audit_context",
        lambda **_: (
            events.append(
                "context"
            )
            or _context()
        ),
    )

    monkeypatch.setattr(
        resolution,
        "assert_audit_cycle_snapshot_current",
        lambda **_: (
            events.append(
                "snapshot"
            )
            or SimpleNamespace(
                project_snapshot_id=(
                    "SNAP-000001"
                )
            )
        ),
    )

    monkeypatch.setattr(
        resolution,
        "load_requirement_state",
        lambda **_: (
            events.append(
                "state"
            )
            or _state()
        ),
    )

    monkeypatch.setattr(
        resolution,
        "requirement_state_matches_context",
        lambda **_: True,
    )

    monkeypatch.setattr(
        resolution,
        "bootstrap_audit_runtime",
        lambda **_: (
            pytest.fail(
                "resume must not bootstrap"
            )
        ),
    )

    result = (
        resolve_vnext_audit_cycle(
            repository_path=(
                tmp_path
                / "repo"
            ),
            task_directory=task,
        )
    )

    assert (
        result.mode
        == "resumed"
    )

    assert (
        result.resumed
        is True
    )

    assert (
        result.audit_cycle
        == 1
    )

    assert events == [
        "context",
        "snapshot",
        "state",
    ]


def test_highest_existing_cycle_is_the_only_resume_candidate(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    task = (
        tmp_path
        / "task"
    )

    _cycle_directory(
        task,
        1,
    )

    _cycle_directory(
        task,
        3,
    )

    _cycle_directory(
        task,
        2,
    )

    monkeypatch.setattr(
        resolution,
        "load_active_requirement_revision",
        lambda **_: _active(),
    )

    seen_cycles: list[
        int
    ] = []

    def load_context(
        **kwargs: object,
    ) -> object:
        cycle = cast(
            int,
            kwargs[
                "audit_cycle"
            ],
        )

        seen_cycles.append(
            cycle
        )

        return _context(
            cycle=cycle
        )

    monkeypatch.setattr(
        resolution,
        "load_audit_context",
        load_context,
    )

    monkeypatch.setattr(
        resolution,
        "assert_audit_cycle_snapshot_current",
        lambda **_: (
            SimpleNamespace(
                project_snapshot_id=(
                    "SNAP-000001"
                )
            )
        ),
    )

    monkeypatch.setattr(
        resolution,
        "load_requirement_state",
        lambda **_: _state(),
    )

    monkeypatch.setattr(
        resolution,
        "requirement_state_matches_context",
        lambda **_: True,
    )

    result = (
        resolve_vnext_audit_cycle(
            repository_path=tmp_path,
            task_directory=task,
        )
    )

    assert (
        result.audit_cycle
        == 3
    )

    assert seen_cycles == [
        3,
    ]


def test_latest_cycle_from_different_revision_bootstraps_fresh_cycle(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    task = (
        tmp_path
        / "task"
    )

    _cycle_directory(
        task,
        4,
    )

    monkeypatch.setattr(
        resolution,
        "load_active_requirement_revision",
        lambda **_: (
            _active(
                "REQREV-000002"
            )
        ),
    )

    monkeypatch.setattr(
        resolution,
        "load_audit_context",
        lambda **_: (
            _context(
                cycle=4,
                revision=(
                    "REQREV-000001"
                ),
            )
        ),
    )

    snapshot_called = False

    def snapshot(
        **_: object,
    ) -> object:
        nonlocal snapshot_called
        snapshot_called = True
        return SimpleNamespace()

    monkeypatch.setattr(
        resolution,
        "assert_audit_cycle_snapshot_current",
        snapshot,
    )

    monkeypatch.setattr(
        resolution,
        "bootstrap_audit_runtime",
        lambda **_: (
            _bootstrap_result(
                cycle=5,
                revision=(
                    "REQREV-000002"
                ),
                snapshot=(
                    "SNAP-000005"
                ),
            )
        ),
    )

    result = (
        resolve_vnext_audit_cycle(
            repository_path=tmp_path,
            task_directory=task,
        )
    )

    assert (
        result.mode
        == "bootstrapped"
    )

    assert (
        result.audit_cycle
        == 5
    )

    assert (
        snapshot_called
        is False
    )


def test_snapshot_drift_bootstraps_fresh_cycle(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    task = (
        tmp_path
        / "task"
    )

    _cycle_directory(
        task,
        2,
    )

    monkeypatch.setattr(
        resolution,
        "load_active_requirement_revision",
        lambda **_: _active(),
    )

    monkeypatch.setattr(
        resolution,
        "load_audit_context",
        lambda **_: (
            _context(
                cycle=2
            )
        ),
    )

    def drift(
        **_: object,
    ) -> object:
        raise AuditSnapshotDriftError(
            project_snapshot_id=(
                "SNAP-000001"
            ),
            expected_fingerprint=(
                "sha256:"
                + "a" * 64
            ),
            actual_fingerprint=(
                "sha256:"
                + "b" * 64
            ),
        )

    monkeypatch.setattr(
        resolution,
        "assert_audit_cycle_snapshot_current",
        drift,
    )

    state_called = False

    def load_state(
        **_: object,
    ) -> object:
        nonlocal state_called
        state_called = True
        return _state()

    monkeypatch.setattr(
        resolution,
        "load_requirement_state",
        load_state,
    )

    monkeypatch.setattr(
        resolution,
        "bootstrap_audit_runtime",
        lambda **_: (
            _bootstrap_result(
                cycle=3,
                snapshot=(
                    "SNAP-000003"
                ),
            )
        ),
    )

    result = (
        resolve_vnext_audit_cycle(
            repository_path=tmp_path,
            task_directory=task,
        )
    )

    assert (
        result.mode
        == "bootstrapped"
    )

    assert (
        result.audit_cycle
        == 3
    )

    assert (
        state_called
        is False
    )


def test_snapshot_guard_identity_mismatch_fails_closed(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    task = (
        tmp_path
        / "task"
    )

    _cycle_directory(
        task,
        1,
    )

    monkeypatch.setattr(
        resolution,
        "load_active_requirement_revision",
        lambda **_: _active(),
    )

    monkeypatch.setattr(
        resolution,
        "load_audit_context",
        lambda **_: _context(),
    )

    monkeypatch.setattr(
        resolution,
        "assert_audit_cycle_snapshot_current",
        lambda **_: (
            SimpleNamespace(
                project_snapshot_id=(
                    "SNAP-000099"
                )
            )
        ),
    )

    with pytest.raises(
        AuditCycleResolutionStateError,
        match="snapshot guard identity",
    ):
        resolve_vnext_audit_cycle(
            repository_path=tmp_path,
            task_directory=task,
        )


def test_requirement_state_mismatch_fails_closed_instead_of_bootstrapping(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    task = (
        tmp_path
        / "task"
    )

    _cycle_directory(
        task,
        1,
    )

    monkeypatch.setattr(
        resolution,
        "load_active_requirement_revision",
        lambda **_: _active(),
    )

    monkeypatch.setattr(
        resolution,
        "load_audit_context",
        lambda **_: _context(),
    )

    monkeypatch.setattr(
        resolution,
        "assert_audit_cycle_snapshot_current",
        lambda **_: (
            SimpleNamespace(
                project_snapshot_id=(
                    "SNAP-000001"
                )
            )
        ),
    )

    monkeypatch.setattr(
        resolution,
        "load_requirement_state",
        lambda **_: _state(),
    )

    monkeypatch.setattr(
        resolution,
        "requirement_state_matches_context",
        lambda **_: False,
    )

    bootstrap_called = False

    def bootstrap(
        **_: object,
    ) -> object:
        nonlocal bootstrap_called
        bootstrap_called = True
        return _bootstrap_result(
            cycle=2
        )

    monkeypatch.setattr(
        resolution,
        "bootstrap_audit_runtime",
        bootstrap,
    )

    with pytest.raises(
        AuditCycleResolutionStateError,
        match="Requirement State",
    ):
        resolve_vnext_audit_cycle(
            repository_path=tmp_path,
            task_directory=task,
        )

    assert (
        bootstrap_called
        is False
    )


def test_malformed_cycle_directory_fails_closed(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    task = (
        tmp_path
        / "task"
    )

    (
        task
        / "audit"
        / "cycle-1"
    ).mkdir(
        parents=True
    )

    monkeypatch.setattr(
        resolution,
        "load_active_requirement_revision",
        lambda **_: _active(),
    )

    with pytest.raises(
        AuditCycleResolutionStateError,
        match="invalid Audit Cycle directory",
    ):
        resolve_vnext_audit_cycle(
            repository_path=tmp_path,
            task_directory=task,
        )


def test_unrelated_audit_directories_are_ignored(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    task = (
        tmp_path
        / "task"
    )

    (
        task
        / "audit"
        / "evidence-cache"
    ).mkdir(
        parents=True
    )

    monkeypatch.setattr(
        resolution,
        "load_active_requirement_revision",
        lambda **_: _active(),
    )

    monkeypatch.setattr(
        resolution,
        "bootstrap_audit_runtime",
        lambda **_: (
            _bootstrap_result(
                cycle=1
            )
        ),
    )

    result = (
        resolve_vnext_audit_cycle(
            repository_path=tmp_path,
            task_directory=task,
        )
    )

    assert (
        result.mode
        == "bootstrapped"
    )


def test_bootstrap_returning_none_after_active_resolution_fails_closed(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    monkeypatch.setattr(
        resolution,
        "load_active_requirement_revision",
        lambda **_: _active(),
    )

    monkeypatch.setattr(
        resolution,
        "bootstrap_audit_runtime",
        lambda **_: None,
    )

    with pytest.raises(
        AuditCycleResolutionStateError,
        match="disappeared",
    ):
        resolve_vnext_audit_cycle(
            repository_path=tmp_path,
            task_directory=(
                tmp_path
                / "task"
            ),
        )
