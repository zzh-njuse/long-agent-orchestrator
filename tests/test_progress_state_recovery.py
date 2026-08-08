"""Progress Monitor V1: persistence compatibility + recovery/budget semantics.

Covers task section E (old states load safely; historical idle_timeout remains
recoverable) and section F (timeout recovery is bounded and never consumes a new
Development attempt/Stage; repair_round is untouched).
"""

from __future__ import annotations

import json
from pathlib import Path

from long_agent_orchestrator.autonomous_recovery import can_attempt_recovery
from long_agent_orchestrator.autonomous_state import (
    AutonomousState,
    load_autonomous_state,
)
from long_agent_orchestrator.budget import BudgetUsage
from long_agent_orchestrator.cli import (
    _should_resume_interrupted_plan_session,
)
from long_agent_orchestrator.stage_runner import (
    NO_MARKER_RESULT,
    update_state_after_stage,
)

NEW_FAILURE_KINDS = ("model_progress_timeout", "tool_execution_timeout")


def _old_state_dict(**overrides: object) -> dict:
    data: dict = {
        "schema_version": 1,
        "task_id": "task-old",
        "repository_path": "/tmp/repository",
        "task_description": "legacy task",
        "base_commit": "abc123",
        "status": "blocked",
        "failure_kind": "idle_timeout",
        "claude_session_id": "resume-me",
        "stage_count": 2,
        # Note: deliberately contains none of the Progress Monitor V1 fields.
    }
    data.update(overrides)
    return data


# ══════════════════════════════════════════════════════════════════
# E. Persistence compatibility
# ══════════════════════════════════════════════════════════════════


def test_old_state_without_progress_fields_loads_with_defaults() -> None:
    state = AutonomousState.model_validate(_old_state_dict())

    assert state.progress_active_actor == "NONE"
    assert state.progress_sequence == 0
    assert state.stream_event_sequence == 0
    assert state.last_progress_at is None
    assert state.last_progress_type is None
    assert state.active_tool_use_ids == []
    assert state.tool_phase_started_at is None
    # Historical fields remain intact.
    assert state.failure_kind == "idle_timeout"
    assert state.claude_session_id == "resume-me"


def test_old_state_file_round_trips_from_disk(tmp_path: Path) -> None:
    task_directory = tmp_path / "task"
    task_directory.mkdir()
    (task_directory / "autonomous-state.json").write_text(
        json.dumps(_old_state_dict()),
        encoding="utf-8",
    )

    loaded = load_autonomous_state(task_directory)
    assert loaded is not None
    assert loaded.progress_active_actor == "NONE"
    assert loaded.progress_sequence == 0
    assert loaded.failure_kind == "idle_timeout"


def test_historical_idle_timeout_remains_recoverable() -> None:
    # Historical idle_timeout recovery is session-resume based (it blocks with a
    # resumable failure kind rather than routing through the fresh-session
    # finalizer), and must remain readable/recoverable.
    state = AutonomousState.model_validate(_old_state_dict())
    assert state.failure_kind == "idle_timeout"
    assert _should_resume_interrupted_plan_session(state) is True


# ══════════════════════════════════════════════════════════════════
# F. Recovery / stage-attempt-budget semantics
# ══════════════════════════════════════════════════════════════════


def test_new_timeout_kinds_are_resumable_like_idle_timeout() -> None:
    for failure_kind in NEW_FAILURE_KINDS:
        state = AutonomousState.model_validate(
            _old_state_dict(failure_kind=failure_kind)
        )
        assert (
            _should_resume_interrupted_plan_session(state) is True
        ), failure_kind


def test_new_timeout_kinds_are_recoverable() -> None:
    for failure_kind in NEW_FAILURE_KINDS:
        state = AutonomousState.model_validate(_old_state_dict())
        state.last_stage_result = failure_kind
        assert (
            can_attempt_recovery(
                state=state,
                stage_result=NO_MARKER_RESULT,
            )
            is True
        ), failure_kind


def test_timeout_recovery_is_not_a_new_stage_or_attempt() -> None:
    for failure_kind in NEW_FAILURE_KINDS:
        state = AutonomousState.model_validate(
            _old_state_dict(status="running", failure_kind=None)
        )
        state.max_audit_repair_rounds = 3
        prior_stage_count = state.stage_count

        update_state_after_stage(
            state,
            stage_result=NO_MARKER_RESULT,
            session_id="session-x",
            is_new_session=False,
            budget_usage=BudgetUsage(),
            log_path=None,
            result_text="",
            failure_kind=failure_kind,
            last_error=None,
            invocation_already_accounted=True,
        )

        # Interrupted work blocks; it does not complete or advance a Stage.
        assert state.status == "blocked"
        assert state.last_stage_result == f"error:{failure_kind}"
        assert state.failure_kind == failure_kind
        assert state.stage_count == prior_stage_count
        # Task Audit repair budget is untouched by watchdog timeouts.
        assert state.max_audit_repair_rounds == 3
