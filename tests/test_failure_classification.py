"""Focused tests for the observation-only failure classifier."""

from __future__ import annotations

import builtins
import copy
from dataclasses import FrozenInstanceError
from pathlib import Path
from typing import get_args

import pytest

import long_agent_orchestrator.failure_classification as failure_classification
from long_agent_orchestrator.autonomous_state import AutonomousState
from long_agent_orchestrator.claude_runner import FailureKind
from long_agent_orchestrator.failure_classification import (
    FAILURE_CLASS_VALUES,
    FailureClassification,
    FailureSignalSnapshot,
    classify_failure,
)

_FROZEN_FAILURE_CLASSES = (
    "PRODUCT_DEFECT",
    "VERIFICATION_INFRASTRUCTURE",
    "VERIFICATION_FAILURE",
    "ENVIRONMENT_FAILURE",
    "AUDIT_PROTOCOL_FAILURE",
    "CONTROL_PLANE_FAILURE",
    "UNKNOWN_FAILURE",
)

_CONTROLLER_FAILURE_KIND_EXTENSIONS = {
    "plan_invalid",
    "plan_incomplete",
    "plan_blocked",
    "plan_revision_invalid",
    "plan_revision_resolution_invalid",
    "requirement_revision_invalid",
    "verification_invalid",
}


def _required_classification(
    values: FailureSignalSnapshot | dict[str, object],
) -> FailureClassification:
    result = classify_failure(values)
    assert result is not None
    return result


def test_failure_class_registry_is_the_exact_frozen_seven_class_taxonomy() -> None:
    assert FAILURE_CLASS_VALUES == _FROZEN_FAILURE_CLASSES


def test_failure_kind_mapping_covers_runner_and_controller_extensions_exactly() -> None:
    """A new Runner or Controller failure kind must make policy explicit."""

    expected = set(get_args(FailureKind)) | _CONTROLLER_FAILURE_KIND_EXTENSIONS

    assert set(failure_classification._FAILURE_KIND_RULES) == expected


@pytest.mark.parametrize(
    ("values", "expected_class"),
    [
        (
            {
                "status": "human_required",
                "human_required_reason": "audit_protocol_failed",
            },
            "AUDIT_PROTOCOL_FAILURE",
        ),
        (
            {"preflight_failure_category": "command_policy"},
            "VERIFICATION_INFRASTRUCTURE",
        ),
        ({"failure_kind": "plan_invalid"}, "CONTROL_PLANE_FAILURE"),
        ({"verification_status": "failed"}, "VERIFICATION_FAILURE"),
        ({"human_verification_status": "rejected"}, "PRODUCT_DEFECT"),
    ],
    ids=(
        "audit-protocol",
        "preflight-command-policy",
        "invalid-plan",
        "verification-failed",
        "human-verification-rejected",
    ),
)
def test_typed_signals_map_to_deterministic_failure_classes(
    values: dict[str, object],
    expected_class: str,
) -> None:
    result = _required_classification(values)

    assert result.failure_class == expected_class
    assert result.confidence == "deterministic"
    assert result.ambiguous is False


@pytest.mark.parametrize("status", ["completed", "waiting_input"])
def test_terminal_success_and_real_human_wait_ignore_stale_failure_fields(
    status: str,
) -> None:
    result = classify_failure(
        {
            "status": status,
            "pending_input_type": "stage_decision",
            "failure_kind": "process_error",
            "last_stage_result": "verification_failed",
        }
    )

    assert result is None


@pytest.mark.parametrize(
    "values",
    [
        {
            "status": "human_required",
            "human_required_reason": "development_blocked",
        },
        {"failure_kind": "process_error"},
        {"verification_status": "timeout"},
        {"audit_verdict": "insufficient_evidence"},
        {"last_stage_result": "legacy_untyped_failure"},
    ],
    ids=(
        "development-blocked",
        "process-error",
        "verification-timeout-without-provenance",
        "audit-insufficient-evidence",
        "unknown-legacy-stage-result",
    ),
)
def test_ambiguous_legacy_or_unproven_failures_classify_as_unknown(
    values: dict[str, object],
) -> None:
    result = _required_classification(values)

    assert result.failure_class == "UNKNOWN_FAILURE"
    assert result.confidence == "weak"
    assert result.ambiguous is True


