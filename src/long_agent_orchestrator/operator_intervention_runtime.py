"""Controller activation of generic Operator Intervention.

This layer connects immutable human intervention intent to a durable
workflow Recovery Anchor and then back to the ordinary autonomous state
machine.

It does not invoke a model, interpret guidance, classify failures, or
reset historical counters.

The caller must hold the task-level autonomous lock.
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

from long_agent_orchestrator.autonomous_state import (
    AutonomousState,
    save_autonomous_state,
)
from long_agent_orchestrator.operator_intervention import (
    OperatorInterventionActivationDocument,
    OperatorInterventionIntentDocument,
    create_operator_intervention_intent,
    list_operator_intervention_intents,
    load_operator_intervention_activation,
    make_operator_intervention_activation,
    operator_intervention_activation_path,
    persist_operator_intervention_activation,
)
from long_agent_orchestrator.operator_intervention_epoch_budget import (
    collect_operator_intervention_budget_baselines,
)
from long_agent_orchestrator.operator_intervention_recovery import (
    OperatorRecoveryAnchor,
    OperatorRecoveryResolutionError,
    authorize_operator_recovery_anchor_state,
    resolve_operator_recovery_anchor,
    restore_human_required_source_state,
)


class OperatorInterventionActivationError(
    RuntimeError
):
    """Operator Intervention cannot be activated safely."""


@dataclass(
    frozen=True,
    slots=True,
)
class OperatorInterventionRuntimeResult:
    """Result of one Controller-side intervention activation."""

    state: AutonomousState
    intent: OperatorInterventionIntentDocument
    activation: OperatorInterventionActivationDocument
    recovery_anchor: OperatorRecoveryAnchor
    resumed_activation: bool


def _intent_matches_source(
    *,
    intent: OperatorInterventionIntentDocument,
    source_state: AutonomousState,
    operator_message: str,
) -> bool:
    """Identify a crash-interrupted intervention intent."""

    return (
        intent.task_id
        == source_state.task_id
        and intent.operator_message
        == operator_message
        and intent.source_status
        == source_state.status
        and intent.source_last_stage_result
        == source_state.last_stage_result
        and intent.source_failure_kind
        == source_state.failure_kind
        and intent.source_human_required_reason
        == source_state.human_required_reason
        and intent.source_human_required_detail
        == source_state.human_required_detail
        and intent.source_human_required_at
        == source_state.human_required_at
    )


def _intent_matches_request(
    *,
    intent: OperatorInterventionIntentDocument,
    source_state: AutonomousState,
    operator_message: str,
    anchor: OperatorRecoveryAnchor,
) -> bool:
    """Identify one exact crash-replayable intervention request."""

    expected_workflow_identities = {
        "recovery_anchor_kind": anchor.kind,
        **anchor.identities,
    }

    return (
        _intent_matches_source(
            intent=intent,
            source_state=source_state,
            operator_message=operator_message,
        )
        and intent.workflow_identities
        == expected_workflow_identities
    )


def _load_or_create_intent(
    *,
    task_directory: Path,
    state: AutonomousState,
    source_state: AutonomousState,
    operator_message: str,
    anchor: OperatorRecoveryAnchor,
) -> tuple[
    OperatorInterventionIntentDocument,
    OperatorInterventionActivationDocument | None,
    bool,
]:
    """Resume interrupted activation or allocate one new INT identity."""

    active_id = (
        state.active_operator_intervention_id
    )

    intents = (
        list_operator_intervention_intents(
            task_directory,
            expected_task_id=state.task_id,
            allow_incomplete_reservations=True,
        )
    )

    if active_id is not None:
        matches = tuple(
            item
            for item in intents
            if item.intervention_id
            == active_id
        )

        if len(matches) != 1:
            raise OperatorInterventionActivationError(
                "active Operator Intervention "
                "identity is missing from the "
                "durable ledger"
            )

        intent = matches[0]

        try:
            activation = (
                load_operator_intervention_activation(
                    task_directory,
                    intervention_id=active_id,
                    expected_task_id=state.task_id,
                )
            )
        except FileNotFoundError as exc:
            raise OperatorInterventionActivationError(
                "active Operator Intervention "
                "pointer exists without its "
                "activation artifact"
            ) from exc

        exact_replay = (
            _intent_matches_request(
                intent=intent,
                source_state=source_state,
                operator_message=operator_message,
                anchor=anchor,
            )
            and activation.recovery_anchor
            == anchor.kind
            and activation.recovery_identities
            == anchor.identities
        )

        if exact_replay:
            return (
                intent,
                activation,
                True,
            )

        # The existing INT remains immutable historical authority.
        # A new explicit intervention at a different workflow state,
        # Recovery Anchor, or with different guidance starts a fresh
        # bounded Autonomy Epoch with fresh cumulative baselines.

    if intents:
        latest = intents[-1]

        if (
            latest.intervention_id
            != active_id
            and _intent_matches_request(
                intent=latest,
                source_state=source_state,
                operator_message=operator_message,
                anchor=anchor,
            )
        ):
            activation_path = (
                operator_intervention_activation_path(
                    task_directory,
                    latest.intervention_id,
                )
            )

            replayed_activation: (
                OperatorInterventionActivationDocument
                | None
            ) = (
                load_operator_intervention_activation(
                    task_directory,
                    intervention_id=(
                        latest.intervention_id
                    ),
                    expected_task_id=(
                        state.task_id
                    ),
                )
                if activation_path.is_file()
                else None
            )

            return (
                latest,
                replayed_activation,
                True,
            )

    collected_budget_baselines = (
        collect_operator_intervention_budget_baselines(
            task_directory=task_directory,
            repository_path=(
                Path(
                    state.repository_path
                )
                .expanduser()
                .resolve()
            ),
            state=state,
        )
    )

    budget_baselines: dict[str, int | float] = {
        key: value
        for key, value in collected_budget_baselines.items()
    }

    intent = (
        create_operator_intervention_intent(
            task_directory=task_directory,
            state=source_state,
            operator_message=operator_message,
            workflow_identities={
                "recovery_anchor_kind": (
                    anchor.kind
                ),
                **anchor.identities,
            },
            budget_baselines=(
                budget_baselines
            ),
        )
    )

    return (
        intent,
        None,
        False,
    )


def _validate_existing_activation(
    *,
    activation: OperatorInterventionActivationDocument,
    anchor: OperatorRecoveryAnchor,
) -> None:
    """Require replayed activation to match current durable workflow."""

    if (
        activation.recovery_anchor
        != anchor.kind
        or activation.recovery_identities
        != anchor.identities
    ):
        raise OperatorInterventionActivationError(
            "existing Operator Intervention "
            "activation no longer matches "
            "the durable Recovery Anchor"
        )


def _restore_for_activation(
    *,
    state: AutonomousState,
    anchor: OperatorRecoveryAnchor,
) -> AutonomousState:
    """Return normal runtime state authorized by the intervention."""

    if state.status != "human_required":
        return state.model_copy(
            deep=True
        )

    if (
        state.human_required_source_status
        is not None
    ):
        try:
            return (
                restore_human_required_source_state(
                    state
                )
            )
        except OperatorRecoveryResolutionError as exc:
            raise OperatorInterventionActivationError(
                "preserved HUMAN_REQUIRED "
                "workflow state cannot be restored"
            ) from exc

    if anchor.kind == "completion_audit":
        # Backward-compatible recovery for older persistent-PLAN tasks:
        # PLAN authority itself proves Development is complete.
        restored = state.model_copy(
            deep=True
        )

        restored.status = "paused"
        restored.last_stage_result = (
            "plan_exhausted"
        )
        restored.handoff_ready = False
        restored.pending_input_type = (
            "stage_decision"
        )
        restored.pending_human_verification_cycle = (
            None
        )

        restored.human_required_reason = None
        restored.human_required_detail = None
        restored.human_required_at = None

        return restored

    raise OperatorInterventionActivationError(
        "legacy HUMAN_REQUIRED state has "
        "no preserved continuation facts "
        f"for Recovery Anchor {anchor.kind!r}"
    )


def activate_operator_intervention(
    *,
    task_directory: Path,
    state: AutonomousState,
    repository_path: Path,
    operator_message: str,
    intent_source_state: AutonomousState | None = None,
) -> OperatorInterventionRuntimeResult:
    """Persist and activate one human intervention without model calls.

    ``state`` is the safe workflow state used for Recovery Anchor
    resolution.

    ``intent_source_state`` may preserve an earlier macro-state, such as
    stale-running, while ``state`` is a transient lock-proven normalized
    copy. This avoids writing the normalization before intervention
    artifacts are durable.
    """

    if not operator_message.strip():
        raise ValueError(
            "operator_message must not be blank"
        )

    if state.status == "completed":
        raise OperatorInterventionActivationError(
            "completed tasks are terminal "
            "and cannot be intervened"
        )

    if state.status == "running":
        raise OperatorInterventionActivationError(
            "running state must first be "
            "normalized after stale-process "
            "proof under the task lock"
        )

    source_state = (
        state
        if intent_source_state is None
        else intent_source_state
    )

    if (
        source_state.task_id
        != state.task_id
    ):
        raise OperatorInterventionActivationError(
            "intervention source state "
            "task identity mismatch"
        )

    try:
        anchor = (
            resolve_operator_recovery_anchor(
                state=state,
                repository_path=repository_path,
            )
        )
    except OperatorRecoveryResolutionError as exc:
        raise OperatorInterventionActivationError(
            "cannot establish a safe "
            "Operator Intervention "
            "Recovery Anchor"
        ) from exc

    (
        intent,
        existing_activation,
        resumed_activation,
    ) = _load_or_create_intent(
        task_directory=task_directory,
        state=state,
        source_state=source_state,
        operator_message=operator_message,
        anchor=anchor,
    )

    if existing_activation is None:
        activation = (
            make_operator_intervention_activation(
                intent=intent,
                recovery_anchor=anchor.kind,
                recovery_identities=(
                    anchor.identities
                ),
            )
        )

        activation = (
            persist_operator_intervention_activation(
                task_directory=task_directory,
                document=activation,
            )
        )
    else:
        activation = existing_activation

        _validate_existing_activation(
            activation=activation,
            anchor=anchor,
        )

    updated = _restore_for_activation(
        state=state,
        anchor=anchor,
    )

    updated = authorize_operator_recovery_anchor_state(
        state=updated,
        anchor=anchor,
    )

    updated.active_operator_intervention_id = (
        intent.intervention_id
    )

    save_autonomous_state(
        updated,
        task_directory,
    )

    return OperatorInterventionRuntimeResult(
        state=updated,
        intent=intent,
        activation=activation,
        recovery_anchor=anchor,
        resumed_activation=(
            resumed_activation
        ),
    )


__all__ = [
    "OperatorInterventionActivationError",
    "OperatorInterventionRuntimeResult",
    "activate_operator_intervention",
]
