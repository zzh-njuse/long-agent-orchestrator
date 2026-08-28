"""Read-only human recovery status assembled from authoritative projections.

The view is explanatory only. It does not write artifacts, resolve requests,
select Recovery Anchors, authorize routes, or change lifecycle state.
"""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, ConfigDict

from long_agent_orchestrator.autonomous_state import AutonomousState
from long_agent_orchestrator.failure_classification import (
    FailureClass,
    FailureClassification,
    FailureConfidence,
)
from long_agent_orchestrator.human_request_semantics import (
    HumanRequestProjection,
)
from long_agent_orchestrator.recovery_action_eligibility import (
    DeepEligibilityProjection,
)
from long_agent_orchestrator.recovery_action_registry import (
    RECOVERY_ACTION_CONTRACTS,
)

RecoveryAuthority = Literal[
    "NONE",
    "CONTROLLER_DERIVED_ONLY",
    "EXPLICIT_HUMAN_RESPONSE",
    "EXPLICIT_HUMAN_AUTHORIZATION",
    "HUMAN_VERIFICATION_PROTOCOL",
]


class RelevantBudgetState(BaseModel):
    """Bounded counters relevant to a human-facing recovery decision."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    stage_development_attempts: int | None = None
    stage_development_limit: int | None = None
    audit_repair_round: int | None = None
    audit_repair_limit: int
    local_recovery_attempts: int
    local_recovery_limit: int = 2
    verification_recovery_required: bool
    verification_recovery_episode_id: str | None = None
    global_calls: int
    global_total_tokens: int
    global_cost_usd: float


class FailureClassificationSignal(BaseModel):
    """One grounding fact behind the rendered failure classification."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    name: str
    value: str


class FailureProvenanceView(BaseModel):
    """Trusted producer/cause facts attached to an ambiguous signal."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    signal: str
    producer_domain: str
    cause: str
    call_kind: str | None = None
    runner_subtype: str | None = None
    stage_id: str | None = None
    attempts_used: int | None = None
    max_attempts: int | None = None


class RecoveryActionView(BaseModel):
    """One admissible Controller recovery action for the state."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    action_id: str
    disposition: str
    root_artifact: str
    entry_point: str


class HumanRecoveryStatus(BaseModel):
    """Complete advisory explanation for status and recovery UX.

    The classification fields are explanatory projections for fast
    localization; they grant no routing, retry, or budget authority.
    """

    model_config = ConfigDict(extra="forbid", frozen=True)

    why_stopped: str
    failure_class: FailureClass | None
    human_request_semantic: str
    human_protocol: str
    allowed_human_actions: tuple[str, ...]
    recommended_action: str
    relevant_budget_state: RelevantBudgetState
    recovery_authority: RecoveryAuthority
    advisory_only: Literal[True] = True
    observability_warnings: tuple[str, ...] = ()
    failure_classification_confidence: FailureConfidence | None = None
    failure_classification_ambiguous: bool | None = None
    failure_classification_signals: tuple[FailureClassificationSignal, ...] = ()
    failure_provenance: FailureProvenanceView | None = None
    admissible_recovery_actions: tuple[RecoveryActionView, ...] = ()
    inadmissible_recovery_actions: tuple[tuple[str, tuple[str, ...]], ...] = ()


def _why_stopped(state: AutonomousState, request: HumanRequestProjection) -> str:
    if state.status == "human_required":
        detail = state.human_required_detail
        reason = state.human_required_reason or "unknown"
        return detail or f"Autonomous continuation stopped: {reason}."
    if state.status == "waiting_input":
        return request.reason
    if state.status == "blocked":
        return state.last_error or "The task is blocked."
    if state.status == "paused":
        return state.last_error or "The task is paused at a Controller boundary."
    if state.status == "completed":
        return "The task is complete; no human recovery action is required."
    return "The task is running; no human recovery action is currently required."


