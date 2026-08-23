"""Provenance is observational and cannot change legacy authority."""

from pathlib import Path
from typing import Any

import pytest

import long_agent_orchestrator.cli as cli_module
from long_agent_orchestrator.autonomous_recovery import (
    can_attempt_recovery,
)
from long_agent_orchestrator.autonomous_routing import (
    _AUTO_SAME_STAGE_RETRY_RESULTS,
    decide_autonomous_next_action,
)
from long_agent_orchestrator.autonomous_state import AutonomousState
from long_agent_orchestrator.failure_provenance import (
    FailureSignalProvenance,
)
from long_agent_orchestrator.stage_attempt_budget import (
    SAME_STAGE_RETRY_RESULTS,
    TERMINATED_DEVELOPMENT_ATTEMPT_RESULTS,
    development_commencement_authorized,
)
from long_agent_orchestrator.stage_runner import NO_MARKER_RESULT
from long_agent_orchestrator.task_retry import RETRYABLE_FAILURE_KINDS


def _state(**updates: Any) -> AutonomousState:
    values: dict[str, Any] = {
        "task_id": "provenance-routing-equivalence",
        "repository_path": "/tmp/repository",
        "task_description": "Prove observation-only provenance.",
        "base_commit": "abc123",
        "status": "paused",
        "failure_kind": "process_error",
        "last_stage_result": "max_turns",
        "handoff_ready": False,
        "plan_required": False,
    }
    values.update(updates)
    return AutonomousState.model_validate(values)


@pytest.mark.parametrize(
    "updates",
    [
        {"last_stage_result": "max_turns"},
        {"last_stage_result": "verification_failed"},
        {"last_stage_result": "verification_timeout"},
        {"last_stage_result": "handoff_invalid"},
        {"last_stage_result": "context_limit"},
        {"status": "blocked", "last_stage_result": "error:process_error"},
    ],
)
def test_process_error_provenance_does_not_change_authority(
    tmp_path: Path,
    updates: dict[str, object],
) -> None:
    repository = tmp_path / "repository"
    task_directory = tmp_path / "task"
    repository.mkdir()
    task_directory.mkdir()

    legacy = _state(**updates)
    enriched = legacy.model_copy(deep=True)
    enriched.failure_signal_provenance = FailureSignalProvenance(
        signal="process_error",
        producer_domain="model_subprocess",
        cause="runner_reported_process_error",
        call_kind="development",
        runner_subtype="error_during_execution",
    )

    assert decide_autonomous_next_action(
        legacy,
        stages_started=1,
        max_stages=4,
    ) == decide_autonomous_next_action(
        enriched,
        stages_started=1,
        max_stages=4,
    )
    assert can_attempt_recovery(
        state=legacy,
        stage_result=NO_MARKER_RESULT,
        allow_incomplete_result=True,
    ) == can_attempt_recovery(
        state=enriched,
        stage_result=NO_MARKER_RESULT,
        allow_incomplete_result=True,
    )
    assert development_commencement_authorized(
        legacy,
        repository,
        task_directory,
    ) == development_commencement_authorized(
        enriched,
        repository,
        task_directory,
    )


def test_development_blocked_provenance_does_not_change_stop_route() -> None:
    legacy = _state(
        status="human_required",
        failure_kind=None,
        last_stage_result="human_required",
        human_required_reason="development_blocked",
    )
    enriched = legacy.model_copy(deep=True)
    enriched.failure_signal_provenance = FailureSignalProvenance(
        signal="development_blocked",
        producer_domain="stage_attempt_budget",
        cause="stage_attempt_exhausted",
        stage_id="stage-003",
        attempts_used=3,
        max_attempts=3,
    )

    assert decide_autonomous_next_action(
        legacy,
        stages_started=3,
        max_stages=4,
    ) == decide_autonomous_next_action(
        enriched,
        stages_started=3,
        max_stages=4,
    ) == "stop"


def test_retry_sets_keep_their_distinct_authority_meanings() -> None:
    assert _AUTO_SAME_STAGE_RETRY_RESULTS < SAME_STAGE_RETRY_RESULTS
    assert SAME_STAGE_RETRY_RESULTS - _AUTO_SAME_STAGE_RETRY_RESULTS == {
        "verification_timeout",
        "verification_setup_error",
        "verification_rejected",
    }
    assert (
        cli_module._VERIFICATION_RETRY_RESULTS
        is SAME_STAGE_RETRY_RESULTS
    )
    assert TERMINATED_DEVELOPMENT_ATTEMPT_RESULTS.isdisjoint(
        SAME_STAGE_RETRY_RESULTS
    )
    assert RETRYABLE_FAILURE_KINDS != SAME_STAGE_RETRY_RESULTS
