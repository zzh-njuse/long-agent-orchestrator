"""Controller-owned registry of terminal recovery-action reachability.

Every production writer of the ``blocked`` macro state and every escalation
to ``human_required`` must carry a registered disposition: either an
admissible Controller action that changes the root-cause-bearing
authoritative artifact, an explicit external repair, an irreversible human
choice, or an intentionally terminal declaration. A label, route name, or
advisory sentence alone is not implemented recovery.

The registry is a pure projection surface:

- ``RecoveryActionContract`` freezes one action's identity, root artifact,
  disposition, postcondition, replay identity, audit artifact, and CLI
  entry point. Actions registered for later checkpoints carry
  ``available=False`` and are never advertised.
- ``TERMINAL_PRODUCER_INVENTORY`` freezes the R0 producer audit: each
  terminal writer's macro state, reason/failure facts, typed cause, root
  artifact, and registered disposition.
- ``project_recovery_actions`` answers, for the durable state alone, which
  available actions the same validator used by the command accepts. It
  performs no I/O and mutates nothing; lifecycle routing, budgets, and
  eligibility seams stay exactly where they are.

The conformance suite in ``tests/test_recovery_action_registry.py`` fails
when a terminal producer lacks a disposition or when an unavailable action
would be advertised.
"""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

from long_agent_orchestrator.autonomous_state import (
    HUMAN_REQUIRED_REASON_VALUES,
    AutonomousState,
)

SCHEMA_VERSION = 1

RecoveryActionId = Literal[
    # Existing executable Controller entry points.
    "operator-intervene",
    "fresh-audit",
    "apply-requirements",
    "revise-plan-exhausted-stage",
    "answer-pending-input",
    "submit-human-verification",
    # Registered for later reachability checkpoints; unavailable until
    # their command, validator, and tests land.
    "revise-verification-definition",
    "repair-verification-recovery-state",
    "reconcile-plan-state",
    "recover-plan",
    "repair-requirement-authority",
]

RecoveryActionDisposition = Literal[
    "executable",
    "external",
    "human",
    "terminal",
]


class RecoveryActionContract(BaseModel):
    """One frozen Controller recovery-action identity.

    ``root_artifact`` names the authoritative artifact whose change
    repairs the root cause (or the explicit protocol surface for
    non-executable dispositions). ``available=False`` marks an action
    registered for a later checkpoint: its validator still runs, but the
    projection never advertises it and no command accepts it.
    """

    model_config = ConfigDict(extra="forbid", frozen=True)

    action_id: RecoveryActionId
    summary: str = Field(min_length=1)
    disposition: RecoveryActionDisposition
    root_artifact: str = Field(min_length=1)
    postcondition: str = Field(min_length=1)
    replay_identity: str = Field(min_length=1)
    audit_artifact: str = Field(min_length=1)
    entry_point: str = Field(min_length=1)
    available: bool
    introduced_by: str = Field(min_length=1)


