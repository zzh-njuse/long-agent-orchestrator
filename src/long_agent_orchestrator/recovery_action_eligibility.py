"""Full artifact-aware eligibility for Controller recovery actions.

F1 of the post-review correction: the state-only projection in
``recovery_action_registry.project_recovery_actions`` is a candidate
hint, never an admissibility proof. This module is the single full,
read-only validator that both ``autonomous-status`` and every command
entry point consult: it performs the repository/task-context and
artifact checks the commands themselves perform — the exact same
underlying validators — so an action advertised here is an action the
command accepts, and an action the command would reject is reported
with its rejection reason.

The validator never mutates anything and never grants authority: it
delegates to each action's existing deep validator (verification
revision eligibility, recovery-state diagnosis, PLAN health, Operator
Intervention anchor resolution, Requirement-apply preconditions,
pending-input artifacts). Unreadable or contradictory artifacts make
the action inadmissible — fail closed, with the reason.
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

from long_agent_orchestrator.autonomous_state import (
    AutonomousState,
)
from long_agent_orchestrator.plan_recovery import (
    plan_health,
)
from long_agent_orchestrator.recovery_action_registry import (
    RECOVERY_ACTION_CONTRACTS,
    RecoveryActionId,
)
from long_agent_orchestrator.recovery_action_registry import (
    _evaluate_action as _state_candidate_gate,
)


@dataclass(frozen=True, slots=True)
class ActionAdmissibility:
    """One action's full admissibility answer."""

    action_id: RecoveryActionId
    admissible: bool
    rejection_reasons: tuple[str, ...]


@dataclass(frozen=True, slots=True)
class DeepEligibilityProjection:
    """Full artifact-aware admissibility for one durable state."""

    actions: tuple[ActionAdmissibility, ...]

    @property
    def admissible_actions(self) -> tuple[RecoveryActionId, ...]:
        return tuple(
            item.action_id
            for item in self.actions
            if item.admissible
        )

    def rejection_reasons(
        self,
        action_id: RecoveryActionId,
    ) -> tuple[str, ...]:
        for item in self.actions:
            if item.action_id == action_id:
                return item.rejection_reasons
        return ()


def _revision_action_admissibility(
    *,
    state: AutonomousState,
    task_directory: Path,
    repository_path: Path,
) -> ActionAdmissibility:
    """revise-verification-definition: the R1 deep validator."""

    from long_agent_orchestrator.verification_revision import (
        verification_revision_eligibility,
    )

    try:
        result = verification_revision_eligibility(
            state=state,
            task_directory=task_directory,
            repository_path=repository_path,
        )
    except Exception as exc:
        return ActionAdmissibility(
            action_id="revise-verification-definition",
            admissible=False,
            rejection_reasons=(
                f"deep validation failed closed: {exc}",
            ),
        )
    from long_agent_orchestrator.verification_revision import (
        VerificationRevisionContext,
    )

    if isinstance(result, VerificationRevisionContext):
        return ActionAdmissibility(
            action_id="revise-verification-definition",
            admissible=True,
            rejection_reasons=(),
        )
    # Incident door: a journaled verification-revision transaction
    # whose progress is not proven keeps the action executable even
    # when the macro escalation was already cleared — a converged
    # journal marker alone never suppresses the progress proof, and
    # replay heals the transaction without re-running the durably
    # bound verification.
    from long_agent_orchestrator.verification_revision import (
        unhealed_verification_revision_transaction,
    )

    try:
        unhealed = (
            unhealed_verification_revision_transaction(
                state=state,
                task_directory=task_directory,
                repository_path=repository_path,
            )
        )
    except Exception as exc:
        return ActionAdmissibility(
            action_id="revise-verification-definition",
            admissible=False,
            rejection_reasons=(
                *result,
                f"unhealed-transaction probe failed closed: {exc}",
            ),
        )
    if unhealed is not None:
        return ActionAdmissibility(
            action_id="revise-verification-definition",
            admissible=True,
            rejection_reasons=(),
        )
    return ActionAdmissibility(
        action_id="revise-verification-definition",
        admissible=False,
        rejection_reasons=tuple(result),
    )


