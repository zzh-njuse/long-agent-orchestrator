"""Dedicated Human Requirement waiting-input runtime tests."""

from __future__ import annotations

from pathlib import Path

import pytest

import long_agent_orchestrator.human_verification_runtime as runtime
from long_agent_orchestrator.human_verification_runtime import (
    HumanVerificationWaitingInputError,
    handle_human_verification_waiting_input,
)


def test_missing_response_remains_waiting(
    tmp_path: Path,
) -> None:
    result = (
        handle_human_verification_waiting_input(
            task_directory=tmp_path,
            task_id="task-1",
            audit_cycle=1,
        )
    )

    assert result.action == "waiting"
    assert result.should_continue is False
    assert result.application is None


def test_existing_response_is_applied(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    response = (
        tmp_path
        / "audit"
        / "cycle-001"
        / "human-verification"
        / "response.json"
    )

    response.parent.mkdir(
        parents=True
    )

    response.write_text(
        "{}\n",
        encoding="utf-8",
    )

    application = object()

    calls: list[
        dict[str, object]
    ] = []

    def fake_apply(
        **kwargs: object,
    ) -> object:
        calls.append(
            kwargs
        )
        return application

    monkeypatch.setattr(
        runtime,
        "apply_human_verification_response",
        fake_apply,
    )

    result = (
        handle_human_verification_waiting_input(
            task_directory=tmp_path,
            task_id="task-1",
            audit_cycle=1,
        )
    )

    assert result.action == "resolved"
    assert result.should_continue is True
    assert result.application is application

    assert calls == [
        {
            "task_directory": tmp_path,
            "audit_cycle": 1,
            "expected_task_id": "task-1",
        }
    ]


def test_application_failure_is_wrapped(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    response = (
        tmp_path
        / "audit"
        / "cycle-001"
        / "human-verification"
        / "response.json"
    )

    response.parent.mkdir(
        parents=True
    )

    response.write_text(
        "{}\n",
        encoding="utf-8",
    )

    def fake_apply(
        **_: object,
    ) -> object:
        raise (
            runtime
            .HumanVerificationApplicationError(
                "bad response"
            )
        )

    monkeypatch.setattr(
        runtime,
        "apply_human_verification_response",
        fake_apply,
    )

    with pytest.raises(
        HumanVerificationWaitingInputError,
        match="bad response",
    ):
        handle_human_verification_waiting_input(
            task_directory=tmp_path,
            task_id="task-1",
            audit_cycle=1,
        )
