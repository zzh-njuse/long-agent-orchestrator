"""Pure projection of legacy human interaction state into explicit semantics."""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, ConfigDict

from long_agent_orchestrator.autonomous_state import AutonomousState
from long_agent_orchestrator.human_authorization import HumanAuthorizationRequest
from long_agent_orchestrator.human_input import PendingHumanInput

HumanRequestSemantic = Literal[
    "NONE",
    "FAILURE_ESCALATION",
    "HUMAN_DECISION_REQUIRED",
    "HUMAN_AUTHORIZATION_REQUIRED",
]
HumanProtocol = Literal[
    "NONE",
    "STAGE_DECISION",
    "PLAN_REVISION",
    "REQUIREMENT_REVISION",
    "HUMAN_VERIFICATION",
]
TimeoutPolicy = Literal[
    "NOT_APPLICABLE",
    "LEGACY_DECLARED_FALLBACK",
    "FORBIDDEN",
]
AuthorityValidation = Literal[
    "NOT_APPLICABLE",
    "UNPROVEN_LEGACY",
    "CONTROLLER_SEPARATED",
]


class HumanRequestProjection(BaseModel):
    """Read-only semantics; this record grants no transition authority."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    semantic: HumanRequestSemantic
    protocol: HumanProtocol
    timeout_policy: TimeoutPolicy
    authority_validation: AuthorityValidation
    reason: str
    request_reference: str | None = None


def project_human_request(
    state: AutonomousState,
    *,
    pending: PendingHumanInput | None = None,
    authorization: HumanAuthorizationRequest | None = None,
) -> HumanRequestProjection:
    """Project current facts without mutating state or resolving any request."""

    if state.status == "human_required":
        if state.human_required_reason == "requirement_revision_required":
            reference = None
            if authorization is not None and authorization.task_id == state.task_id:
                reference = (
                    "human-authorization-request.json#"
                    f"{authorization.request_id}"
                )
            return HumanRequestProjection(
                semantic="HUMAN_AUTHORIZATION_REQUIRED",
                protocol="REQUIREMENT_REVISION",
                timeout_policy="FORBIDDEN",
                authority_validation="CONTROLLER_SEPARATED",
                reason=(
                    "Requirement authority changed; a proposal is not approval "
                    "and cannot be accepted by timeout"
                ),
                request_reference=reference,
            )
        return HumanRequestProjection(
            semantic="FAILURE_ESCALATION",
            protocol="NONE",
            timeout_policy="FORBIDDEN",
            authority_validation="NOT_APPLICABLE",
            reason=(
                "HUMAN_REQUIRED is a hard-stop failure boundary; the reserved "
                "human_decision_required reason is not activated as a writer"
            ),
        )

    if state.status != "waiting_input":
        return HumanRequestProjection(
            semantic="NONE",
            protocol="NONE",
            timeout_policy="NOT_APPLICABLE",
            authority_validation="NOT_APPLICABLE",
            reason="No active generic human request",
        )

    if state.pending_input_type == "requirement_verification":
        return HumanRequestProjection(
            semantic="NONE",
            protocol="HUMAN_VERIFICATION",
            timeout_policy="FORBIDDEN",
            authority_validation="CONTROLLER_SEPARATED",
            reason=(
                "Human Verification is a separate evidence protocol, not an "
                "ordinary decision or authorization proposal"
            ),
        )

    if state.pending_input_type == "plan_revision":
        reference = None
        if pending is not None:
            reference = f"pending-human-input.json#{pending.request_id}"
        return HumanRequestProjection(
            semantic="HUMAN_AUTHORIZATION_REQUIRED",
            protocol="PLAN_REVISION",
            timeout_policy="FORBIDDEN",
            authority_validation="CONTROLLER_SEPARATED",
            reason="PLAN revision requires an explicit human response",
            request_reference=reference,
        )

    reference = None
    if pending is not None:
        reference = f"pending-human-input.json#{pending.request_id}"

    # 2.4 Step D（D2 裁决）：携带已验证 typed 载荷的 stage_decision
    # 通过权威门——封闭注册表成员资格 + 闭合选项集是"问题/所有答案/
    # 持久化兜底保持用户自有语义"的结构性证明。旧自由文本形态的投影
    # 保持逐字节不变（UNPROVEN_LEGACY 祖父豁免）。
    if pending is not None and pending.typed_decision is not None:
        return HumanRequestProjection(
            semantic="HUMAN_DECISION_REQUIRED",
            protocol="STAGE_DECISION",
            timeout_policy="LEGACY_DECLARED_FALLBACK",
            authority_validation="CONTROLLER_SEPARATED",
            reason=(
                "Typed capability-driven request: membership in the closed "
                "decision-kind registry plus the closed option set "
                "structurally prove that the question, every answer, and "
                "the persisted fallback preserve user-owned semantics"
            ),
            request_reference=reference,
        )

    return HumanRequestProjection(
        semantic="HUMAN_DECISION_REQUIRED",
        protocol="STAGE_DECISION",
        timeout_policy="LEGACY_DECLARED_FALLBACK",
        authority_validation="UNPROVEN_LEGACY",
        reason=(
            "The sole stage_decision producer accepts model-authored prose; "
            "objective/scope preservation is not mechanically proven, so "
            "Phase G timeout normalization remains prohibited"
        ),
        request_reference=reference,
    )


def phase_g_timeout_eligible(projection: HumanRequestProjection) -> bool:
    """Return whether the frozen Phase G authority gate is satisfied.

    Legacy ``stage_decision`` requests deliberately fail this gate: their
    model-authored alternatives have not been mechanically proven to preserve
    user-owned semantics. Existing legacy timeout behavior remains compatible,
    but its default cannot be broadened or normalized by Phase G.
    """

    return (
        projection.semantic == "HUMAN_DECISION_REQUIRED"
        and projection.protocol == "STAGE_DECISION"
        and projection.timeout_policy == "LEGACY_DECLARED_FALLBACK"
        and projection.authority_validation == "CONTROLLER_SEPARATED"
    )


__all__ = [
    "HumanRequestProjection",
    "phase_g_timeout_eligible",
    "project_human_request",
]
