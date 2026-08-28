from long_agent_orchestrator.autonomous_state import AutonomousState
from long_agent_orchestrator.failure_classification import (
    FailureSignalSnapshot,
    classify_failure,
)
from long_agent_orchestrator.failure_provenance import (
    FailureSignalProvenance,
)
from long_agent_orchestrator.human_recovery_status import (
    build_human_recovery_status,
)
from long_agent_orchestrator.human_request_semantics import project_human_request


def _state(**updates: object) -> AutonomousState:
    state = AutonomousState(
        task_id="task-1",
        repository_path="/repo",
        task_description="status projection",
        base_commit="abc123",
        max_audit_repair_rounds=3,
        recovery_attempt_count=2,
    )
    state.budget_usage.calls = 7
    state.budget_usage.input_tokens = 100
    state.budget_usage.output_tokens = 25
    state.budget_usage.cost_usd = 1.5
    return state.model_copy(update=updates, deep=True)


def _status(state: AutonomousState):
    failure = classify_failure(
        FailureSignalSnapshot(
            status=state.status,
            human_required_reason=state.human_required_reason,
            last_stage_result=state.last_stage_result,
        )
    )
    request = project_human_request(state)
    return build_human_recovery_status(
        state,
        failure=failure,
        request=request,
        audit_repair_round=3,
        stage_development_attempts=3,
        stage_development_limit=3,
    )


def test_failure_escalation_explains_authority_and_budgets() -> None:
    from long_agent_orchestrator.failure_provenance import (
        FailureSignalProvenance,
    )

    state = _state(
        status="human_required",
        human_required_reason="development_blocked",
        human_required_detail="Stage attempt budget 3/3 is exhausted.",
        last_stage_result="verification_failed",
        current_plan_stage_id="stage-001",
        failure_signal_provenance=FailureSignalProvenance(
            signal="development_blocked",
            producer_domain="stage_attempt_budget",
            cause="stage_attempt_exhausted",
            stage_id="stage-001",
            attempts_used=3,
            max_attempts=3,
        ),
    )

    view = _status(state)

    assert view.why_stopped == "Stage attempt budget 3/3 is exhausted."
    assert view.failure_class == "UNKNOWN_FAILURE"
    assert view.human_request_semantic == "FAILURE_ESCALATION"
    assert view.recovery_authority == "CONTROLLER_DERIVED_ONLY"
    assert view.allowed_human_actions == (
        "REQUEST_PLAN_REVISION",
        "AUTHORIZE_BOUNDED_OPERATOR_INTERVENTION",
    )
    # F1: the view renders ONLY what the full artifact-aware deep
    # validator admits. Without a deep projection nothing is
    # advertised; with one that admits the exhausted-stage revision
    # (the deep validator would, given the provenance-proven boundary
    # and a matching PLAN), exactly that is rendered.
    assert view.admissible_recovery_actions == ()
    from long_agent_orchestrator.recovery_action_eligibility import (
        ActionAdmissibility,
        DeepEligibilityProjection,
    )

    deep = DeepEligibilityProjection(
        actions=(
            ActionAdmissibility(
                action_id="revise-plan-exhausted-stage",
                admissible=True,
                rejection_reasons=(),
            ),
            ActionAdmissibility(
                action_id="operator-intervene",
                admissible=True,
                rejection_reasons=(),
            ),
        )
    )
    view = build_human_recovery_status(
        state,
        failure=classify_failure(
            FailureSignalSnapshot(
                status=state.status,
                human_required_reason=(
                    state.human_required_reason
                ),
                last_stage_result=(
                    state.last_stage_result
                ),
            )
        ),
        request=project_human_request(state),
        audit_repair_round=3,
        stage_development_attempts=3,
        stage_development_limit=3,
        deep_eligibility=deep,
    )
    advertised = {
        action.action_id
        for action in view.admissible_recovery_actions
    }
    assert "revise-plan-exhausted-stage" in advertised
    assert "operator-intervene" in advertised
    assert view.relevant_budget_state.stage_development_attempts == 3
    assert view.relevant_budget_state.stage_development_limit == 3
    assert view.relevant_budget_state.audit_repair_round == 3
    assert view.relevant_budget_state.audit_repair_limit == 3
    assert view.relevant_budget_state.local_recovery_attempts == 2
    assert view.relevant_budget_state.global_calls == 7
    assert view.relevant_budget_state.global_total_tokens == 125
    assert view.advisory_only is True


def test_requirement_authorization_never_offers_timeout_or_self_approval() -> None:
    state = _state(
        status="human_required",
        human_required_reason="requirement_revision_required",
    )

    view = _status(state)

    assert view.failure_class is None
    assert view.human_request_semantic == "HUMAN_AUTHORIZATION_REQUIRED"
    assert view.human_protocol == "REQUIREMENT_REVISION"
    assert view.recovery_authority == "EXPLICIT_HUMAN_AUTHORIZATION"
    assert view.allowed_human_actions == (
        "RESTORE_REQUIREMENT_SOURCE",
        "RESTART_WITH_EXPLICIT_REQUIREMENTS",
    )
    assert all("TIMEOUT" not in action for action in view.allowed_human_actions)
    assert all("APPROVE" not in action for action in view.allowed_human_actions)


