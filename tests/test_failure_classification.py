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
from long_agent_orchestrator.backends.claude.process import FailureKind
from long_agent_orchestrator.failure_classification import (
    FAILURE_CLASS_VALUES,
    FailureClassification,
    FailureSignalSnapshot,
    classify_failure,
)
from long_agent_orchestrator.failure_provenance import (
    FailureSignalProvenance,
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


def test_provenance_rule_table_is_the_exact_frozen_contract_mapping() -> None:
    """A new provenance producer/cause must make its refinement explicit.

    The contract never refines toward PRODUCT_DEFECT: attempt exhaustion
    routes to Human Resolution, and unresolved attributions stay unknown.
    """

    assert set(failure_classification._PROVENANCE_RULES) == {
        "verification_failure_diagnosis:diagnosis_history_invalid",
        "repair_planning:repair_planning_protocol_invalid",
        "stage_outcome_resolver:outcome_resolution_exception",
        "model_subprocess:runner_reported_process_error",
    }
    for rule in failure_classification._PROVENANCE_RULES.values():
        assert rule.failure_class != "PRODUCT_DEFECT"
        assert rule.confidence == "deterministic"
        assert rule.ambiguous is False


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


def _development_blocked_mapping(
    *,
    producer_domain: str,
    cause: str,
) -> dict[str, object]:
    return {
        "status": "human_required",
        "human_required_reason": "development_blocked",
        "failure_signal_provenance": {
            "signal": "development_blocked",
            "producer_domain": producer_domain,
            "cause": cause,
        },
    }


@pytest.mark.parametrize(
    ("producer_domain", "cause", "expected_class"),
    [
        (
            "verification_failure_diagnosis",
            "diagnosis_history_invalid",
            "CONTROL_PLANE_FAILURE",
        ),
        (
            "repair_planning",
            "repair_planning_protocol_invalid",
            "CONTROL_PLANE_FAILURE",
        ),
    ],
    ids=(
        "diagnosis-history-invalid",
        "repair-planning-protocol-invalid",
    ),
)
def test_contract_mapped_development_blocked_provenance_narrows_the_class(
    producer_domain: str,
    cause: str,
    expected_class: str,
) -> None:
    result = _required_classification(
        _development_blocked_mapping(
            producer_domain=producer_domain,
            cause=cause,
        )
    )

    assert result.failure_class == expected_class
    assert result.confidence == "deterministic"
    assert result.ambiguous is False
    assert result.reason == "development_blocked"
    assert (
        "failure_signal_provenance",
        f"{producer_domain}:{cause}",
    ) in {(signal.name, signal.value) for signal in result.signals}


@pytest.mark.parametrize(
    ("producer_domain", "cause"),
    [
        ("stage_attempt_budget", "stage_attempt_exhausted"),
        ("verification_failure_diagnosis", "diagnosis_exhausted"),
    ],
    ids=(
        "stage-attempt-exhausted",
        "diagnosis-exhausted",
    ),
)
def test_exhaustion_provenance_never_refines_toward_product_defect(
    producer_domain: str,
    cause: str,
) -> None:
    """Attempt exhaustion routes to Human Resolution, not Development repair."""

    result = _required_classification(
        _development_blocked_mapping(
            producer_domain=producer_domain,
            cause=cause,
        )
    )

    assert result.failure_class == "UNKNOWN_FAILURE"
    assert result.confidence == "weak"
    assert result.ambiguous is True
    assert result.failure_class != "PRODUCT_DEFECT"
    # The record still grounds the explanation for fast localization.
    assert (
        "failure_signal_provenance",
        f"{producer_domain}:{cause}",
    ) in {(signal.name, signal.value) for signal in result.signals}


def _process_error_mapping(
    *,
    producer_domain: str,
    cause: str,
) -> dict[str, object]:
    return {
        "status": "running",
        "failure_kind": "process_error",
        "failure_signal_provenance": {
            "signal": "process_error",
            "producer_domain": producer_domain,
            "cause": cause,
        },
    }


@pytest.mark.parametrize(
    ("producer_domain", "cause", "expected_class"),
    [
        (
            "model_subprocess",
            "runner_reported_process_error",
            "ENVIRONMENT_FAILURE",
        ),
        (
            "stage_outcome_resolver",
            "outcome_resolution_exception",
            "CONTROL_PLANE_FAILURE",
        ),
    ],
    ids=(
        "runner-reported-process-error",
        "outcome-resolution-exception",
    ),
)
def test_contract_mapped_process_error_provenance_narrows_the_class(
    producer_domain: str,
    cause: str,
    expected_class: str,
) -> None:
    result = _required_classification(
        _process_error_mapping(
            producer_domain=producer_domain,
            cause=cause,
        )
    )

    assert result.failure_class == expected_class
    assert result.confidence == "deterministic"
    assert result.ambiguous is False
    assert result.reason == "process_error"
    assert (
        "failure_signal_provenance",
        f"{producer_domain}:{cause}",
    ) in {(signal.name, signal.value) for signal in result.signals}


def test_unmapped_process_error_provenance_stays_unknown_but_grounds() -> None:
    result = _required_classification(
        _process_error_mapping(
            producer_domain="autonomous_invocation",
            cause="invocation_exception",
        )
    )

    assert result.failure_class == "UNKNOWN_FAILURE"
    assert result.confidence == "weak"
    assert result.ambiguous is True
    assert (
        "failure_signal_provenance",
        "autonomous_invocation:invocation_exception",
    ) in {(signal.name, signal.value) for signal in result.signals}


def test_embedded_process_error_stage_result_refines_with_provenance() -> None:
    values = _process_error_mapping(
        producer_domain="model_subprocess",
        cause="runner_reported_process_error",
    )
    del values["failure_kind"]
    values["status"] = "blocked"
    values["last_stage_result"] = "error:process_error"

    result = _required_classification(values)

    assert result.failure_class == "ENVIRONMENT_FAILURE"
    assert result.confidence == "deterministic"
    signal_pairs = {(signal.name, signal.value) for signal in result.signals}
    assert ("last_stage_result", "error:process_error") in signal_pairs
    assert (
        "failure_signal_provenance",
        "model_subprocess:runner_reported_process_error",
    ) in signal_pairs


def test_provenance_signal_kind_mismatch_is_ignored_fail_closed() -> None:
    # A process_error record cannot narrow a development_blocked escalation.
    escalation = _development_blocked_mapping(
        producer_domain="model_subprocess",
        cause="runner_reported_process_error",
    )
    provenance = escalation["failure_signal_provenance"]
    assert isinstance(provenance, dict)
    provenance["signal"] = "process_error"

    result = _required_classification(escalation)

    assert result.failure_class == "UNKNOWN_FAILURE"
    assert result.confidence == "weak"
    assert result.ambiguous is True
    assert all(
        signal.name != "failure_signal_provenance" for signal in result.signals
    )

    # Nor can a development_blocked record narrow a process_error kind.
    process_error = _process_error_mapping(
        producer_domain="verification_failure_diagnosis",
        cause="diagnosis_history_invalid",
    )
    mismatched = process_error["failure_signal_provenance"]
    assert isinstance(mismatched, dict)
    mismatched["signal"] = "development_blocked"

    result = _required_classification(process_error)

    assert result.failure_class == "UNKNOWN_FAILURE"
    assert result.confidence == "weak"
    assert result.ambiguous is True


def test_provenance_refinement_keeps_conflicting_signals_fail_closed() -> None:
    values = _process_error_mapping(
        producer_domain="model_subprocess",
        cause="runner_reported_process_error",
    )
    values["verification_status"] = "failed"

    result = _required_classification(values)

    assert result.failure_class == "UNKNOWN_FAILURE"
    assert result.confidence == "weak"
    assert result.ambiguous is True
    assert result.reason == "conflicting_failure_signals"
    assert {signal.name for signal in result.signals} == {
        "failure_kind",
        "verification_status",
        "failure_signal_provenance",
    }


def test_state_dump_projections_carry_provenance_to_the_classifier() -> None:
    state = AutonomousState.model_validate(
        {
            "task_id": "provenance-projection",
            "repository_path": "/tmp/repository",
            "task_description": "Projection task.",
            "base_commit": "abc123",
            "status": "human_required",
            "human_required_reason": "development_blocked",
        }
    )
    state.failure_signal_provenance = FailureSignalProvenance(
        signal="development_blocked",
        producer_domain="verification_failure_diagnosis",
        cause="diagnosis_history_invalid",
        stage_id="stage-001",
        attempts_used=1,
        max_attempts=3,
    )

    for dumped in (
        state.model_dump(mode="python"),
        state.model_dump(mode="json"),
    ):
        result = classify_failure(dumped)
        assert result is not None
        assert result.failure_class == "CONTROL_PLANE_FAILURE"
        assert result.confidence == "deterministic"