RECOVERY_ACTION_CONTRACTS: dict[
    RecoveryActionId,
    RecoveryActionContract,
] = {
    "operator-intervene": RecoveryActionContract(
        action_id="operator-intervene",
        summary=(
            "Open one bounded Operator Intervention epoch over the "
            "durable recovery anchor; guidance is delivery-only."
        ),
        disposition="executable",
        root_artifact=(
            "operator-interventions/INT-NNNNNN (epoch authority)"
        ),
        postcondition=(
            "State carries an active intervention id and the "
            "anchor-authorized workflow shape; no attempt is granted."
        ),
        replay_identity=(
            "OperatorInterventionIntentDocument source-state identity"
        ),
        audit_artifact="operator-interventions/INT-NNNNNN/intent.json",
        entry_point="autonomous-intervene",
        available=True,
        introduced_by="existing",
    ),
    "fresh-audit": RecoveryActionContract(
        action_id="fresh-audit",
        summary=(
            "Replace HUMAN_REQUIRED(audit_protocol_failed) with a fresh "
            "vNext Audit Cycle."
        ),
        disposition="executable",
        root_artifact="audit/cycle-NNN (fresh audit cycle)",
        postcondition=(
            "A new audit cycle is bootstrapped and the task returns to "
            "the audit continuation seam."
        ),
        replay_identity=(
            "Fresh audit cycle bootstrap under the task lock"
        ),
        audit_artifact="audit-context.json (new cycle)",
        entry_point="autonomous-fresh-audit",
        available=True,
        introduced_by="existing",
    ),
    "apply-requirements": RecoveryActionContract(
        action_id="apply-requirements",
        summary=(
            "Freeze and activate a human-supplied complete Requirement "
            "source set at HUMAN_REQUIRED(requirement_revision_required)."
        ),
        disposition="executable",
        root_artifact=(
            "requirements/REQREV-NNNNNN + requirements/active.json"
        ),
        postcondition=(
            "A new frozen revision is active, an immutable apply record "
            "exists, and the pre-escalation routing state is restored."
        ),
        replay_identity=(
            "write-once requirement-revision-apply-history record"
        ),
        audit_artifact=(
            "requirement-revision-apply-history/REQREV-NNNNNN.json"
        ),
        entry_point="autonomous-apply-requirements",
        available=True,
        introduced_by="existing",
    ),
    "revise-plan-exhausted-stage": RecoveryActionContract(
        action_id="revise-plan-exhausted-stage",
        summary=(
            "Propose a bounded human-approved PLAN revision for a stage "
            "with an exactly exhausted Development attempt budget."
        ),
        disposition="executable",
        root_artifact="docs/agent/PLAN.json (approved revision)",
        postcondition=(
            "The approved revision replaces the exhausted stage and "
            "preserves all other runtime history."
        ),
        replay_identity=(
            "immutable plan-revision-history audit record"
        ),
        audit_artifact="plan-revision-history/<sha256>.json",
        entry_point="autonomous-revise-plan",
        available=True,
        introduced_by="existing",
    ),
    "answer-pending-input": RecoveryActionContract(
        action_id="answer-pending-input",
        summary=(
            "Submit an explicit human answer to a pending stage decision "
            "or PLAN revision request."
        ),
        disposition="executable",
        root_artifact="pending-human-input.json / human-response.json",
        postcondition=(
            "The pending request is resolved by an explicit human "
            "response; fallback never resolves it."
        ),
        replay_identity="pending request_id + human-input lock",
        audit_artifact="human-resolution.json + DECISIONS.md",
        entry_point="autonomous-answer",
        available=True,
        introduced_by="existing",
    ),
    "submit-human-verification": RecoveryActionContract(
        action_id="submit-human-verification",
        summary=(
            "Submit explicit Requirement verification decisions for the "
            "pending Human Verification cycle."
        ),
        disposition="executable",
        root_artifact=(
            "audit/cycle-NNN human verification response artifacts"
        ),
        postcondition=(
            "Human evidence is persisted and Requirement State is "
            "updated; unresolved Requirements keep waiting."
        ),
        replay_identity="audit cycle + requirement verification ids",
        audit_artifact="human verification response record",
        entry_point="autonomous-verify",
        available=True,
        introduced_by="existing",
    ),
    "revise-verification-definition": RecoveryActionContract(
        action_id="revise-verification-definition",
        summary=(
            "Repair an invalid current-stage verification definition "
            "through a bounded, human-approved revision that changes "
            "only the obsolete verification boundary."
        ),
        disposition="executable",
        root_artifact=(
            "docs/agent/PLAN.json (verification_commands of one stage)"
        ),
        postcondition=(
            "The stage's verification commands pass canonical "
            "no-execution preflight; history and attempts are preserved "
            "and execution resumes at verification."
        ),
        replay_identity=(
            "immutable verification-revision audit record"
        ),
        audit_artifact="verification revision audit record",
        entry_point="autonomous-revise-verification",
        available=True,
        introduced_by="R1",
    ),
    "repair-verification-recovery-state": RecoveryActionContract(
        action_id="repair-verification-recovery-state",
        summary=(
            "Mechanically reconstruct an invalid verification recovery "
            "state from durable evidence only."
        ),
        disposition="executable",
        root_artifact="verification-recovery.json episode ledger",
        postcondition=(
            "The recovery pointer and episode agree with durable PLAN, "
            "preflight, result, attempt, and replay evidence."
        ),
        replay_identity=(
            "episode identity (task, revision, stage, attempt, digest)"
        ),
        audit_artifact="verification-recovery.json (append-only)",
        entry_point="autonomous-repair-verification-recovery",
        available=True,
        introduced_by="R2",
    ),
    "reconcile-plan-state": RecoveryActionContract(
        action_id="reconcile-plan-state",
        summary=(
            "Reconcile valid PLAN/state mirrors that disagree, deriving "
            "authority field-by-field from durable evidence."
        ),
        disposition="executable",
        root_artifact="docs/agent/PLAN.json + autonomous-state.json",
        postcondition=(
            "PLAN and state mirrors agree; conflicting credible "
            "histories require a structured human choice instead."
        ),
        replay_identity="reconciliation audit record",
        audit_artifact="plan reconciliation audit record",
        entry_point="autonomous-reconcile-plan-state",
        available=True,
        introduced_by="R3",
    ),
    "recover-plan": RecoveryActionContract(
        action_id="recover-plan",
        summary=(
            "Recover a missing, unparsable, or schema-invalid PLAN from "
            "a validated snapshot, prior revision, or bounded "
            "human-approved candidate; diagnose blocked graphs."
        ),
        disposition="executable",
        root_artifact="docs/agent/PLAN.json",
        postcondition=(
            "A valid PLAN loads with preserved runtime history, or the "
            "blocked graph routes to a named cause with a disposition."
        ),
        replay_identity="recovery audit record",
        audit_artifact="plan recovery audit record",
        entry_point="autonomous-recover-plan",
        available=True,
        introduced_by="R3",
    ),
    "repair-requirement-authority": RecoveryActionContract(
        action_id="repair-requirement-authority",
        summary=(
            "Repair a corrupt Requirement authority (pointer or frozen "
            "revision) from validated frozen evidence only."
        ),
        disposition="executable",
        root_artifact="requirements/active.json + frozen revisions",
        postcondition=(
            "A validated frozen revision is active or an explicit "
            "human choice is recorded; damaged authority stays "
            "preserved as evidence."
        ),
        replay_identity="requirement authority repair record",
        audit_artifact="requirement authority repair record",
        entry_point="autonomous-repair-requirement-authority",
        available=True,
        introduced_by="R4",
    ),
}


