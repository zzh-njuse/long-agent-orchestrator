"""Controller-owned recovery policy projection.

This module is the single pure implementation of the autonomous loop's
existing routing precedence. It adds a typed semantic projection without
granting a model, classifier, event, or free-form operator guidance any
transition authority.

Only branches whose current meaning is deterministic receive one of the six
frozen recovery routes. Ambiguous legacy branches keep their exact historical
``next_action`` under ``LEGACY_COMPATIBILITY`` and deliberately expose no
semantic route. Later phases may migrate those branches only after adding the
missing trusted facts and proving equivalence or explicitly approving a
behavior change.

The context also carries the observation-only failure classification projected
from Controller-owned state fields (no file I/O, no artifact facts), and the
module records the frozen class-to-route contract in
``FAILURE_CLASS_ROUTE_MAP``. Both are inputs to future route naming only:
per the 2026-08-25 ruling the ambiguous legacy branches are deliberately NOT
migrated yet, so no decision output changes here.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Literal, get_args

from pydantic import BaseModel, ConfigDict, model_validator

from long_agent_orchestrator.autonomous_state import AutonomousState, AutonomousStatus
from long_agent_orchestrator.failure_classification import (
    FailureClass,
    FailureConfidence,
    FailureSignalSnapshot,
    classify_failure,
)

SCHEMA_VERSION = 1

RecoveryRoute = Literal[
    "RETRY_CURRENT_EXECUTION",
    "VERIFICATION_REPAIR",
    "DEVELOPMENT_REPAIR",
    "AUDIT_RECOVERY",
    "PLAN_REVISION",
    "HUMAN_RESOLUTION",
]

RECOVERY_ROUTE_VALUES: tuple[RecoveryRoute, ...] = get_args(RecoveryRoute)

RecoveryRouteAuthority = Literal[
    "CONTROLLER",
    "HUMAN_REQUIRED",
    "NONE",
]

RecoveryDecisionBasis = Literal[
    "LIFECYCLE",
    "TYPED_POLICY",
    "LEGACY_COMPATIBILITY",
]

RecoveryPolicyReason = Literal[
    "TERMINAL_STATE",
    "WAITING_INPUT",
    "PLAN_EXHAUSTED_COMPLETION_AUDIT",
    "VERIFICATION_FAILURE_RETRY",
    "FINALIZER_SAME_STAGE_RETRY",
    "PENDING_STAGE_RETRY_COMPATIBILITY",
    "GLOBAL_STAGE_LIMIT",
    "NEXT_DEVELOPMENT_STAGE",
    "TERMINATED_EXECUTION_RECOVERY",
    "TRANSIENT_API_RECOVERY",
    "AMBIGUOUS_RECOVERY_COMPATIBILITY",
    "UNHANDLED_STATE",
]

AutonomousNextAction = Literal[
    "stop",
    "handle_waiting_input",
    "run_completion_audit",
    "pause_max_stages",
    "run_development_stage",
    "run_recovery",
    "stop_unhandled",
]

AUTONOMOUS_NEXT_ACTION_VALUES: tuple[AutonomousNextAction, ...] = get_args(AutonomousNextAction)

# This is the existing continuous-loop auto-development registry. It is a
# strict subset of the broader stage-attempt retry registry: verification
# timeout/setup/rejection remain outside it until later phases add trusted
# diagnosis and a dedicated verification-recovery authority.
AUTO_SAME_STAGE_RETRY_RESULTS = frozenset(
    {
        "verification_failed",
        "finalizer_stage_acceptance_incomplete",
        "finalizer_development_required",
    }
)

_FINALIZER_SAME_STAGE_RETRY_RESULTS = frozenset(
    {
        "finalizer_stage_acceptance_incomplete",
        "finalizer_development_required",
    }
)

_RECOVERY_RESULTS = frozenset(
    {
        "max_turns",
        "no_marker",
        "api_retry_exhausted",
        "structured_finalizer_invalid",
    }
)


@dataclass(frozen=True, slots=True)
class RecoveryPolicyContext:
    """Narrow snapshot of the Controller facts used by routing.

    ``status`` through ``stage_attempt_retry_pending`` are copied directly from
    the current AutonomousState; ``stages_started`` and ``max_stages`` are the
    current loop arguments. The context intentionally contains no EventLedger
    history, budget derived from event counts, model recommendation, operator
    prose, or proposed route. Stage-attempt and recovery eligibility remain at
    their existing authoritative budget and validator seams.

    ``failure_class`` / ``failure_confidence`` / ``failure_ambiguous`` are the
    observation-only classification projected from Controller-owned state
    fields alone (no file I/O, no artifact facts). It may therefore be coarser
    than the status view's classification; coarser means the fallback keeps
    current behavior. It grants no transition authority: ambiguous legacy
    branches are not migrated yet and no decision output consumes it today.
    """

    status: AutonomousStatus
    plan_required: bool
    last_stage_result: str | None
    handoff_ready: bool
    stage_attempt_retry_pending: bool
    stages_started: int
    max_stages: int
    failure_class: FailureClass | None = None
    failure_confidence: FailureConfidence | None = None
    failure_ambiguous: bool = False


# Frozen class-to-route contract (recovery matrix, user-approved 2026-08-25).
# The mapping is Controller-owned and may only name one of the six frozen
# routes; budget and eligibility stay at their validator seams. It is recorded
# now as the reference for future route naming, but the ambiguous legacy
# branches are deliberately NOT migrated yet, so nothing consumes it today.
# UNKNOWN_FAILURE maps to HUMAN_RESOLUTION fail-closed as the reference says;
# the fallback rule (unknown/ambiguous keeps exact legacy behavior) prevents
# it from ever firing through an ambiguous branch.
FAILURE_CLASS_ROUTE_MAP: dict[FailureClass, tuple[RecoveryRoute, RecoveryRouteAuthority]] = {
    "PRODUCT_DEFECT": ("DEVELOPMENT_REPAIR", "CONTROLLER"),
    "VERIFICATION_INFRASTRUCTURE": ("VERIFICATION_REPAIR", "CONTROLLER"),
    "VERIFICATION_FAILURE": ("RETRY_CURRENT_EXECUTION", "CONTROLLER"),
    "ENVIRONMENT_FAILURE": ("RETRY_CURRENT_EXECUTION", "CONTROLLER"),
    "AUDIT_PROTOCOL_FAILURE": ("AUDIT_RECOVERY", "CONTROLLER"),
    "CONTROL_PLANE_FAILURE": ("HUMAN_RESOLUTION", "HUMAN_REQUIRED"),
    "UNKNOWN_FAILURE": ("HUMAN_RESOLUTION", "HUMAN_REQUIRED"),
}


class RecoveryPolicyDecision(BaseModel):
    """Frozen Controller decision plus its bounded semantic projection."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    schema_version: int = SCHEMA_VERSION
    next_action: AutonomousNextAction
    recovery_route: RecoveryRoute | None = None
    # Route ownership only; budget and validator seams still decide eligibility.
    route_authority: RecoveryRouteAuthority = "NONE"
    basis: RecoveryDecisionBasis
    reason: RecoveryPolicyReason

    @model_validator(mode="after")
    def _validate_route_authority(self) -> RecoveryPolicyDecision:
        if self.recovery_route is None:
            if self.route_authority != "NONE":
                raise ValueError("a decision without a route has no route authority")
            if self.basis == "TYPED_POLICY":
                raise ValueError("a typed policy decision must name a recovery route")
            return self

        if self.basis != "TYPED_POLICY":
            raise ValueError("only typed policy decisions may name a recovery route")

        if self.route_authority == "NONE":
            raise ValueError("a recovery route must name its route ownership")

        human_route = self.recovery_route in {
            "PLAN_REVISION",
            "HUMAN_RESOLUTION",
        }
        if human_route != (self.route_authority == "HUMAN_REQUIRED"):
            raise ValueError("human-only routes require HUMAN_REQUIRED authority")

        return self


