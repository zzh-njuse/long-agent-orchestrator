"""R5: provenance-aware development blocking guidance.

Every ``development_blocked`` producer routes by its typed cause at
the candidate level: the exhausted-stage PLAN revision is a candidate
only when the provenance proves the current stage's exactly-exhausted
lifetime attempts. (F1 correction: true advertisement is proven by the
full artifact-aware validator in test_recovery_action_eligibility.py,
which calls the real command validators over real artifacts.)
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
    projection = project_recovery_actions(state)
    assert "revise-plan-exhausted-stage" in (
        projection.candidate_actions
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
    projection = project_recovery_actions(state)
    assert "revise-plan-exhausted-stage" not in (
        projection.candidate_actions
    )
    rejection = {
        item.action_id: item
        for item in projection.candidate_rejections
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
    projection = project_recovery_actions(
        _state(exhausted)
    )
    assert "revise-plan-exhausted-stage" in (
        projection.candidate_actions
    )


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
    projection = project_recovery_actions(state)
    assert "revise-plan-exhausted-stage" not in (
        projection.candidate_actions
    )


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
    projection = project_recovery_actions(state)
    assert "revise-plan-exhausted-stage" not in (
        projection.candidate_actions
    )
    assert "operator-intervene" in (
        projection.candidate_actions
    )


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
    projection = project_recovery_actions(state)
    assert "revise-plan-exhausted-stage" not in (
        projection.candidate_actions
    )
