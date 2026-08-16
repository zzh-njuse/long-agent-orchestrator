"""Recovery exhaustion continues into the next Development attempt.

A live Round-2 task paused after a recoverable failed Development
attempt exhausted its stage-local Recovery budget while the logical
Stage still had unused Development attempts:

    stage-031 attempts 1/3, recovery 2/2,
    last_stage_result = structured_finalizer_invalid

Recovery exhaustion is NOT an operator boundary — it means "this
recovery strategy for the failed attempt is exhausted", not "the
logical Stage exhausted its Development budget". The lifecycle must
therefore, inside the SAME invocation:

    retire the exhausted recovery epoch
    -> authorize the next Development attempt through the existing
       stage-attempt-budget authority (``stage_attempt_retry_pending``
       -> ``commit_pending_stage_attempt``)
    -> continue into Development attempt N+1 (attempts 1/3 -> 2/3),

and likewise 2/3 -> 3/3. Only when the Development budget itself is
exhausted (attempts >= max_attempts) does the canonical
HUMAN_REQUIRED(development_blocked) boundary win — attempt 4 for a
3/3 Stage remains impossible. Every other unavailable-recovery reason
(non-retryable results, plan_invalid, human input, blocked states)
keeps its existing hard stop.
"""

from __future__ import annotations

import json
import subprocess
from pathlib import Path
from typing import Any

import pytest

import long_agent_orchestrator.cli as cli_module
from long_agent_orchestrator.autonomous_lifecycle import (
    durable_progress_fingerprint,
)
from long_agent_orchestrator.autonomous_plan import (
    AutonomousPlanDocument,
    AutonomousPlanStage,
    load_autonomous_plan,
    save_autonomous_plan,
    save_plan_runtime_snapshot,
)
from long_agent_orchestrator.autonomous_plan_runtime import (
    prepare_next_plan_stage,
)
from long_agent_orchestrator.autonomous_recovery import (
    can_attempt_recovery,
)
from long_agent_orchestrator.autonomous_routing import (
    decide_autonomous_next_action,
)
from long_agent_orchestrator.autonomous_state import (
    AutonomousState,
    load_autonomous_state,
    save_autonomous_state,
)
from long_agent_orchestrator.cli import _continue_autonomous_lifecycle
from long_agent_orchestrator.operator_intervention_epoch_budget import (
    recovery_cumulative_total,
)
from long_agent_orchestrator.stage_attempt_budget import (
    recovery_exhaustion_development_remaining,
)
from long_agent_orchestrator.stage_runner import (
    NO_MARKER_RESULT,
)

TASK_ID = "recovery-exhaustion-continuation"

FINALIZER_FAILURE = (
    "Invalid structured finalizer output: structured output "
    "retries exhausted (terminal_reason="
    "structured_output_retry_exhausted): schema validation failed"
)


# ──────────────────────────────────────────────────────────────────
# Fixtures: the durable real-R2 shape
# ──────────────────────────────────────────────────────────────────


def _git(
    repository: Path,
    *arguments: str,
) -> str:
    completed = subprocess.run(
        ["git", *arguments],
        cwd=repository,
        check=True,
        capture_output=True,
        text=True,
    )
    return completed.stdout.strip()


def _repository(tmp_path: Path) -> Path:
    repository = tmp_path / "repository"
    repository.mkdir()
    _git(repository, "init")
    _git(repository, "config", "user.email", "test@example.com")
    _git(repository, "config", "user.name", "Test")

    agent_docs = repository / "docs" / "agent"
    agent_docs.mkdir(parents=True)
    (agent_docs / "TASK.md").write_text(
        "# Task\n\nComplete the planned work.\n",
        encoding="utf-8",
    )
    (agent_docs / "DECISIONS.md").write_text(
        "# Decisions\n",
        encoding="utf-8",
    )
    (agent_docs / "HANDOFF.md").write_text(
        "# Handoff\n\n_Updated: 2026-08-15T00:00:00+00:00_\n",
        encoding="utf-8",
    )
    _git(repository, "add", "docs")
    _git(repository, "commit", "-m", "dev docs")
    return repository