def build_recovery_policy_context(
    state: AutonomousState,
    *,
    stages_started: int,
    max_stages: int,
) -> RecoveryPolicyContext:
    """Project immutable current facts without I/O or state mutation."""

    provenance = state.failure_signal_provenance
    classification = classify_failure(
        FailureSignalSnapshot(
            failure_kind=state.failure_kind,
            last_stage_result=state.last_stage_result,
            human_required_reason=state.human_required_reason,
            status=state.status,
            failure_provenance_signal=(
                None if provenance is None else provenance.signal
            ),
            failure_provenance_producer_domain=(
                None if provenance is None else provenance.producer_domain
            ),
            failure_provenance_cause=(
                None if provenance is None else provenance.cause
            ),
        )
    )
    return RecoveryPolicyContext(
        status=state.status,
        plan_required=state.plan_required,
        last_stage_result=state.last_stage_result,
        handoff_ready=state.handoff_ready,
        stage_attempt_retry_pending=state.stage_attempt_retry_pending,
        stages_started=stages_started,
        max_stages=max_stages,
        failure_class=(
            None if classification is None else classification.failure_class
        ),
        failure_confidence=(
            None if classification is None else classification.confidence
        ),
        failure_ambiguous=(
            classification.ambiguous if classification is not None else False
        ),
    )


