"""Single independent Task Audit Phase B Auditor invocation.

This service connects the already-established Phase B foundations:

    authoritative Phase B context
        ->
    verified snapshot-only product view
        ->
    independent Phase B prompt
        ->
    one fresh structured Claude invocation
        ->
    strict CandidatePhaseBTurn parsing

It deliberately does not:

- preflight candidate actions;
- create or persist Phase B transactions;
- execute candidate commands;
- create Evidence;
- create Check Results;
- decide whether Phase B is actually complete;
- decide Requirement verdicts;
- decide TASK_COMPLETE.

The snapshot-only product view has one-invocation lifetime and is cleaned in a
finally boundary whether the model call succeeds, fails, or raises.
"""

from __future__ import annotations

from dataclasses import dataclass

from long_agent_orchestrator.autonomous_invocation import (
    AutonomousInvocationRunResult,
    AutonomousInvocationService,
)
from long_agent_orchestrator.autonomous_state import (
    AutonomousState,
)
from long_agent_orchestrator.phase_b_access_boundary import (
    build_phase_b_invocation_profile,
)
from long_agent_orchestrator.phase_b_audit_context import (
    build_phase_b_audit_context,
)
from long_agent_orchestrator.phase_b_audit_prompt import (
    build_phase_b_audit_prompt,
)
from long_agent_orchestrator.phase_b_product_view import (
    PhaseBProductViewError,
    cleanup_phase_b_product_view,
)
from long_agent_orchestrator.phase_b_protocol import (
    CandidatePhaseBTurn,
    PhaseBProtocolSchemaError,
    candidate_phase_b_turn_json_schema,
    parse_candidate_phase_b_turn,
)


class PhaseBAuditorTurnError(
    RuntimeError
):
    """Base error for one independent Phase B Auditor turn."""


class PhaseBAuditorTurnBindingError(
    PhaseBAuditorTurnError
):
    """Controller-owned Phase B identities disagree before invocation."""


class PhaseBAuditorTurnInvocationError(
    PhaseBAuditorTurnError
):
    """The independent Phase B model invocation did not succeed."""


class PhaseBAuditorTurnProtocolError(
    PhaseBAuditorTurnError
):
    """The model returned no valid CandidatePhaseBTurn."""


class PhaseBAuditorTurnCleanupError(
    PhaseBAuditorTurnError
):
    """The one-invocation snapshot-only product view could not be removed."""


@dataclass(
    frozen=True,
    slots=True,
)
class PhaseBAuditorTurnRunResult:
    """One parsed candidate Phase B turn plus invocation-level runtime state."""

    state: AutonomousState
    candidate_turn: CandidatePhaseBTurn
    invocation: AutonomousInvocationRunResult


@dataclass(
    frozen=True,
)
class PhaseBAuditorTurnService:
    """Run one fresh independent structured Phase B Auditor invocation."""

    invocation: AutonomousInvocationService

    def run(
        self,
        *,
        state: AutonomousState,
        audit_cycle: int,
        max_turns: int,
        protocol_correction_feedback: str | None = None,
    ) -> PhaseBAuditorTurnRunResult:
        """Return one non-authoritative candidate Phase B turn.

        The call always starts a fresh Claude session. Future multi-turn Phase B
        orchestration can repeatedly invoke this service after rebuilding
        authoritative Controller context.

        ``phase_complete=true`` remains only a candidate Auditor statement.
        This service does not interpret it as audit completion.
        """
        runtime = (
            self.invocation.runtime
        )

        task_directory = (
            runtime.task_directory
        )

        context = (
            build_phase_b_audit_context(
                repository_path=(
                    runtime.repository_path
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

        profile = (
            build_phase_b_invocation_profile(
                task_directory=(
                    task_directory
                ),
                repository_path=(
                    runtime.repository_path
                ),
                audit_cycle=audit_cycle,
            )
        )

        try:
            if (
                profile.project_snapshot_id
                != context.audit_context
                .project_snapshot_id
            ):
                raise (
                    PhaseBAuditorTurnBindingError(
                        "Phase B product-view "
                        "Project Snapshot does not "
                        "match authoritative audit "
                        "context"
                    )
                )

            prompt = (
                build_phase_b_audit_prompt(
                    context=context,
                    product_view=(
                        profile
                        .product_view
                        .path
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
                        "task_audit_phase_b"
                    ),
                    resume_session_id=None,
                    json_schema=(
                        candidate_phase_b_turn_json_schema()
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
                        "task_audit_phase_b"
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
                        "outstanding_check_count": (
                            len(
                                context
                                .outstanding_check_ids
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

            if not model_result.success:
                reason = (
                    model_result
                    .terminal_reason
                    or model_result
                    .failure_kind
                    or "unknown_failure"
                )

                raise (
                    PhaseBAuditorTurnInvocationError(
                        "Phase B Auditor invocation "
                        "did not complete "
                        "successfully: "
                        f"{reason}"
                    )
                )

            structured_output = (
                model_result
                .structured_output
            )

            if structured_output is None:
                raise (
                    PhaseBAuditorTurnProtocolError(
                        "Phase B Auditor completed "
                        "without structured_output"
                    )
                )

            try:
                candidate_turn = (
                    parse_candidate_phase_b_turn(
                        structured_output
                    )
                )
            except (
                PhaseBProtocolSchemaError
            ) as exc:
                raise (
                    PhaseBAuditorTurnProtocolError(
                        "Phase B Auditor returned "
                        "an invalid candidate turn "
                        "schema"
                    )
                ) from exc

            return PhaseBAuditorTurnRunResult(
                state=(
                    invocation_result.state
                ),
                candidate_turn=(
                    candidate_turn
                ),
                invocation=(
                    invocation_result
                ),
            )

        finally:
            try:
                cleanup_phase_b_product_view(
                    task_directory=(
                        task_directory
                    ),
                    view=(
                        profile.product_view
                    ),
                )
            except (
                PhaseBProductViewError
            ) as exc:
                raise (
                    PhaseBAuditorTurnCleanupError(
                        "unable to clean the "
                        "one-invocation Phase B "
                        "product view"
                    )
                ) from exc