def _failure_escalation_guidance(
    state: AutonomousState,
) -> tuple[tuple[str, ...], str, RecoveryAuthority]:
    reason = state.human_required_reason
    if reason == "development_blocked":
        provenance = state.failure_signal_provenance
        cause = (
            None
            if provenance is None
            else (
                f"{provenance.producer_domain}:"
                f"{provenance.cause}"
            )
        )
        if cause == (
            "stage_attempt_budget:stage_attempt_exhausted"
        ):
            return (
                (
                    "REQUEST_PLAN_REVISION",
                    "AUTHORIZE_BOUNDED_OPERATOR_INTERVENTION",
                ),
                "Review the exhausted stage and request an explicit "
                "PLAN revision.",
                "CONTROLLER_DERIVED_ONLY",
            )
        if cause == (
            "verification_failure_diagnosis:"
            "diagnosis_exhausted"
        ):
            return (
                (
                    "INSPECT_VERIFICATION_DIAGNOSIS_HISTORY",
                    "AUTHORIZE_BOUNDED_OPERATOR_INTERVENTION",
                ),
                "The verification failure attribution bound is "
                "exhausted; resolve the attribution out of band or, "
                "when the stage budget is also exhausted, request an "
                "explicit PLAN revision.",
                "CONTROLLER_DERIVED_ONLY",
            )
        if cause == (
            "verification_failure_diagnosis:"
            "diagnosis_history_invalid"
        ):
            return (
                (
                    "INSPECT_VERIFICATION_DIAGNOSIS_HISTORY",
                    "AUTHORIZE_BOUNDED_OPERATOR_INTERVENTION",
                ),
                "The verification diagnosis history is invalid; "
                "inspect and repair the durable evidence before "
                "continuing.",
                "CONTROLLER_DERIVED_ONLY",
            )
        if cause == (
            "repair_planning:"
            "repair_planning_protocol_invalid"
        ):
            return (
                (
                    "AUTHORIZE_BOUNDED_OPERATOR_INTERVENTION",
                ),
                "The completion-audit repair planner violated its "
                "protocol; authorize a bounded recovery window before "
                "retrying the audit repair path.",
                "CONTROLLER_DERIVED_ONLY",
            )
        if provenance is not None and (
            provenance.attempts_used is not None
            and provenance.max_attempts is not None
            and provenance.attempts_used
            == provenance.max_attempts
        ):
            return (
                (
                    "REQUEST_PLAN_REVISION",
                    "AUTHORIZE_BOUNDED_OPERATOR_INTERVENTION",
                ),
                "The producer facts prove an exactly-exhausted stage "
                "budget; review the stage and request an explicit "
                "PLAN revision.",
                "CONTROLLER_DERIVED_ONLY",
            )
        return (
            (
                "INSPECT_AUTHORITATIVE_STATE",
                "AUTHORIZE_BOUNDED_OPERATOR_INTERVENTION",
            ),
                "The development_blocked escalation carries no "
                "proof of an exactly-exhausted current stage; inspect "
                "the durable state before any revision request.",
            "CONTROLLER_DERIVED_ONLY",
        )
    if reason == "verification_recovery_state_invalid":
        return (
            (
                "REPAIR_VERIFICATION_RECOVERY_STATE",
                "INSPECT_AUTHORITATIVE_RECOVERY_STATE",
            ),
            "Run the mechanical verification recovery state "
            "reconstruction from durable evidence.",
            "CONTROLLER_DERIVED_ONLY",
        )
    if reason == "human_decision_required":
        return (
            ("INSPECT_AUTHORITATIVE_STATE",),
            "Inspect the invalid legacy hard stop; it is not a timeout decision.",
            "CONTROLLER_DERIVED_ONLY",
        )
    return (
        ("AUTHORIZE_BOUNDED_OPERATOR_INTERVENTION",),
        "Inspect the durable failure evidence before authorizing bounded recovery.",
        "CONTROLLER_DERIVED_ONLY",
    )


def _request_guidance(
    state: AutonomousState,
    request: HumanRequestProjection,
) -> tuple[tuple[str, ...], str, RecoveryAuthority]:
    if request.protocol == "HUMAN_VERIFICATION":
        return (
            ("SUBMIT_HUMAN_VERIFICATION",),
            "Submit explicit Requirement verification decisions.",
            "HUMAN_VERIFICATION_PROTOCOL",
        )
    if request.protocol == "PLAN_REVISION":
        return (
            ("REVIEW_PLAN_REVISION", "SUBMIT_EXPLICIT_RESPONSE"),
            "Review the PLAN revision and submit an explicit response.",
            "EXPLICIT_HUMAN_RESPONSE",
        )
    if request.protocol == "REQUIREMENT_REVISION":
        return (
            ("RESTORE_REQUIREMENT_SOURCE", "RESTART_WITH_EXPLICIT_REQUIREMENTS"),
            "Restore the frozen source or start an explicit Requirement revision.",
            "EXPLICIT_HUMAN_AUTHORIZATION",
        )
    if request.semantic == "HUMAN_DECISION_REQUIRED":
        return (
            ("ANSWER_PENDING_DECISION",),
            "Answer before the recorded deadline if a human preference is desired.",
            "EXPLICIT_HUMAN_RESPONSE",
        )
    if request.semantic == "FAILURE_ESCALATION":
        return _failure_escalation_guidance(state)
    if state.status in {"blocked", "paused"}:
        return (
            ("INSPECT_AUTHORITATIVE_STATE",),
            "Inspect the authoritative state and its durable evidence.",
            "CONTROLLER_DERIVED_ONLY",
        )
    return ((), "No human action is currently recommended.", "NONE")