def _recovery_repair_admissibility(
    *,
    state: AutonomousState,
    task_directory: Path,
    repository_path: Path,
) -> ActionAdmissibility:
    """repair-verification-recovery-state: the R2 diagnosis gate."""

    from long_agent_orchestrator.verification_recovery_reconstruction import (
        RecoveryDiagnosisResult,
        diagnose_verification_recovery_state,
    )

    if (
        state.status != "human_required"
        or state.human_required_reason
        != "verification_recovery_state_invalid"
    ):
        return ActionAdmissibility(
            action_id="repair-verification-recovery-state",
            admissible=False,
            rejection_reasons=(
                "requires HUMAN_REQUIRED("
                "verification_recovery_state_invalid), got "
                f"status={state.status!r}, reason="
                f"{state.human_required_reason!r}",
            ),
        )
    try:
        diagnosis = diagnose_verification_recovery_state(
            state=state,
            task_directory=task_directory,
            repository_path=repository_path,
        )
    except Exception as exc:
        return ActionAdmissibility(
            action_id="repair-verification-recovery-state",
            admissible=False,
            rejection_reasons=(
                f"recovery-state diagnosis failed closed: {exc}",
            ),
        )
    if isinstance(diagnosis, RecoveryDiagnosisResult):
        return ActionAdmissibility(
            action_id="repair-verification-recovery-state",
            admissible=True,
            rejection_reasons=(),
        )
    return ActionAdmissibility(
        action_id="repair-verification-recovery-state",
        admissible=False,
        rejection_reasons=tuple(diagnosis),
    )


def _plan_operation_admissibility(
    *,
    action_id: RecoveryActionId,
    state: AutonomousState,
    task_directory: Path,
    repository_path: Path,
) -> ActionAdmissibility:
    """reconcile-plan-state / recover-plan split by actual PLAN health."""

    if state.status != "blocked":
        return ActionAdmissibility(
            action_id=action_id,
            admissible=False,
            rejection_reasons=(
                f"requires status='blocked', got {state.status!r}",
            ),
        )

    try:
        health, _plan, reason = plan_health(
            repository_path,
            expected_task_id=state.task_id,
        )
    except Exception as exc:
        return ActionAdmissibility(
            action_id=action_id,
            admissible=False,
            rejection_reasons=(
                f"PLAN health cannot be determined: {exc}",
            ),
        )

    if action_id == "reconcile-plan-state":
        if health != "valid":
            return ActionAdmissibility(
                action_id=action_id,
                admissible=False,
                rejection_reasons=(
                    "requires a valid authoritative PLAN "
                    f"(health={health}: {reason}); recover-plan "
                    "owns the invalid-document domain",
                ),
            )
        return ActionAdmissibility(
            action_id=action_id,
            admissible=True,
            rejection_reasons=(),
        )

    # recover-plan owns missing/unparsable/schema-invalid documents
    # and, for a valid INCOMPLETE plan, the blocked-graph diagnosis
    # mode; a valid COMPLETE plan is reconcile territory only.
    if health == "valid":
        from long_agent_orchestrator.autonomous_plan import (
            AutonomousPlanError,
            all_plan_stages_completed,
            load_autonomous_plan,
        )

        try:
            valid_plan = load_autonomous_plan(
                repository_path,
                expected_task_id=state.task_id,
            )
        except (
            FileNotFoundError,
            AutonomousPlanError,
        ) as exc:
            return ActionAdmissibility(
                action_id=action_id,
                admissible=False,
                rejection_reasons=(
                    f"cannot inspect the valid PLAN: {exc}",
                ),
            )
        if all_plan_stages_completed(valid_plan):
            return ActionAdmissibility(
                action_id=action_id,
                admissible=False,
                rejection_reasons=(
                    "the authoritative PLAN is valid and complete; "
                    "reconcile-plan-state owns mirror disagreements",
                ),
            )
        return ActionAdmissibility(
            action_id=action_id,
            admissible=True,
            rejection_reasons=(),
        )
    # C1: the same request-aware admission service the command and
    # the CLI gate use evaluates the sources. Status evaluates the
    # no-candidate request honestly: an action is advertised only
    # when a MECHANICAL source (snapshot or immutable prior revision)
    # passes the full binding + canonical preflight; a sole
    # forbidden-command source is never advertised. When no
    # mechanical source is immediately executable the reason says a
    # human candidate is required.
    from long_agent_orchestrator.plan_recovery import (
        evaluate_plan_recovery_sources,
    )

    admission = evaluate_plan_recovery_sources(
        state=state,
        task_directory=task_directory,
        repository_path=repository_path,
    )
    if admission.admitted is not None:
        return ActionAdmissibility(
            action_id=action_id,
            admissible=True,
            rejection_reasons=(),
        )
    reasons = list(admission.source_failures)
    if admission.candidate_required:
        reasons.append(
            "no immediately executable mechanical recovery source "
            "(validated snapshot or immutable prior revision); a "
            "complete human candidate with explicit --approve is "
            "required before the action is executable"
        )
    return ActionAdmissibility(
        action_id=action_id,
        admissible=False,
        rejection_reasons=tuple(reasons),
    )


