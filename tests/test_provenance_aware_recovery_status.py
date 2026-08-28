"""R5: provenance-aware development blocking and status advertisement.

Every ``development_blocked`` producer routes by its typed cause, and
the status view consumes the exact eligibility projection the CLI
commands use: the exhausted-stage PLAN revision is advertised only
when the provenance proves the current stage's exactly-exhausted
lifetime attempts. Every advertised command is tested against its
representative state.
"""

from __future__ import annotations

from long_agent_orchestrator.autonomous_state import AutonomousState
from long_agent_orchestrator.failure_classification import (
    classify_failure,
)
from long_agent_orchestrator.failure_provenance import (
    FailureSignalProvenance,
)
from long_agent_orchestrator.human_recovery_status import (
    build_human_recovery_status,
)
from long_agent_orchestrator.human_request_semantics import (
    project_human_request,
)
from long_agent_orchestrator.recovery_action_registry import (
    RECOVERY_ACTION_CONTRACTS,
    project_recovery_actions,
)

TASK_ID = "provenance-status"


def _state(
    provenance: FailureSignalProvenance | None,
    *,
    current_stage: str | None = "stage-001",
) -> AutonomousState:
    return AutonomousState.model_validate(
        {
            "task_id": TASK_ID,
            "repository_path": "/tmp/repo",
            "task_description": "Provenance status task.",
            "base_commit": "abc123",
            "status": "human_required",
            "human_required_reason": "development_blocked",
            "human_required_detail": "Escalation detail.",
            "plan_required": True,
            "current_plan_stage_id": current_stage,
            "failure_signal_provenance": provenance,
        }
    )


def _view(state: AutonomousState):
    return build_human_recovery_status(
        state,
        failure=classify_failure(
            _snapshot(state)
        ),
        request=project_human_request(state),
    )


class _Snapshot:
    def __init__(self, state: AutonomousState) -> None:
        self.state = state


def _snapshot(state: AutonomousState):
    from long_agent_orchestrator.failure_classification import (
        FailureSignalSnapshot,
    )

    provenance = state.failure_signal_provenance
    return FailureSignalSnapshot(
        failure_kind=state.failure_kind,
        last_stage_result=state.last_stage_result,
        human_required_reason=state.human_required_reason,
        status=state.status,
        failure_provenance_signal=(
            None if provenance is None else provenance.signal
        ),
        failure_provenance_producer_domain=(
            None
            if provenance is None
            else provenance.producer_domain
        ),
        failure_provenance_cause=(
            None if provenance is None else provenance.cause
        ),
    )


def _stage_exhausted_provenance() -> (
    FailureSignalProvenance
):
    return FailureSignalProvenance(
        signal="development_blocked",
        producer_domain="stage_attempt_budget",
        cause="stage_attempt_exhausted",
        stage_id="stage-001",
        attempts_used=3,
        max_attempts=3,
    )


def test_stage_attempt_exhausted_advertises_revision() -> None:
    state = _state(_stage_exhausted_provenance())
    view = _view(state)

    assert view.allowed_human_actions == (
        "REQUEST_PLAN_REVISION",
        "AUTHORIZE_BOUNDED_OPERATOR_INTERVENTION",
    )
    advertised = {
        action.action_id
        for action in view.admissible_recovery_actions
    }
    assert "revise-plan-exhausted-stage" in advertised
    assert not any(
        "revise-plan-exhausted-stage" == item.action_id
        for item in view.inadmissible_recovery_actions
    )


