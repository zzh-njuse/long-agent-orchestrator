"""CLI transport tests for final Human Requirement verification."""

from __future__ import annotations

from argparse import Namespace
from pathlib import Path
from types import SimpleNamespace

import pytest

import long_agent_orchestrator.cli as cli
from long_agent_orchestrator.autonomous_state import (
    AutonomousState,
)


def _state() -> AutonomousState:
    return (
        AutonomousState(
            task_id="task-1",
            repository_path="/tmp/repo",
            task_description="task",
            base_commit="abc123",
            status="waiting_input",
            pending_input_type=(
                "requirement_verification"
            ),
            pending_human_verification_cycle=7,
            handoff_ready=False,
            last_stage_result=(
                "human_verification_pending_input"
            ),
        )
    )


def _arguments(
    state_root: Path,
    *,
    decisions: list[str] | None = None,
    summaries: list[str] | None = None,
) -> Namespace:
    return Namespace(
        task_id="task-1",
        state_root=state_root,
        decision=(
            decisions
            if decisions is not None
            else [
                "REQ-001=verified",
                "REQ-002=rejected",
            ]
        ),
        summary=(
            summaries
            if summaries is not None
            else [
                "REQ-001=Accepted manually",
                "REQ-002=Observed failure",
            ]
        ),
    )


def _request() -> SimpleNamespace:
    return (
        SimpleNamespace(
            request_id="HVRQ-000007",
            task_id="task-1",
            audit_cycle=7,
            requirement_revision_id=(
                "REQREV-000001"
            ),
            project_snapshot_id=(
                "SNAP-000010"
            ),
            requirements=(
                SimpleNamespace(
                    requirement_id="REQ-001"
                ),
                SimpleNamespace(
                    requirement_id="REQ-002"
                ),
            ),
        )
    )


def test_autonomous_verify_persists_exact_hvrq_response(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    task_directory = (
        tmp_path
        / "task"
    )
    task_directory.mkdir()

    monkeypatch.setattr(
        cli,
        "_task_directory",
        lambda *_args: task_directory,
    )

    monkeypatch.setattr(
        cli,
        "load_autonomous_state",
        lambda _path: _state(),
    )

    monkeypatch.setattr(
        cli,
        "load_human_verification_request",
        lambda **_kwargs: _request(),
    )

    monkeypatch.setattr(
        cli,
        "human_verification_response_path",
        lambda *_args, **_kwargs: (
            task_directory
            / "missing-response.json"
        ),
    )

    monkeypatch.setattr(
        cli,
        "acquire_autonomous_lock",
        lambda _path: 123,
    )

    released: list[int] = []

    monkeypatch.setattr(
        cli,
        "release_autonomous_lock",
        released.append,
    )

    persisted: list[object] = []

    def fake_persist(
        **kwargs: object,
    ) -> object:
        persisted.append(
            kwargs["document"]
        )
        return kwargs["document"]

    monkeypatch.setattr(
        cli,
        "persist_human_verification_response",
        fake_persist,
    )

    monkeypatch.setattr(
        cli,
        "_utc_now_iso",
        lambda: (
            "2026-08-05T10:00:00+00:00"
        ),
    )

    result = (
        cli._run_autonomous_verify(
            _arguments(
                tmp_path
            )
        )
    )

    assert result == 0
    assert released == [123]
    assert len(persisted) == 1

    response = persisted[0]

    assert (
        response.request_id
        == "HVRQ-000007"
    )
    assert response.audit_cycle == 7

    assert tuple(
        (
            item.requirement_id,
            item.status,
            item.summary,
        )
        for item in (
            response.responses
        )
    ) == (
        (
            "REQ-001",
            "verified",
            "Accepted manually",
        ),
        (
            "REQ-002",
            "rejected",
            "Observed failure",
        ),
    )


def test_autonomous_verify_rejects_unknown_requirement(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    task_directory = (
        tmp_path
        / "task"
    )
    task_directory.mkdir()

    monkeypatch.setattr(
        cli,
        "_task_directory",
        lambda *_args: task_directory,
    )

    monkeypatch.setattr(
        cli,
        "load_autonomous_state",
        lambda _path: _state(),
    )

    monkeypatch.setattr(
        cli,
        "load_human_verification_request",
        lambda **_kwargs: _request(),
    )

    monkeypatch.setattr(
        cli,
        "acquire_autonomous_lock",
        lambda _path: 456,
    )

    released: list[int] = []

    monkeypatch.setattr(
        cli,
        "release_autonomous_lock",
        released.append,
    )

    with pytest.raises(
        ValueError,
        match="unknown",
    ):
        cli._run_autonomous_verify(
            _arguments(
                tmp_path,
                decisions=[
                    "REQ-NOPE=verified",
                ],
                summaries=[
                    "REQ-NOPE=Accepted",
                ],
            )
        )

    assert released == [456]


def test_autonomous_verify_rejects_wrong_waiting_state(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    task_directory = (
        tmp_path
        / "task"
    )
    task_directory.mkdir()

    state = _state().model_copy(
        deep=True
    )
    state.pending_input_type = (
        "stage_decision"
    )

    monkeypatch.setattr(
        cli,
        "_task_directory",
        lambda *_args: task_directory,
    )

    monkeypatch.setattr(
        cli,
        "load_autonomous_state",
        lambda _path: state,
    )

    monkeypatch.setattr(
        cli,
        "acquire_autonomous_lock",
        lambda _path: 789,
    )

    released: list[int] = []

    monkeypatch.setattr(
        cli,
        "release_autonomous_lock",
        released.append,
    )

    with pytest.raises(
        ValueError,
        match="not waiting",
    ):
        cli._run_autonomous_verify(
            _arguments(
                tmp_path
            )
        )

    assert released == [789]


def test_parser_accepts_autonomous_verify(
    tmp_path: Path,
) -> None:
    parser = cli.build_parser()

    arguments = parser.parse_args(
        [
            "autonomous-verify",
            "--task-id",
            "task-1",
            "--state-root",
            str(tmp_path),
            "--decision",
            "REQ-001=verified",
            "--summary",
            "REQ-001=Accepted",
        ]
    )

    assert (
        arguments.command
        == "autonomous-verify"
    )

    assert arguments.decision == [
        "REQ-001=verified"
    ]

    assert arguments.summary == [
        "REQ-001=Accepted"
    ]
