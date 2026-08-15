"""Resume-aware vNext Task Auditor runtime coordinator.

This layer connects the already-implemented Task Auditor services without
granting task-completion authority.

The surrounding autonomous Controller lock must remain held across ``run()``.

Recovery checkpoints are existing durable artifacts:

    audit-plan.json
    Phase B PBTXN journal
    audit-result.json

No separate orchestration checkpoint file is introduced.

Recovery order:

    existing audit-result.json
        -> Verified Gate only

    no audit-result.json
        + no audit-plan.json
        -> Phase A

    audit-plan.json exists
        + latest committed PBTXN is terminal
        -> reconstruct terminal Phase B result
        -> Final Verdict

    otherwise
        -> Phase B orchestration
        -> Final Verdict

    finally
        -> Verified Gate

A committed terminal PBTXN is therefore a durable cross-process checkpoint.
An incomplete terminal PBTXN remains owned by PhaseBOrchestrationService,
which reconciles it before any new Auditor invocation.

This coordinator does not emit TASK_COMPLETE or mutate completion status.
"""

from __future__ import annotations

from dataclasses import dataclass

from long_agent_orchestrator.audit_cycle_resolution import (
    AuditCycleResolution,
    resolve_vnext_audit_cycle,
)
from long_agent_orchestrator.audit_plan import (
    audit_plan_path,
    load_audit_plan,
)
from long_agent_orchestrator.audit_protocol_budget import (
    DEFAULT_MAX_AUDIT_RESULT_PROTOCOL_REPAIRS,
    DEFAULT_MAX_PHASE_A_PROTOCOL_REPAIRS,
    DEFAULT_MAX_PHASE_B_PROTOCOL_REPAIRS,
    AuditProtocolBudgetExhaustedError,
    record_audit_result_protocol_correction,
    record_phase_a_protocol_correction,
)
from long_agent_orchestrator.audit_result import (
    AuditResultSchemaError,
    AuditResultValidationError,
)
from long_agent_orchestrator.audit_result_persistence import (
    audit_result_path,
)
from long_agent_orchestrator.autonomous_runtime import (
    AutonomousInvocationContext,
)
from long_agent_orchestrator.autonomous_state import (
    AutonomousState,
)
from long_agent_orchestrator.operator_intervention_epoch_budget import (
    protocol_correction_usage_in_epoch,
)
from long_agent_orchestrator.phase_a_planning_service import (
    PhaseAPlanningProtocolError,
    PhaseAPlanningService,
    reset_phase_a_workspace,
)
from long_agent_orchestrator.phase_b_audit_context import (
    build_phase_b_audit_context,
)
from long_agent_orchestrator.phase_b_final_verdict_service import (
    PhaseBFinalVerdictProtocolError,
    PhaseBFinalVerdictService,
)
from long_agent_orchestrator.phase_b_orchestration_service import (
    PhaseBOrchestrationRunResult,
    PhaseBOrchestrationService,
)
from long_agent_orchestrator.phase_b_transaction import (
    PhaseBTransactionState,
    list_phase_b_transactions,
)
from long_agent_orchestrator.verified_gate import (
    VerifiedGateDecision,
    evaluate_verified_gate,
)


class TaskAuditCoordinatorError(
    RuntimeError
):
    """Base error for vNext Task Auditor runtime coordination."""


class TaskAuditCoordinatorCheckpointError(
    TaskAuditCoordinatorError
):
    """Durable Task Audit checkpoints are internally inconsistent."""


@dataclass(
    frozen=True,
    slots=True,
)
class TaskAuditCoordinatorRunResult:
    """One resume-aware Task Auditor coordinator result."""

    state: AutonomousState

    cycle_resolution: (
        AuditCycleResolution
    )

    gate_decision: (
        VerifiedGateDecision
        | None
    )

    phase_a_ran: bool

    phase_b_ran: bool

    final_verdict_ran: bool

    recovered_terminal_transaction_id: (
        str
        | None
    )

    @property
    def is_legacy(
        self,
    ) -> bool:
        return (
            self.cycle_resolution
            .mode
            == "legacy"
        )


