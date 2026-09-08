"""Controller orchestration loop for independent Task Audit Phase B.

This layer connects already-established authorities:

    single independent Auditor turn
        ->
    Controller preflight
        ->
    durable PBTXN intent
        ->
    idempotent PBTXN reconciliation
        ->
    rebuilt authoritative context on the next fresh Auditor turn

The surrounding caller must hold the task-level autonomous Controller lock for
the complete ``run()`` call.

That requirement is deliberate. ``AutonomousInvocationService`` mutates
invocation-level autonomous state, while Phase B preflight, identity allocation,
transaction creation, controlled execution, authoritative artifact persistence,
and transaction commit all operate on shared task runtime state.

This service therefore does not acquire or release the autonomous lock itself;
the existing outer autonomous Controller remains the lock owner.

This layer still does not:

- create ``audit-result.json``;
- aggregate Requirement verdicts;
- implement the Verified Gate;
- repair the product;
- change TASK_COMPLETE authority.

``phase_complete=true`` remains only the accepted end of Phase B interaction.
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

from long_agent_orchestrator.audit_protocol_budget import (
    DEFAULT_MAX_PHASE_B_PROTOCOL_REPAIRS,
    AuditProtocolBudgetExhaustedError,
    record_phase_b_protocol_correction,
)
from long_agent_orchestrator.autonomous_state import (
    AutonomousState,
)
from long_agent_orchestrator.operator_intervention_epoch_budget import (
    protocol_correction_usage_in_epoch,
)
from long_agent_orchestrator.phase_b_auditor_turn_service import (
    PhaseBAuditorTurnProtocolError,
    PhaseBAuditorTurnService,
)
from long_agent_orchestrator.phase_b_ingestion import (
    PhaseBPreflightValidationError,
    preflight_phase_b_turn,
)
from long_agent_orchestrator.phase_b_protocol import (
    CandidatePhaseBTurn,
)
from long_agent_orchestrator.phase_b_transaction import (
    create_phase_b_transaction_intent,
    find_incomplete_phase_b_transaction,
    reconcile_phase_b_transaction,
)


class PhaseBOrchestrationError(
    RuntimeError
):
    """Base error for the Phase B interaction loop."""


class PhaseBInteractionLimitError(
    PhaseBOrchestrationError
):
    """Phase B did not reach a terminal interaction within its hard limit."""


def _protocol_correction_feedback(
    exc: BaseException,
) -> str:
    """Render one structured Phase B protocol rejection."""

    candidates = (
        exc,
        exc.__cause__,
    )

    for candidate in candidates:
        if candidate is None:
            continue

        issues = getattr(
            candidate,
            "issues",
            None,
        )

        if not issues:
            continue

        lines: list[str] = []

        for issue in issues:
            line = (
                "- type: "
                + str(
                    getattr(
                        issue,
                        "type",
                        "unknown",
                    )
                )
            )

            for attribute in (
                "action_kind",
                "action_index",
                "check_id",
                "requirement_id",
                "detail",
            ):
                value = getattr(
                    issue,
                    attribute,
                    None,
                )

                if value is not None:
                    line += (
                        f"; {attribute}: {value}"
                    )

            lines.append(line)

        return "\n".join(lines)

    if exc.__cause__ is not None:
        return str(exc.__cause__)

    return str(exc)


@dataclass(
    frozen=True,
    slots=True,
)
class PhaseBOrchestrationRunResult:
    """Result of one bounded Phase B interaction-loop run.

    ``phase_complete_requested`` is not an audit verdict.
    """

    state: AutonomousState

    phase_complete_requested: bool

    interaction_count: int

    recovered_transaction_ids: tuple[
        str,
        ...
    ]

    committed_transaction_ids: tuple[
        str,
        ...
    ]

    final_turn: CandidatePhaseBTurn


@dataclass(
    frozen=True,
)
class PhaseBOrchestrationService:
    """Coordinate bounded fresh-session Phase B Auditor interactions."""

    auditor_turn_service: (
        PhaseBAuditorTurnService
    )

    def _reconcile_incomplete(
        self,
        *,
        repository_path: Path,
        task_directory: Path,
        audit_cycle: int,
        expected_task_id: str,
    ) -> tuple[
        tuple[str, ...],
        CandidatePhaseBTurn | None,
    ]:
        """Recover at most one durable incomplete PBTXN before new model work."""
        incomplete = (
            find_incomplete_phase_b_transaction(
                task_directory=(
                    task_directory
                ),
                audit_cycle=audit_cycle,
                expected_task_id=(
                    expected_task_id
                ),
            )
        )

        if incomplete is None:
            return (), None

        transaction_id = (
            incomplete
            .intent
            .transaction_id
        )

        recovered_turn = (
            incomplete
            .intent
            .candidate_turn
        )

        # A legacy incomplete terminal PBTXN may have been created before
        # terminal completeness became a pre-persistence invariant. Terminal
        # turns are action-free, so they can be safely re-preflighted before
        # reconciliation without replaying candidate writes.
        if recovered_turn.phase_complete:
            try:
                preflight_phase_b_turn(
                    repository_path=(
                        repository_path
                    ),
                    task_directory=(
                        task_directory
                    ),
                    audit_cycle=audit_cycle,
                    expected_task_id=(
                        expected_task_id
                    ),
                    turn=recovered_turn,
                )
            except (
                PhaseBPreflightValidationError
            ) as exc:
                raise PhaseBOrchestrationError(
                    "refusing to reconcile an "
                    "incomplete terminal Phase B "
                    "transaction that no longer "
                    "satisfies terminal preflight"
                ) from exc

        reconcile_phase_b_transaction(
            repository_path=(
                repository_path
            ),
            task_directory=(
                task_directory
            ),
            audit_cycle=audit_cycle,
            expected_task_id=(
                expected_task_id
            ),
            transaction_id=(
                transaction_id
            ),
        )

        return (
            (
                transaction_id,
            ),
            recovered_turn,
        )

    def run(
        self,
        *,
        state: AutonomousState,
        audit_cycle: int,
        model_max_turns: int,
        max_interactions: int,
        max_protocol_repairs: int = (
            DEFAULT_MAX_PHASE_B_PROTOCOL_REPAIRS
        ),
    ) -> PhaseBOrchestrationRunResult:
        """Run a bounded Phase B interaction loop.

        ``model_max_turns`` limits one Claude invocation.

        ``max_interactions`` separately limits the number of fresh Phase B
        Auditor invocations in this orchestration run.

        Every successfully preflighted candidate turn, including an action-free
        terminal turn, receives a durable PBTXN before the loop acts on its
        ``phase_complete`` field.
        """
        if (
            isinstance(
                model_max_turns,
                bool,
            )
            or not isinstance(
                model_max_turns,
                int,
            )
            or model_max_turns <= 0
        ):
            raise ValueError(
                "model_max_turns must be "
                "a positive integer"
            )

        if (
            isinstance(
                max_interactions,
                bool,
            )
            or not isinstance(
                max_interactions,
                int,
            )
            or max_interactions <= 0
        ):
            raise ValueError(
                "max_interactions must be "
                "a positive integer"
            )

        if (
            isinstance(
                max_protocol_repairs,
                bool,
            )
            or not isinstance(
                max_protocol_repairs,
                int,
            )
            or max_protocol_repairs < 0
        ):
            raise ValueError(
                "max_protocol_repairs must be "
                "a non-negative integer"
            )

        runtime = (
            self.auditor_turn_service
            .invocation
            .runtime
        )

        repository_path = (
            runtime.repository_path
        )

        task_directory = (
            runtime.task_directory
        )

        expected_task_id = (
            state.task_id
        )

        (
            recovered_transaction_ids,
            recovered_turn,
        ) = self._reconcile_incomplete(
            repository_path=(
                repository_path
            ),
            task_directory=(
                task_directory
            ),
            audit_cycle=audit_cycle,
            expected_task_id=(
                expected_task_id
            ),
        )

        if (
            recovered_turn is not None
            and recovered_turn.phase_complete
        ):
            return (
                PhaseBOrchestrationRunResult(
                    state=state,
                    phase_complete_requested=True,
                    interaction_count=0,
                    recovered_transaction_ids=(
                        recovered_transaction_ids
                    ),
                    committed_transaction_ids=(),
                    final_turn=(
                        recovered_turn
                    ),
                )
            )

        current_state = state

        committed_transaction_ids: list[
            str
        ] = []

        protocol_correction_feedback: str | None = None
        correction_resume_session_id: str | None = None
        committed_nonterminal_count = 0

        while True:
            terminal_grace = (
                committed_nonterminal_count
                >= max_interactions
            )

            rejected_candidate_payload: (
                str | None
            ) = None
            candidate_session_id: str | None = None

            try:
                turn_result = (
                    self.auditor_turn_service
                    .run(
                        state=current_state,
                        audit_cycle=(
                            audit_cycle
                        ),
                        max_turns=(
                            model_max_turns
                        ),
                        protocol_correction_feedback=(
                            protocol_correction_feedback
                        ),
                        resume_session_id=(
                            correction_resume_session_id
                        ),
                    )
                )

                current_state = (
                    turn_result.state
                )

                turn = (
                    turn_result
                    .candidate_turn
                )

                rejected_candidate_payload = (
                    turn.model_dump_json(
                        exclude_none=True,
                    )
                )

                candidate_session_id = (
                    turn_result
                    .invocation
                    .outcome
                    .result
                    .session_id
                )

                preflight = (
                    preflight_phase_b_turn(
                        repository_path=(
                            repository_path
                        ),
                        task_directory=(
                            task_directory
                        ),
                        audit_cycle=(
                            audit_cycle
                        ),
                        expected_task_id=(
                            expected_task_id
                        ),
                        turn=turn,
                    )
                )

            except (
                PhaseBAuditorTurnProtocolError,
                PhaseBPreflightValidationError,
            ) as exc:
                record = (
                    record_phase_b_protocol_correction(
                        task_directory,
                        audit_cycle=(
                            audit_cycle
                        ),
                        expected_task_id=(
                            expected_task_id
                        ),
                    )
                )

                epoch_corrections = (
                    protocol_correction_usage_in_epoch(
                        task_directory=(
                            task_directory
                        ),
                        state=current_state,
                        audit_cycle=(
                            audit_cycle
                        ),
                        phase="phase_b",
                        cumulative_total=(
                            record
                            .phase_b_protocol_corrections
                        ),
                    )
                )

                if (
                    epoch_corrections
                    > max_protocol_repairs
                ):
                    raise (
                        AuditProtocolBudgetExhaustedError(
                            phase="phase_b",
                            corrections_used=(
                                epoch_corrections
                                - 1
                            ),
                            max_corrections=(
                                max_protocol_repairs
                            ),
                            last_error=(
                                str(exc)
                            ),
                        )
                    ) from exc

                protocol_correction_feedback = (
                    _protocol_correction_feedback(
                        exc
                    )
                )

                # Preflight rejects before every authoritative Phase B write.
                # Resume that Auditor session for the bounded correction so
                # its inspection work is retained. Invocation/protocol
                # failures have no candidate context and remain fresh.
                correction_resume_session_id = (
                    candidate_session_id
                    if isinstance(
                        exc,
                        PhaseBPreflightValidationError,
                    )
                    else None
                )

                if (
                    rejected_candidate_payload
                    is not None
                ):
                    protocol_correction_feedback += (
                        "\n\n"
                        "## Rejected candidate turn "
                        "(non-authoritative)\n"
                        + rejected_candidate_payload
                        + "\n\n"
                        "The Controller rejected the candidate "
                        "atomically before Phase B persistence. "
                        "None of its actions or candidate-only "
                        "identities became authoritative. Use the "
                        "rejected candidate only as repair context "
                        "for the fresh turn. Re-evaluate the "
                        "validator issues above and produce a new "
                        "complete candidate that satisfies the "
                        "current authoritative state and protocol. "
                        "Actions not implicated by the reported "
                        "issues may be reconstructed or re-submitted "
                        "when they remain valid; actions implicated "
                        "by an issue must be independently corrected "
                        "or omitted by the Auditor. Do not assume "
                        "that the Controller has chosen a semantic "
                        "repair for you."
                    )

                continue

            protocol_correction_feedback = None
            correction_resume_session_id = None

            if (
                terminal_grace
                and not turn.phase_complete
            ):
                raise PhaseBInteractionLimitError(
                    "Phase B exceeded its committed "
                    "non-terminal interaction limit "
                    "without an action-free "
                    "phase_complete=true terminal "
                    "grace turn: "
                    f"{max_interactions}"
                )

            intent = (
                create_phase_b_transaction_intent(
                    repository_path=(
                        repository_path
                    ),
                    task_directory=(
                        task_directory
                    ),
                    audit_cycle=(
                        audit_cycle
                    ),
                    expected_task_id=(
                        expected_task_id
                    ),
                    turn=turn,
                    preflight=(
                        preflight
                    ),
                )
            )

            reconciled = (
                reconcile_phase_b_transaction(
                    repository_path=(
                        repository_path
                    ),
                    task_directory=(
                        task_directory
                    ),
                    audit_cycle=(
                        audit_cycle
                    ),
                    expected_task_id=(
                        expected_task_id
                    ),
                    transaction_id=(
                        intent.transaction_id
                    ),
                )
            )

            if not (
                reconciled
                .transaction
                .committed
            ):
                raise (
                    PhaseBOrchestrationError(
                        "Phase B reconciliation "
                        "returned without a "
                        "committed transaction"
                    )
                )

            committed_transaction_ids.append(
                intent.transaction_id
            )

            if turn.phase_complete:
                return (
                    PhaseBOrchestrationRunResult(
                        state=current_state,
                        phase_complete_requested=(
                            True
                        ),
                        interaction_count=(
                            committed_nonterminal_count
                            + 1
                        ),
                        recovered_transaction_ids=(
                            recovered_transaction_ids
                        ),
                        committed_transaction_ids=(
                            tuple(
                                committed_transaction_ids
                            )
                        ),
                        final_turn=turn,
                    )
                )

            committed_nonterminal_count += 1