def _plan_stage(
    index: int,
    *,
    status: str,
    attempts: int,
) -> AutonomousPlanStage:
    return AutonomousPlanStage.model_validate(
        {
            "stage_id": f"stage-{index:03d}",
            "title": f"Stage {index}",
            "objective": f"Implement planned stage {index}",
            "dependencies": (
                [] if index == 1 else [f"stage-{index - 1:03d}"]
            ),
            "acceptance_criteria": ["External verification passes"],
            "verification_commands": ["true"],
            "status": status,
            "attempts": attempts,
            "max_attempts": 3,
            "completed_stage_number": (
                index if status == "completed" else None
            ),
            "last_summary": (
                f"Stage {index} completed"
                if status == "completed"
                else None
            ),
        }
    )


def _write_plan(
    repository: Path,
    *,
    current_attempts: int = 1,
    total_stages: int = 33,
) -> None:
    """PLAN revision 7 mirroring the live R2 shape.

    stage-001..030 completed, stage-031 ``in_progress`` with the given
    attempt usage, stage-032/033 pending.
    """

    stages = [
        _plan_stage(
            index,
            status="completed",
            attempts=1,
        )
        for index in range(1, 31)
    ]
    stages.append(
        _plan_stage(
            31,
            status="in_progress",
            attempts=current_attempts,
        ),
    )
    stages.extend(
        _plan_stage(
            index,
            status="pending",
            attempts=0,
        )
        for index in range(32, total_stages + 1)
    )

    save_autonomous_plan(
        repository,
        AutonomousPlanDocument(
            task_id=TASK_ID,
            objective="Complete the planned work.",
            revision=7,
            stages=stages,
        ),
    )


def _r2_state(
    repository: Path,
    *,
    current_attempts: int = 1,
    last_stage_result: str = "structured_finalizer_invalid",
    recovery_count: int = 2,
) -> AutonomousState:
    """The persisted paused checkpoint the live R2 run left behind."""

    state = AutonomousState(
        task_id=TASK_ID,
        repository_path=str(repository),
        task_description="Complete the planned work.",
        base_commit=_git(repository, "rev-parse", "HEAD"),
        plan_required=True,
        plan_revision=7,
        plan_stage_count=33,
        completed_plan_stages=30,
        current_plan_stage_id="stage-031",
        current_plan_stage_title="Stage 31",
        stage_count=30,
    )
    state.status = "paused"
    state.handoff_ready = False
    state.last_stage_result = last_stage_result
    state.last_error = FINALIZER_FAILURE
    state.last_call_terminal_reason = (
        "structured_output_retry_exhausted"
    )
    state.failure_kind = None
    state.recovery_required = True
    state.recovery_attempted_stage = 30
    state.recovery_attempt_count = recovery_count
    state.recovery_attempt_totals_by_stage = {
        "30": recovery_count,
    }
    state.recovery_last_failure = FINALIZER_FAILURE
    state.claude_session_id = None
    state.current_stage_session_id = None
    return state


def _setup(
    tmp_path: Path,
    *,
    current_attempts: int = 1,
    last_stage_result: str = "structured_finalizer_invalid",
    recovery_count: int = 2,
) -> tuple[Path, Path, AutonomousState]:
    repository = _repository(tmp_path)
    task_directory = tmp_path / "task"
    task_directory.mkdir()

    _write_plan(repository, current_attempts=current_attempts)
    state = _r2_state(
        repository,
        current_attempts=current_attempts,
        last_stage_result=last_stage_result,
        recovery_count=recovery_count,
    )
    save_autonomous_state(state, task_directory)
    save_plan_runtime_snapshot(
        task_directory,
        load_autonomous_plan(
            repository,
            expected_task_id=TASK_ID,
        ),
    )
    return repository, task_directory, state


def _stage_of(
    repository: Path,
    stage_id: str,
) -> AutonomousPlanStage:
    plan = load_autonomous_plan(
        repository,
        expected_task_id=TASK_ID,
    )
    return next(
        stage
        for stage in plan.stages
        if stage.stage_id == stage_id
    )


