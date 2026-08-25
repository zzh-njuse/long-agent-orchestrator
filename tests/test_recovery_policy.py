from __future__ import annotations

import builtins
import inspect
from dataclasses import FrozenInstanceError, asdict, dataclass, fields
from itertools import product
from pathlib import Path
from typing import get_args

import pytest
from pydantic import ValidationError

from long_agent_orchestrator import autonomous_routing, recovery_policy
from long_agent_orchestrator.autonomous_state import AutonomousState
from long_agent_orchestrator.failure_classification import FAILURE_CLASS_VALUES
from long_agent_orchestrator.failure_provenance import FailureSignalProvenance
from long_agent_orchestrator.recovery_policy import (
    AUTO_SAME_STAGE_RETRY_RESULTS,
    AUTONOMOUS_NEXT_ACTION_VALUES,
    RECOVERY_ROUTE_VALUES,
    RecoveryPolicyContext,
    RecoveryPolicyDecision,
    RecoveryRoute,
    build_recovery_policy_context,
    decide_recovery_policy,
    evaluate_recovery_policy,
)


@dataclass
class _StateStub:
    status: str = "running"
    plan_required: bool = False
    last_stage_result: str | None = None
    handoff_ready: bool = False
    stage_attempt_retry_pending: bool = False
    failure_kind: str | None = None
    human_required_reason: str | None = None
    failure_signal_provenance: FailureSignalProvenance | None = None


_LEGACY_AUTO_SAME_STAGE_RETRY_RESULTS = frozenset(
    {
        "verification_failed",
        "finalizer_stage_acceptance_incomplete",
        "finalizer_development_required",
    }
)


_LAST_STAGE_RESULTS = (
    None,
    "plan_exhausted",
    "verification_failed",
    "finalizer_stage_acceptance_incomplete",
    "finalizer_development_required",
    "stage_complete",
    "task_complete_pending_input",
    "max_turns",
    "no_marker",
    "api_retry_exhausted",
    "structured_finalizer_invalid",
    "unhandled_result",
)


def _legacy_reference(context: RecoveryPolicyContext) -> str:
    """Local copy of the precedence that predates the policy adapter."""
    if context.status in {"completed", "blocked", "human_required"}:
        return "stop"
    if context.status == "waiting_input":
        return "handle_waiting_input"
    if context.plan_required and context.last_stage_result == "plan_exhausted":
        return "run_completion_audit"
    if not context.handoff_ready and (
        context.last_stage_result in _LEGACY_AUTO_SAME_STAGE_RETRY_RESULTS
        or context.stage_attempt_retry_pending
    ):
        return "run_development_stage"
    if context.stages_started >= context.max_stages:
        return "pause_max_stages"
    if context.handoff_ready and context.last_stage_result in {
        "stage_complete",
        "task_complete_pending_input",
        None,
    }:
        return "run_development_stage"
    if not context.handoff_ready and context.last_stage_result in {
        "max_turns",
        "no_marker",
        "api_retry_exhausted",
        "structured_finalizer_invalid",
    }:
        return "run_recovery"
    return "stop_unhandled"


def test_recovery_route_registry_is_exactly_the_six_frozen_values() -> None:
    expected = (
        "RETRY_CURRENT_EXECUTION",
        "VERIFICATION_REPAIR",
        "DEVELOPMENT_REPAIR",
        "AUDIT_RECOVERY",
        "PLAN_REVISION",
        "HUMAN_RESOLUTION",
    )

    assert RECOVERY_ROUTE_VALUES == expected
    assert get_args(RecoveryRoute) == expected


def test_policy_matches_complete_legacy_precedence_cross_product() -> None:
    statuses = (
        "completed",
        "blocked",
        "human_required",
        "waiting_input",
        "running",
        "unknown_status",
    )

    for (
        status,
        plan_required,
        last_stage_result,
        handoff_ready,
        retry_pending,
        stages_started,
    ) in product(
        statuses,
        (False, True),
        _LAST_STAGE_RESULTS,
        (False, True),
        (False, True),
        (0, 3),
    ):
        state = _StateStub(
            status=status,
            plan_required=plan_required,
            last_stage_result=last_stage_result,
            handoff_ready=handoff_ready,
            stage_attempt_retry_pending=retry_pending,
        )
        context = build_recovery_policy_context(
            state,
            stages_started=stages_started,
            max_stages=3,
        )
        expected = _legacy_reference(context)

        assert evaluate_recovery_policy(context).next_action == expected
        assert (
            decide_recovery_policy(
                state,
                stages_started=stages_started,
                max_stages=3,
            ).next_action
            == expected
        )
        assert (
            autonomous_routing.decide_autonomous_next_action(
                state,
                stages_started=stages_started,
                max_stages=3,
            )
            == expected
        )