def _apply_requirements_admissibility(
    *,
    state: AutonomousState,
    task_directory: Path,
) -> ActionAdmissibility:
    """apply-requirements: the apply seam's own preconditions."""

    from long_agent_orchestrator.requirement_revision_apply import (
        verify_requirement_revision_apply_preconditions,
    )

    reasons = verify_requirement_revision_apply_preconditions(
        state,
        task_directory=task_directory,
    )
    return ActionAdmissibility(
        action_id="apply-requirements",
        admissible=not reasons,
        rejection_reasons=tuple(reasons),
    )


def _fresh_audit_admissibility(
    *,
    state: AutonomousState,
    repository_path: Path,
) -> ActionAdmissibility:
    if state.status != "human_required" or (
        state.human_required_reason != "audit_protocol_failed"
    ):
        return ActionAdmissibility(
            action_id="fresh-audit",
            admissible=False,
            rejection_reasons=(
                "requires HUMAN_REQUIRED(audit_protocol_failed), "
                f"got status={state.status!r}, reason="
                f"{state.human_required_reason!r}",
            ),
        )
    if not repository_path.is_dir():
        return ActionAdmissibility(
            action_id="fresh-audit",
            admissible=False,
            rejection_reasons=(
                f"repository path is not a directory: "
                f"{repository_path}",
            ),
        )
    return ActionAdmissibility(
        action_id="fresh-audit",
        admissible=True,
        rejection_reasons=(),
    )


def _operator_intervene_admissibility(
    *,
    state: AutonomousState,
    repository_path: Path,
) -> ActionAdmissibility:
    """operator-intervene: the recovery anchor must resolve."""

    from long_agent_orchestrator.operator_intervention_recovery import (
        resolve_operator_recovery_anchor,
    )

    try:
        resolve_operator_recovery_anchor(
            state=state,
            repository_path=repository_path,
        )
    except Exception as exc:
        return ActionAdmissibility(
            action_id="operator-intervene",
            admissible=False,
            rejection_reasons=(
                f"no recovery anchor resolves: {exc}",
            ),
        )
    return ActionAdmissibility(
        action_id="operator-intervene",
        admissible=True,
        rejection_reasons=(),
    )


