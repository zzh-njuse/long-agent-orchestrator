"""Fresh final Task Auditor verdict invocation and Controller application.

This service connects:

    completed Phase B orchestration
        ->
    fresh authoritative Phase B context
        ->
    fresh independent final-verdict invocation
        ->
    SemanticVerdictProposal (Auditor-owned judgment)
        ->
    Controller canonicalization
        ->
    canonical CandidateAuditResult
        ->
    Controller mechanical validation
        ->
    immutable audit-result.json
        ->
    mutable Requirement State automated statuses

The surrounding caller owns the existing task-level Controller lock.

This service deliberately does not decide TASK_COMPLETE.
"""

from __future__ import annotations

from dataclasses import dataclass

from long_agent_orchestrator.audit_result import (
    AuditResultDocument,
    AuditResultValidationError,
    CandidateAuditResult,
    validate_candidate_audit_result,
)
from long_agent_orchestrator.audit_result_canonicalization import (
    AuditResultCanonicalizationError,
    SemanticVerdictProposal,
    SemanticVerdictProposalSchemaError,
    canonicalize_final_verdict,
    parse_semantic_verdict_proposal,
    semantic_verdict_proposal_json_schema,
)
from long_agent_orchestrator.audit_result_persistence import (
    AuditResultApplyResult,
    persist_audit_result_and_apply_requirement_state,
)
from long_agent_orchestrator.autonomous_invocation import (
    AutonomousInvocationRunResult,
    AutonomousInvocationService,
)
from long_agent_orchestrator.autonomous_state import (
    AutonomousState,
)
from long_agent_orchestrator.controller_lineage import (
    ERROR_FAMILY_CANONICAL_DOCUMENT,
    ERROR_FAMILY_MISSING_STRUCTURED_OUTPUT,
    ERROR_FAMILY_PROPOSAL_SCHEMA,
    ERROR_FAMILY_PROPOSAL_SEMANTIC,
    EVENT_CANONICAL_DOCUMENT_REJECTED,
    EVENT_PROPOSAL_REJECTED,
    EVENT_PROTOCOL_PERSISTED,
    append_controller_lineage_event,
    bound_error_detail,
    build_controller_lineage_event,
    canonical_protocol_digest,
    persistence_target_field,
    run_linkage_fields,
)
from long_agent_orchestrator.phase_b_access_boundary import (
    build_phase_b_invocation_profile,
)
from long_agent_orchestrator.phase_b_audit_context import (
    build_phase_b_audit_context,
)
from long_agent_orchestrator.phase_b_final_verdict_prompt import (
    build_phase_b_final_verdict_prompt,
)
from long_agent_orchestrator.phase_b_orchestration_service import (
    PhaseBOrchestrationRunResult,
)
from long_agent_orchestrator.phase_b_product_view import (
    cleanup_phase_b_product_view,
)
from long_agent_orchestrator.requirement_revision import (
    parse_frozen_requirement_revision,
)


class PhaseBFinalVerdictError(
    RuntimeError
):
    """Base error for final Phase B Requirement verdict invocation."""


class PhaseBFinalVerdictPrerequisiteError(
    PhaseBFinalVerdictError
):
    """Phase B has not reached a valid final-verdict boundary."""


class PhaseBFinalVerdictBindingError(
    PhaseBFinalVerdictError
):
    """Final-verdict product view does not match authoritative context."""


class PhaseBFinalVerdictInvocationError(
    PhaseBFinalVerdictError
):
    """Final Task Auditor invocation failed."""


class PhaseBFinalVerdictProtocolError(
    PhaseBFinalVerdictError
):
    """Final Task Auditor did not provide structured verdict output."""


@dataclass(
    frozen=True,
    slots=True,
)
class PhaseBFinalVerdictRunResult:
    """Result of one validated and durably applied final verdict."""

    state: AutonomousState

    semantic_proposal: (
        SemanticVerdictProposal
    )

    candidate_result: CandidateAuditResult

    audit_result: AuditResultDocument

    application: AuditResultApplyResult

    invocation: AutonomousInvocationRunResult


