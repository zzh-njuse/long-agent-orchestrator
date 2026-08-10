"""Explicit audit-protocol fresh-cycle recovery tests."""

from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace

import pytest

import long_agent_orchestrator.audit_protocol_recovery as recovery
from long_agent_orchestrator.autonomous_state import (
    AutonomousState,
)


def _state(
    repository: Path,
    *,
    reason: str = "audit_protocol_failed",
    at: str = "2026-08-10T10:00:00+00:00",
) -> AutonomousState:
    return AutonomousState.model_construct(
        task_id="task-1",
        repository_path=str(repository),
        status="human_required",
        human_required_reason=reason,
        human_required_detail="protocol failure",
        human_required_at=at,
        handoff_ready=False,
        pending_input_type="stage_decision",
        pending_human_verification_cycle=None,
        last_stage_result="human_required",
        failure_kind=None,
        last_error=None,
        last_plan_error="stale plan error",
        claude_session_id=None,
        current_stage_session_id=None,
        active_call=False,
        active_call_kind=None,
        active_call_started_at=None,
        active_call_pid=None,
        active_resume_session_id=None,
        active_claude_executable=None,
        active_context_guard_level=None,
        orchestrator_pid=None,
    )


def _context(
    cycle: int,
    *,
    snapshot: str,
) -> SimpleNamespace:
    return SimpleNamespace(
        task_id="task-1",
        audit_cycle=cycle,
        requirement_revision_id=(
            "REQREV-000001"
        ),
        project_snapshot_id=snapshot,
    )


