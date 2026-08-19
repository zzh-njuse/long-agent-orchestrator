"""Dedicated Human Requirement waiting-input runtime tests."""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace

import pytest

import long_agent_orchestrator.human_verification_runtime as runtime
from long_agent_orchestrator.human_verification_runtime import (
    HumanVerificationWaitingInputError,
    handle_human_verification_waiting_input,
)


def _entry(
    requirement_id: str,
    status: str,
) -> SimpleNamespace:
    return (
        SimpleNamespace(
            requirement_id=(
                requirement_id
            ),
            status=status,
        )
    )


def _patch_waiting_inputs(
    monkeypatch: pytest.MonkeyPatch,
    *,
    responses: tuple[SimpleNamespace, ...],
    requested_ids: tuple[str, ...] = (
        "REQ-MANUAL",
    ),
) -> SimpleNamespace:
    document = (
        SimpleNamespace(
            responses=(
                responses
            )
        )
    )

    application = (
        SimpleNamespace(
            response=(
                document
            )
        )
    )

    monkeypatch.setattr(
        runtime,
        "reconcile_human_verification_response",
        lambda **_kwargs: document,
    )

    monkeypatch.setattr(
        runtime,
        "apply_human_verification_response",
        lambda **_kwargs: application,
    )

    monkeypatch.setattr(
        runtime,
        "load_human_verification_request",
        lambda **_kwargs: (
            SimpleNamespace(
                requirements=tuple(
                    _entry(
                        requirement_id,
                        "manual",
                    )
                    for requirement_id in (
                        requested_ids
                    )
                )
            )
        ),
    )

    return application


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


def test_existing_full_verification_resolves(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    application = (
        _patch_waiting_inputs(
            monkeypatch,
            responses=(
                _entry(
                    "REQ-MANUAL",
                    "verified",
                ),
            ),
        )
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


def test_partial_verification_stays_waiting(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    application = (
        _patch_waiting_inputs(
            monkeypatch,
            responses=(
                _entry(
                    "REQ-A",
                    "verified",
                ),
            ),
            requested_ids=(
                "REQ-A",
                "REQ-B",
            ),
        )
    )

    result = (
        handle_human_verification_waiting_input(
            task_directory=tmp_path,
            task_id="task-1",
            audit_cycle=1,
        )
    )

    assert result.action == "waiting"
    assert result.should_continue is False
    assert result.application is application


def test_single_rejection_resolves_without_siblings(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    _patch_waiting_inputs(
        monkeypatch,
        responses=(
            _entry(
                "REQ-A",
                "rejected",
            ),
        ),
        requested_ids=(
            "REQ-A",
            "REQ-B",
            "REQ-C",
        ),
    )

    result = (
        handle_human_verification_waiting_input(
            task_directory=tmp_path,
            task_id="task-1",
            audit_cycle=1,
        )
    )

    assert result.action == "resolved"


def test_all_deferred_stays_waiting(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    _patch_waiting_inputs(
        monkeypatch,
        responses=(
            _entry(
                "REQ-A",
                "deferred",
            ),
            _entry(
                "REQ-B",
                "deferred",
            ),
        ),
        requested_ids=(
            "REQ-A",
            "REQ-B",
        ),
    )

    result = (
        handle_human_verification_waiting_input(
            task_directory=tmp_path,
            task_id="task-1",
            audit_cycle=1,
        )
    )

    assert result.action == "waiting"


def test_deferred_does_not_complete_verification(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    _patch_waiting_inputs(
        monkeypatch,
        responses=(
            _entry(
                "REQ-A",
                "verified",
            ),
            _entry(
                "REQ-B",
                "deferred",
            ),
        ),
        requested_ids=(
            "REQ-A",
            "REQ-B",
        ),
    )

    result = (
        handle_human_verification_waiting_input(
            task_directory=tmp_path,
            task_id="task-1",
            audit_cycle=1,
        )
    )

    assert result.action == "waiting"


def test_application_failure_is_wrapped(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    document = (
        SimpleNamespace(
            responses=(
                _entry(
                    "REQ-MANUAL",
                    "verified",
                ),
            )
        )
    )

    monkeypatch.setattr(
        runtime,
        "reconcile_human_verification_response",
        lambda **_kwargs: document,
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