@dataclass(
    frozen=True,
)
class PhaseBFinalVerdictService:
    """Run one fresh final Task Auditor verdict invocation."""

    invocation: AutonomousInvocationService

    def run(
        self,
        *,
        orchestration: PhaseBOrchestrationRunResult,
        audit_cycle: int,
        max_turns: int,
        protocol_correction_feedback: (
            str
            | None
        ) = None,
    ) -> PhaseBFinalVerdictRunResult:
        """Produce, validate, persist, and apply one final Audit Result.

        The caller must already hold the task-level Controller lock.

        ``protocol_correction_feedback`` is supplied only on a bounded
        correction attempt after a previous protocol-invalid candidate.
        """

        if (
            isinstance(
                max_turns,
                bool,
            )
            or not isinstance(
                max_turns,
                int,
            )
            or max_turns <= 0
        ):
            raise ValueError(
                "max_turns must be a positive integer"
            )

        if (
            not orchestration
            .phase_complete_requested
            or not orchestration
            .final_turn
            .phase_complete
        ):
            raise PhaseBFinalVerdictPrerequisiteError(
                "final verdict requires a durably accepted "
                "terminal Phase B turn"
            )

        state = (
            orchestration.state
        )

        runtime = (
            self.invocation.runtime
        )

        task_directory = (
            runtime.task_directory
        )

        repository_path = (
            runtime.repository_path
        )

        context = (
            build_phase_b_audit_context(
                repository_path=(
                    repository_path
                ),
                task_directory=(
                    task_directory
                ),
                audit_cycle=audit_cycle,
                expected_task_id=(
                    state.task_id
                ),
            )
        )

        if (
            context.outstanding_check_ids
        ):
            raise PhaseBFinalVerdictPrerequisiteError(
                "final verdict requires every current "
                "Check to have an authoritative final "
                "Check Result; outstanding="
                + ",".join(
                    context
                    .outstanding_check_ids
                )
            )

        requirements = (
            parse_frozen_requirement_revision(
                task_directory=(
                    task_directory
                ),
                requirement_revision_id=(
                    context
                    .audit_context
                    .requirement_revision_id
                ),
            )
        )

        profile = (
            build_phase_b_invocation_profile(
                task_directory=(
                    task_directory
                ),
                repository_path=(
                    repository_path
                ),
                audit_cycle=audit_cycle,
            )
        )

        try:
            if (
                profile.project_snapshot_id
                != context
                .audit_context
                .project_snapshot_id
            ):
                raise PhaseBFinalVerdictBindingError(
                    "final-verdict product-view "
                    "Project Snapshot does not match "
                    "authoritative audit context"
                )

            prompt = (
                build_phase_b_final_verdict_prompt(
                    context=context,
                    requirements=(
                        requirements
                    ),
                    protocol_correction_feedback=(
                        protocol_correction_feedback
                    ),
                )
            )

            invocation_result = (
                self.invocation.run(
                    state=state,
                    max_turns=max_turns,
                    prompt=prompt,
                    call_kind=(
                        "task_audit_phase_b_final_verdict"
                    ),
                    resume_session_id=None,
                    json_schema=(
                        semantic_verdict_proposal_json_schema()
                    ),
                    permission_mode=(
                        profile.permission_mode
                    ),
                    allowed_tools=(
                        profile.allowed_tools
                    ),
                    available_tools=(
                        profile.available_tools
                    ),
                    safe_mode=(
                        profile.safe_mode
                    ),
                    additional_directories=(
                        profile
                        .additional_directories
                    ),
                    include_environment_capabilities=(
                        profile
                        .include_environment_capabilities
                    ),
                    working_directory=(
                        profile
                        .working_directory
                    ),
                    node_name=(
                        "task_audit_phase_b_final_verdict"
                    ),
                    metadata={
                        "audit_cycle": (
                            audit_cycle
                        ),
                        "requirement_revision_id": (
                            context
                            .audit_context
                            .requirement_revision_id
                        ),
                        "project_snapshot_id": (
                            context
                            .audit_context
                            .project_snapshot_id
                        ),
                        "requirement_count": (
                            len(
                                requirements
                            )
                        ),
                        "finalized_check_count": (
                            len(
                                context
                                .finalized_check_ids
                            )
                        ),
                    },
                )
            )

            model_result = (
                invocation_result
                .outcome
                .result
            )

            def record_lineage(
                **event_fields: object,
            ) -> None:
                """Append the Controller-side lineage event for this run.

                Diagnostic only and fail-open: it never influences the
                verdict chain below, which stays owned by the strict
                canonicalization, validation, and persistence protocol.
                The authoritative AuditResultDocument schema itself is
                deliberately left untouched; the lineage record points
                at the immutable audit-result.json by existing
                ``run_id`` / ``audit_cycle`` instead.
                """

                append_controller_lineage_event(
                    task_directory,
                    build_controller_lineage_event(
                        task_id=(
                            state.task_id
                        ),
                        # Diagnostic-only access: tolerate result
                        # doubles without a log_path instead of ever
                        # affecting the verdict path.
                        **run_linkage_fields(
                            getattr(
                                invocation_result
                                .outcome,
                                "log_path",
                                None,
                            )
                        ),
                        node_name=(
                            "task_audit_phase_b_final_verdict"
                        ),
                        call_kind=(
                            "task_audit_phase_b_final_verdict"
                        ),
                        active_call_sequence=(
                            getattr(
                                state,
                                "active_call_sequence",
                                None,
                            )
                        ),
                        audit_cycle=(
                            audit_cycle
                        ),
                        proposal_type=(
                            "SemanticVerdictProposal"
                        ),
                        **event_fields,
                    ),
                )

            if not model_result.success:
                failure_kind = model_result.failure_kind
                terminal_reason = model_result.terminal_reason

                if (
                    failure_kind is not None
                    and terminal_reason is not None
                    and failure_kind != terminal_reason
                ):
                    reason = (
                        f"{failure_kind} "
                        f"(terminal_reason={terminal_reason})"
                    )
                else:
                    reason = (
                        failure_kind
                        or terminal_reason
                        or "unknown_failure"
                    )

                raise PhaseBFinalVerdictInvocationError(
                    "final Task Auditor invocation "
                    "did not complete successfully: "
                    f"{reason}"
                )

            structured_output = (
                model_result
                .structured_output
            )

            if structured_output is None:
                record_lineage(
                    event_kind=(
                        EVENT_PROPOSAL_REJECTED
                    ),
                    error_family=(
                        ERROR_FAMILY_MISSING_STRUCTURED_OUTPUT
                    ),
                    error_detail=(
                        "final Task Auditor completed "
                        "without structured_output"
                    ),
                )

                raise PhaseBFinalVerdictProtocolError(
                    "final Task Auditor completed "
                    "without structured_output"
                )

            try:
                proposal = (
                    parse_semantic_verdict_proposal(
                        structured_output
                    )
                )
            except (
                SemanticVerdictProposalSchemaError
            ) as exc:
                record_lineage(
                    event_kind=(
                        EVENT_PROPOSAL_REJECTED
                    ),
                    error_family=(
                        ERROR_FAMILY_PROPOSAL_SCHEMA
                    ),
                    error_detail=(
                        bound_error_detail(
                            f"{exc}"
                        )
                    ),
                )

                raise

            try:
                candidate = (
                    canonicalize_final_verdict(
                        context=context,
                        requirements=(
                            requirements
                        ),
                        proposal=(
                            proposal
                        ),
                    )
                )
            except (
                AuditResultCanonicalizationError
            ) as exc:
                record_lineage(
                    event_kind=(
                        EVENT_PROPOSAL_REJECTED
                    ),
                    error_family=(
                        ERROR_FAMILY_PROPOSAL_SEMANTIC
                    ),
                    error_detail=(
                        bound_error_detail(
                            f"{exc}"
                        )
                    ),
                )

                raise

            try:
                authoritative_result = (
                    validate_candidate_audit_result(
                        context=context,
                        requirements=(
                            requirements
                        ),
                        candidate=(
                            candidate
                        ),
                    )
                )
            except AuditResultValidationError as exc:
                # Controller-side mechanical validation of the
                # compiled candidate: reported separately from a
                # model-side proposal rejection.
                record_lineage(
                    event_kind=(
                        EVENT_CANONICAL_DOCUMENT_REJECTED
                    ),
                    error_family=(
                        ERROR_FAMILY_CANONICAL_DOCUMENT
                    ),
                    error_detail=(
                        bound_error_detail(
                            f"{exc}"
                        )
                    ),
                )

                raise

            application = (
                persist_audit_result_and_apply_requirement_state(
                    task_directory=(
                        task_directory
                    ),
                    audit_cycle=(
                        audit_cycle
                    ),
                    expected_task_id=(
                        state.task_id
                    ),
                    result=(
                        authoritative_result
                    ),
                )
            )

            record_lineage(
                event_kind=(
                    EVENT_PROTOCOL_PERSISTED
                ),
                canonical_protocol_type=(
                    "AuditResultDocument"
                ),
                canonical_digest=(
                    canonical_protocol_digest(
                        authoritative_result
                        .model_dump(
                            mode="json"
                        )
                    )
                ),
                persistence_targets=[
                    persistence_target_field(
                        application
                        .audit_result_path,
                        root=(
                            task_directory
                        ),
                    )
                ],
                requirement_state_changed=(
                    application
                    .requirement_state_changed
                ),
            )

            return PhaseBFinalVerdictRunResult(
                state=(
                    invocation_result.state
                ),
                semantic_proposal=(
                    proposal
                ),
                candidate_result=(
                    candidate
                ),
                audit_result=(
                    authoritative_result
                ),
                application=(
                    application
                ),
                invocation=(
                    invocation_result
                ),
            )
        finally:
            cleanup_phase_b_product_view(
                task_directory=(
                    task_directory
                ),
                view=(
                    profile.product_view
                ),
            )