# ──────────────────────────────────────────────────────────────────
# 1. Canonical predicate shapes
# ──────────────────────────────────────────────────────────────────


def test_predicate_requires_terminated_attempt_with_budget(
    tmp_path: Path,
) -> None:
    repository, task_directory, state = _setup(tmp_path)

    # The real R2 shape: terminated recoverable attempt, recovery
    # exhausted, Development budget remaining.
    assert recovery_exhaustion_development_remaining(
        state,
        repository,
        task_directory,
    )

    # Non-terminated results never reroute: same-stage retry results
    # own their own commit seam, operator/protocol failures keep their
    # existing stops.
    for result in (
        "verification_failed",
        "finalizer_stage_acceptance_incomplete",
        "verification_invalid",
        "handoff_invalid",
        "plan_invalid",
        "stage_complete",
        None,
    ):
        shape = state.model_copy(deep=True)
        shape.last_stage_result = result
        assert not recovery_exhaustion_development_remaining(
            shape,
            repository,
            task_directory,
        ), result

    # The terminated retryable family qualifies uniformly.
    for result in (
        "max_turns",
        "context_limit",
        "api_retry_exhausted",
        "no_marker",
        "recovery_incomplete",
        "structured_finalizer_invalid",
    ):
        shape = state.model_copy(deep=True)
        shape.last_stage_result = result
        assert recovery_exhaustion_development_remaining(
            shape,
            repository,
            task_directory,
        ), result

    # A pending retry commit already owns attempt authorization.
    pending = state.model_copy(deep=True)
    pending.stage_attempt_retry_pending = True
    assert not recovery_exhaustion_development_remaining(
        pending,
        repository,
        task_directory,
    )

    # No current logical stage identity: fail closed.
    no_stage = state.model_copy(deep=True)
    no_stage.current_plan_stage_id = None
    assert not recovery_exhaustion_development_remaining(
        no_stage,
        repository,
        task_directory,
    )

    # Legacy no-PLAN tasks keep the historical resume semantics.
    legacy = state.model_copy(deep=True)
    legacy.plan_required = False
    assert not recovery_exhaustion_development_remaining(
        legacy,
        repository,
        task_directory,
    )

    # Exhausted Development budget (checked last — it rewrites the
    # shared PLAN on disk): the HUMAN_REQUIRED boundary owns the
    # shape, not the reroute.
    _write_plan(repository, current_attempts=3)
    assert not recovery_exhaustion_development_remaining(
        state,
        repository,
        task_directory,
    )


def test_predicate_fails_closed_without_readable_plan(
    tmp_path: Path,
) -> None:
    repository, task_directory, state = _setup(tmp_path)

    assert not recovery_exhaustion_development_remaining(
        state,
        tmp_path / "absent-repository",
        task_directory,
    )


# ──────────────────────────────────────────────────────────────────
# 2 + 3. Recovery exhausted at 1/3 and 2/3 continues Development
# ──────────────────────────────────────────────────────────────────


@pytest.mark.parametrize(
    ("entry_attempts", "committed_attempts"),
    [
        (1, 2),
        (2, 3),
    ],
)
def test_recovery_exhaustion_continues_to_next_development_attempt(
    tmp_path: Path,
    entry_attempts: int,
    committed_attempts: int,
) -> None:
    repository, task_directory, state = _setup(
        tmp_path,
        current_attempts=entry_attempts,
    )

    fingerprint_before = durable_progress_fingerprint(state)

    result_state, directive = cli_module._run_recovery_once(
        state=state,
        task_directory=task_directory,
        repository_path=repository,
        claude_executable="fake-claude",
        max_turns=10,
        human_wait_minutes=15,
    )

    # No fake pause: the same invocation continues.
    assert directive == "continue"
    assert result_state.status == "paused"
    assert result_state.human_required_reason is None

    # The reroute step IS durable progress (no-progress guard safe).
    assert durable_progress_fingerprint(result_state) != (
        fingerprint_before
    )

    # Routing sends the rerouted shape to Development — never back to
    # the exhausted Recovery node.
    assert decide_autonomous_next_action(
        result_state,
        stages_started=0,
        max_stages=5,
    ) == "run_development_stage"

    # The next real Development call goes through the normal
    # attempt-authorization path: the commencement seam commits the
    # attempt durably before any model call.
    resumed = prepare_next_plan_stage(
        state=result_state,
        repository_path=repository,
        task_directory=task_directory,
    )
    assert resumed is not None
    assert resumed.stage_id == "stage-031"
    assert resumed.attempts == committed_attempts
    assert result_state.stage_attempt_retry_pending is False

    assert _stage_of(repository, "stage-031").attempts == (
        committed_attempts
    )
    assert (
        _stage_of(repository, "stage-031").status == "in_progress"
    )


