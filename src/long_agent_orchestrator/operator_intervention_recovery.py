"""Workflow-neutral Recovery Anchor resolution for Operator Intervention.

The resolver answers one question:

    What durable workflow work remains authoritative and incomplete?

It deliberately does not classify the failure that caused intervention.

Concrete error strings, HUMAN_REQUIRED reason codes, Auditor mistakes,
Requirement failures, and model behavior are not recovery inputs.

The result is a workflow anchor consumed later by intervention activation
and ordinary autonomous routing.
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Literal

from long_agent_orchestrator.autonomous_plan import (
    AutonomousPlanError,
    all_plan_stages_completed,
    get_plan_stage,
    load_autonomous_plan,
    next_ready_plan_stage,
)
from long_agent_orchestrator.autonomous_state import (
    AutonomousState,
)
from long_agent_orchestrator.operator_intervention import (
    ScalarIdentityValue,
)

type OperatorRecoveryAnchorKind = Literal[
    "structured_human_input",
    "development_stage",
    "stage_recovery",
    "verification_recovery",
    "completion_audit",
    "ordinary_resume",
]


class OperatorRecoveryResolutionError(
    RuntimeError
):
    """No safe workflow Recovery Anchor can be established."""


@dataclass(
    frozen=True,
    slots=True,
)
class OperatorRecoveryAnchor:
    """One Controller-resolved workflow continuation point."""

    kind: OperatorRecoveryAnchorKind

    identities: dict[
        str,
        ScalarIdentityValue,
    ]


def _plan_anchor(
    *,
    state: AutonomousState,
    repository_path: Path,
) -> OperatorRecoveryAnchor:
    """Resolve continuation from persistent PLAN authority."""

    try:
        plan = load_autonomous_plan(
            repository_path,
            expected_task_id=state.task_id,
        )
    except (
        FileNotFoundError,
        AutonomousPlanError,
    ) as exc:
        raise (
            OperatorRecoveryResolutionError(
                "persistent PLAN cannot be "
                "loaded for intervention "
                "recovery"
            )
        ) from exc

    in_progress = tuple(
        stage
        for stage in plan.stages
        if stage.status == "in_progress"
    )

    if len(in_progress) > 1:
        raise (
            OperatorRecoveryResolutionError(
                "persistent PLAN contains "
                "multiple in-progress stages"
            )
        )

    current_stage_id = (
        state.current_plan_stage_id
    )

    if current_stage_id is not None:
        try:
            current = get_plan_stage(
                plan,
                current_stage_id,
            )
        except AutonomousPlanError as exc:
            raise (
                OperatorRecoveryResolutionError(
                    "AutonomousState current "
                    "PLAN stage does not exist"
                )
            ) from exc

        if current.status != "in_progress":
            raise (
                OperatorRecoveryResolutionError(
                    "AutonomousState current "
                    "PLAN stage is not "
                    "in-progress"
                )
            )

        if (
            len(in_progress) != 1
            or in_progress[0].stage_id
            != current.stage_id
        ):
            raise (
                OperatorRecoveryResolutionError(
                    "AutonomousState current "
                    "PLAN stage does not match "
                    "the durable in-progress "
                    "stage"
                )
            )

        if state.verification_recovery_required:
            episode_id = (
                state.verification_recovery_episode_id
            )
            identities: dict[
                str,
                ScalarIdentityValue,
            ] = {
                "plan_revision": state.plan_revision,
                "stage_id": current.stage_id,
                "stage_attempts": current.attempts,
                "verification_recovery_required": True,
            }
            if episode_id is None:
                identities["verification_preflight_failure"] = True
            else:
                identities[
                    "verification_recovery_episode_id"
                ] = episode_id
            return OperatorRecoveryAnchor(
                kind="verification_recovery",
                identities=identities,
            )

        if state.recovery_required:
            return OperatorRecoveryAnchor(
                kind="stage_recovery",
                identities={
                    "plan_revision": (
                        state.plan_revision
                    ),
                    "stage_id": (
                        current.stage_id
                    ),
                    "stage_attempts": (
                        current.attempts
                    ),
                },
            )

        return OperatorRecoveryAnchor(
            kind="development_stage",
            identities={
                "plan_revision": (
                    state.plan_revision
                ),
                "stage_id": (
                    current.stage_id
                ),
                "stage_attempts": (
                    current.attempts
                ),
            },
        )

    if in_progress:
        raise (
            OperatorRecoveryResolutionError(
                "persistent PLAN has an "
                "in-progress stage but "
                "AutonomousState has no "
                "current stage identity"
            )
        )

    if state.recovery_required:
        raise (
            OperatorRecoveryResolutionError(
                "recovery_required is set "
                "without a durable in-progress "
                "PLAN stage"
            )
        )

    blocked_stages = tuple(
        stage
        for stage in plan.stages
        if stage.status == "blocked"
    )

    if blocked_stages:
        if len(blocked_stages) != 1:
            raise OperatorRecoveryResolutionError(
                "persistent PLAN contains multiple "
                "blocked stages; intervention cannot "
                "choose one safely"
            )

        blocked = blocked_stages[0]
        completed_ids = {
            stage.stage_id
            for stage in plan.stages
            if stage.status == "completed"
        }
        missing_dependencies = tuple(
            dependency
            for dependency in blocked.dependencies
            if dependency not in completed_ids
        )

        if missing_dependencies:
            raise OperatorRecoveryResolutionError(
                "blocked PLAN stage has incomplete "
                "dependencies and cannot be safely "
                "re-authorized"
            )

        return OperatorRecoveryAnchor(
            kind="development_stage",
            identities={
                "plan_revision": state.plan_revision,
                "stage_id": blocked.stage_id,
                "stage_attempts": blocked.attempts,
                "stage_status": "blocked",
            },
        )

    if all_plan_stages_completed(
        plan
    ):
        return OperatorRecoveryAnchor(
            kind="completion_audit",
            identities={
                "plan_revision": (
                    state.plan_revision
                ),
                "completed_plan_stages": (
                    state
                    .completed_plan_stages
                ),
                "plan_stage_count": (
                    state.plan_stage_count
                ),
            },
        )

    try:
        ready = next_ready_plan_stage(
            plan
        )
    except AutonomousPlanError as exc:
        raise (
            OperatorRecoveryResolutionError(
                "persistent PLAN readiness "
                "cannot be resolved"
            )
        ) from exc

    if ready is None:
        raise (
            OperatorRecoveryResolutionError(
                "persistent PLAN has "
                "unfinished work but no safe "
                "ready stage"
            )
        )

    return OperatorRecoveryAnchor(
        kind="development_stage",
        identities={
            "plan_revision": (
                state.plan_revision
            ),
            "stage_id": ready.stage_id,
            "stage_attempts": (
                ready.attempts
            ),
        },
    )


def authorize_operator_recovery_anchor_state(
    *,
    state: AutonomousState,
    anchor: OperatorRecoveryAnchor,
) -> AutonomousState:
    """Apply state-only continuation authorization for an anchor."""

    if (
        anchor.kind != "development_stage"
        or anchor.identities.get(
            "stage_status"
        ) != "blocked"
    ):
        return state

    stage_id = anchor.identities.get(
        "stage_id"
    )

    if (
        not isinstance(stage_id, str)
        or not stage_id.strip()
    ):
        raise OperatorRecoveryResolutionError(
            "blocked-stage Recovery Anchor has "
            "invalid stage identity"
        )

    attempts = anchor.identities.get(
        "stage_attempts"
    )

    if (
        isinstance(attempts, bool)
        or not isinstance(attempts, int)
        or attempts < 0
    ):
        raise OperatorRecoveryResolutionError(
            "blocked-stage Recovery Anchor has "
            "invalid attempt identity"
        )

    if not state.plan_required:
        raise OperatorRecoveryResolutionError(
            "blocked-stage Recovery Anchor requires "
            "persistent PLAN mode"
        )

    updated = state.model_copy(deep=True)
    updated.status = "paused"
    updated.handoff_ready = False
    updated.current_plan_stage_id = stage_id
    updated.current_plan_stage_title = None
    updated.stage_attempt_retry_pending = True
    updated.last_stage_result = "verification_failed"
    updated.failure_kind = None

    return updated

def restore_human_required_source_state(
    state: AutonomousState,
) -> AutonomousState:
    """Reconstruct workflow state captured before HUMAN_REQUIRED.

    This uses only Controller-preserved routing facts. It never interprets
    the HUMAN_REQUIRED reason or detail.

    A source status of ``running`` is normalized to ``paused`` because the
    original autonomous process is no longer authoritative once the task
    has crossed into HUMAN_REQUIRED.
    """

    if state.status != "human_required":
        raise OperatorRecoveryResolutionError(
            "source-state restoration requires "
            "status='human_required'"
        )

    source_status = (
        state.human_required_source_status
    )

    if source_status is None:
        raise OperatorRecoveryResolutionError(
            "HUMAN_REQUIRED state has no "
            "preserved source workflow state"
        )

    if source_status in {
        "completed",
        "human_required",
    }:
        raise OperatorRecoveryResolutionError(
            "preserved HUMAN_REQUIRED source "
            "status is not resumable"
        )

    restored = state.model_copy(
        deep=True
    )

    restored.status = (
        "paused"
        if source_status == "running"
        else source_status
    )

    restored.last_stage_result = (
        state
        .human_required_source_last_stage_result
    )

    source_handoff = (
        state
        .human_required_source_handoff_ready
    )

    if source_handoff is not None:
        restored.handoff_ready = (
            source_handoff
        )

    source_pending = (
        state
        .human_required_source_pending_input_type
    )

    if source_pending is not None:
        restored.pending_input_type = (
            source_pending
        )

    restored.pending_human_verification_cycle = (
        state
        .human_required_source_pending_human_verification_cycle
    )

    restored.human_required_reason = None
    restored.human_required_detail = None
    restored.human_required_at = None

    restored.human_required_source_status = (
        None
    )
    restored.human_required_source_last_stage_result = (
        None
    )
    restored.human_required_source_handoff_ready = (
        None
    )
    restored.human_required_source_pending_input_type = (
        None
    )
    restored.human_required_source_pending_human_verification_cycle = (
        None
    )

    return restored


def resolve_operator_recovery_anchor(
    *,
    state: AutonomousState,
    repository_path: Path,
) -> OperatorRecoveryAnchor:
    """Resolve the nearest safe workflow continuation point.

    Recovery is derived from durable workflow authority, never from
    concrete failure kinds or human-readable error text.

    ``running`` is intentionally rejected here. The CLI/operator layer
    must first prove that a running task is stale under the autonomous
    task lock before passing a normalized stopped state to this resolver.
    """

    if state.status == "completed":
        raise (
            OperatorRecoveryResolutionError(
                "completed tasks are terminal "
                "and cannot be revived by "
                "Operator Intervention"
            )
        )

    if state.status == "running":
        raise (
            OperatorRecoveryResolutionError(
                "running task must be proven "
                "stale under the autonomous "
                "task lock before recovery "
                "resolution"
            )
        )

    if (
        state.status == "human_required"
        and state.human_required_source_status
        is not None
    ):
        restored = (
            restore_human_required_source_state(
                state
            )
        )

        return resolve_operator_recovery_anchor(
            state=restored,
            repository_path=repository_path,
        )

    if state.status == "waiting_input":
        identities: dict[
            str,
            ScalarIdentityValue,
        ] = {
            "pending_input_type": (
                state.pending_input_type
            ),
        }

        if (
            state
            .pending_human_verification_cycle
            is not None
        ):
            identities[
                "pending_human_verification_cycle"
            ] = (
                state
                .pending_human_verification_cycle
            )

        return OperatorRecoveryAnchor(
            kind=(
                "structured_human_input"
            ),
            identities=identities,
        )

    if state.plan_required:
        return _plan_anchor(
            state=state,
            repository_path=(
                repository_path
            ),
        )

    if state.recovery_required:
        return OperatorRecoveryAnchor(
            kind="stage_recovery",
            identities={
                "stage_count": (
                    state.stage_count
                ),
            },
        )

    if (
        state.status
        == "human_required"
        and state.last_stage_result
        == "human_required"
    ):
        # Legacy/non-persistent HUMAN_REQUIRED states lose their
        # pre-escalation routing value because enter_human_required()
        # overwrites last_stage_result. Without another durable workflow
        # authority there is no safe fact from which to reconstruct the
        # continuation point.
        #
        # Newly-created HUMAN_REQUIRED states preserve pre-escalation
        # continuation facts. This branch is only for legacy states that
        # predate that durable source-state capture.
        raise (
            OperatorRecoveryResolutionError(
                "legacy non-persistent "
                "HUMAN_REQUIRED state has no "
                "durable continuation anchor"
            )
        )

    return OperatorRecoveryAnchor(
        kind="ordinary_resume",
        identities={
            "last_stage_result": (
                state.last_stage_result
            ),
            "handoff_ready": (
                state.handoff_ready
            ),
            "stage_count": (
                state.stage_count
            ),
        },
    )


__all__ = [
    "authorize_operator_recovery_anchor_state",
    "OperatorRecoveryAnchor",
    "OperatorRecoveryAnchorKind",
    "OperatorRecoveryResolutionError",
    "resolve_operator_recovery_anchor",
    "restore_human_required_source_state",
]