def test_fresh_cycle_bootstraps_and_clears_human_required(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    repository = tmp_path / "repo"
    repository.mkdir()

    task = tmp_path / "task"
    (
        task
        / "audit"
        / "cycle-003"
    ).mkdir(
        parents=True
    )

    current_cycle = [3]
    saved: list[
        AutonomousState
    ] = []
    bootstrap_calls = [0]

    source = _context(
        3,
        snapshot="SNAP-000003",
    )
    target = _context(
        4,
        snapshot="SNAP-000004",
    )

    monkeypatch.setattr(
        recovery,
        "load_requirement_state",
        lambda **_: SimpleNamespace(
            audit_cycle=current_cycle[0]
        ),
    )

    monkeypatch.setattr(
        recovery,
        "load_audit_context",
        lambda *,
        task_directory,
        audit_cycle: (
            source
            if audit_cycle == 3
            else target
        ),
    )

    monkeypatch.setattr(
        recovery,
        "requirement_state_matches_context",
        lambda *,
        state,
        requirement_revision_id,
        project_snapshot_id,
        audit_cycle: (
            state.audit_cycle
            == audit_cycle
        ),
    )

    monkeypatch.setattr(
        recovery,
        "load_active_requirement_revision",
        lambda **_: (
            SimpleNamespace(
                requirement_revision_id=(
                    "REQREV-000001"
                )
            ),
            SimpleNamespace(),
        ),
    )

    def bootstrap(**_: object) -> SimpleNamespace:
        bootstrap_calls[0] += 1
        current_cycle[0] = 4
        (
            task
            / "audit"
            / "cycle-004"
        ).mkdir()
        return SimpleNamespace(
            audit_context=target
        )

    monkeypatch.setattr(
        recovery,
        "bootstrap_audit_runtime",
        bootstrap,
    )

    monkeypatch.setattr(
        recovery,
        "save_autonomous_state",
        lambda state, task_directory: (
            saved.append(state)
        ),
    )

    result = (
        recovery
        .recover_audit_protocol_failure_to_fresh_cycle(
            state=_state(repository),
            repository_path=repository,
            task_directory=task,
        )
    )

    assert bootstrap_calls == [1]
    assert result.source_audit_cycle == 3
    assert result.audit_cycle == 4
    assert (
        result.project_snapshot_id
        == "SNAP-000004"
    )
    assert result.resumed_recovery is False

    assert result.state.status == "paused"
    assert (
        result.state.last_stage_result
        == "plan_exhausted"
    )
    assert (
        result.state.human_required_reason
        is None
    )
    assert (
        result.state.human_required_detail
        is None
    )
    assert (
        result.state.human_required_at
        is None
    )
    assert result.state.last_plan_error is None

    assert saved == [
        result.state
    ]

    journal = json.loads(
        (
            task
            / "audit"
            / "operator-recoveries"
            / "cycle-003-fresh-audit.json"
        ).read_text()
    )

    assert journal["status"] == "completed"
    assert (
        journal["target_audit_cycle"]
        == 4
    )
    assert (
        journal["project_snapshot_id"]
        == "SNAP-000004"
    )


def test_partial_bootstrap_recovery_does_not_allocate_second_cycle(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    repository = tmp_path / "repo"
    repository.mkdir()

    task = tmp_path / "task"

    (
        task
        / "audit"
        / "cycle-003"
    ).mkdir(
        parents=True
    )
    (
        task
        / "audit"
        / "cycle-004"
    ).mkdir()

    journal_root = (
        task
        / "audit"
        / "operator-recoveries"
    )
    journal_root.mkdir()

    human_required_at = (
        "2026-08-10T10:00:00+00:00"
    )

    (
        journal_root
        / "cycle-003-fresh-audit.json"
    ).write_text(
        json.dumps(
            {
                "schema_version": 1,
                "source_audit_cycle": 3,
                "target_audit_cycle": 4,
                "requirement_revision_id": (
                    "REQREV-000001"
                ),
                "source_project_snapshot_id": (
                    "SNAP-000003"
                ),
                "human_required_reason": (
                    "audit_protocol_failed"
                ),
                "human_required_at": (
                    human_required_at
                ),
                "status": "prepared",
                "project_snapshot_id": None,
            }
        )
    )

    source = _context(
        3,
        snapshot="SNAP-000003",
    )
    target = _context(
        4,
        snapshot="SNAP-000004",
    )

    monkeypatch.setattr(
        recovery,
        "load_requirement_state",
        lambda **_: SimpleNamespace(
            audit_cycle=4
        ),
    )

    monkeypatch.setattr(
        recovery,
        "load_audit_context",
        lambda *,
        task_directory,
        audit_cycle: (
            source
            if audit_cycle == 3
            else target
        ),
    )

    monkeypatch.setattr(
        recovery,
        "requirement_state_matches_context",
        lambda *,
        state,
        requirement_revision_id,
        project_snapshot_id,
        audit_cycle: (
            state.audit_cycle
            == audit_cycle
        ),
    )

    monkeypatch.setattr(
        recovery,
        "load_active_requirement_revision",
        lambda **_: (
            SimpleNamespace(
                requirement_revision_id=(
                    "REQREV-000001"
                )
            ),
            SimpleNamespace(),
        ),
    )

    monkeypatch.setattr(
        recovery,
        "bootstrap_audit_runtime",
        lambda **_: pytest.fail(
            "partial recovery must not "
            "bootstrap Cycle005"
        ),
    )

    monkeypatch.setattr(
        recovery,
        "save_autonomous_state",
        lambda state, task_directory: None,
    )

    result = (
        recovery
        .recover_audit_protocol_failure_to_fresh_cycle(
            state=_state(
                repository,
                at=human_required_at,
            ),
            repository_path=repository,
            task_directory=task,
        )
    )

    assert result.audit_cycle == 4
    assert result.resumed_recovery is True
    assert result.state.status == "paused"

    journal = json.loads(
        (
            journal_root
            / "cycle-003-fresh-audit.json"
        ).read_text()
    )

    assert journal["status"] == "completed"


def test_recovery_rejects_other_human_required_reason(
    tmp_path: Path,
) -> None:
    repository = tmp_path / "repo"
    repository.mkdir()

    with pytest.raises(
        recovery
        .AuditProtocolFreshCycleRecoveryError,
        match="only supports",
    ):
        recovery.recover_audit_protocol_failure_to_fresh_cycle(
            state=_state(
                repository,
                reason="development_blocked",
            ),
            repository_path=repository,
            task_directory=(
                tmp_path / "task"
            ),
        )


def test_prepared_recovery_rejects_changed_active_revision_before_bootstrap(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    repository = tmp_path / "repo"
    repository.mkdir()

    task = tmp_path / "task"

    (
        task
        / "audit"
        / "cycle-003"
    ).mkdir(
        parents=True
    )

    journal_root = (
        task
        / "audit"
        / "operator-recoveries"
    )
    journal_root.mkdir()

    human_required_at = (
        "2026-08-10T10:00:00+00:00"
    )

    (
        journal_root
        / "cycle-003-fresh-audit.json"
    ).write_text(
        json.dumps(
            {
                "schema_version": 1,
                "source_audit_cycle": 3,
                "target_audit_cycle": 4,
                "requirement_revision_id": (
                    "REQREV-000001"
                ),
                "source_project_snapshot_id": (
                    "SNAP-000003"
                ),
                "human_required_reason": (
                    "audit_protocol_failed"
                ),
                "human_required_at": (
                    human_required_at
                ),
                "status": "prepared",
                "project_snapshot_id": None,
            }
        )
    )

    monkeypatch.setattr(
        recovery,
        "load_active_requirement_revision",
        lambda **_: (
            SimpleNamespace(
                requirement_revision_id=(
                    "REQREV-000002"
                )
            ),
            SimpleNamespace(),
        ),
    )

    monkeypatch.setattr(
        recovery,
        "bootstrap_audit_runtime",
        lambda **_: pytest.fail(
            "revision drift must be rejected "
            "before fresh bootstrap"
        ),
    )

    with pytest.raises(
        recovery
        .AuditProtocolFreshCycleRecoveryError,
        match="Requirement Revision changed",
    ):
        recovery.recover_audit_protocol_failure_to_fresh_cycle(
            state=_state(
                repository,
                at=human_required_at,
            ),
            repository_path=repository,
            task_directory=task,
        )

    assert not (
        task
        / "audit"
        / "cycle-004"
    ).exists()
