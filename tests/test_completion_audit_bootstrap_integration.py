"""Integration tests for the autonomous completion runtime seam."""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

import long_agent_orchestrator.cli as cli
from long_agent_orchestrator.autonomous_state import (
    AutonomousState,
)


def _state(
    repository: Path,
) -> AutonomousState:
    return AutonomousState(
        task_id="task-1",
        repository_path=str(
            repository
        ),
        task_description=(
            "completion runtime integration test"
        ),
        base_commit="deadbeef",
        status="paused",
        plan_required=True,
        handoff_ready=False,
        last_stage_result=(
            "plan_exhausted"
        ),
    )


class _FakeCompletionAuditService:
    def __init__(
        self,
        *,
        events: list[str],
    ) -> None:
        self.events = events
        self.calls: list[
            tuple[int, int]
        ] = []

    def run_once(
        self,
        *,
        state: AutonomousState,
        max_turns: int,
        human_wait_minutes: int,
    ) -> tuple[
        AutonomousState,
        None,
    ]:
        self.events.append(
            "legacy_completion_audit"
        )

        self.calls.append(
            (
                max_turns,
                human_wait_minutes,
            )
        )

        return state, None


class _FakeTaskAuditCompletionRuntime:
    def __init__(
        self,
        *,
        returned_state: AutonomousState,
        is_legacy: bool,
        events: list[str],
    ) -> None:
        self.returned_state = (
            returned_state
        )
        self.is_legacy = is_legacy
        self.events = events
        self.calls: list[
            tuple[int, int]
        ] = []

    def run(
        self,
        *,
        state: AutonomousState,
        model_max_turns: int,
        phase_b_max_interactions: int,
    ) -> Any:
        self.events.append(
            "task_audit"
        )

        self.calls.append(
            (
                model_max_turns,
                phase_b_max_interactions,
            )
        )

        assert state is self.returned_state

        return SimpleNamespace(
            state=state,
            is_legacy=(
                self.is_legacy
            ),
        )


def test_completion_factory_shares_one_invocation_runtime(
    tmp_path: Path,
) -> None:
    repository = (
        tmp_path
        / "repository"
    )

    task_directory = (
        tmp_path
        / "task"
    )

    repository.mkdir()
    task_directory.mkdir()

    service = (
        cli
        ._create_task_audit_completion_runtime_service(
            task_directory=(
                task_directory
            ),
            repository_path=repository,
            claude_executable=(
                "fake-claude"
            ),
        )
    )

    phase_a_invocation = (
        service
        .coordinator
        .phase_a
        .invocation
    )

    phase_b_invocation = (
        service
        .coordinator
        .phase_b
        .auditor_turn_service
        .invocation
    )

    final_invocation = (
        service
        .coordinator
        .final_verdict
        .invocation
    )

    repair_invocation = (
        service
        .repair_runtime
        .orchestration
        .planning
        .invocation
    )

    assert (
        phase_a_invocation
        is phase_b_invocation
    )

    assert (
        phase_a_invocation
        is final_invocation
    )

    assert (
        phase_a_invocation
        is repair_invocation
    )

    assert (
        service.coordinator.runtime
        is phase_a_invocation.runtime
    )


def test_legacy_completion_delegates_only_after_task_audit_resolution(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    repository = (
        tmp_path
        / "repository"
    )

    task_directory = (
        tmp_path
        / "task"
    )

    repository.mkdir()
    task_directory.mkdir()

    state = _state(
        repository
    )

    events: list[str] = []

    task_audit = (
        _FakeTaskAuditCompletionRuntime(
            returned_state=state,
            is_legacy=True,
            events=events,
        )
    )

    legacy = (
        _FakeCompletionAuditService(
            events=events
        )
    )

    monkeypatch.setattr(
        cli,
        "_create_task_audit_completion_runtime_service",
        lambda **_: task_audit,
    )

    monkeypatch.setattr(
        cli,
        "_create_completion_audit_service",
        lambda **_: legacy,
    )

    returned_state, document = (
        cli._run_completion_audit_once(
            state=state,
            task_directory=(
                task_directory
            ),
            repository_path=repository,
            claude_executable=(
                "fake-claude"
            ),
            max_turns=11,
            human_wait_minutes=17,
        )
    )

    assert returned_state is state
    assert document is None

    assert task_audit.calls == [
        (
            11,
            cli
            ._TASK_AUDIT_PHASE_B_MAX_INTERACTIONS,
        )
    ]

    assert legacy.calls == [
        (
            11,
            17,
        )
    ]

    assert events == [
        "task_audit",
        "legacy_completion_audit",
    ]


def test_vnext_repair_state_returns_without_legacy_completion(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    repository = (
        tmp_path
        / "repository"
    )

    task_directory = (
        tmp_path
        / "task"
    )

    repository.mkdir()
    task_directory.mkdir()

    state = _state(
        repository
    )

    events: list[str] = []

    task_audit = (
        _FakeTaskAuditCompletionRuntime(
            returned_state=state,
            is_legacy=False,
            events=events,
        )
    )

    monkeypatch.setattr(
        cli,
        "_create_task_audit_completion_runtime_service",
        lambda **_: task_audit,
    )

    def fail_legacy(
        **_: object,
    ) -> object:
        raise AssertionError(
            "vNext Task Audit must not "
            "fall through to legacy "
            "CompletionAuditService"
        )

    monkeypatch.setattr(
        cli,
        "_create_completion_audit_service",
        fail_legacy,
    )

    returned_state, document = (
        cli._run_completion_audit_once(
            state=state,
            task_directory=(
                task_directory
            ),
            repository_path=repository,
            claude_executable=(
                "fake-claude"
            ),
            max_turns=13,
            human_wait_minutes=19,
        )
    )

    assert returned_state is state
    assert document is None

    assert task_audit.calls == [
        (
            13,
            cli
            ._TASK_AUDIT_PHASE_B_MAX_INTERACTIONS,
        )
    ]

    assert events == [
        "task_audit",
    ]


def test_phase_b_interaction_limit_is_independent_of_model_turn_limit(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    repository = (
        tmp_path
        / "repository"
    )

    task_directory = (
        tmp_path
        / "task"
    )

    repository.mkdir()
    task_directory.mkdir()

    state = _state(
        repository
    )

    task_audit = (
        _FakeTaskAuditCompletionRuntime(
            returned_state=state,
            is_legacy=False,
            events=[],
        )
    )

    monkeypatch.setattr(
        cli,
        "_create_task_audit_completion_runtime_service",
        lambda **_: task_audit,
    )

    cli._run_completion_audit_once(
        state=state,
        task_directory=task_directory,
        repository_path=repository,
        claude_executable=(
            "fake-claude"
        ),
        max_turns=37,
        human_wait_minutes=23,
    )

    assert task_audit.calls == [
        (
            37,
            cli
            ._TASK_AUDIT_PHASE_B_MAX_INTERACTIONS,
        )
    ]

    assert (
        cli
        ._TASK_AUDIT_PHASE_B_MAX_INTERACTIONS
        != 37
    )