class TerminalProducerRecord(BaseModel):
    """One audited terminal producer and its registered disposition."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    producer: str = Field(min_length=1)
    macro_state: Literal["blocked", "human_required"]
    human_required_reason: str | None = None
    failure_kind: str | None = None
    last_stage_result: str | None = None
    typed_cause: str | None = None
    root_artifact: str = Field(min_length=1)
    disposition: RecoveryActionDisposition
    action_ids: tuple[RecoveryActionId, ...] = ()

    @property
    def key(self) -> str:
        return f"{self.macro_state}:{self.producer}"


# R0 producer audit. Every production writer of the ``blocked`` macro
# state and every escalation reason to ``human_required`` appears here
# with its durable shape, root-cause artifact, and the registered
# disposition that closes its reachability. Non-executable dispositions
# are explicit: ``external`` names an out-of-band repair the operator
# performs on the named artifact, ``human`` an irreversible human choice
# protocol, ``terminal`` an intentionally terminal declaration.
TERMINAL_PRODUCER_INVENTORY: tuple[TerminalProducerRecord, ...] = (
    # -- blocked: PLAN graph / document authority ----------------------
    TerminalProducerRecord(
        producer="autonomous_plan_runtime.prepare_next_plan_stage#plan_blocked",
        macro_state="blocked",
        failure_kind="plan_blocked",
        last_stage_result="plan_blocked",
        root_artifact="docs/agent/PLAN.json",
        disposition="executable",
        action_ids=("recover-plan",),
    ),
    TerminalProducerRecord(
        producer=(
            "autonomous_plan_runtime.prepare_next_plan_stage#plan_invalid"
        ),
        macro_state="blocked",
        failure_kind="plan_invalid",
        last_stage_result="plan_invalid",
        root_artifact="docs/agent/PLAN.json",
        disposition="executable",
        action_ids=("recover-plan",),
    ),
    TerminalProducerRecord(
        producer=(
            "autonomous_completion_audit.run_completion_audit#plan_invalid"
        ),
        macro_state="blocked",
        failure_kind="plan_invalid",
        last_stage_result="plan_invalid",
        root_artifact="docs/agent/PLAN.json",
        disposition="executable",
        action_ids=("recover-plan",),
    ),
    TerminalProducerRecord(
        producer=(
            "autonomous_completion_audit.run_completion_audit"
            "#snapshot_restore_failed"
        ),
        macro_state="blocked",
        failure_kind="plan_invalid",
        last_stage_result="plan_invalid",
        root_artifact="docs/agent/PLAN.json (runtime snapshot)",
        disposition="executable",
        action_ids=("recover-plan",),
    ),
    TerminalProducerRecord(
        producer=(
            "autonomous_completion_audit.run_completion_audit"
            "#plan_incomplete"
        ),
        macro_state="blocked",
        failure_kind="plan_incomplete",
        last_stage_result="plan_incomplete",
        root_artifact=(
            "docs/agent/PLAN.json vs autonomous-state.json progress"
        ),
        disposition="executable",
        action_ids=("reconcile-plan-state",),
    ),
    TerminalProducerRecord(
        producer=(
            "autonomous_completion_audit.run_completion_audit"
            "#invalid_completion_result"
        ),
        macro_state="blocked",
        failure_kind=None,
        last_stage_result="plan_exhausted",
        root_artifact="completion-audit stage result artifacts",
        disposition="executable",
        action_ids=("operator-intervene",),
    ),
    # -- blocked: requirement authority --------------------------------
    TerminalProducerRecord(
        producer=(
            "requirement_source_authority._blocked_authority_state"
        ),
        macro_state="blocked",
        failure_kind="requirement_revision_invalid",
        last_stage_result="requirement_revision_invalid",
        root_artifact="requirements/active.json + frozen revisions",
        disposition="executable",
        action_ids=("repair-requirement-authority",),
    ),
    TerminalProducerRecord(
        producer=(
            "autonomous_stage_execution.run#vnext_completion_barrier"
        ),
        macro_state="blocked",
        failure_kind="requirement_revision_invalid",
        last_stage_result="requirement_revision_invalid",
        root_artifact="requirements/active.json + frozen revisions",
        disposition="executable",
        action_ids=("repair-requirement-authority",),
    ),
    # -- blocked: process / environment --------------------------------
    TerminalProducerRecord(
        producer="autonomous_stage_execution.run#invocation_exception",
        macro_state="blocked",
        failure_kind="process_error",
        last_stage_result="error:process_error",
        typed_cause="autonomous_invocation:invocation_exception",
        root_artifact="task execution environment",
        disposition="external",
        action_ids=(),
    ),
    TerminalProducerRecord(
        producer="autonomous_recovery.run_recovery#failure_kind",
        macro_state="blocked",
        failure_kind=None,
        last_stage_result=None,
        root_artifact="task execution environment",
        disposition="external",
        action_ids=(),
    ),
    TerminalProducerRecord(
        producer="stage_runner.apply_stage_failure#generic_failure_kind",
        macro_state="blocked",
        failure_kind=None,
        last_stage_result=None,
        root_artifact="task execution environment",
        disposition="external",
        action_ids=(),
    ),
    # -- blocked: human-input protocol corruption ----------------------
    TerminalProducerRecord(
        producer="cli._run_autonomous_resume#waiting_input_corrupted",
        macro_state="blocked",
        failure_kind=None,
        last_stage_result=None,
        root_artifact="pending-human-input.json / human-resolution.json",
        disposition="external",
        action_ids=(),
    ),
    TerminalProducerRecord(
        producer=(
            "autonomous_graph_handlers.handle_waiting_input"
            "#waiting_input_corrupted"
        ),
        macro_state="blocked",
        failure_kind=None,
        last_stage_result=None,
        root_artifact="pending-human-input.json / human-resolution.json",
        disposition="external",
        action_ids=(),
    ),
    TerminalProducerRecord(
        producer=(
            "vnext_control_flow.resolve_requirement_verification_waiting"
            "#missing_audit_cycle"
        ),
        macro_state="blocked",
        failure_kind=None,
        last_stage_result=None,
        root_artifact="audit cycle artifacts",
        disposition="external",
        action_ids=(),
    ),
    TerminalProducerRecord(
        producer=(
            "vnext_control_flow.resolve_requirement_verification_waiting"
            "#handler_failed_closed"
        ),
        macro_state="blocked",
        failure_kind=None,
        last_stage_result=None,
        root_artifact="audit cycle artifacts",
        disposition="external",
        action_ids=(),
    ),
    # -- blocked: PLAN revision protocol --------------------------------
    TerminalProducerRecord(
        producer="plan_revision_runtime._block_invalid_request",
        macro_state="blocked",
        failure_kind="plan_revision_invalid",
        last_stage_result="plan_revision_invalid",
        root_artifact="docs/agent/PLAN_REVISION_REQUEST.json",
        disposition="external",
        action_ids=(),
    ),
    TerminalProducerRecord(
        producer="plan_revision_resolution._block_resolution",
        macro_state="blocked",
        failure_kind="plan_revision_resolution_invalid",
        last_stage_result="plan_revision_resolution_invalid",
        root_artifact=(
            "human-resolution.json + plan-revision-history"
        ),
        disposition="external",
        action_ids=(),
    ),
    # -- blocked: initial PLAN approval protocol ------------------------
    TerminalProducerRecord(
        producer=(
            "cli._run_bootstrap_planning#previous_plan_unloadable"
        ),
        macro_state="blocked",
        failure_kind="plan_bootstrap_failed",
        last_stage_result="plan_bootstrap_failed",
        root_artifact="docs/agent/PLAN.json",
        disposition="external",
        action_ids=(),
    ),
    TerminalProducerRecord(
        producer="cli._run_bootstrap_planning#planning_failed",
        macro_state="blocked",
        failure_kind="plan_bootstrap_failed",
        last_stage_result="plan_bootstrap_failed",
        root_artifact="docs/agent/PLAN.json",
        disposition="external",
        action_ids=(),
    ),
    TerminalProducerRecord(
        producer="initial_plan_approval._block_resolution",
        macro_state="blocked",
        failure_kind="initial_plan_approval_blocked",
        last_stage_result=None,
        root_artifact=(
            "initial-plan-approval-request.json + "
            "human-resolution.json"
        ),
        disposition="external",
        action_ids=(),
    ),
    TerminalProducerRecord(
        producer=(
            "initial_plan_approval"
            ".apply_initial_plan_approval_resolution#rejected"
        ),
        macro_state="blocked",
        failure_kind="initial_plan_rejected",
        last_stage_result="initial_plan_rejected",
        root_artifact=(
            "human-response.json + "
            "initial-plan-approval-request.json"
        ),
        disposition="external",
        action_ids=(),
    ),
    TerminalProducerRecord(
        producer=(
            "cli._run_autonomous_resume#initial_plan_not_approved"
        ),
        macro_state="blocked",
        failure_kind="initial_plan_not_approved",
        last_stage_result="initial_plan_not_approved",
        root_artifact=(
            "docs/agent/PLAN.json + "
            "initial-plan-approval-request.json"
        ),
        disposition="external",
        action_ids=(),
    ),
    TerminalProducerRecord(
        producer=(
            "autonomous_plan_runtime"
            ".prepare_next_plan_stage#initial_plan_not_approved"
        ),
        macro_state="blocked",
        failure_kind="initial_plan_not_approved",
        last_stage_result="initial_plan_not_approved",
        root_artifact="docs/agent/PLAN.json",
        disposition="external",
        action_ids=(),
    ),
    TerminalProducerRecord(
        producer=(
            "autonomous_plan_runtime"
            ".apply_plan_progress#unapproved_bootstrap"
        ),
        macro_state="blocked",
        failure_kind="initial_plan_not_approved",
        last_stage_result="unapproved_bootstrap",
        root_artifact="docs/agent/PLAN.json",
        disposition="external",
        action_ids=(),
    ),
    # -- human_required: the eight escalation reasons -------------------
    TerminalProducerRecord(
        producer="task_audit_completion_runtime#repair_limit_reached",
        macro_state="human_required",
        human_required_reason="repair_limit_reached",
        root_artifact="audit repair budget authority",
        disposition="executable",
        action_ids=("operator-intervene",),
    ),
    TerminalProducerRecord(
        producer="task_audit_completion_runtime#audit_protocol_failed",
        macro_state="human_required",
        human_required_reason="audit_protocol_failed",
        root_artifact="audit protocol execution",
        disposition="executable",
        action_ids=("operator-intervene", "fresh-audit"),
    ),
    TerminalProducerRecord(
        producer=(
            "task_audit_completion_runtime"
            "#verification_environment_unavailable"
        ),
        macro_state="human_required",
        human_required_reason="verification_environment_unavailable",
        root_artifact="verification environment (outside the repo)",
        disposition="external",
        action_ids=(),
    ),
    TerminalProducerRecord(
        producer=(
            "autonomous_plan_runtime#verification_infrastructure_unresolved"
        ),
        macro_state="human_required",
        human_required_reason="verification_infrastructure_unresolved",
        root_artifact=(
            "docs/agent/PLAN.json verification definition"
        ),
        disposition="executable",
        action_ids=("revise-verification-definition",),
    ),
    TerminalProducerRecord(
        producer=(
            "autonomous_plan_runtime/autonomous_development_stage"
            "#verification_recovery_state_invalid"
        ),
        macro_state="human_required",
        human_required_reason="verification_recovery_state_invalid",
        root_artifact="verification-recovery.json episode ledger",
        disposition="executable",
        action_ids=("repair-verification-recovery-state",),
    ),
    TerminalProducerRecord(
        producer=(
            "requirement_source_authority#requirement_revision_required"
        ),
        macro_state="human_required",
        human_required_reason="requirement_revision_required",
        root_artifact="requirements/ source set",
        disposition="executable",
        action_ids=("apply-requirements",),
    ),
    TerminalProducerRecord(
        producer="(reserved; no production writer)",
        macro_state="human_required",
        human_required_reason="human_decision_required",
        root_artifact="(none: reserved reason)",
        disposition="terminal",
        action_ids=(),
    ),
    TerminalProducerRecord(
        producer="stage_attempt_budget#stage_attempt_exhausted",
        macro_state="human_required",
        human_required_reason="development_blocked",
        typed_cause=(
            "stage_attempt_budget:stage_attempt_exhausted"
        ),
        root_artifact="docs/agent/PLAN.json (exhausted stage)",
        disposition="executable",
        action_ids=("revise-plan-exhausted-stage",),
    ),
    TerminalProducerRecord(
        producer=(
            "autonomous_plan_runtime#development_blocked"
            "_diagnosis_exhausted"
        ),
        macro_state="human_required",
        human_required_reason="development_blocked",
        typed_cause=(
            "verification_failure_diagnosis:diagnosis_exhausted"
        ),
        root_artifact=(
            "verification-failure-diagnoses.json"
        ),
        disposition="executable",
        action_ids=("revise-plan-exhausted-stage",),
    ),
    TerminalProducerRecord(
        producer=(
            "autonomous_plan_runtime#development_blocked"
            "_diagnosis_history_invalid"
        ),
        macro_state="human_required",
        human_required_reason="development_blocked",
        typed_cause=(
            "verification_failure_diagnosis:diagnosis_history_invalid"
        ),
        root_artifact="verification-failure-diagnoses.json",
        disposition="executable",
        action_ids=("revise-plan-exhausted-stage",),
    ),
    TerminalProducerRecord(
        producer=(
            "task_audit_completion_runtime#development_blocked"
            "_repair_planning_protocol_invalid"
        ),
        macro_state="human_required",
        human_required_reason="development_blocked",
        typed_cause=(
            "repair_planning:repair_planning_protocol_invalid"
        ),
        root_artifact="repair planning invocation",
        disposition="executable",
        action_ids=("operator-intervene",),
    ),
)


class RecoveryActionEligibility(BaseModel):
    """One action's state-level candidate answer (a hint, not proof)."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    action_id: RecoveryActionId
    candidate: bool
    rejection_reasons: tuple[str, ...] = ()