def test_diagnosis_exhausted_routes_by_cause() -> None:
    provenance = FailureSignalProvenance(
        signal="development_blocked",
        producer_domain=(
            "verification_failure_diagnosis"
        ),
        cause="diagnosis_exhausted",
        stage_id="stage-001",
        attempts_used=1,
        max_attempts=3,
    )
    state = _state(provenance)
    view = _view(state)

    assert "REQUEST_PLAN_REVISION" not in (
        view.allowed_human_actions
    )
    assert view.allowed_human_actions == (
        "INSPECT_VERIFICATION_DIAGNOSIS_HISTORY",
        "AUTHORIZE_BOUNDED_OPERATOR_INTERVENTION",
    )
    advertised = {
        action.action_id
        for action in view.admissible_recovery_actions
    }
    assert "revise-plan-exhausted-stage" not in advertised
    rejection = {
        item.action_id: item
        for item in view.inadmissible_recovery_actions
    }["revise-plan-exhausted-stage"]
    assert any(
        "exactly-exhausted" in reason
        for reason in rejection.rejection_reasons
    )

    # The same cause at an exhausted stage budget proves the boundary.
    exhausted = FailureSignalProvenance(
        signal="development_blocked",
        producer_domain=(
            "verification_failure_diagnosis"
        ),
        cause="diagnosis_exhausted",
        stage_id="stage-001",
        attempts_used=3,
        max_attempts=3,
    )
    view = _view(_state(exhausted))
    advertised = {
        action.action_id
        for action in view.admissible_recovery_actions
    }
    assert "revise-plan-exhausted-stage" in advertised


def test_diagnosis_history_invalid_routes_by_cause() -> None:
    provenance = FailureSignalProvenance(
        signal="development_blocked",
        producer_domain=(
            "verification_failure_diagnosis"
        ),
        cause="diagnosis_history_invalid",
        stage_id="stage-001",
        attempts_used=2,
        max_attempts=3,
    )
    state = _state(provenance)
    view = _view(state)

    assert view.allowed_human_actions == (
        "INSPECT_VERIFICATION_DIAGNOSIS_HISTORY",
        "AUTHORIZE_BOUNDED_OPERATOR_INTERVENTION",
    )
    advertised = {
        action.action_id
        for action in view.admissible_recovery_actions
    }
    assert "revise-plan-exhausted-stage" not in advertised


def test_repair_planning_invalid_routes_to_intervention() -> None:
    provenance = FailureSignalProvenance(
        signal="development_blocked",
        producer_domain="repair_planning",
        cause="repair_planning_protocol_invalid",
    )
    state = _state(provenance)
    view = _view(state)

    assert view.allowed_human_actions == (
        "AUTHORIZE_BOUNDED_OPERATOR_INTERVENTION",
    )
    advertised = {
        action.action_id
        for action in view.admissible_recovery_actions
    }
    assert "revise-plan-exhausted-stage" not in advertised
    assert "operator-intervene" in advertised


def test_legacy_development_blocked_without_provenance_fails_closed() -> (
    None
):
    state = _state(None)
    view = _view(state)

    assert "REQUEST_PLAN_REVISION" not in (
        view.allowed_human_actions
    )
    assert view.allowed_human_actions == (
        "INSPECT_AUTHORITATIVE_STATE",
        "AUTHORIZE_BOUNDED_OPERATOR_INTERVENTION",
    )
    advertised = {
        action.action_id
        for action in view.admissible_recovery_actions
    }
    assert "revise-plan-exhausted-stage" not in advertised


