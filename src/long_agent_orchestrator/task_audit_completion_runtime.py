"""Controller runtime adapter from whole-task audit to autonomous repair.

This layer consumes the result of TaskAuditCoordinator and translates its
Verified Gate into the next Controller runtime action.

Current authority intentionally remains narrow:

    legacy
        -> return control to the legacy completion adapter

    repair_required
        -> create/reuse immutable Repair Request
        -> run/recover the repair runtime chain

    human_required
        -> create/reuse immutable Human Verification Request
        -> enter dedicated requirement_verification waiting-input state
        (this is AWAITING_HUMAN_VERIFICATION, not the HUMAN_REQUIRED
        macro state)

    complete
        -> mechanically revalidate Requirement State
        -> return Controller-authorized TASK_COMPLETE state

Bounded autonomy is enforced here as well:

    repair_required with the durable repair budget exhausted
        -> HUMAN_REQUIRED (repair_limit_reached)

    Auditor protocol budget exhausted / interaction limit / structured
    Auditor protocol failure
        -> HUMAN_REQUIRED (audit_protocol_failed)

    Development repair planning protocol failure
        -> HUMAN_REQUIRED (development_blocked)

    completion-required Check cannot run because the verification
    environment capability is mechanically unavailable
        -> HUMAN_REQUIRED (verification_environment_unavailable)

This module does not invoke the legacy CompletionAuditService and does not
grant TASK_COMPLETE.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Literal

from long_agent_orchestrator.audit_protocol_budget import (
    AuditProtocolBudgetExhaustedError,
)
from long_agent_orchestrator.audit_result import (
    AuditResultSchemaError,
    AuditResultValidationError,
)
from long_agent_orchestrator.autonomous_state import (
    AutonomousState,
    HumanRequiredReason,
)
from long_agent_orchestrator.failure_provenance import (
    FailureSignalProvenance,
)
from long_agent_orchestrator.human_required_escalation import (
    escalate_to_human_required,
    escalate_verification_environment_unavailable,
)
from long_agent_orchestrator.human_verification_request import (
    HumanVerificationRequestDocument,
    create_human_verification_request,
)
from long_agent_orchestrator.operator_intervention_epoch_budget import (
    audit_repair_usage_in_epoch,
)
from long_agent_orchestrator.phase_a_planning_service import (
    PhaseAPlanningProtocolError,
)
from long_agent_orchestrator.phase_b_auditor_turn_service import (
    PhaseBAuditorTurnProtocolError,
)
from long_agent_orchestrator.phase_b_final_verdict_service import (
    PhaseBFinalVerdictProtocolError,
)
from long_agent_orchestrator.phase_b_orchestration_service import (
    PhaseBInteractionLimitError,
)
from long_agent_orchestrator.repair_budget import (
    current_repair_round,
)
from long_agent_orchestrator.repair_planning_invocation import (
    RepairPlanningProtocolError,
)
from long_agent_orchestrator.repair_request import (
    RepairRequestDocument,
    create_repair_request,
)
from long_agent_orchestrator.repair_runtime_service import (
    RepairRuntimeRunResult,
    RepairRuntimeService,
)
from long_agent_orchestrator.requirement_source_authority import (
    RequirementSourceDriftError,
    assert_active_requirement_sources_unchanged,
)
from long_agent_orchestrator.task_audit_coordinator import (
    TaskAuditCoordinator,
    TaskAuditCoordinatorRunResult,
)
from long_agent_orchestrator.task_audit_runtime_decision import (
    TaskAuditRuntimeDecision,
    decide_task_audit_runtime,
)
from long_agent_orchestrator.task_completion_authority import (
    apply_task_completion_authority,
)
from long_agent_orchestrator.verification_environment_capabilities import (
    VerificationEnvironmentUnavailableError,
)

TaskAuditCompletionRuntimeMode = Literal[
    "legacy",
    "repair",
    "human",
    "complete",
    "human_required",
]

# Structured Auditor protocol failures. None of them may escape the
# autonomous runtime as an uncaught exception, be mapped to a product
# Requirement failure, or fall back to the legacy completion path. They
# fail closed through HUMAN_REQUIRED(audit_protocol_failed).
_AUDITOR_PROTOCOL_FAILURES = (
    PhaseAPlanningProtocolError,
    PhaseBAuditorTurnProtocolError,
    PhaseBFinalVerdictProtocolError,
    AuditResultSchemaError,
    AuditResultValidationError,
)


class TaskAuditCompletionRuntimeError(
    RuntimeError
):
    """Base error for Task Audit completion-runtime adaptation."""


class TaskAuditCompletionRuntimeContextError(
    TaskAuditCompletionRuntimeError
):
    """Task Audit runtime checkpoints are missing or inconsistent."""


@dataclass(
    frozen=True,
    slots=True,
)
class TaskAuditCompletionRuntimeResult:
    """One Task Audit completion-runtime adaptation result."""

    state: AutonomousState

    mode: TaskAuditCompletionRuntimeMode

    # None when the escalation happened before any coordinator result
    # existed (Auditor protocol failure / interaction limit).
    coordinator: (
        TaskAuditCoordinatorRunResult
        | None
    )

    decision: (
        TaskAuditRuntimeDecision
        | None
    )

    repair_request: (
        RepairRequestDocument
        | None
    )

    repair_runtime: (
        RepairRuntimeRunResult
        | None
    )

    human_verification_request: (
        HumanVerificationRequestDocument
        | None
    ) = None

    @property
    def is_legacy(
        self,
    ) -> bool:
        return (
            self.mode
            == "legacy"
        )

    @property
    def repair_routed(
        self,
    ) -> bool:
        return (
            self.mode
            == "repair"
        )

    @property
    def is_human_required(
        self,
    ) -> bool:
        return (
            self.mode
            == "human_required"
        )


@dataclass(
    frozen=True,
)
class TaskAuditCompletionRuntimeService:
    """Route one completion seam through vNext Task Audit authority."""

    coordinator: TaskAuditCoordinator

    repair_runtime: RepairRuntimeService

    def _escalate_human_required(
        self,
        state: AutonomousState,
        *,
        reason: HumanRequiredReason,
        detail: str,
        coordinator_result: (
            TaskAuditCoordinatorRunResult
            | None
        ) = None,
        decision: (
            TaskAuditRuntimeDecision
            | None
        ) = None,
        failure_signal_provenance: (
            FailureSignalProvenance
            | None
        ) = None,
    ) -> TaskAuditCompletionRuntimeResult:
        """Fail closed into the durable HUMAN_REQUIRED macro state.

        The transition persists the state itself so the escalation is
        durable on every call path. No Development, Audit, or Repair may
        automatically continue from this state.
        """

        escalation_source = state
        if failure_signal_provenance is not None:
            escalation_source = state.model_copy(
                deep=True
            )
            escalation_source.failure_signal_provenance = (
                failure_signal_provenance
            )

        escalated = escalate_to_human_required(
            escalation_source,
            self.coordinator.runtime.task_directory,
            reason=reason,
            detail=detail,
        )

        return (
            TaskAuditCompletionRuntimeResult(
                state=escalated,
                mode="human_required",
                coordinator=(
                    coordinator_result
                ),
                decision=decision,
                repair_request=None,
                repair_runtime=None,
            )
        )

    def run(
        self,
        *,
        state: AutonomousState,
        model_max_turns: int,
        phase_b_max_interactions: int,
    ) -> TaskAuditCompletionRuntimeResult:
        """Run/resume Task Audit and act only on supported runtime decisions."""

        try:
            coordinator_result = (
                self.coordinator.run(
                    state=state,
                    model_max_turns=(
                        model_max_turns
                    ),
                    phase_b_max_interactions=(
                        phase_b_max_interactions
                    ),
                )
            )
        except (
            AuditProtocolBudgetExhaustedError,
            PhaseBInteractionLimitError,
        ) as exc:
            # Bounded Auditor protocol/interaction budgets exhausted:
            # this is an Auditor/protocol failure, never a product
            # Requirement failure. Fail closed through HUMAN_REQUIRED.
            return (
                self._escalate_human_required(
                    state,
                    reason="audit_protocol_failed",
                    detail=str(exc),
                )
            )
        except _AUDITOR_PROTOCOL_FAILURES as exc:
            # Structured Auditor protocol failures must not escape the
            # autonomous runtime even outside the correction loop.
            return (
                self._escalate_human_required(
                    state,
                    reason="audit_protocol_failed",
                    detail=(
                        "Auditor protocol failure: "
                        + str(exc)
                    ),
                )
            )
        except (
            VerificationEnvironmentUnavailableError
        ) as exc:
            # A completion-required Check could not run because the
            # verification environment capability is mechanically
            # unavailable. This is never a product Requirement failure
            # and never an Auditor protocol failure: it escalates through
            # the dedicated verification-environment seam.
            escalated = (
                escalate_verification_environment_unavailable(
                    state,
                    self.coordinator
                    .runtime
                    .task_directory,
                    detail=(
                        exc.human_required_detail
                    ),
                )
            )

            return (
                TaskAuditCompletionRuntimeResult(
                    state=escalated,
                    mode="human_required",
                    coordinator=None,
                    decision=None,
                    repair_request=None,
                    repair_runtime=None,
                )
            )

        current_state = (
            coordinator_result.state
        )

        if coordinator_result.is_legacy:
            if (
                coordinator_result
                .gate_decision
                is not None
            ):
                raise (
                    TaskAuditCompletionRuntimeContextError(
                        "legacy Task Audit resolution "
                        "must not contain a "
                        "Verified Gate decision"
                    )
                )

            return (
                TaskAuditCompletionRuntimeResult(
                    state=current_state,
                    mode="legacy",
                    coordinator=(
                        coordinator_result
                    ),
                    decision=None,
                    repair_request=None,
                    repair_runtime=None,
                )
            )

        gate = (
            coordinator_result
            .gate_decision
        )

        if gate is None:
            raise (
                TaskAuditCompletionRuntimeContextError(
                    "vNext Task Audit completed "
                    "without a Verified Gate decision"
                )
            )

        decision = (
            decide_task_audit_runtime(
                gate
            )
        )

        if (
            decision.action
            == "human_required"
        ):
            request = (
                create_human_verification_request(
                    task_directory=(
                        self.coordinator
                        .runtime
                        .task_directory
                    ),
                    decision=decision,
                )
            )

            waiting_state = (
                current_state.model_copy(
                    deep=True
                )
            )

            waiting_state.status = (
                "waiting_input"
            )
            waiting_state.handoff_ready = False
            waiting_state.last_stage_result = (
                "human_verification_pending_input"
            )
            waiting_state.pending_input_type = (
                "requirement_verification"
            )
            waiting_state.pending_human_verification_cycle = (
                decision.audit_cycle
            )
            waiting_state.failure_kind = None
            waiting_state.last_error = None

            return (
                TaskAuditCompletionRuntimeResult(
                    state=waiting_state,
                    mode="human",
                    coordinator=(
                        coordinator_result
                    ),
                    decision=decision,
                    repair_request=None,
                    repair_runtime=None,
                    human_verification_request=(
                        request
                    ),
                )
            )

        if (
            decision.action
            == "complete"
        ):
            # Final Requirement source drift boundary: even a Verified Gate
            # decision that allows completion must not grant TASK_COMPLETE
            # while the authoritative Requirement sources drifted from the
            # active revision. This re-check runs inside the same Controller
            # lock, immediately before Completion Authority, so drift that
            # appeared during the audit step itself still fails closed.
            try:
                (
                    assert_active_requirement_sources_unchanged(
                        repository_path=(
                            self.coordinator
                            .runtime
                            .repository_path
                        ),
                        task_directory=(
                            self.coordinator
                            .runtime
                            .task_directory
                        ),
                    )
                )
            except (
                RequirementSourceDriftError
            ) as exc:
                return (
                    self._escalate_human_required(
                        current_state,
                        reason=(
                            "requirement_revision_required"
                        ),
                        detail=exc.detail,
                        coordinator_result=(
                            coordinator_result
                        ),
                        decision=decision,
                    )
                )

            completed_state = (
                apply_task_completion_authority(
                    task_directory=(
                        self.coordinator
                        .runtime
                        .task_directory
                    ),
                    state=current_state,
                    decision=decision,
                )
            )

            return (
                TaskAuditCompletionRuntimeResult(
                    state=completed_state,
                    mode="complete",
                    coordinator=(
                        coordinator_result
                    ),
                    decision=decision,
                    repair_request=None,
                    repair_runtime=None,
                    human_verification_request=None,
                )
            )

        if (
            decision.action
            != "repair_required"
        ):
            raise (
                TaskAuditCompletionRuntimeContextError(
                    "unsupported Task Audit runtime "
                    f"decision: {decision.action!r}"
                )
            )

        task_directory = (
            self.coordinator
            .runtime
            .task_directory
        )

        # Historical Repair Requests remain immutable and cumulative.
        # Ordinary resume does not renew this authority. An explicit
        # Operator Intervention may establish a new finite Autonomy
        # Epoch whose usage is measured from its immutable baseline.
        cumulative_consumed = current_repair_round(
            task_directory=task_directory,
            expected_task_id=(
                current_state.task_id
            ),
        )

        epoch_consumed = (
            audit_repair_usage_in_epoch(
                task_directory=task_directory,
                state=current_state,
                cumulative_total=(
                    cumulative_consumed
                ),
            )
        )

        if (
            epoch_consumed
            >= current_state.max_audit_repair_rounds
        ):
            return (
                self._escalate_human_required(
                    current_state,
                    reason="repair_limit_reached",
                    detail=(
                        "autonomous repair budget "
                        "exhausted: "
                        f"{epoch_consumed}/"
                        f"{current_state.max_audit_repair_rounds} "
                        "repair rounds consumed; audit "
                        f"cycle {decision.audit_cycle} "
                        "still blocks completion via: "
                        + ", ".join(
                            decision
                            .blocking_requirement_ids
                        )
                    ),
                    coordinator_result=(
                        coordinator_result
                    ),
                    decision=decision,
                )
            )

        repair_request = (
            create_repair_request(
                task_directory=(
                    task_directory
                ),
                decision=decision,
            )
        )

        try:
            repair_result = (
                self.repair_runtime.run(
                    state=current_state,
                    model_max_turns=(
                        model_max_turns
                    ),
                )
            )
        except (
            RepairPlanningProtocolError
        ) as exc:
            # Development-side repair planning produced a protocol-invalid
            # plan candidate. This is not an Auditor protocol failure and
            # must not be misreported as one; it is a Development blocker
            # the autonomous loop cannot reliably continue past.
            return (
                self._escalate_human_required(
                    current_state,
                    reason="development_blocked",
                    detail=(
                        "Development repair planning "
                        "produced a protocol-invalid "
                        "plan candidate; autonomous "
                        "repair cannot continue: "
                        + str(exc)
                    ),
                    coordinator_result=(
                        coordinator_result
                    ),
                    decision=decision,
                    failure_signal_provenance=FailureSignalProvenance(
                        signal="development_blocked",
                        producer_domain="repair_planning",
                        cause="repair_planning_protocol_invalid",
                    ),
                )
            )

        if (
            repair_result.state
            is not current_state
        ):
            raise (
                TaskAuditCompletionRuntimeContextError(
                    "repair runtime returned a "
                    "different AutonomousState object"
                )
            )

        runtime_request = (
            repair_result
            .orchestration
            .repair_request
        )

        if (
            runtime_request
            != repair_request
        ):
            raise (
                TaskAuditCompletionRuntimeContextError(
                    "repair runtime did not consume "
                    "the Repair Request created for "
                    "this Task Audit decision"
                )
            )

        return (
            TaskAuditCompletionRuntimeResult(
                state=current_state,
                mode="repair",
                coordinator=(
                    coordinator_result
                ),
                decision=decision,
                repair_request=(
                    repair_request
                ),
                repair_runtime=(
                    repair_result
                ),
            )
        )