# ──────────────────────────────────────────────────────────────────
# 4. Recovery exhausted at 3/3: HUMAN_REQUIRED, never attempt 4
# ──────────────────────────────────────────────────────────────────


def test_recovery_exhaustion_at_three_of_three_escalates(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    repository, task_directory, state = _setup(
        tmp_path,
        current_attempts=3,
    )

    def unexpected_recovery(**_kwargs: object) -> Any:
        raise AssertionError(
            "an exhausted recovery budget must not start "
            "another finalizer attempt"
        )

    def unexpected_development(**_kwargs: object) -> Any:
        raise AssertionError(
            "a 3/3 stage budget must not authorize "
            "another Development invocation"
        )

    monkeypatch.setattr(
        cli_module,
        "_recover_stage_once",
        unexpected_recovery,
    )
    monkeypatch.setattr(
        cli_module,
        "_run_development_stage_once",
        unexpected_development,
    )

    final = _continue_autonomous_lifecycle(
        state=state,
        task_directory=task_directory,
        repository_path=repository,
        claude_executable="fake-claude",
        max_turns=10,
        max_stages=5,
        lock_fd=-1,
        stages_started=0,
        human_wait_minutes=15,
        wait_for_human_input=True,
    )

    # The canonical boundary wins inside the SAME invocation.
    assert final.status == "human_required"
    assert final.human_required_reason == "development_blocked"
    detail = final.human_required_detail or ""
    assert "stage-031" in detail
    assert "3/3" in detail
    assert final.stage_attempt_retry_pending is False

    saved = load_autonomous_state(task_directory)
    assert saved is not None
    assert saved.status == "human_required"
    assert saved.human_required_reason == "development_blocked"

    # PLAN budget was never inflated: no attempt 4.
    assert _stage_of(repository, "stage-031").attempts == 3


# ──────────────────────────────────────────────────────────────────
# 5. Available recovery runs first — the reroute never skips it
# ──────────────────────────────────────────────────────────────────


def test_available_recovery_runs_before_any_development(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    repository, task_directory, state = _setup(
        tmp_path,
        recovery_count=1,
    )

    recovery_entry_states: list[AutonomousState] = []

    def scripted_recovery(
        *,
        state: AutonomousState,
        task_directory: Path,
        **_kwargs: object,
    ) -> tuple[AutonomousState, None]:
        recovery_entry_states.append(state)
        updated = state.model_copy(deep=True)
        updated.recovery_attempt_count = 2
        updated.recovery_attempt_totals_by_stage = {"30": 2}
        updated.recovery_attempted_stage = 30
        updated.status = "paused"
        updated.handoff_ready = False
        updated.last_stage_result = "structured_finalizer_invalid"
        save_autonomous_state(updated, task_directory)
        return updated, None

    monkeypatch.setattr(
        cli_module,
        "_recover_stage_once",
        scripted_recovery,
    )

    result_state, directive = cli_module._run_recovery_once(
        state=state,
        task_directory=task_directory,
        repository_path=repository,
        claude_executable="fake-claude",
        max_turns=10,
        human_wait_minutes=15,
    )

    # The legitimate remaining recovery attempt ran first, with no
    # reroute marker set at its entry.
    assert len(recovery_entry_states) == 1
    assert (
        recovery_entry_states[0].stage_attempt_retry_pending
        is False
    )

    # After that attempt exhausted the budget, the SAME invocation
    # rerouted into the next Development attempt.
    assert directive == "continue"
    assert result_state.stage_attempt_retry_pending is True
    assert result_state.recovery_attempt_count == 0


def test_structured_finalizer_invalid_with_budget_runs_recovery(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    """bf3058e semantics: budget-eligible finalizer recovery runs."""

    repository, task_directory, state = _setup(
        tmp_path,
        recovery_count=1,
    )

    assert can_attempt_recovery(
        state=state,
        stage_result=NO_MARKER_RESULT,
        allow_incomplete_result=True,
        task_directory=task_directory,
    )

    calls: list[int] = []

    def scripted_recovery(
        *,
        state: AutonomousState,
        task_directory: Path,
        **_kwargs: object,
    ) -> tuple[AutonomousState, None]:
        calls.append(1)
        save_autonomous_state(state, task_directory)
        return state, None

    monkeypatch.setattr(
        cli_module,
        "_recover_stage_once",
        scripted_recovery,
    )

    _result_state, directive = cli_module._run_recovery_once(
        state=state,
        task_directory=task_directory,
        repository_path=repository,
        claude_executable="fake-claude",
        max_turns=10,
        human_wait_minutes=15,
    )

    assert calls == [1]
    assert directive == "continue"


# ──────────────────────────────────────────────────────────────────
# 6 + 7. Non-retryable and operator shapes keep their hard stops
# ──────────────────────────────────────────────────────────────────


@pytest.mark.parametrize(
    "last_stage_result",
    [
        "verification_invalid",
        "handoff_invalid",
        "plan_invalid",
        "stage_result_invalid",
    ],
)
def test_nonretryable_unavailable_recovery_stays_paused(
    tmp_path: Path,
    last_stage_result: str,
) -> None:
    repository, task_directory, state = _setup(
        tmp_path,
        last_stage_result=last_stage_result,
    )

    result_state, directive = cli_module._run_recovery_once(
        state=state,
        task_directory=task_directory,
        repository_path=repository,
        claude_executable="fake-claude",
        max_turns=10,
        human_wait_minutes=15,
    )

    # No automatic Development attempt is fabricated for a
    # fundamentally non-retryable unavailable-recovery reason.
    assert directive == "break"
    assert result_state.status == "paused"
    assert result_state.stage_attempt_retry_pending is False
    assert result_state.human_required_reason is None
    assert decide_autonomous_next_action(
        result_state,
        stages_started=0,
        max_stages=5,
    ) != "run_development_stage"


def test_generic_blocked_result_does_not_auto_start_development(
    tmp_path: Path,
) -> None:
    repository, task_directory, state = _setup(tmp_path)

    state.status = "blocked"
    state.failure_kind = "unknown"
    state.last_stage_result = "error:unknown"

    # Routing owns the nonrecoverable stop: the lifecycle never sends
    # a blocked state into recovery or development.
    assert decide_autonomous_next_action(
        state,
        stages_started=0,
        max_stages=5,
    ) == "stop"

    result_state, directive = cli_module._run_recovery_once(
        state=state,
        task_directory=task_directory,
        repository_path=repository,
        claude_executable="fake-claude",
        max_turns=10,
        human_wait_minutes=15,
    )

    # Even at the node itself, a generic blocked failure never
    # fabricates a Development continuation.
    assert directive == "break"
    assert result_state.stage_attempt_retry_pending is False


def test_blocked_recovery_outcome_never_receives_development_marker(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    """A recovery attempt ending blocked keeps its unconditional stop."""

    repository, task_directory, state = _setup(
        tmp_path,
        last_stage_result="max_turns",
        recovery_count=1,
    )

    def blocked_recovery(
        *,
        state: AutonomousState,
        task_directory: Path,
        **_kwargs: object,
    ) -> tuple[AutonomousState, None]:
        updated = state.model_copy(deep=True)
        updated.recovery_attempt_count = 2
        updated.recovery_attempt_totals_by_stage = {"30": 2}
        updated.recovery_attempted_stage = 30
        updated.status = "blocked"
        updated.failure_kind = "error:died"
        updated.handoff_ready = False
        updated.last_stage_result = "max_turns"
        save_autonomous_state(updated, task_directory)
        return updated, None

    monkeypatch.setattr(
        cli_module,
        "_recover_stage_once",
        blocked_recovery,
    )

    result_state, directive = cli_module._run_recovery_once(
        state=state,
        task_directory=task_directory,
        repository_path=repository,
        claude_executable="fake-claude",
        max_turns=10,
        human_wait_minutes=15,
    )

    # The nonrecoverable blocked outcome stops the invocation and is
    # never stamped with a Development authorization marker.
    assert directive == "break"
    assert result_state.stage_attempt_retry_pending is False


def test_waiting_input_and_human_required_remain_hard_stops(
    tmp_path: Path,
) -> None:
    repository, task_directory, state = _setup(tmp_path)

    waiting = state.model_copy(deep=True)
    waiting.status = "waiting_input"
    assert decide_autonomous_next_action(
        waiting,
        stages_started=0,
        max_stages=5,
    ) == "handle_waiting_input"

    # Even a pending reroute marker cannot bypass the macro-state
    # precedence: operator boundaries outrank Development routing.
    waiting_marker = waiting.model_copy(deep=True)
    waiting_marker.stage_attempt_retry_pending = True
    assert decide_autonomous_next_action(
        waiting_marker,
        stages_started=0,
        max_stages=5,
    ) == "handle_waiting_input"

    human = state.model_copy(deep=True)
    human.status = "human_required"
    human.human_required_reason = "development_blocked"
    human_marker = human.model_copy(deep=True)
    human_marker.stage_attempt_retry_pending = True
    assert decide_autonomous_next_action(
        human_marker,
        stages_started=0,
        max_stages=5,
    ) == "stop"


# ──────────────────────────────────────────────────────────────────
# 8 + 10. Epoch retirement bookkeeping and durable progress
# ──────────────────────────────────────────────────────────────────


def test_recovery_epoch_retired_monotonic_history_preserved(
    tmp_path: Path,
) -> None:
    repository, task_directory, state = _setup(tmp_path)
    state.recovery_attempt_totals_by_stage = {"29": 1, "30": 2}
    save_autonomous_state(state, task_directory)

    result_state, directive = cli_module._run_recovery_once(
        state=state,
        task_directory=task_directory,
        repository_path=repository,
        claude_executable="fake-claude",
        max_turns=10,
        human_wait_minutes=15,
    )

    assert directive == "continue"

    # The exhausted epoch's local chain is fully retired.
    assert result_state.recovery_required is False
    assert result_state.recovery_attempt_count == 0
    assert result_state.recovery_attempted_stage is None
    assert result_state.recovery_last_failure is None

    # The durable per-stage monotonic history is untouched — including
    # other stages' totals (cross-stage isolation).
    assert result_state.recovery_attempt_totals_by_stage == {
        "29": 1,
        "30": 2,
    }
    assert (
        recovery_cumulative_total(state=result_state)
        == 2
    )

    # The retired epoch opens a fresh bounded chain for the NEXT
    # Development attempt (matching the accepted-finalization reset);
    # a later recovery for this stage rebases onto the monotonic
    # history rather than restarting it.
    assert can_attempt_recovery(
        state=result_state,
        stage_result=NO_MARKER_RESULT,
        allow_incomplete_result=True,
        task_directory=task_directory,
    )


def test_cross_stage_recovery_isolation_preserved(
    tmp_path: Path,
) -> None:
    """The reroute never leaks one stage's chain into another."""

    repository, task_directory, state = _setup(tmp_path)
    state.recovery_attempt_totals_by_stage = {"29": 1, "30": 2}

    result_state, _directive = cli_module._run_recovery_once(
        state=state,
        task_directory=task_directory,
        repository_path=repository,
        claude_executable="fake-claude",
        max_turns=10,
        human_wait_minutes=15,
    )

    assert result_state.recovery_attempted_stage is None

    # A later logical stage (stage_count advanced past the completed
    # stage-031) starts its own chain from its own totals.
    next_stage_state = result_state.model_copy(deep=True)
    next_stage_state.stage_count = 31
    assert (
        recovery_cumulative_total(state=next_stage_state) == 0
    )


# ──────────────────────────────────────────────────────────────────
# 9. Crash/reload at the reroute boundary
# ──────────────────────────────────────────────────────────────────


def test_crash_reload_at_reroute_boundary_commits_exactly_once(
    tmp_path: Path,
) -> None:
    repository, task_directory, state = _setup(tmp_path)

    # Apply the reroute (this persists the boundary checkpoint).
    result_state, directive = cli_module._run_recovery_once(
        state=state,
        task_directory=task_directory,
        repository_path=repository,
        claude_executable="fake-claude",
        max_turns=10,
        human_wait_minutes=15,
    )
    assert directive == "continue"

    # Simulate a fresh process: reload every durable fact.
    reloaded = load_autonomous_state(task_directory)
    assert reloaded is not None
    assert reloaded.stage_attempt_retry_pending is True
    assert decide_autonomous_next_action(
        reloaded,
        stages_started=0,
        max_stages=5,
    ) == "run_development_stage"

    # Crash BEFORE the attempt commit: the marker still authorizes
    # exactly one commit.
    first = prepare_next_plan_stage(
        state=reloaded,
        repository_path=repository,
        task_directory=task_directory,
    )
    assert first is not None
    assert first.attempts == 2
    assert _stage_of(repository, "stage-031").attempts == 2

    # Crash AFTER the commit (marker cleared): replay continues the
    # already-committed attempt without double-counting.
    second = prepare_next_plan_stage(
        state=reloaded,
        repository_path=repository,
        task_directory=task_directory,
    )
    assert second is not None
    assert second.attempts == 2
    assert _stage_of(repository, "stage-031").attempts == 2
    assert reloaded.stage_attempt_retry_pending is False


# ──────────────────────────────────────────────────────────────────
# 11. The real-R2-shape regression: one lifecycle invocation
# ──────────────────────────────────────────────────────────────────


def _stage_completing_fake(
    tmp_path: Path,
    *,
    plan_capture_directory: Path,
) -> Path:
    """Fake Claude: completes each prompted stage; captures PLAN.json."""

    counter = tmp_path / "call-counter.txt"
    script = tmp_path / "fake-r2-claude.sh"

    script.write_text(
        f"""#!/usr/bin/env bash
set -euo pipefail
COUNT=0
if [ -f "{counter}" ]; then COUNT=$(cat "{counter}"); fi
COUNT=$((COUNT + 1))
echo "$COUNT" > "{counter}"
mkdir -p "{plan_capture_directory}"
cp docs/agent/PLAN.json "{plan_capture_directory}/plan-at-call-$COUNT.json"
STAGE_NUM=$(echo " $* " | grep -oP "Expected stage_number:\\s*\\K[0-9]+" || echo "$COUNT")
OUTCOME="stage_complete"
if echo " $* " | grep -q "Completion Audit"; then OUTCOME="task_complete"; fi

mkdir -p docs/agent
cat > docs/agent/HANDOFF.md <<HANDOFF
# Handoff

## Overall progress
Call $COUNT complete.

## Completed this stage
Planned stage $STAGE_NUM complete.

## Current architecture
Stable.

## Verification
Passed.

## Known issues
None.

## Next actions
Continue.

## Human decision
Question: None
Recommendation: None
Fallback: None

---
_Updated: 2026-08-15T00:00:$(printf '%02d' $((COUNT % 60))):00+00:00_
HANDOFF

cat > docs/agent/STAGE_RESULT.json <<RESULT
{{
  "schema_version": 1,
  "stage_number": $STAGE_NUM,
  "outcome": "$OUTCOME",
  "summary": "planned stage $STAGE_NUM complete",
  "verification": {{"passed": true, "commands": ["true"]}},
  "human_request": null
}}
RESULT

cat <<JSON
{{
  "is_error": false,
  "terminal_reason": "completed",
  "subtype": "success",
  "session_id": "r2-session-$COUNT",
  "num_turns": 1,
  "usage": {{"input_tokens": 100, "output_tokens": 20}},
  "result": "done"
}}
JSON
""",
        encoding="utf-8",
    )
    script.chmod(0o755)
    return script


def test_real_r2_shape_continues_without_manual_resume(
    tmp_path: Path,
) -> None:
    """The exact live-R2 durable shape, ONE lifecycle invocation.

    stage-031 ``in_progress`` 1/3, recovery 2/2 exhausted over
    ``structured_finalizer_invalid``: the single invocation must
    discover the exhaustion, reroute into Development attempt 2/3
    through the normal authorization path, complete stage-031, and
    proceed normally — with no manual second resume anywhere.
    """

    repository, task_directory, state = _setup(tmp_path)

    # Before anything runs: the persisted boundary facts.
    assert _stage_of(repository, "stage-031").attempts == 1
    assert state.recovery_attempt_count == 2

    plan_capture = tmp_path / "plan-captures"
    fake = _stage_completing_fake(
        tmp_path,
        plan_capture_directory=plan_capture,
    )

    final = _continue_autonomous_lifecycle(
        state=state,
        task_directory=task_directory,
        repository_path=repository,
        claude_executable=str(fake),
        max_turns=10,
        max_stages=20,
        lock_fd=-1,
        stages_started=0,
        human_wait_minutes=15,
        wait_for_human_input=True,
    )

    # The lifecycle proceeded normally to completion — one invocation.
    assert final.status == "completed"
    assert final.completed_plan_stages == 33

    saved = load_autonomous_state(task_directory)
    assert saved is not None
    assert saved.status == "completed"

    # stage-031 completed through attempt 2/3 exactly: never 3, never
    # an uncounted call. The authoritative PLAN is re-loaded FRESH from
    # disk after the lifecycle finished — not the in-memory state or a
    # captured call-time copy.
    final_plan = load_autonomous_plan(
        repository,
        expected_task_id=TASK_ID,
    )
    stage_thirty_one = next(
        stage
        for stage in final_plan.stages
        if stage.stage_id == "stage-031"
    )
    assert stage_thirty_one.status == "completed"
    assert stage_thirty_one.attempts == 2
    assert stage_thirty_one.completed_stage_number == 31

    # The next routable stages also proceeded normally.
    for stage_id in ("stage-032", "stage-033"):
        stage = _stage_of(repository, stage_id)
        assert stage.status == "completed"
        assert stage.attempts == 1

    # The Development call that completed stage-031 was authorized
    # BEFORE the model call: PLAN already said 2/3 at call time.
    plan_at_first_call = json.loads(
        (
            plan_capture / "plan-at-call-1.json"
        ).read_text(encoding="utf-8"),
    )
    first_call_stage = next(
        stage
        for stage in plan_at_first_call["stages"]
        if stage["stage_id"] == "stage-031"
    )
    assert first_call_stage["attempts"] == 2
    assert first_call_stage["status"] == "in_progress"

    # Exactly four model calls: Development 2/3 for stage-031, then
    # stage-032, stage-033, and the Completion Audit. No finalizer
    # recovery call (the exhausted epoch was retired, not retried),
    # no extra invocation.
    counter = (tmp_path / "call-counter.txt").read_text(
        encoding="utf-8",
    ).strip()
    assert counter == "4"
    assert final.last_completion_audit_session_id == "r2-session-4"

    # Recovery bookkeeping ended retired; the monotonic per-stage
    # history preserves the two spent attempts.
    assert final.recovery_required is False
    assert final.recovery_attempt_count == 0
    assert final.recovery_attempted_stage is None
    assert final.recovery_attempt_totals_by_stage == {"30": 2}
    assert final.stage_attempt_retry_pending is False