def _answer_pending_input_admissibility(
    *,
    state: AutonomousState,
    task_directory: Path,
) -> ActionAdmissibility:
    if state.status != "waiting_input":
        return ActionAdmissibility(
            action_id="answer-pending-input",
            admissible=False,
            rejection_reasons=(
                f"requires status='waiting_input', got "
                f"{state.status!r}",
            ),
        )
    if state.pending_input_type not in (
        "stage_decision",
        "plan_revision",
    ):
        return ActionAdmissibility(
            action_id="answer-pending-input",
            admissible=False,
            rejection_reasons=(
                "no answerable pending request "
                f"(pending_input_type={state.pending_input_type!r})",
            ),
        )
    from long_agent_orchestrator.human_input import (
        load_pending_human_input,
    )

    try:
        pending = load_pending_human_input(task_directory)
    except Exception as exc:
        return ActionAdmissibility(
            action_id="answer-pending-input",
            admissible=False,
            rejection_reasons=(
                f"pending human input artifact is unreadable: {exc}",
            ),
        )
    if pending is None:
        return ActionAdmissibility(
            action_id="answer-pending-input",
            admissible=False,
            rejection_reasons=(
                "no pending-human-input.json exists to answer",
            ),
        )
    if pending.input_type != state.pending_input_type:
        return ActionAdmissibility(
            action_id="answer-pending-input",
            admissible=False,
            rejection_reasons=(
                f"pending artifact input_type "
                f"{pending.input_type!r} does not match the state "
                f"pending_input_type {state.pending_input_type!r}",
            ),
        )
    return ActionAdmissibility(
        action_id="answer-pending-input",
        admissible=True,
        rejection_reasons=(),
    )


def _human_verification_admissibility(
    *,
    state: AutonomousState,
) -> ActionAdmissibility:
    if state.status != "waiting_input" or (
        state.pending_input_type != "requirement_verification"
    ):
        return ActionAdmissibility(
            action_id="submit-human-verification",
            admissible=False,
            rejection_reasons=(
                "requires waiting_input with "
                "pending_input_type='requirement_verification', "
                f"got status={state.status!r}, "
                f"pending_input_type={state.pending_input_type!r}",
            ),
        )
    if state.pending_human_verification_cycle is None:
        return ActionAdmissibility(
            action_id="submit-human-verification",
            admissible=False,
            rejection_reasons=(
                "the verification wait carries no exact audit "
                "cycle; the waiting state is structurally unusable",
            ),
        )
    return ActionAdmissibility(
        action_id="submit-human-verification",
        admissible=True,
        rejection_reasons=(),
    )