def _decision(
    context: RecoveryPolicyContext,
    *,
    next_action: AutonomousNextAction,
    basis: RecoveryDecisionBasis,
    reason: RecoveryPolicyReason,
    recovery_route: RecoveryRoute | None = None,
    route_authority: RecoveryRouteAuthority = "NONE",
) -> RecoveryPolicyDecision:
    return RecoveryPolicyDecision(
        next_action=next_action,
        recovery_route=recovery_route,
        route_authority=route_authority,
        basis=basis,
        reason=reason,
    )


def evaluate_recovery_policy(
    context: RecoveryPolicyContext,
) -> RecoveryPolicyDecision:
    """Apply the existing autonomous routing precedence exactly once."""

    if context.status in ("completed", "blocked", "human_required"):
        return _decision(
            context,
            next_action="stop",
            basis="LIFECYCLE",
            reason="TERMINAL_STATE",
        )

    if context.status == "waiting_input":
        return _decision(
            context,
            next_action="handle_waiting_input",
            basis="LIFECYCLE",
            reason="WAITING_INPUT",
        )

    if context.plan_required and context.last_stage_result == "plan_exhausted":
        return _decision(
            context,
            next_action="run_completion_audit",
            basis="LIFECYCLE",
            reason="PLAN_EXHAUSTED_COMPLETION_AUDIT",
        )

    if not context.handoff_ready and (
        context.last_stage_result in AUTO_SAME_STAGE_RETRY_RESULTS
        or context.stage_attempt_retry_pending
    ):
        if context.last_stage_result == "verification_failed":
            return _decision(
                context,
                next_action="run_development_stage",
                basis="TYPED_POLICY",
                reason="VERIFICATION_FAILURE_RETRY",
                recovery_route="RETRY_CURRENT_EXECUTION",
                route_authority="CONTROLLER",
            )

        if context.last_stage_result in _FINALIZER_SAME_STAGE_RETRY_RESULTS:
            return _decision(
                context,
                next_action="run_development_stage",
                basis="TYPED_POLICY",
                reason="FINALIZER_SAME_STAGE_RETRY",
                recovery_route="RETRY_CURRENT_EXECUTION",
                route_authority="CONTROLLER",
            )

        return _decision(
            context,
            next_action="run_development_stage",
            basis="LEGACY_COMPATIBILITY",
            reason="PENDING_STAGE_RETRY_COMPATIBILITY",
        )

    if context.stages_started >= context.max_stages:
        return _decision(
            context,
            next_action="pause_max_stages",
            basis="LIFECYCLE",
            reason="GLOBAL_STAGE_LIMIT",
        )

    if context.handoff_ready and context.last_stage_result in (
        "stage_complete",
        "task_complete_pending_input",
        None,
    ):
        return _decision(
            context,
            next_action="run_development_stage",
            basis="LIFECYCLE",
            reason="NEXT_DEVELOPMENT_STAGE",
        )

    if not context.handoff_ready and context.last_stage_result in _RECOVERY_RESULTS:
        if context.last_stage_result == "api_retry_exhausted":
            return _decision(
                context,
                next_action="run_recovery",
                basis="TYPED_POLICY",
                reason="TRANSIENT_API_RECOVERY",
                recovery_route="RETRY_CURRENT_EXECUTION",
                route_authority="CONTROLLER",
            )

        if context.last_stage_result == "max_turns":
            return _decision(
                context,
                next_action="run_recovery",
                basis="TYPED_POLICY",
                reason="TERMINATED_EXECUTION_RECOVERY",
                recovery_route="RETRY_CURRENT_EXECUTION",
                route_authority="CONTROLLER",
            )

        return _decision(
            context,
            next_action="run_recovery",
            basis="LEGACY_COMPATIBILITY",
            reason="AMBIGUOUS_RECOVERY_COMPATIBILITY",
        )

    return _decision(
        context,
        next_action="stop_unhandled",
        basis="LEGACY_COMPATIBILITY",
        reason="UNHANDLED_STATE",
    )


def decide_recovery_policy(
    state: AutonomousState,
    *,
    stages_started: int,
    max_stages: int,
) -> RecoveryPolicyDecision:
    """Build and evaluate the Controller projection in one pure call."""

    return evaluate_recovery_policy(
        build_recovery_policy_context(
            state,
            stages_started=stages_started,
            max_stages=max_stages,
        )
    )


__all__ = [
    "AUTO_SAME_STAGE_RETRY_RESULTS",
    "AUTONOMOUS_NEXT_ACTION_VALUES",
    "AutonomousNextAction",
    "FAILURE_CLASS_ROUTE_MAP",
    "RECOVERY_ROUTE_VALUES",
    "RecoveryDecisionBasis",
    "RecoveryRouteAuthority",
    "RecoveryPolicyContext",
    "RecoveryPolicyDecision",
    "RecoveryPolicyReason",
    "RecoveryRoute",
    "build_recovery_policy_context",
    "decide_recovery_policy",
    "evaluate_recovery_policy",
]