class RecoveryActionProjection(BaseModel):
    """Pure state-only CANDIDATE projection of recovery actions.

    F1 correction: this projection reads state fields alone. It is a
    candidate hint for fast narrowing — it is never an admissibility
    proof, because the commands additionally validate PLAN, artifacts,
    and task context. Admissibility is answered only by the full
    artifact-aware validator in ``recovery_action_eligibility``.
    """

    model_config = ConfigDict(extra="forbid", frozen=True)

    macro_state: str
    human_required_reason: str | None = None
    failure_kind: str | None = None
    typed_cause: str | None = None
    candidate_actions: tuple[RecoveryActionId, ...] = ()
    candidate_rejections: tuple[RecoveryActionEligibility, ...] = ()
    registered_unavailable: tuple[RecoveryActionId, ...] = ()


def _typed_cause(state: AutonomousState) -> str | None:
    provenance = state.failure_signal_provenance
    if provenance is None:
        return None
    return (
        f"{provenance.producer_domain}:{provenance.cause}"
    )


def _human_required_gate(
    state: AutonomousState,
    reason: str,
) -> tuple[bool, tuple[str, ...]]:
    if state.status != "human_required":
        return (
            False,
            (
                f"requires status='human_required', "
                f"got {state.status!r}",
            ),
        )
    if state.human_required_reason != reason:
        return (
            False,
            (
                f"requires human_required_reason={reason!r}, "
                f"got {state.human_required_reason!r}",
            ),
        )
    return True, ()