def evaluate_recovery_actions_deep(
    *,
    state: AutonomousState,
    task_directory: Path,
    repository_path: Path,
) -> DeepEligibilityProjection:
    """Evaluate every registered action with full artifact awareness.

    Read-only and fail-closed per action: any unreadable or
    contradictory artifact makes that action inadmissible with a
    reason. Status rendering and command entry points both consume
    this exact projection.
    """

    results: list[ActionAdmissibility] = []

    for action_id, contract in (
        RECOVERY_ACTION_CONTRACTS.items()
    ):
        if not contract.available:
            continue

        if action_id == "operator-intervene":
            results.append(
                _operator_intervene_admissibility(
                    state=state,
                    repository_path=repository_path,
                )
            )
        elif action_id == "fresh-audit":
            results.append(
                _fresh_audit_admissibility(
                    state=state,
                    repository_path=repository_path,
                )
            )
        elif action_id == "apply-requirements":
            results.append(
                _apply_requirements_admissibility(
                    state=state,
                    task_directory=task_directory,
                )
            )
        elif action_id == "revise-plan-exhausted-stage":
            reasons: tuple[str, ...] = ()
            accepted, gate_reasons = _state_candidate_gate(
                action_id,
                state,
            )
            if accepted:
                reasons = _revise_plan_artifact_reasons(
                    state=state,
                    task_directory=task_directory,
                    repository_path=repository_path,
                )
            else:
                reasons = gate_reasons
            results.append(
                ActionAdmissibility(
                    action_id=action_id,
                    admissible=not reasons,
                    rejection_reasons=reasons,
                )
            )
        elif action_id == "answer-pending-input":
            results.append(
                _answer_pending_input_admissibility(
                    state=state,
                    task_directory=task_directory,
                )
            )
        elif action_id == "submit-human-verification":
            results.append(
                _human_verification_admissibility(state=state)
            )
        elif action_id == "revise-verification-definition":
            results.append(
                _revision_action_admissibility(
                    state=state,
                    task_directory=task_directory,
                    repository_path=repository_path,
                )
            )
        elif action_id == "repair-verification-recovery-state":
            results.append(
                _recovery_repair_admissibility(
                    state=state,
                    task_directory=task_directory,
                    repository_path=repository_path,
                )
            )
        elif action_id in (
            "reconcile-plan-state",
            "recover-plan",
        ):
            results.append(
                _plan_operation_admissibility(
                    action_id=action_id,
                    state=state,
                    task_directory=task_directory,
                    repository_path=repository_path,
                )
            )
        elif action_id == "repair-requirement-authority":
            reasons = (
                _requirement_authority_reasons(
                    state=state,
                    task_directory=task_directory,
                )
            )
            results.append(
                ActionAdmissibility(
                    action_id=action_id,
                    admissible=not reasons,
                    rejection_reasons=reasons,
                )
            )
        else:  # pragma: no cover - registry is closed
            results.append(
                ActionAdmissibility(
                    action_id=action_id,
                    admissible=False,
                    rejection_reasons=(
                        "no deep validator registered",
                    ),
                )
            )

    return DeepEligibilityProjection(
        actions=tuple(results)
    )


def _revise_plan_artifact_reasons(
    *,
    state: AutonomousState,
    task_directory: Path,
    repository_path: Path,
) -> tuple[str, ...]:
    """Deep artifact facts for the exhausted-stage revision command."""

    from long_agent_orchestrator.autonomous_plan import (
        AutonomousPlanError,
        get_plan_stage,
        load_autonomous_plan,
    )

    provenance = state.failure_signal_provenance
    if provenance is None or provenance.stage_id is None:
        return (
            "the escalation carries no stage identity to revise",
        )
    try:
        plan = load_autonomous_plan(
            repository_path,
            expected_task_id=state.task_id,
        )
        stage = get_plan_stage(plan, provenance.stage_id)
    except (
        FileNotFoundError,
        AutonomousPlanError,
    ) as exc:
        return (f"cannot load the bound stage from PLAN.json: {exc}",)
    if (
        stage.status != "in_progress"
        or stage.attempts != stage.max_attempts
    ):
        return (
            f"{stage.stage_id} is {stage.status!r} at "
            f"{stage.attempts}/{stage.max_attempts}; the exhausted "
            "in-progress boundary cannot be proven",
        )
    return ()


def _requirement_authority_reasons(
    *,
    state: AutonomousState,
    task_directory: Path,
) -> tuple[str, ...]:
    from long_agent_orchestrator.requirement_authority_repair import (
        diagnose_requirement_authority,
    )

    if (
        state.status != "blocked"
        or state.failure_kind
        != "requirement_revision_invalid"
    ):
        return (
            "requires blocked(requirement_revision_invalid), got "
            f"status={state.status!r}, failure_kind="
            f"{state.failure_kind!r}",
        )
    try:
        diagnosis = diagnose_requirement_authority(task_directory)
    except Exception as exc:
        return (
            f"requirement authority diagnosis failed closed: {exc}",
        )
    if diagnosis.damage == "authority_healthy":
        return (
            "the Requirement authority passes integrity checks; the "
            "blocked state has another cause",
        )
    return ()


__all__ = [
    "ActionAdmissibility",
    "DeepEligibilityProjection",
    "evaluate_recovery_actions_deep",
]
