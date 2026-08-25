"""Controller-owned recovery policy projection.

This module is the single pure implementation of the autonomous loop's
existing routing precedence. It adds a typed semantic projection without
granting a model, classifier, event, or free-form operator guidance any
transition authority.

Only branches whose current meaning is deterministic receive one of the six
frozen recovery routes. Every branch keeps its exact historical
``next_action`` in every state; the routing precedence itself never changes.

The context also carries the observation-only failure classification projected
from Controller-owned state fields (no file I/O, no artifact facts), and the
module records the frozen class-to-route contract in
``FAILURE_CLASS_ROUTE_MAP``. Per the 2026-08-25 per-branch rulings the three
compatibility branches name a route only under a deterministic, non-ambiguous
classification explicitly allowed for that branch:

- ``PENDING_STAGE_RETRY_COMPATIBILITY`` names ``RETRY_CURRENT_EXECUTION`` for
  ``VERIFICATION_FAILURE`` and ``ENVIRONMENT_FAILURE``.
  ``VERIFICATION_INFRASTRUCTURE`` deliberately stays legacy: its canonical
  route (``VERIFICATION_REPAIR``) does not match the branch's rerun-the-stage
  action, so naming it would mislabel the action.
- ``AMBIGUOUS_RECOVERY_COMPATIBILITY`` wires ``ENVIRONMENT_FAILURE`` to
  ``RETRY_CURRENT_EXECUTION``. The wiring is dormant today: the branch's
  reachable results (``no_marker``, ``structured_finalizer_invalid``)
  classify as ``UNKNOWN_FAILURE``, so the legacy fallback is what fires.
- ``UNHANDLED_STATE`` names ``HUMAN_RESOLUTION`` (``HUMAN_REQUIRED``) for
  ``CONTROL_PLANE_FAILURE`` only, matching the recovery matrix's fail-closed
  row; the action stays the hard stop.

Every migration is projection-only: any classification that is absent, weak,
ambiguous, or ``UNKNOWN_FAILURE`` keeps the byte-identical legacy output
(``LEGACY_COMPATIBILITY``, no route), and the compatibility branch reasons
still identify the branch even when a route is named.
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
    current behavior. It grants no transition authority: the three
    compatibility branches consume it only to name a semantic route and its
    ownership; ``next_action`` stays the exact historical action in every
    state, and budget/eligibility remain at their validator seams.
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
# routes; budget and eligibility stay at their validator seams. The per-branch
# migration gate below reads this map, restricted to each branch's approved
# class subset (per-branch rulings, user-approved 2026-08-25). UNKNOWN_FAILURE
# maps to HUMAN_RESOLUTION fail-closed as the reference says; no compatibility
# branch admits UNKNOWN_FAILURE, so that row can never fire.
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


# Per-branch migration gate (per-branch rulings, user-approved 2026-08-25).
# Each compatibility branch admits only the classification classes whose
# canonical route matches the branch's existing action:
# - PENDING_STAGE_RETRY_COMPATIBILITY reruns the stage, so only the two
#   retry-canonical classes migrate; VERIFICATION_INFRASTRUCTURE's canonical
#   VERIFICATION_REPAIR does not match a rerun and stays legacy.
# - AMBIGUOUS_RECOVERY_COMPATIBILITY runs bounded recovery whose historical
#   meaning is transient retry, so only ENVIRONMENT_FAILURE is wired. The
#   wiring is dormant today: the branch's reachable results (no_marker,
#   structured_finalizer_invalid) classify UNKNOWN_FAILURE.
# - UNHANDLED_STATE is the fail-closed hard stop; only CONTROL_PLANE_FAILURE
#   matches HUMAN_RESOLUTION. Classes such as PRODUCT_DEFECT reaching the
#   hard stop are semantically incompatible with it and stay legacy.
_PENDING_RETRY_COMPATIBILITY_CLASSES: frozenset[FailureClass] = frozenset(
    {"VERIFICATION_FAILURE", "ENVIRONMENT_FAILURE"}
)
_AMBIGUOUS_RECOVERY_COMPATIBILITY_CLASSES: frozenset[FailureClass] = frozenset(
    {"ENVIRONMENT_FAILURE"}
)
_UNHANDLED_STATE_CLASSES: frozenset[FailureClass] = frozenset(
    {"CONTROL_PLANE_FAILURE"}
)


def _typed_migration_route(
    context: RecoveryPolicyContext,
    allowed_classes: frozenset[FailureClass],
) -> tuple[RecoveryRoute, RecoveryRouteAuthority] | None:
    """Name the branch's frozen route under a trusted classification.

    Returns ``None`` — and the branch keeps its byte-identical legacy output —
    unless the classification is deterministic, non-ambiguous, and its class is
    in the branch's approved subset.
    """

    if (
        context.failure_confidence != "deterministic"
        or context.failure_ambiguous
        or context.failure_class is None
        or context.failure_class not in allowed_classes
    ):
        return None
    return FAILURE_CLASS_ROUTE_MAP[context.failure_class]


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

        migration = _typed_migration_route(
            context,
            _PENDING_RETRY_COMPATIBILITY_CLASSES,
        )
        if migration is not None:
            migration_route, migration_authority = migration
            return _decision(
                context,
                next_action="run_development_stage",
                basis="TYPED_POLICY",
                reason="PENDING_STAGE_RETRY_COMPATIBILITY",
                recovery_route=migration_route,
                route_authority=migration_authority,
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

        migration = _typed_migration_route(
            context,
            _AMBIGUOUS_RECOVERY_COMPATIBILITY_CLASSES,
        )
        if migration is not None:
            migration_route, migration_authority = migration
            return _decision(
                context,
                next_action="run_recovery",
                basis="TYPED_POLICY",
                reason="AMBIGUOUS_RECOVERY_COMPATIBILITY",
                recovery_route=migration_route,
                route_authority=migration_authority,
            )
        return _decision(
            context,
            next_action="run_recovery",
            basis="LEGACY_COMPATIBILITY",
            reason="AMBIGUOUS_RECOVERY_COMPATIBILITY",
        )

    migration = _typed_migration_route(
        context,
        _UNHANDLED_STATE_CLASSES,
    )
    if migration is not None:
        migration_route, migration_authority = migration
        return _decision(
            context,
            next_action="stop_unhandled",
            basis="TYPED_POLICY",
            reason="UNHANDLED_STATE",
            recovery_route=migration_route,
            route_authority=migration_authority,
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