def _evaluate_action(
    action_id: RecoveryActionId,
    state: AutonomousState,
) -> tuple[bool, tuple[str, ...]]:
    """Pure state-level candidate gate (necessary, never sufficient).

    The command re-checks these exact state facts before any durable
    change and adds its I/O-bound checks (locks, artifacts, PLAN
    loading) on top; only the deep validator in
    ``recovery_action_eligibility`` answers admissibility. An
    unavailable action is never a candidate.
    """

    contract = RECOVERY_ACTION_CONTRACTS[action_id]
    if not contract.available:
        return (
            False,
            (
                f"action is registered for checkpoint "
                f"{contract.introduced_by} and not yet available",
            ),
        )

    if action_id == "operator-intervene":
        if state.status == "completed":
            return (
                False,
                ("intervention cannot be activated on a completed task",),
            )
        if state.status == "running":
            return (
                False,
                (
                    "a live running task must be proven stale under the "
                    "task lock before intervention",
                ),
            )
        return True, ()

    if action_id == "fresh-audit":
        return _human_required_gate(
            state,
            "audit_protocol_failed",
        )

    if action_id == "apply-requirements":
        return _human_required_gate(
            state,
            "requirement_revision_required",
        )

    if action_id == "revise-plan-exhausted-stage":
        gate, reasons = _human_required_gate(
            state,
            "development_blocked",
        )
        if not gate:
            return gate, reasons
        # Provenance-aware advertisement (R5): only a producer proving
        # the current stage's exactly-exhausted lifetime attempts may
        # advertise the exhausted-stage revision. The command's deep
        # validator re-proves the same boundary from PLAN.json before
        # entry, so a legacy escalation without provenance simply is
        # not advertised here (fail closed).
        provenance = state.failure_signal_provenance
        if provenance is None:
            return (
                False,
                (
                    "the development_blocked escalation carries no "
                    "typed provenance; an exactly-exhausted current "
                    "stage cannot be proven from state alone",
                ),
            )
        if (
            provenance.stage_id is None
            or provenance.attempts_used is None
            or provenance.max_attempts is None
        ):
            return (
                False,
                (
                    "provenance "
                    f"{provenance.producer_domain}:"
                    f"{provenance.cause} carries no stage attempt "
                    "facts; an exactly-exhausted current stage cannot "
                    "be proven",
                ),
            )
        if (
            state.current_plan_stage_id is not None
            and state.current_plan_stage_id
            != provenance.stage_id
        ):
            return (
                False,
                (
                    f"provenance stage {provenance.stage_id} is not "
                    "the current stage "
                    f"{state.current_plan_stage_id}",
                ),
            )
        if provenance.attempts_used != provenance.max_attempts:
            return (
                False,
                (
                    f"provenance reports {provenance.attempts_used}/"
                    f"{provenance.max_attempts} attempts; only an "
                    "exactly-exhausted stage may enter the "
                    "exhausted-stage revision",
                ),
            )
        return True, ()

    if action_id == "answer-pending-input":
        if state.status != "waiting_input":
            return (
                False,
                (
                    f"requires status='waiting_input', "
                    f"got {state.status!r}",
                ),
            )
        if state.pending_input_type not in (
            "stage_decision",
            "plan_revision",
        ):
            return (
                False,
                (
                    "no answerable pending request "
                    f"(pending_input_type={state.pending_input_type!r})",
                ),
            )
        return True, ()

    if action_id == "submit-human-verification":
        if state.status != "waiting_input":
            return (
                False,
                (
                    f"requires status='waiting_input', "
                    f"got {state.status!r}",
                ),
            )
        if state.pending_input_type != "requirement_verification":
            return (
                False,
                (
                    "requires pending_input_type="
                    "'requirement_verification', got "
                    f"{state.pending_input_type!r}",
                ),
            )
        return True, ()

    if action_id == "revise-verification-definition":
        return _human_required_gate(
            state,
            "verification_infrastructure_unresolved",
        )

    if action_id == "repair-verification-recovery-state":
        return _human_required_gate(
            state,
            "verification_recovery_state_invalid",
        )

    if action_id in ("reconcile-plan-state", "recover-plan"):
        if state.status != "blocked":
            return (
                False,
                (
                    f"requires status='blocked', "
                    f"got {state.status!r}",
                ),
            )
        return True, ()

    if action_id == "repair-requirement-authority":
        if state.status != "blocked":
            return (
                False,
                (
                    f"requires status='blocked', "
                    f"got {state.status!r}",
                ),
            )
        if state.failure_kind != "requirement_revision_invalid":
            return (
                False,
                (
                    "requires failure_kind="
                    "'requirement_revision_invalid', "
                    f"got {state.failure_kind!r}",
                ),
            )
        return True, ()

    raise ValueError(
        f"no eligibility validator registered for {action_id!r}"
    )


