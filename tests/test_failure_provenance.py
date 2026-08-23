"""Tests for typed, immutable autonomous failure provenance."""

from __future__ import annotations

import pytest
from pydantic import ValidationError

from long_agent_orchestrator.failure_provenance import (
    FailureSignalProvenance,
    UnhandledStopProvenance,
)


def test_failure_signal_provenance_round_trips_structured_facts() -> None:
    provenance = FailureSignalProvenance(
        signal="development_blocked",
        producer_domain="development_stage",
        cause="attempt_budget_exhausted",
        call_kind="autonomous_stage",
        runner_subtype="claude_cli",
        stage_id="stage-007",
        attempts_used=3,
        max_attempts=3,
    )

    assert provenance.model_dump(mode="json") == {
        "signal": "development_blocked",
        "producer_domain": "development_stage",
        "cause": "attempt_budget_exhausted",
        "call_kind": "autonomous_stage",
        "runner_subtype": "claude_cli",
        "stage_id": "stage-007",
        "attempts_used": 3,
        "max_attempts": 3,
    }


def test_failure_signal_provenance_allows_non_stage_process_error() -> None:
    provenance = FailureSignalProvenance(
        signal="process_error",
        producer_domain="model_runner",
        cause="subprocess_exit",
    )

    assert provenance.stage_id is None
    assert provenance.attempts_used is None
    assert provenance.max_attempts is None


@pytest.mark.parametrize(
    ("stage_id", "attempts_used", "max_attempts"),
    [
        ("stage-001", None, None),
        (None, 1, None),
        (None, None, 3),
        ("stage-001", 1, None),
        ("stage-001", None, 3),
        (None, 1, 3),
    ],
)
def test_stage_attempt_provenance_is_all_or_none(
    stage_id: str | None,
    attempts_used: int | None,
    max_attempts: int | None,
) -> None:
    with pytest.raises(ValidationError, match="must be provided together"):
        FailureSignalProvenance(
            signal="development_blocked",
            producer_domain="development_stage",
            cause="attempt_budget_exhausted",
            stage_id=stage_id,
            attempts_used=attempts_used,
            max_attempts=max_attempts,
        )


@pytest.mark.parametrize(
    ("attempts_used", "max_attempts", "message"),
    [
        (-1, 3, "greater than or equal to 0"),
        (0, 0, "greater than or equal to 1"),
    ],
)
def test_stage_attempt_provenance_rejects_invalid_accounting(
    attempts_used: int,
    max_attempts: int,
    message: str,
) -> None:
    with pytest.raises(ValidationError, match=message):
        FailureSignalProvenance(
            signal="development_blocked",
            producer_domain="development_stage",
            cause="attempt_budget_exhausted",
            stage_id="stage-001",
            attempts_used=attempts_used,
            max_attempts=max_attempts,
        )


def test_stage_attempt_provenance_preserves_legacy_over_budget_facts() -> None:
    provenance = FailureSignalProvenance(
        signal="development_blocked",
        producer_domain="stage_attempt_budget",
        cause="stage_attempt_exhausted",
        stage_id="stage-001",
        attempts_used=4,
        max_attempts=3,
    )

    assert provenance.attempts_used == 4
    assert provenance.max_attempts == 3


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("signal", "timeout"),
        ("producer_domain", "Model Runner"),
        ("cause", "free text cause"),
        ("call_kind", ""),
        ("runner_subtype", "claude-cli"),
        ("stage_id", "legacy-stage"),
    ],
)
def test_failure_signal_provenance_rejects_invalid_structured_values(
    field: str,
    value: str,
) -> None:
    values: dict[str, object] = {
        "signal": "process_error",
        "producer_domain": "model_runner",
        "cause": "subprocess_exit",
    }
    values[field] = value

    with pytest.raises(ValidationError):
        FailureSignalProvenance.model_validate(values)


def test_failure_signal_provenance_is_frozen_and_forbids_extra_fields() -> None:
    provenance = FailureSignalProvenance(
        signal="process_error",
        producer_domain="model_runner",
        cause="subprocess_exit",
    )

    with pytest.raises(ValidationError, match="frozen"):
        provenance.cause = "spawn_failed"

    with pytest.raises(ValidationError, match="Extra inputs are not permitted"):
        FailureSignalProvenance.model_validate(
            {
                **provenance.model_dump(mode="python"),
                "routing_action": "retry",
            }
        )


def test_unhandled_stop_provenance_round_trips_raw_controller_facts() -> None:
    payload = {
        "action": "stop_unhandled",
        "status": "blocked",
        "last_stage_result": "legacy_untyped_failure",
        "failure_kind": "future_runner_failure",
        "handoff_ready": False,
        "plan_required": True,
        "stage_attempt_retry_pending": False,
        "stages_started": 9,
        "max_stages": 4,
    }

    provenance = UnhandledStopProvenance.model_validate(payload)

    assert provenance.model_dump(mode="json") == payload


def test_unhandled_stop_action_defaults_to_closed_literal() -> None:
    provenance = UnhandledStopProvenance(
        status="paused",
        handoff_ready=True,
        plan_required=False,
        stage_attempt_retry_pending=True,
        stages_started=1,
        max_stages=4,
    )

    assert provenance.action == "stop_unhandled"
    assert provenance.last_stage_result is None
    assert provenance.failure_kind is None


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("action", "stop"),
        ("status", ""),
        ("last_stage_result", ""),
        ("failure_kind", ""),
        ("stages_started", -1),
        ("max_stages", 0),
    ],
)
def test_unhandled_stop_provenance_rejects_invalid_facts(
    field: str,
    value: object,
) -> None:
    values: dict[str, object] = {
        "status": "blocked",
        "last_stage_result": "handoff_invalid",
        "failure_kind": "process_error",
        "handoff_ready": False,
        "plan_required": True,
        "stage_attempt_retry_pending": False,
        "stages_started": 1,
        "max_stages": 4,
    }
    values[field] = value

    with pytest.raises(ValidationError):
        UnhandledStopProvenance.model_validate(values)


def test_unhandled_stop_provenance_is_frozen_and_forbids_extra_fields() -> None:
    provenance = UnhandledStopProvenance(
        status="blocked",
        handoff_ready=False,
        plan_required=True,
        stage_attempt_retry_pending=False,
        stages_started=1,
        max_stages=4,
    )

    with pytest.raises(ValidationError, match="frozen"):
        provenance.status = "running"

    with pytest.raises(ValidationError, match="Extra inputs are not permitted"):
        UnhandledStopProvenance.model_validate(
            {
                **provenance.model_dump(mode="python"),
                "retry_authorized": True,
            }
        )