def test_stage_decision_only_offers_explicit_answer() -> None:
    state = _state(
        status="waiting_input",
        pending_input_type="stage_decision",
    )

    view = _status(state)

    assert view.failure_class is None
    assert view.human_request_semantic == "HUMAN_DECISION_REQUIRED"
    assert view.human_protocol == "STAGE_DECISION"
    assert view.allowed_human_actions == ("ANSWER_PENDING_DECISION",)
    assert view.recovery_authority == "EXPLICIT_HUMAN_RESPONSE"


def test_plan_revision_and_human_verification_remain_distinct() -> None:
    plan = _status(
        _state(
            status="waiting_input",
            pending_input_type="plan_revision",
        )
    )
    verification = _status(
        _state(
            status="waiting_input",
            pending_input_type="requirement_verification",
        )
    )

    assert plan.human_protocol == "PLAN_REVISION"
    assert plan.recovery_authority == "EXPLICIT_HUMAN_RESPONSE"
    assert plan.allowed_human_actions == (
        "REVIEW_PLAN_REVISION",
        "SUBMIT_EXPLICIT_RESPONSE",
    )
    assert verification.human_request_semantic == "NONE"
    assert verification.human_protocol == "HUMAN_VERIFICATION"
    assert verification.recovery_authority == "HUMAN_VERIFICATION_PROTOCOL"
    assert verification.allowed_human_actions == ("SUBMIT_HUMAN_VERIFICATION",)


def test_completed_status_has_no_recovery_authority() -> None:
    view = _status(_state(status="completed", last_stage_result="task_complete"))

    assert view.failure_class is None
    assert view.allowed_human_actions == ()
    assert view.recommended_action == "No human action is currently recommended."
    assert view.recovery_authority == "NONE"


def test_projection_is_pure_and_preserves_observability_warnings() -> None:
    state = _state(status="paused", last_stage_result="context_limit")
    before = state.model_dump(mode="json")
    request = project_human_request(state)

    view = build_human_recovery_status(
        state,
        failure=None,
        request=request,
        observability_warnings=("pending_human_input_invalid",),
    )

    assert state.model_dump(mode="json") == before
    assert view.observability_warnings == ("pending_human_input_invalid",)
    assert view.advisory_only is True


def _status_with_provenance(state: AutonomousState):
    provenance = state.failure_signal_provenance
    failure = classify_failure(
        FailureSignalSnapshot(
            status=state.status,
            human_required_reason=state.human_required_reason,
            last_stage_result=state.last_stage_result,
            failure_provenance_signal=(
                None if provenance is None else provenance.signal
            ),
            failure_provenance_producer_domain=(
                None if provenance is None else provenance.producer_domain
            ),
            failure_provenance_cause=(
                None if provenance is None else provenance.cause
            ),
        )
    )
    return build_human_recovery_status(
        state,
        failure=failure,
        request=project_human_request(state),
    )


def test_recovery_view_carries_classification_grounding_and_provenance() -> None:
    state = _state(
        status="human_required",
        human_required_reason="development_blocked",
        human_required_detail="Failure escalation: diagnosis exhausted.",
        last_stage_result="verification_failed",
    )
    state.failure_signal_provenance = FailureSignalProvenance(
        signal="development_blocked",
        producer_domain="verification_failure_diagnosis",
        cause="diagnosis_exhausted",
        stage_id="stage-002",
        attempts_used=2,
        max_attempts=3,
    )

    view = _status_with_provenance(state)

    assert view.failure_class == "UNKNOWN_FAILURE"
    assert view.failure_classification_confidence == "weak"
    assert view.failure_classification_ambiguous is True
    assert {
        (signal.name, signal.value)
        for signal in view.failure_classification_signals
    } == {
        ("human_required_reason", "development_blocked"),
        (
            "failure_signal_provenance",
            "verification_failure_diagnosis:diagnosis_exhausted",
        ),
    }
    assert view.failure_provenance is not None
    assert view.failure_provenance.producer_domain == (
        "verification_failure_diagnosis"
    )
    assert view.failure_provenance.cause == "diagnosis_exhausted"
    assert view.failure_provenance.stage_id == "stage-002"
    assert view.failure_provenance.attempts_used == 2
    assert view.failure_provenance.max_attempts == 3


def test_recovery_view_renders_refined_control_plane_classification() -> None:
    state = _state(
        status="human_required",
        human_required_reason="development_blocked",
        human_required_detail="Diagnosis history could not be validated.",
        last_stage_result="verification_failed",
    )
    state.failure_signal_provenance = FailureSignalProvenance(
        signal="development_blocked",
        producer_domain="verification_failure_diagnosis",
        cause="diagnosis_history_invalid",
        stage_id="stage-001",
        attempts_used=1,
        max_attempts=3,
    )

    view = _status_with_provenance(state)

    assert view.failure_class == "CONTROL_PLANE_FAILURE"
    assert view.failure_classification_confidence == "deterministic"
    assert view.failure_classification_ambiguous is False


def test_stale_provenance_without_current_failure_is_not_rendered() -> None:
    state = _state(status="completed", last_stage_result="task_complete")
    state.failure_signal_provenance = FailureSignalProvenance(
        signal="process_error",
        producer_domain="model_subprocess",
        cause="runner_reported_process_error",
    )

    view = _status_with_provenance(state)

    assert view.failure_class is None
    assert view.failure_classification_confidence is None
    assert view.failure_classification_ambiguous is None
    assert view.failure_classification_signals == ()
    assert view.failure_provenance is None