def project_recovery_actions(
    state: AutonomousState,
) -> RecoveryActionProjection:
    """Project state-level CANDIDATE actions for this durable state.

    Pure and read-only: the projection reads only ``state`` fields,
    never performs I/O, and never lists an unavailable action. F1
    correction: its answers are candidates, not admissibility —
    commands additionally validate PLAN, artifacts, and task context.
    The full artifact-aware admissibility answer is
    ``recovery_action_eligibility.evaluate_recovery_actions_deep``,
    which status and command entry points both consume.
    """

    candidates: list[RecoveryActionId] = []
    rejections: list[RecoveryActionEligibility] = []
    unavailable: list[RecoveryActionId] = []

    provenance = state.failure_signal_provenance
    typed_cause = (
        None
        if provenance is None
        else f"{provenance.producer_domain}:{provenance.cause}"
    )

    for action_id, contract in (
        RECOVERY_ACTION_CONTRACTS.items()
    ):
        accepted, reasons = _evaluate_action(
            action_id,
            state,
        )
        if accepted:
            candidates.append(action_id)
            continue
        if not contract.available:
            unavailable.append(action_id)
            continue
        rejections.append(
            RecoveryActionEligibility(
                action_id=action_id,
                candidate=False,
                rejection_reasons=reasons,
            )
        )

    return RecoveryActionProjection(
        macro_state=state.status,
        human_required_reason=state.human_required_reason,
        failure_kind=state.failure_kind,
        typed_cause=typed_cause,
        candidate_actions=tuple(candidates),
        candidate_rejections=tuple(rejections),
        registered_unavailable=tuple(unavailable),
    )