@pytest.mark.parametrize(
    ("last_stage_result", "next_action"),
    (
        ("verification_failed", "run_development_stage"),
        ("finalizer_stage_acceptance_incomplete", "run_development_stage"),
        ("finalizer_development_required", "run_development_stage"),
        ("max_turns", "run_recovery"),
        ("api_retry_exhausted", "run_recovery"),
    ),
)
def test_deterministic_same_stage_retries_project_to_retry_current_execution(
    last_stage_result: str,
    next_action: str,
) -> None:
    decision = evaluate_recovery_policy(
        RecoveryPolicyContext(
            status="running",
            plan_required=False,
            last_stage_result=last_stage_result,
            handoff_ready=False,
            stage_attempt_retry_pending=False,
            stages_started=0,
            max_stages=3,
        )
    )

    assert decision.next_action == next_action
    assert decision.recovery_route == "RETRY_CURRENT_EXECUTION"
    assert decision.route_authority == "CONTROLLER"
    assert decision.basis == "TYPED_POLICY"


@pytest.mark.parametrize(
    (
        "last_stage_result",
        "stage_attempt_retry_pending",
        "expected_next_action",
    ),
    (
        ("unhandled_result", True, "run_development_stage"),
        ("no_marker", False, "run_recovery"),
        ("structured_finalizer_invalid", False, "run_recovery"),
        ("unhandled_result", False, "stop_unhandled"),
    ),
)
def test_untyped_legacy_branches_do_not_invent_a_recovery_route(
    last_stage_result: str,
    stage_attempt_retry_pending: bool,
    expected_next_action: str,
) -> None:
    """Without any classification facts the branches stay byte-identical legacy.

    The contexts below carry no failure classification (the exact pre-C2
    shape); the migration gate must not fire and no route may be invented.
    """
    decision = evaluate_recovery_policy(
        RecoveryPolicyContext(
            status="running",
            plan_required=False,
            last_stage_result=last_stage_result,
            handoff_ready=False,
            stage_attempt_retry_pending=stage_attempt_retry_pending,
            stages_started=0,
            max_stages=3,
        )
    )

    assert decision.next_action == expected_next_action
    assert decision.recovery_route is None
    assert decision.basis == "LEGACY_COMPATIBILITY"