def build_human_recovery_status(
    state: AutonomousState,
    *,
    failure: FailureClassification | None,
    request: HumanRequestProjection,
    audit_repair_round: int | None = None,
    stage_development_attempts: int | None = None,
    stage_development_limit: int | None = None,
    observability_warnings: tuple[str, ...] = (),
    deep_eligibility: DeepEligibilityProjection | None = None,
) -> HumanRecoveryStatus:
    """Build an immutable view without mutating or retaining input objects."""

    allowed, recommended, authority = _request_guidance(state, request)

    # Provenance is rendered only alongside a current failure: a leftover
    # record without a current failure signal is stale and would mislead.
    provenance = state.failure_signal_provenance
    provenance_view = None
    if failure is not None and provenance is not None:
        provenance_view = FailureProvenanceView(
            signal=provenance.signal,
            producer_domain=provenance.producer_domain,
            cause=provenance.cause,
            call_kind=provenance.call_kind,
            runner_subtype=provenance.runner_subtype,
            stage_id=provenance.stage_id,
            attempts_used=provenance.attempts_used,
            max_attempts=provenance.max_attempts,
        )

    # F1 correction: admissibility comes ONLY from the full
    # artifact-aware projection (the exact validator the command entry
    # points use). The state-only candidate projection is a hint and
    # is never rendered as admissible.
    admissible: tuple[RecoveryActionView, ...] = ()
    rejections: tuple[
        tuple[str, tuple[str, ...]], ...
    ] = ()
    if deep_eligibility is not None:
        admissible = tuple(
            RecoveryActionView(
                action_id=action_id,
                disposition=(
                    RECOVERY_ACTION_CONTRACTS[
                        action_id
                    ].disposition
                ),
                root_artifact=(
                    RECOVERY_ACTION_CONTRACTS[
                        action_id
                    ].root_artifact
                ),
                entry_point=(
                    RECOVERY_ACTION_CONTRACTS[
                        action_id
                    ].entry_point
                ),
            )
            for action_id in (
                deep_eligibility.admissible_actions
            )
        )
        rejections = tuple(
            (
                item.action_id,
                item.rejection_reasons,
            )
            for item in deep_eligibility.actions
            if not item.admissible
        )

    return HumanRecoveryStatus(
        why_stopped=_why_stopped(state, request),
        failure_class=None if failure is None else failure.failure_class,
        failure_classification_confidence=(
            None if failure is None else failure.confidence
        ),
        failure_classification_ambiguous=(
            None if failure is None else failure.ambiguous
        ),
        failure_classification_signals=(
            ()
            if failure is None
            else tuple(
                FailureClassificationSignal(
                    name=signal.name,
                    value=signal.value,
                )
                for signal in failure.signals
            )
        ),
        failure_provenance=provenance_view,
        admissible_recovery_actions=admissible,
        inadmissible_recovery_actions=rejections,
        human_request_semantic=request.semantic,
        human_protocol=request.protocol,
        allowed_human_actions=allowed,
        recommended_action=recommended,
        relevant_budget_state=RelevantBudgetState(
            stage_development_attempts=stage_development_attempts,
            stage_development_limit=stage_development_limit,
            audit_repair_round=audit_repair_round,
            audit_repair_limit=state.max_audit_repair_rounds,
            local_recovery_attempts=state.recovery_attempt_count,
            verification_recovery_required=state.verification_recovery_required,
            verification_recovery_episode_id=state.verification_recovery_episode_id,
            global_calls=state.budget_usage.calls,
            global_total_tokens=state.budget_usage.total_tokens,
            global_cost_usd=state.budget_usage.cost_usd,
        ),
        recovery_authority=authority,
        observability_warnings=observability_warnings,
    )


__all__ = [
    "FailureClassificationSignal",
    "FailureProvenanceView",
    "HumanRecoveryStatus",
    "RecoveryActionView",
    "RelevantBudgetState",
    "build_human_recovery_status",
]