@pytest.mark.parametrize("boundary", ["budget_exhausted", "context_limit"])
def test_enforcement_boundaries_are_not_failures(boundary: str) -> None:
    assert classify_failure({"failure_kind": boundary}) is None
    assert classify_failure({"last_stage_result": boundary}) is None


def test_running_process_error_remains_an_ambiguous_failure() -> None:
    result = _required_classification(
        {
            "status": "running",
            "failure_kind": "process_error",
        }
    )

    assert result.failure_class == "UNKNOWN_FAILURE"
    assert result.confidence == "weak"
    assert result.ambiguous is True


def test_conflicting_typed_failure_classes_fail_closed_to_unknown() -> None:
    result = _required_classification(
        {
            "failure_kind": "api_error",
            "verification_status": "failed",
        }
    )

    assert result.failure_class == "UNKNOWN_FAILURE"
    assert result.confidence == "weak"
    assert result.ambiguous is True
    assert result.reason == "conflicting_failure_signals"
    assert {signal.name for signal in result.signals} == {
        "failure_kind",
        "verification_status",
    }


def test_classifier_performs_no_file_io(monkeypatch: pytest.MonkeyPatch) -> None:
    def unexpected_io(*args: object, **kwargs: object) -> None:
        raise AssertionError(f"classifier attempted file I/O: {args!r} {kwargs!r}")

    monkeypatch.setattr(builtins, "open", unexpected_io)
    monkeypatch.setattr(Path, "open", unexpected_io)
    monkeypatch.setattr(Path, "read_text", unexpected_io)
    monkeypatch.setattr(Path, "read_bytes", unexpected_io)
    monkeypatch.setattr(Path, "write_text", unexpected_io)
    monkeypatch.setattr(Path, "write_bytes", unexpected_io)

    result = _required_classification({"failure_kind": "api_error"})

    assert result.failure_class == "ENVIRONMENT_FAILURE"


def test_classifier_does_not_mutate_mapping_input_and_snapshot_is_frozen() -> None:
    values: dict[str, object] = {
        "status": "blocked",
        "failure_kind": "process_error",
        "legacy_metadata": {"history": ["preserve-me"]},
    }
    original = copy.deepcopy(values)

    _required_classification(values)

    assert values == original

    snapshot = FailureSignalSnapshot(failure_kind="api_error")
    with pytest.raises(FrozenInstanceError):
        snapshot.failure_kind = "process_error"


def test_legacy_autonomous_state_loads_and_classifies_without_new_metadata() -> None:
    legacy_payload = {
        "schema_version": 1,
        "task_id": "legacy-task",
        "repository_path": "/tmp/legacy-repository",
        "task_description": "legacy task",
        "base_commit": "abc123",
        "status": "blocked",
        "failure_kind": "process_error",
    }

    state = AutonomousState.model_validate(legacy_payload)
    result = _required_classification(state.model_dump(mode="python"))

    assert state.pending_input_type == "stage_decision"
    assert result.failure_class == "UNKNOWN_FAILURE"
    assert result.confidence == "weak"
    assert result.ambiguous is True


@pytest.mark.parametrize(
    ("reason", "expected_class"),
    [
        (
            "verification_infrastructure_unresolved",
            "VERIFICATION_INFRASTRUCTURE",
        ),
        (
            "verification_recovery_state_invalid",
            "CONTROL_PLANE_FAILURE",
        ),
    ],
)
def test_verification_recovery_escalations_have_typed_classes(
    reason: str,
    expected_class: str,
) -> None:
    result = _required_classification(
        {"status": "human_required", "human_required_reason": reason}
    )

    assert result.failure_class == expected_class
    assert result.confidence == "deterministic"