def test_policy_projection_is_pure_and_does_not_mutate_inputs(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    state = _StateStub(last_stage_result="max_turns")
    state_before = asdict(state)
    context = build_recovery_policy_context(
        state,
        stages_started=2,
        max_stages=5,
    )
    context_before = asdict(context)

    def unexpected_io(*args: object, **kwargs: object) -> None:
        del args, kwargs
        raise AssertionError("recovery policy must not perform file I/O")

    monkeypatch.setattr(builtins, "open", unexpected_io)
    monkeypatch.setattr(Path, "open", unexpected_io)
    monkeypatch.setattr(Path, "read_text", unexpected_io)
    monkeypatch.setattr(Path, "write_text", unexpected_io)

    projected_again = build_recovery_policy_context(
        state,
        stages_started=2,
        max_stages=5,
    )
    direct = evaluate_recovery_policy(context)
    adapted = decide_recovery_policy(
        state,
        stages_started=2,
        max_stages=5,
    )

    assert projected_again == context
    assert adapted == direct
    assert asdict(state) == state_before
    assert asdict(context) == context_before

    with pytest.raises(FrozenInstanceError):
        context.status = "blocked"
    with pytest.raises((AttributeError, TypeError, ValidationError)):
        direct.next_action = "stop"


def test_policy_interfaces_exclude_model_event_operator_and_route_inputs() -> None:
    expected_signatures = {
        build_recovery_policy_context: (
            "state",
            "stages_started",
            "max_stages",
        ),
        evaluate_recovery_policy: ("context",),
        decide_recovery_policy: (
            "state",
            "stages_started",
            "max_stages",
        ),
    }

    for function, expected_parameters in expected_signatures.items():
        signature = inspect.signature(function)
        assert tuple(signature.parameters) == expected_parameters
        assert all(
            parameter.kind is not inspect.Parameter.VAR_KEYWORD
            for parameter in signature.parameters.values()
        )

    # The trailing classification projection is a deterministic read of
    # Controller-owned state fields: it is not EventLedger history, event
    # budget, model recommendation, operator prose, or proposed route.
    assert tuple(field.name for field in fields(RecoveryPolicyContext)) == (
        "status",
        "plan_required",
        "last_stage_result",
        "handoff_ready",
        "stage_attempt_retry_pending",
        "stages_started",
        "max_stages",
        "failure_class",
        "failure_confidence",
        "failure_ambiguous",
    )


def test_autonomous_routing_adapter_preserves_policy_exports_and_signature() -> None:
    assert AUTO_SAME_STAGE_RETRY_RESULTS == _LEGACY_AUTO_SAME_STAGE_RETRY_RESULTS
    assert (
        autonomous_routing._AUTO_SAME_STAGE_RETRY_RESULTS == _LEGACY_AUTO_SAME_STAGE_RETRY_RESULTS
    )

    adapter_signature = inspect.signature(autonomous_routing.decide_autonomous_next_action)
    policy_signature = inspect.signature(decide_recovery_policy)

    assert tuple(adapter_signature.parameters) == tuple(policy_signature.parameters)
    for name, adapter_parameter in adapter_signature.parameters.items():
        policy_parameter = policy_signature.parameters[name]
        assert adapter_parameter.kind is policy_parameter.kind
        assert adapter_parameter.default == policy_parameter.default


def test_policy_projection_reaches_every_legacy_next_action() -> None:
    contexts = (
        RecoveryPolicyContext("completed", False, None, False, False, 0, 3),
        RecoveryPolicyContext("waiting_input", False, None, False, False, 0, 3),
        RecoveryPolicyContext("running", True, "plan_exhausted", False, False, 0, 3),
        RecoveryPolicyContext("running", False, None, False, False, 3, 3),
        RecoveryPolicyContext("running", False, "stage_complete", True, False, 0, 3),
        RecoveryPolicyContext("running", False, "max_turns", False, False, 0, 3),
        RecoveryPolicyContext("running", False, "unknown", False, False, 0, 3),
    )

    assert {evaluate_recovery_policy(context).next_action for context in contexts} == set(
        AUTONOMOUS_NEXT_ACTION_VALUES
    )


@pytest.mark.parametrize(
    "values",
    (
        {
            "next_action": "stop",
            "basis": "TYPED_POLICY",
            "reason": "TERMINAL_STATE",
        },
        {
            "next_action": "stop",
            "basis": "LIFECYCLE",
            "reason": "TERMINAL_STATE",
            "route_authority": "CONTROLLER",
        },
        {
            "next_action": "run_recovery",
            "basis": "LEGACY_COMPATIBILITY",
            "reason": "AMBIGUOUS_RECOVERY_COMPATIBILITY",
            "recovery_route": "RETRY_CURRENT_EXECUTION",
            "route_authority": "CONTROLLER",
        },
        {
            "next_action": "stop",
            "basis": "TYPED_POLICY",
            "reason": "TERMINAL_STATE",
            "recovery_route": "HUMAN_RESOLUTION",
            "route_authority": "CONTROLLER",
        },
        {
            "next_action": "run_recovery",
            "basis": "TYPED_POLICY",
            "reason": "TRANSIENT_API_RECOVERY",
            "recovery_route": "RETRY_CURRENT_EXECUTION",
            "route_authority": "HUMAN_REQUIRED",
        },
    ),
)
def test_invalid_route_basis_and_authority_shapes_are_rejected(
    values: dict[str, object],
) -> None:
    with pytest.raises(ValidationError):
        RecoveryPolicyDecision.model_validate(values)


def test_legacy_state_and_phase_b_provenance_keep_the_same_legacy_route() -> None:
    legacy = AutonomousState.model_validate(
        {
            "schema_version": 1,
            "task_id": "legacy-policy-state",
            "repository_path": "/tmp/repository",
            "task_description": "legacy state without policy metadata",
            "base_commit": "abc123",
            "status": "paused",
            "last_stage_result": "no_marker",
            "handoff_ready": False,
        }
    )
    enriched = legacy.model_copy(deep=True)
    enriched.failure_signal_provenance = FailureSignalProvenance(
        signal="process_error",
        producer_domain="model_subprocess",
        cause="runner_reported_process_error",
    )

    legacy_decision = decide_recovery_policy(
        legacy,
        stages_started=1,
        max_stages=3,
    )
    enriched_decision = decide_recovery_policy(
        enriched,
        stages_started=1,
        max_stages=3,
    )

    assert legacy.failure_signal_provenance is None
    assert enriched_decision == legacy_decision
    assert legacy_decision.next_action == "run_recovery"
    assert legacy_decision.recovery_route is None
    assert legacy_decision.basis == "LEGACY_COMPATIBILITY"


def test_policy_module_has_no_event_shadow_or_comparator_dependency() -> None:
    source = inspect.getsource(recovery_policy)

    for forbidden_import in (
        "from long_agent_orchestrator.unified_event",
        "from long_agent_orchestrator.event_ledger",
        "from long_agent_orchestrator.control_context_resolver",
        "from long_agent_orchestrator.shadow_policy",
        "from long_agent_orchestrator.shadow_comparator",
    ):
        assert forbidden_import not in source


def test_context_projects_failure_classification_from_state_fields() -> None:
    typed_environment = build_recovery_policy_context(
        _StateStub(status="paused", failure_kind="api_error"),
        stages_started=1,
        max_stages=3,
    )
    assert typed_environment.failure_class == "ENVIRONMENT_FAILURE"
    assert typed_environment.failure_confidence == "deterministic"
    assert typed_environment.failure_ambiguous is False

    ambiguous_unknown = build_recovery_policy_context(
        _StateStub(status="paused", last_stage_result="no_marker"),
        stages_started=1,
        max_stages=3,
    )
    assert ambiguous_unknown.failure_class == "UNKNOWN_FAILURE"
    assert ambiguous_unknown.failure_confidence == "weak"
    assert ambiguous_unknown.failure_ambiguous is True

    refined_control_plane = build_recovery_policy_context(
        _StateStub(
            status="human_required",
            human_required_reason="development_blocked",
            failure_signal_provenance=FailureSignalProvenance(
                signal="development_blocked",
                producer_domain="verification_failure_diagnosis",
                cause="diagnosis_history_invalid",
            ),
        ),
        stages_started=1,
        max_stages=3,
    )
    assert refined_control_plane.failure_class == "CONTROL_PLANE_FAILURE"
    assert refined_control_plane.failure_confidence == "deterministic"
    assert refined_control_plane.failure_ambiguous is False

    no_failure_facts = build_recovery_policy_context(
        _StateStub(status="running"),
        stages_started=0,
        max_stages=3,
    )
    assert no_failure_facts.failure_class is None
    assert no_failure_facts.failure_confidence is None
    assert no_failure_facts.failure_ambiguous is False


def test_failure_class_route_map_is_the_frozen_contract() -> None:
    mapping = recovery_policy.FAILURE_CLASS_ROUTE_MAP
    assert tuple(mapping) == FAILURE_CLASS_VALUES

    human_routes = {"PLAN_REVISION", "HUMAN_RESOLUTION"}
    for failure_class, (route, authority) in mapping.items():
        assert route in RECOVERY_ROUTE_VALUES
        assert (route in human_routes) == (authority == "HUMAN_REQUIRED"), (
            failure_class
        )

    # Fail-closed classes route to Human Resolution.
    assert mapping["CONTROL_PLANE_FAILURE"] == (
        "HUMAN_RESOLUTION",
        "HUMAN_REQUIRED",
    )
    assert mapping["UNKNOWN_FAILURE"] == ("HUMAN_RESOLUTION", "HUMAN_REQUIRED")
    # The contract never names a route outside the frozen six.
    assert {route for route, _ in mapping.values()} <= set(RECOVERY_ROUTE_VALUES)


def test_c2_migrations_name_routes_without_changing_next_action() -> None:
    """The 2026-08-25 per-branch rulings for the compatibility branches."""

    # Branch 1 (PENDING_STAGE_RETRY_COMPATIBILITY): today's live fire —
    # retry pending plus a deterministic ENVIRONMENT_FAILURE (api_error)
    # names the retry route; the action is the exact historical rerun.
    pending_retry = decide_recovery_policy(
        _StateStub(
            status="running",
            last_stage_result=None,
            stage_attempt_retry_pending=True,
            failure_kind="api_error",
        ),
        stages_started=0,
        max_stages=3,
    )
    assert pending_retry.next_action == "run_development_stage"
    assert pending_retry.recovery_route == "RETRY_CURRENT_EXECUTION"
    assert pending_retry.route_authority == "CONTROLLER"
    assert pending_retry.basis == "TYPED_POLICY"
    assert pending_retry.reason == "PENDING_STAGE_RETRY_COMPATIBILITY"

    # Branch 3 (UNHANDLED_STATE): a deterministic CONTROL_PLANE_FAILURE
    # names the fail-closed human route; the hard stop action is unchanged.
    unhandled_control_plane = decide_recovery_policy(
        _StateStub(
            status="running",
            last_stage_result="plan_invalid",
            handoff_ready=True,
            failure_kind="plan_invalid",
        ),
        stages_started=0,
        max_stages=3,
    )
    assert unhandled_control_plane.next_action == "stop_unhandled"
    assert unhandled_control_plane.recovery_route == "HUMAN_RESOLUTION"
    assert unhandled_control_plane.route_authority == "HUMAN_REQUIRED"
    assert unhandled_control_plane.basis == "TYPED_POLICY"
    assert unhandled_control_plane.reason == "UNHANDLED_STATE"


@pytest.mark.parametrize("last_stage_result", ("no_marker", "structured_finalizer_invalid"))
@pytest.mark.parametrize("failure_kind", (None, "api_error"))
def test_ambiguous_recovery_wiring_is_dormant_today(
    last_stage_result: str,
    failure_kind: str | None,
) -> None:
    """Branch 2 wiring cannot fire: reachable results classify UNKNOWN.

    A deterministic failure_kind alongside the ambiguous result conflicts
    back to UNKNOWN_FAILURE, so the legacy fallback is what fires.
    """

    decision = decide_recovery_policy(
        _StateStub(
            status="running",
            last_stage_result=last_stage_result,
            failure_kind=failure_kind,
        ),
        stages_started=0,
        max_stages=3,
    )

    assert decision.next_action == "run_recovery"
    assert decision.recovery_route is None
    assert decision.basis == "LEGACY_COMPATIBILITY"
    assert decision.reason == "AMBIGUOUS_RECOVERY_COMPATIBILITY"


_COMPATIBILITY_BRANCH_SHAPES: dict[str, dict[str, object]] = {
    "PENDING_STAGE_RETRY_COMPATIBILITY": {
        "stage_attempt_retry_pending": True,
        "last_stage_result": "unhandled_result",
    },
    "AMBIGUOUS_RECOVERY_COMPATIBILITY": {
        "stage_attempt_retry_pending": False,
        "last_stage_result": "no_marker",
    },
    "UNHANDLED_STATE": {
        "stage_attempt_retry_pending": False,
        "last_stage_result": "unhandled_result",
    },
}

_COMPATIBILITY_BRANCH_NEXT_ACTION = {
    "PENDING_STAGE_RETRY_COMPATIBILITY": "run_development_stage",
    "AMBIGUOUS_RECOVERY_COMPATIBILITY": "run_recovery",
    "UNHANDLED_STATE": "stop_unhandled",
}


def _compatibility_branch_context(
    *,
    reason: str,
    failure_class: str | None,
    failure_confidence: str | None = "deterministic",
    failure_ambiguous: bool = False,
) -> RecoveryPolicyContext:
    return RecoveryPolicyContext(
        status="running",
        plan_required=False,
        handoff_ready=False,
        stages_started=0,
        max_stages=3,
        failure_class=failure_class,
        failure_confidence=failure_confidence,
        failure_ambiguous=failure_ambiguous,
        **_COMPATIBILITY_BRANCH_SHAPES[reason],  # type: ignore[arg-type]
    )


@pytest.mark.parametrize(
    ("reason", "failure_class", "expected_route", "expected_authority"),
    (
        # Branch 1: the two retry-canonical classes migrate ...
        (
            "PENDING_STAGE_RETRY_COMPATIBILITY",
            "VERIFICATION_FAILURE",
            "RETRY_CURRENT_EXECUTION",
            "CONTROLLER",
        ),
        (
            "PENDING_STAGE_RETRY_COMPATIBILITY",
            "ENVIRONMENT_FAILURE",
            "RETRY_CURRENT_EXECUTION",
            "CONTROLLER",
        ),
        # ... VERIFICATION_INFRASTRUCTURE deliberately stays legacy: its
        # canonical VERIFICATION_REPAIR does not match the rerun action ...
        ("PENDING_STAGE_RETRY_COMPATIBILITY", "VERIFICATION_INFRASTRUCTURE", None, "NONE"),
        # ... and non-retry classes never enter the branch.
        ("PENDING_STAGE_RETRY_COMPATIBILITY", "PRODUCT_DEFECT", None, "NONE"),
        ("PENDING_STAGE_RETRY_COMPATIBILITY", "UNKNOWN_FAILURE", None, "NONE"),
        # Branch 2: only ENVIRONMENT_FAILURE is wired.
        (
            "AMBIGUOUS_RECOVERY_COMPATIBILITY",
            "ENVIRONMENT_FAILURE",
            "RETRY_CURRENT_EXECUTION",
            "CONTROLLER",
        ),
        ("AMBIGUOUS_RECOVERY_COMPATIBILITY", "VERIFICATION_FAILURE", None, "NONE"),
        ("AMBIGUOUS_RECOVERY_COMPATIBILITY", "UNKNOWN_FAILURE", None, "NONE"),
        # Branch 3: only CONTROL_PLANE_FAILURE matches the hard stop.
        ("UNHANDLED_STATE", "CONTROL_PLANE_FAILURE", "HUMAN_RESOLUTION", "HUMAN_REQUIRED"),
        ("UNHANDLED_STATE", "PRODUCT_DEFECT", None, "NONE"),
        ("UNHANDLED_STATE", "VERIFICATION_FAILURE", None, "NONE"),
        ("UNHANDLED_STATE", "UNKNOWN_FAILURE", None, "NONE"),
    ),
)
def test_compatibility_migration_admits_only_approved_classes(
    reason: str,
    failure_class: str,
    expected_route: str | None,
    expected_authority: str,
) -> None:
    decision = evaluate_recovery_policy(
        _compatibility_branch_context(reason=reason, failure_class=failure_class)
    )

    assert decision.next_action == _COMPATIBILITY_BRANCH_NEXT_ACTION[reason]
    assert decision.reason == reason
    assert decision.recovery_route == expected_route
    assert decision.route_authority == expected_authority
    assert decision.basis == (
        "TYPED_POLICY" if expected_route is not None else "LEGACY_COMPATIBILITY"
    )


@pytest.mark.parametrize(
    ("failure_confidence", "failure_ambiguous"),
    (
        ("weak", False),
        ("weak", True),
        ("deterministic", True),
        (None, False),
    ),
)
def test_compatibility_migration_requires_deterministic_unambiguous(
    failure_confidence: str | None,
    failure_ambiguous: bool,
) -> None:
    for reason in _COMPATIBILITY_BRANCH_SHAPES:
        decision = evaluate_recovery_policy(
            _compatibility_branch_context(
                reason=reason,
                failure_class="ENVIRONMENT_FAILURE"
                if reason != "UNHANDLED_STATE"
                else "CONTROL_PLANE_FAILURE",
                failure_confidence=failure_confidence,
                failure_ambiguous=failure_ambiguous,
            )
        )

        assert decision.next_action == _COMPATIBILITY_BRANCH_NEXT_ACTION[reason]
        assert decision.recovery_route is None
        assert decision.route_authority == "NONE"
        assert decision.basis == "LEGACY_COMPATIBILITY"


def test_compatibility_migration_keeps_byte_identical_output_without_classification() -> None:
    """The classification-less fallback reproduces the pre-C2 decisions."""

    for reason, expected_next_action in _COMPATIBILITY_BRANCH_NEXT_ACTION.items():
        decision = evaluate_recovery_policy(
            _compatibility_branch_context(reason=reason, failure_class=None)
        )

        assert decision == RecoveryPolicyDecision(
            next_action=expected_next_action,
            recovery_route=None,
            route_authority="NONE",
            basis="LEGACY_COMPATIBILITY",
            reason=reason,
        )
