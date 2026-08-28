import json
from pathlib import Path

from long_agent_orchestrator.autonomous_state import AutonomousState
from long_agent_orchestrator.cli import _print_autonomous_outcome
from long_agent_orchestrator.failure_provenance import (
    FailureSignalProvenance,
)


def _state(**updates: object) -> AutonomousState:
    state = AutonomousState(
        task_id="task-1",
        repository_path="/missing/repository",
        task_description="status UX",
        base_commit="abc123",
        max_audit_repair_rounds=3,
        recovery_attempt_count=2,
    )
    state.budget_usage.calls = 9
    state.budget_usage.input_tokens = 50
    state.budget_usage.output_tokens = 10
    return state.model_copy(update=updates, deep=True)


def test_text_status_renders_complete_failure_recovery_explanation(
    tmp_path: Path,
    capsys,
) -> None:
    from long_agent_orchestrator.autonomous_plan import (
        AutonomousPlanDocument,
        AutonomousPlanStage,
        save_autonomous_plan,
    )
    from long_agent_orchestrator.failure_provenance import (
        FailureSignalProvenance,
    )

    # A real PLAN fixture so the deep artifact-aware validator the
    # status now consumes genuinely admits the exhausted-stage
    # revision (in_progress, exactly-exhausted budget).
    repository = tmp_path / "repo"
    save_autonomous_plan(
        repository,
        AutonomousPlanDocument(
            task_id="task-1",
            objective="Status UX fixture",
            revision=1,
            stages=[
                AutonomousPlanStage.model_validate(
                    {
                        "stage_id": "stage-001",
                        "title": "Stage",
                        "objective": "Do the work.",
                        "dependencies": [],
                        "acceptance_criteria": ["Checks."],
                        "verification_commands": [
                            "uv run pytest -q"
                        ],
                        "status": "in_progress",
                        "attempts": 3,
                        "max_attempts": 3,
                    }
                )
            ],
        ),
    )

    state = _state(
        repository_path=str(repository),
        plan_required=True,
        status="human_required",
        human_required_reason="development_blocked",
        human_required_detail="Stage attempt budget is exhausted.",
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

    _print_autonomous_outcome(
        state,
        json_output=False,
        task_directory=tmp_path,
        include_failure_classification=True,
    )

    output = capsys.readouterr().out
    assert "Why stopped: Stage attempt budget is exhausted." in output
    assert "Failure class: UNKNOWN_FAILURE" in output
    assert "Human request semantic: FAILURE_ESCALATION" in output
    assert "Allowed human actions: REQUEST_PLAN_REVISION" in output
    assert "Recommended action:" in output
    # R5: status advertises the same actions the CLI projection
    # accepts, with root artifact and entry point.
    assert (
        "Admissible recovery action: revise-plan-exhausted-stage"
        in output
    )
    assert "entry: autonomous-revise-plan" in output
    assert "Relevant budgets:" in output
    assert "recovery=2/2" in output
    assert "global_calls=9" in output
    assert "Recovery authority: CONTROLLER_DERIVED_ONLY" in output
    assert "Recovery recommendation advisory only: True" in output


def test_json_status_fails_soft_for_corrupt_optional_human_artifacts(
    tmp_path: Path,
    capsys,
) -> None:
    pending_path = tmp_path / "pending-human-input.json"
    authorization_path = tmp_path / "human-authorization-request.json"
    pending_path.write_text("{not-json", encoding="utf-8")
    authorization_path.write_text("{not-json", encoding="utf-8")
    before = {
        path.name: path.read_bytes()
        for path in (pending_path, authorization_path)
    }
    state = _state(
        status="human_required",
        human_required_reason="requirement_revision_required",
    )

    _print_autonomous_outcome(
        state,
        json_output=True,
        task_directory=tmp_path,
        include_failure_classification=True,
    )

    payload = json.loads(capsys.readouterr().out)
    recovery = payload["human_recovery"]
    assert recovery["failure_class"] is None
    assert recovery["human_request_semantic"] == "HUMAN_AUTHORIZATION_REQUIRED"
    assert recovery["human_protocol"] == "REQUIREMENT_REVISION"
    assert recovery["recovery_authority"] == "EXPLICIT_HUMAN_AUTHORIZATION"
    assert recovery["advisory_only"] is True
    assert set(recovery["observability_warnings"]) == {
        "pending_human_input_invalid",
        "human_authorization_request_invalid",
    }
    assert {
        path.name: path.read_bytes()
        for path in (pending_path, authorization_path)
    } == before


def _diagnosis_escalation_state() -> AutonomousState:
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
    return state


def test_text_status_renders_grounding_signals_and_provenance(
    tmp_path: Path,
    capsys,
) -> None:
    _print_autonomous_outcome(
        _diagnosis_escalation_state(),
        json_output=False,
        task_directory=tmp_path,
        include_failure_classification=True,
    )

    output = capsys.readouterr().out
    assert "Failure class: CONTROL_PLANE_FAILURE" in output
    assert "Failure classification confidence: deterministic" in output
    assert (
        "failure_signal_provenance="
        "verification_failure_diagnosis:diagnosis_history_invalid"
    ) in output
    assert (
        "Failure provenance: signal=development_blocked; "
        "producer=verification_failure_diagnosis; "
        "cause=diagnosis_history_invalid; "
        "stage=stage-001; attempts=1/3"
    ) in output


def test_json_status_carries_recovery_classification_fields(
    tmp_path: Path,
    capsys,
) -> None:
    _print_autonomous_outcome(
        _diagnosis_escalation_state(),
        json_output=True,
        task_directory=tmp_path,
        include_failure_classification=True,
    )

    payload = json.loads(capsys.readouterr().out)
    recovery = payload["human_recovery"]
    assert recovery["failure_class"] == "CONTROL_PLANE_FAILURE"
    assert recovery["failure_classification_confidence"] == "deterministic"
    assert recovery["failure_classification_ambiguous"] is False
    assert {
        (signal["name"], signal["value"])
        for signal in recovery["failure_classification_signals"]
    } == {
        ("human_required_reason", "development_blocked"),
        (
            "failure_signal_provenance",
            "verification_failure_diagnosis:diagnosis_history_invalid",
        ),
    }
    assert recovery["failure_provenance"] == {
        "signal": "development_blocked",
        "producer_domain": "verification_failure_diagnosis",
        "cause": "diagnosis_history_invalid",
        "call_kind": None,
        "runner_subtype": None,
        "stage_id": "stage-001",
        "attempts_used": 1,
        "max_attempts": 3,
    }
    # The dedicated classification payload keeps its grounding too.
    classification = payload["failure_classification"]
    assert classification["failure_class"] == "CONTROL_PLANE_FAILURE"
    assert {
        (signal["name"], signal["value"])
        for signal in classification["signals"]
    } == {
        ("human_required_reason", "development_blocked"),
        (
            "failure_signal_provenance",
            "verification_failure_diagnosis:diagnosis_history_invalid",
        ),
    }
