import json
from pathlib import Path

from long_agent_orchestrator.autonomous_state import AutonomousState
from long_agent_orchestrator.cli import _print_autonomous_outcome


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
    state = _state(
        status="human_required",
        human_required_reason="development_blocked",
        human_required_detail="Stage attempt budget is exhausted.",
        last_stage_result="verification_failed",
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
