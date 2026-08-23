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
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Literal, get_args

from pydantic import BaseModel, ConfigDict, model_validator

from long_agent_orchestrator.autonomous_state import AutonomousState, AutonomousStatus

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
    """

    status: AutonomousStatus
    plan_required: bool
    last_stage_result: str | None
    handoff_ready: bool
    stage_attempt_retry_pending: bool
    stages_started: int
    max_stages: int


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

    return RecoveryPolicyContext(
        status=state.status,
        plan_required=state.plan_required,
        last_stage_result=state.last_stage_result,
        handoff_ready=state.handoff_ready,
        stage_attempt_retry_pending=state.stage_attempt_retry_pending,
        stages_started=stages_started,
        max_stages=max_stages,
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