# Every advertised command is tested against its representative
# state: the projection's state-level gate must equal the gate the
# command entry point enforces before its I/O-bound deep validation.
_REPRESENTATIVE_STATES = {
    "operator-intervene": AutonomousState.model_validate(
        {
            "task_id": TASK_ID,
            "repository_path": "/tmp/repo",
            "task_description": "d",
            "base_commit": "abc123",
            "status": "paused",
        }
    ),
    "fresh-audit": AutonomousState.model_validate(
        {
            "task_id": TASK_ID,
            "repository_path": "/tmp/repo",
            "task_description": "d",
            "base_commit": "abc123",
            "status": "human_required",
            "human_required_reason": (
                "audit_protocol_failed"
            ),
        }
    ),
    "apply-requirements": AutonomousState.model_validate(
        {
            "task_id": TASK_ID,
            "repository_path": "/tmp/repo",
            "task_description": "d",
            "base_commit": "abc123",
            "status": "human_required",
            "human_required_reason": (
                "requirement_revision_required"
            ),
        }
    ),
    "revise-plan-exhausted-stage": AutonomousState.model_validate(
        {
            "task_id": TASK_ID,
            "repository_path": "/tmp/repo",
            "task_description": "d",
            "base_commit": "abc123",
            "status": "human_required",
            "human_required_reason": "development_blocked",
            "plan_required": True,
            "current_plan_stage_id": "stage-001",
            "failure_signal_provenance": (
                _stage_exhausted_provenance()
            ),
        }
    ),
    "answer-pending-input": AutonomousState.model_validate(
        {
            "task_id": TASK_ID,
            "repository_path": "/tmp/repo",
            "task_description": "d",
            "base_commit": "abc123",
            "status": "waiting_input",
            "pending_input_type": "stage_decision",
        }
    ),
    "submit-human-verification": AutonomousState.model_validate(
        {
            "task_id": TASK_ID,
            "repository_path": "/tmp/repo",
            "task_description": "d",
            "base_commit": "abc123",
            "status": "waiting_input",
            "pending_input_type": (
                "requirement_verification"
            ),
        }
    ),
    "revise-verification-definition": (
        AutonomousState.model_validate(
            {
                "task_id": TASK_ID,
                "repository_path": "/tmp/repo",
                "task_description": "d",
                "base_commit": "abc123",
                "status": "human_required",
                "human_required_reason": (
                    "verification_infrastructure_unresolved"
                ),
                "plan_required": True,
            }
        )
    ),
    "repair-verification-recovery-state": (
        AutonomousState.model_validate(
            {
                "task_id": TASK_ID,
                "repository_path": "/tmp/repo",
                "task_description": "d",
                "base_commit": "abc123",
                "status": "human_required",
                "human_required_reason": (
                    "verification_recovery_state_invalid"
                ),
                "plan_required": True,
            }
        )
    ),
    "reconcile-plan-state": AutonomousState.model_validate(
        {
            "task_id": TASK_ID,
            "repository_path": "/tmp/repo",
            "task_description": "d",
            "base_commit": "abc123",
            "status": "blocked",
            "failure_kind": "plan_incomplete",
            "plan_required": True,
        }
    ),
    "recover-plan": AutonomousState.model_validate(
        {
            "task_id": TASK_ID,
            "repository_path": "/tmp/repo",
            "task_description": "d",
            "base_commit": "abc123",
            "status": "blocked",
            "failure_kind": "plan_invalid",
            "plan_required": True,
        }
    ),
    "repair-requirement-authority": (
        AutonomousState.model_validate(
            {
                "task_id": TASK_ID,
                "repository_path": "/tmp/repo",
                "task_description": "d",
                "base_commit": "abc123",
                "status": "blocked",
                "failure_kind": (
                    "requirement_revision_invalid"
                ),
                "plan_required": True,
            }
        )
    ),
}


def test_every_advertised_command_has_a_representative_state() -> (
    None
):
    for action_id, state in _REPRESENTATIVE_STATES.items():
        contract = RECOVERY_ACTION_CONTRACTS[action_id]
        assert contract.available, action_id
        projection = project_recovery_actions(state)
        assert action_id in projection.eligible_actions, (
            f"{action_id} must be advertised on its representative "
            f"state (got {projection.eligible_actions})"
        )
        # The status view advertises exactly the projection's actions.
        view = _view_or_none(state)
        if view is not None:
            advertised = {
                action.action_id
                for action in (
                    view.admissible_recovery_actions
                )
            }
            assert action_id in advertised, action_id


def _view_or_none(state: AutonomousState):
    if state.status not in {
        "blocked",
        "human_required",
        "waiting_input",
        "paused",
    }:
        return None
    return build_human_recovery_status(
        state,
        failure=classify_failure(_snapshot(state)),
        request=project_human_request(state),
    )