def inventory_records_for_reason(
    reason: str,
) -> tuple[TerminalProducerRecord, ...]:
    """Return every audited producer escalating one human reason."""

    return tuple(
        record
        for record in TERMINAL_PRODUCER_INVENTORY
        if record.human_required_reason == reason
    )


def human_required_reasons_with_inventory() -> frozenset[str]:
    """Every escalation reason that has at least one audited producer."""

    return frozenset(
        record.human_required_reason
        for record in TERMINAL_PRODUCER_INVENTORY
        if record.human_required_reason is not None
    )


__all__ = [
    "RECOVERY_ACTION_CONTRACTS",
    "TERMINAL_PRODUCER_INVENTORY",
    "RecoveryActionContract",
    "RecoveryActionDisposition",
    "RecoveryActionEligibility",
    "RecoveryActionId",
    "RecoveryActionProjection",
    "TerminalProducerRecord",
    "human_required_reasons_with_inventory",
    "inventory_records_for_reason",
    "project_recovery_actions",
]


# Import-order safety: assert the inventory covers every frozen
# escalation reason at import time so a registry that silently drops a
# reason cannot load.
_UNCOVERED = (
    HUMAN_REQUIRED_REASON_VALUES
    - human_required_reasons_with_inventory()
)
if _UNCOVERED:
    raise RuntimeError(
        "terminal producer inventory does not cover "
        f"human_required reasons: {sorted(_UNCOVERED)}"
    )