def _committed_terminal_transaction(
    transactions: tuple[
        PhaseBTransactionState,
        ...
    ],
) -> (
    PhaseBTransactionState
    | None
):
    """Return the sole valid committed terminal Phase B checkpoint."""

    terminals = tuple(
        transaction
        for transaction in (
            transactions
        )
        if (
            transaction.committed
            and transaction
            .intent
            .candidate_turn
            .phase_complete
        )
    )

    if len(
        terminals
    ) > 1:
        raise TaskAuditCoordinatorCheckpointError(
            "multiple committed terminal "
            "Phase B transactions exist"
        )

    if not terminals:
        return None

    terminal = terminals[
        0
    ]

    if (
        not transactions
        or transactions[
            -1
        ]
        is not terminal
    ):
        raise TaskAuditCoordinatorCheckpointError(
            "committed terminal Phase B "
            "transaction is not the final "
            "transaction journal entry"
        )

    return terminal


def _protocol_correction_feedback(
    exc: BaseException,
) -> str:
    """Render structured Controller protocol errors for one correction.

    Validation errors carry structured issues; the feedback renders them
    mechanically so a correction attempt addresses exactly the rejection.
    Canonicalizer and validator rejections reach this coordinator directly,
    so the exception itself is inspected before any chained cause.
    """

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

            requirement_id = getattr(
                issue,
                "requirement_id",
                None,
            )

            if requirement_id:
                line += (
                    f"; requirement: {requirement_id}"
                )

            for attribute in (
                "artifact_id",
                "clauses",
                "check_number",
                "field_name",
                "expected",
                "actual",
                "detail",
            ):
                value = getattr(
                    issue,
                    attribute,
                    None,
                )

                if value:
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
)
class TaskAuditCoordinator:
    """Coordinate the vNext Task Auditor data path with durable recovery."""

    runtime: (
        AutonomousInvocationContext
    )

    phase_a: (
        PhaseAPlanningService
    )

    phase_b: (
        PhaseBOrchestrationService
    )

    final_verdict: (
        PhaseBFinalVerdictService
    )

    # Finite per-Audit-Cycle Auditor protocol correction budgets. These are
    # independent from Development repair rounds, Development retry, API
    # retry, and execution recovery (docs/audit-repair-loop.md §39).
    max_phase_a_protocol_repairs: int = (
        DEFAULT_MAX_PHASE_A_PROTOCOL_REPAIRS
    )

    max_phase_b_protocol_repairs: int = (
        DEFAULT_MAX_PHASE_B_PROTOCOL_REPAIRS
    )

    max_audit_result_protocol_repairs: int = (
        DEFAULT_MAX_AUDIT_RESULT_PROTOCOL_REPAIRS
    )

    def run(
        self,
        *,
        state: AutonomousState,
        model_max_turns: int,
        phase_b_max_interactions: int,
    ) -> TaskAuditCoordinatorRunResult:
        """Run or resume Task Audit through the Verified Gate.

        This function does not grant task completion.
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
                phase_b_max_interactions,
                bool,
            )
            or not isinstance(
                phase_b_max_interactions,
                int,
            )
            or phase_b_max_interactions <= 0
        ):
            raise ValueError(
                "phase_b_max_interactions "
                "must be a positive integer"
            )

        if (
            isinstance(
                self.max_phase_a_protocol_repairs,
                bool,
            )
            or not isinstance(
                self.max_phase_a_protocol_repairs,
                int,
            )
            or self.max_phase_a_protocol_repairs < 0
        ):
            raise ValueError(
                "max_phase_a_protocol_repairs must "
                "be a non-negative integer"
            )

        if (
            isinstance(
                self.max_phase_b_protocol_repairs,
                bool,
            )
            or not isinstance(
                self.max_phase_b_protocol_repairs,
                int,
            )
            or self.max_phase_b_protocol_repairs < 0
        ):
            raise ValueError(
                "max_phase_b_protocol_repairs must "
                "be a non-negative integer"
            )

        if (
            isinstance(
                self.max_audit_result_protocol_repairs,
                bool,
            )
            or not isinstance(
                self.max_audit_result_protocol_repairs,
                int,
            )
            or self.max_audit_result_protocol_repairs < 0
        ):
            raise ValueError(
                "max_audit_result_protocol_repairs "
                "must be a non-negative integer"
            )

        task_directory = (
            self.runtime
            .task_directory
        )

        repository_path = (
            self.runtime
            .repository_path
        )

        resolution = (
            resolve_vnext_audit_cycle(
                repository_path=(
                    repository_path
                ),
                task_directory=(
                    task_directory
                ),
            )
        )

        if not resolution.is_vnext:
            return (
                TaskAuditCoordinatorRunResult(
                    state=state,
                    cycle_resolution=(
                        resolution
                    ),
                    gate_decision=None,
                    phase_a_ran=False,
                    phase_b_ran=False,
                    final_verdict_ran=False,
                    recovered_terminal_transaction_id=None,
                )
            )

        audit_cycle = (
            resolution.audit_cycle
        )

        if audit_cycle is None:
            raise TaskAuditCoordinatorCheckpointError(
                "vNext Audit Cycle resolution "
                "did not provide audit_cycle"
            )

        current_state = state

        phase_a_ran = False
        phase_b_ran = False
        final_verdict_ran = False

        recovered_terminal_transaction_id: (
            str
            | None
        ) = None

        result_path = (
            audit_result_path(
                task_directory,
                audit_cycle=(
                    audit_cycle
                ),
            )
        )

        if result_path.exists():
            gate = (
                evaluate_verified_gate(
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
                        current_state
                        .task_id
                    ),
                )
            )

            return (
                TaskAuditCoordinatorRunResult(
                    state=current_state,
                    cycle_resolution=(
                        resolution
                    ),
                    gate_decision=gate,
                    phase_a_ran=False,
                    phase_b_ran=False,
                    final_verdict_ran=False,
                    recovered_terminal_transaction_id=None,
                )
            )

        plan_path = (
            audit_plan_path(
                task_directory,
                audit_cycle,
            )
        )

        if not plan_path.exists():
            transactions_before_plan = (
                list_phase_b_transactions(
                    task_directory=(
                        task_directory
                    ),
                    audit_cycle=(
                        audit_cycle
                    ),
                    expected_task_id=(
                        current_state
                        .task_id
                    ),
                )
            )

            if transactions_before_plan:
                raise (
                    TaskAuditCoordinatorCheckpointError(
                        "Phase B transaction journal "
                        "exists before audit-plan.json"
                    )
                )

            phase_a_feedback: str | None = None

            while True:
                try:
                    phase_a_result = (
                        self.phase_a.run(
                            state=(
                                current_state
                            ),
                            audit_cycle=(
                                audit_cycle
                            ),
                            max_turns=(
                                model_max_turns
                            ),
                            protocol_correction_feedback=(
                                phase_a_feedback
                            ),
                        )
                    )
                except (
                    PhaseAPlanningProtocolError
                ) as exc:
                    # One durable protocol correction consumed. Protocol
                    # retries never consume a Development repair round.
                    record = (
                        record_phase_a_protocol_correction(
                            task_directory,
                            audit_cycle=(
                                audit_cycle
                            ),
                            expected_task_id=(
                                current_state
                                .task_id
                            ),
                        )
                    )

                    phase_a_epoch_corrections = (
                        protocol_correction_usage_in_epoch(
                            task_directory=task_directory,
                            state=current_state,
                            audit_cycle=audit_cycle,
                            phase="phase_a",
                            cumulative_total=(
                                record
                                .phase_a_protocol_corrections
                            ),
                        )
                    )

                    if (
                        phase_a_epoch_corrections
                        > self
                        .max_phase_a_protocol_repairs
                    ):
                        raise (
                            AuditProtocolBudgetExhaustedError(
                                phase="phase_a",
                                corrections_used=(
                                    phase_a_epoch_corrections
                                    - 1
                                ),
                                max_corrections=(
                                    self
                                    .max_phase_a_protocol_repairs
                                ),
                                last_error=(
                                    str(exc)
                                ),
                            )
                        ) from exc

                    reset_phase_a_workspace(
                        task_directory,
                        audit_cycle,
                    )

                    phase_a_feedback = (
                        _protocol_correction_feedback(
                            exc
                        )
                    )

                    continue

                break

            current_state = (
                phase_a_result.state
            )

            phase_a_ran = True

        else:
            load_audit_plan(
                task_directory=(
                    task_directory
                ),
                audit_cycle=(
                    audit_cycle
                ),
                expected_task_id=(
                    current_state
                    .task_id
                ),
            )

        transactions = (
            list_phase_b_transactions(
                task_directory=(
                    task_directory
                ),
                audit_cycle=(
                    audit_cycle
                ),
                expected_task_id=(
                    current_state
                    .task_id
                ),
            )
        )

        terminal_transaction = (
            _committed_terminal_transaction(
                transactions
            )
        )

        if (
            terminal_transaction
            is not None
        ):
            terminal_context = (
                build_phase_b_audit_context(
                    repository_path=(
                        repository_path
                    ),
                    task_directory=(
                        task_directory
                    ),
                    audit_cycle=audit_cycle,
                    expected_task_id=(
                        current_state.task_id
                    ),
                )
            )

            if (
                terminal_context
                .outstanding_check_ids
            ):
                raise (
                    TaskAuditCoordinatorCheckpointError(
                        "committed terminal Phase B "
                        "checkpoint no longer satisfies "
                        "terminal completeness; "
                        "outstanding="
                        + ",".join(
                            terminal_context
                            .outstanding_check_ids
                        )
                    )
                )

            recovered_terminal_transaction_id = (
                terminal_transaction
                .intent
                .transaction_id
            )

            orchestration = (
                PhaseBOrchestrationRunResult(
                    state=current_state,
                    phase_complete_requested=True,
                    interaction_count=0,
                    recovered_transaction_ids=(),
                    committed_transaction_ids=(
                        (
                            recovered_terminal_transaction_id,
                        )
                    ),
                    final_turn=(
                        terminal_transaction
                        .intent
                        .candidate_turn
                    ),
                )
            )

        else:
            orchestration = (
                self.phase_b.run(
                    state=current_state,
                    audit_cycle=(
                        audit_cycle
                    ),
                    model_max_turns=(
                        model_max_turns
                    ),
                    max_interactions=(
                        phase_b_max_interactions
                    ),
                    max_protocol_repairs=(
                        self.max_phase_b_protocol_repairs
                    ),
                )
            )

            current_state = (
                orchestration.state
            )

            phase_b_ran = True

        if (
            not orchestration
            .phase_complete_requested
            or not orchestration
            .final_turn
            .phase_complete
        ):
            raise TaskAuditCoordinatorCheckpointError(
                "Phase B orchestration returned "
                "without a terminal Phase B turn"
            )

        verdict_feedback: str | None = None

        while True:
            try:
                final_result = (
                    self.final_verdict.run(
                        orchestration=(
                            orchestration
                        ),
                        audit_cycle=(
                            audit_cycle
                        ),
                        max_turns=(
                            model_max_turns
                        ),
                        protocol_correction_feedback=(
                            verdict_feedback
                        ),
                    )
                )
            except (
                PhaseBFinalVerdictProtocolError,
                AuditResultSchemaError,
                AuditResultValidationError,
            ) as exc:
                # One durable protocol correction consumed. Protocol
                # retries never consume a Development repair round.
                record = (
                    record_audit_result_protocol_correction(
                        task_directory,
                        audit_cycle=(
                            audit_cycle
                        ),
                        expected_task_id=(
                            current_state
                            .task_id
                        ),
                    )
                )

                audit_result_epoch_corrections = (
                    protocol_correction_usage_in_epoch(
                        task_directory=task_directory,
                        state=current_state,
                        audit_cycle=audit_cycle,
                        phase="audit_result",
                        cumulative_total=(
                            record
                            .audit_result_protocol_corrections
                        ),
                    )
                )

                if (
                    audit_result_epoch_corrections
                    > self
                    .max_audit_result_protocol_repairs
                ):
                    raise (
                        AuditProtocolBudgetExhaustedError(
                            phase="audit_result",
                            corrections_used=(
                                audit_result_epoch_corrections
                                - 1
                            ),
                            max_corrections=(
                                self
                                .max_audit_result_protocol_repairs
                            ),
                            last_error=(
                                str(exc)
                            ),
                        )
                    ) from exc

                verdict_feedback = (
                    _protocol_correction_feedback(
                        exc
                    )
                )

                continue

            break

        current_state = (
            final_result.state
        )

        final_verdict_ran = True

        gate = (
            evaluate_verified_gate(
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
                    current_state
                    .task_id
                ),
            )
        )

        return (
            TaskAuditCoordinatorRunResult(
                state=current_state,
                cycle_resolution=(
                    resolution
                ),
                gate_decision=gate,
                phase_a_ran=(
                    phase_a_ran
                ),
                phase_b_ran=(
                    phase_b_ran
                ),
                final_verdict_ran=(
                    final_verdict_ran
                ),
                recovered_terminal_transaction_id=(
                    recovered_terminal_transaction_id
                ),
            )
        )
