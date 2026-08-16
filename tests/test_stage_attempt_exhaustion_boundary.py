"""The exhausted stage-attempt boundary must be terminal, never paused.

A live Round-2 run exhausted BOTH budgets of its current logical stage:

    Development attempts   3/3   (PLAN.json ``attempts``/``max_attempts``)
    Recovery attempts      2/2   (per-stage finalizer recovery budget)

after the final Development attempt failed with ``max_turns``. The
framework nevertheless stopped at ``paused + max_turns`` instead of the
already-defined terminal authority
``HUMAN_REQUIRED(development_blocked)`` — and a plain
``autonomous-resume`` could run ANOTHER Development model call while
PLAN still said 3/3, because the in-progress continuation returned the
same stage without committing an attempt.

These tests pin the fixed contract:

- a retryable Development failure (``max_turns`` family) with an
  exhausted stage budget and unavailable recovery escalates
  HUMAN_REQUIRED(development_blocked) inside the SAME invocation;
- one ``autonomous-resume`` of an already-persisted exhausted paused
  checkpoint performs ZERO model calls and escalates durably;
- attempts still below ``max_attempts`` keep the existing contract (no
  premature escalation);
- no commencement seam may start an uncounted attempt N+1;
- a still-available bounded recovery keeps running (the boundary
  targets "no Development authorization remains", not recovery);
- the exhausted budget survives crash/reload.
"""

from __future__ import annotations

import subprocess
from pathlib import Path
from typing import Any

import pytest

import long_agent_orchestrator.cli as cli_module
from long_agent_orchestrator.autonomous_plan import (
    AutonomousPlanDocument,
    AutonomousPlanStage,
    load_autonomous_plan,
    save_autonomous_plan,
)
from long_agent_orchestrator.autonomous_plan_runtime import (
    prepare_next_plan_stage,
)
from long_agent_orchestrator.autonomous_state import (
    AutonomousState,
    load_autonomous_state,
    save_autonomous_state,
)
from long_agent_orchestrator.cli import _task_directory, main
from long_agent_orchestrator.stage_attempt_budget import (
    TERMINATED_DEVELOPMENT_ATTEMPT_RESULTS,
    development_commencement_authorized,
    enforce_exhausted_stage_attempt_boundary,
)

TASK_ID = "exhausted-boundary-task"


# ──────────────────────────────────────────────────────────────────
# Fixtures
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
    readme = repository / "README.md"
    readme.write_text("# test\n", encoding="utf-8")
    _git(repository, "add", "README.md")
    _git(repository, "commit", "-m", "initial")
    return repository


def _plan_stage(
    index: int,
    *,
    status: str = "pending",
    attempts: int = 0,
) -> AutonomousPlanStage:
    values: dict[str, Any] = {
        "stage_id": f"stage-{index:03d}",
        "title": f"Stage {index:03d}",
        "objective": f"Implement bounded stage {index:03d}",
        "dependencies": (
            [] if index == 1 else [f"stage-{index - 1:03d}"]
        ),
        "acceptance_criteria": ["External verification passes"],
        "verification_commands": ["uv run pytest -q"],
        "status": status,
        "attempts": attempts,
        "max_attempts": 3,
        "completed_stage_number": (
            index if status == "completed" else None
        ),
        "last_summary": (
            f"Stage {index:03d} completed"
            if status == "completed"
            else None
        ),
    }
    return AutonomousPlanStage.model_validate(values)


def _write_plan(
    repository: Path,
    *,
    total_stages: int = 2,
    current_attempts: int = 3,
    current_status: str = "in_progress",
) -> None:
    """Persist a plan whose final stage carries the given attempts."""

    stages = [
        _plan_stage(
            index,
            status="completed",
            attempts=1,
        )
        for index in range(1, total_stages)
    ]
    stages.append(
        _plan_stage(
            total_stages,
            status=current_status,
            attempts=current_attempts,
        ),
    )

    save_autonomous_plan(
        repository,
        AutonomousPlanDocument(
            task_id=TASK_ID,
            objective="Exhausted boundary plan",
            revision=1,
            stages=stages,
        ),
    )


def _exhausted_state(
    repository: Path,
    *,
    total_stages: int = 2,
    last_stage_result: str = "max_turns",
) -> AutonomousState:
    """The live-R2 durable shape, generalized to any stage count.

    ``stage_count``/``completed_plan_stages`` point at the completed
    prefix; the current logical stage is ``in_progress`` with its
    budget exhausted; the same-stage recovery chain is exhausted too.
    """

    stage_count = total_stages - 1
    stage_key = str(stage_count)

    state = AutonomousState(
        task_id=TASK_ID,
        repository_path=str(repository),
        task_description="Exhausted stage attempt boundary task",
        base_commit="81e2e32",
        plan_required=True,
        plan_revision=1,
        plan_stage_count=total_stages,
        completed_plan_stages=stage_count,
        current_plan_stage_id=f"stage-{total_stages:03d}",
        current_plan_stage_title=f"Stage {total_stages:03d}",
        stage_count=stage_count,
    )
    state.status = "paused"
    state.handoff_ready = False
    state.last_stage_result = last_stage_result
    state.stage_attempt_retry_pending = False
    state.recovery_required = True
    state.recovery_attempted_stage = stage_count
    state.recovery_attempt_count = 2
    state.recovery_attempt_totals_by_stage = {stage_key: 2}
    return state


def _guarding_claude(
    tmp_path: Path,
    *,
    marker: Path,
) -> Path:
    """A fake Claude executable that records every model invocation."""

    script = tmp_path / "guarding-claude.sh"
    script.write_text(
        f"""#!/usr/bin/env bash
echo "invoked: $*" >> {marker}
echo '{{"is_error": true, "terminal_reason": "max_turns"}}'
""",
        encoding="utf-8",
    )
    script.chmod(0o755)
    return script


# ──────────────────────────────────────────────────────────────────
# TEST 1 — final attempt failure + no recovery escalates in the
# same invocation (the continuous lifecycle loop)
# ──────────────────────────────────────────────────────────────────


def test_final_attempt_failure_without_recovery_escalates(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    repository = _repository(tmp_path)
    task_directory = tmp_path / "task"
    task_directory.mkdir()

    _write_plan(repository)
    state = _exhausted_state(repository)
    save_autonomous_state(state, task_directory)

    def unexpected_development(**_kwargs: object) -> Any:
        raise AssertionError(
            "an exhausted stage budget must not authorize "
            "another Development invocation"
        )

    def unexpected_recovery(**_kwargs: object) -> Any:
        raise AssertionError(
            "an exhausted recovery budget must not start "
            "another finalizer attempt"
        )

    monkeypatch.setattr(
        cli_module,
        "_run_development_stage_once",
        unexpected_development,
    )
    monkeypatch.setattr(
        cli_module,
        "_recover_stage_once",
        unexpected_recovery,
    )

    final = cli_module._continuous_loop(
        state=load_autonomous_state(task_directory)
        or state,
        task_directory=task_directory,
        repository_path=repository,
        claude_executable="fake-claude",
        max_turns=10,
        max_stages=5,
        lock_fd=-1,
        stages_started=0,
    )

    # The already-known exhaustion escalates inside this invocation.
    assert final.status == "human_required"
    assert final.human_required_reason == "development_blocked"
    detail = final.human_required_detail or ""
    assert "stage-002" in detail
    assert "3/3" in detail

    # Durable: the macro state survives reload.
    reloaded = load_autonomous_state(task_directory)
    assert reloaded is not None
    assert reloaded.status == "human_required"
    assert reloaded.human_required_reason == "development_blocked"

    # PLAN budget was never inflated and no attempt 4 was committed.
    plan = load_autonomous_plan(
        repository,
        expected_task_id=TASK_ID,
    )
    assert plan.stages[1].attempts == 3
    assert plan.stages[1].status == "in_progress"


def test_recovery_node_applies_boundary_when_recovery_unavailable(
    tmp_path: Path,
) -> None:
    """The recovery seam itself escalates instead of pausing."""

    repository = _repository(tmp_path)
    task_directory = tmp_path / "task"
    task_directory.mkdir()

    _write_plan(repository)
    state = _exhausted_state(repository)
    save_autonomous_state(state, task_directory)

    result_state, directive = cli_module._run_recovery_once(
        state=state,
        task_directory=task_directory,
        repository_path=repository,
        claude_executable="fake-claude",
        max_turns=10,
        human_wait_minutes=15,
    )

    assert directive == "break"
    assert result_state.status == "human_required"
    assert result_state.human_required_reason == "development_blocked"


# ──────────────────────────────────────────────────────────────────
# TEST 2 — one autonomous-resume of the old persisted paused
# checkpoint: zero model calls, durable escalation
# ──────────────────────────────────────────────────────────────────


def test_old_paused_exhausted_checkpoint_resume_escalates(
    tmp_path: Path,
) -> None:
    repository = _repository(tmp_path)
    state_root = tmp_path / "state"
    task_directory = _task_directory(state_root, TASK_ID)
    task_directory.mkdir(parents=True)

    # The exact live-R2 scale: stage-030 of a 30-stage plan.
    _write_plan(repository, total_stages=30)
    state = _exhausted_state(repository, total_stages=30)
    save_autonomous_state(state, task_directory)

    marker = tmp_path / "model-calls.txt"
    fake_claude = _guarding_claude(tmp_path, marker=marker)

    exit_code = main(
        [
            "autonomous-resume",
            "--task-id",
            TASK_ID,
            "--state-root",
            str(state_root),
            "--claude-executable",
            str(fake_claude),
        ]
    )

    # HUMAN_REQUIRED uses its dedicated exit code (3).
    assert exit_code == 3

    # ZERO model invocations: no Development call, no finalizer call.
    assert not marker.exists()

    saved = load_autonomous_state(task_directory)
    assert saved is not None
    assert saved.status == "human_required"
    assert saved.human_required_reason == "development_blocked"
    detail = saved.human_required_detail or ""
    assert "stage-030" in detail
    assert "3/3" in detail

    # The persisted Stage budget was never reset nor exceeded.
    plan = load_autonomous_plan(
        repository,
        expected_task_id=TASK_ID,
    )
    stage_thirty = plan.stages[29]
    assert stage_thirty.attempts == 3
    assert stage_thirty.max_attempts == 3
    assert stage_thirty.status == "in_progress"


# ──────────────────────────────────────────────────────────────────
# TEST 3 — attempts below max keep the existing contract
# ──────────────────────────────────────────────────────────────────


def test_attempt_two_of_three_is_still_authorized(
    tmp_path: Path,
) -> None:
    repository = _repository(tmp_path)
    task_directory = tmp_path / "task"
    task_directory.mkdir()

    _write_plan(repository, current_attempts=2)

    state = _exhausted_state(repository)
    # The 2-of-3 shape does not carry an exhausted recovery chain in
    # the same stage; only the attempt budget differs.
    state.recovery_required = True
    save_autonomous_state(state, task_directory)

    # The Stage Attempt Controller still authorizes Development.
    assert development_commencement_authorized(
        state,
        repository,
        task_directory,
    )

    # With the recovery chain exhausted, the recovery-unavailable seam
    # no longer pauses: recovery exhaustion is not an operator
    # boundary, so the SAME invocation reroutes into the next (and
    # final) authorized Development attempt instead of prematurely
    # escalating.
    result_state, directive = cli_module._run_recovery_once(
        state=state,
        task_directory=task_directory,
        repository_path=repository,
        claude_executable="fake-claude",
        max_turns=10,
        human_wait_minutes=15,
    )

    assert directive == "continue"
    assert result_state.status == "paused"
    assert result_state.human_required_reason is None
    assert result_state.stage_attempt_retry_pending is True
    assert result_state.recovery_attempt_count == 0
    assert result_state.recovery_attempted_stage is None
    assert result_state.recovery_attempt_totals_by_stage == {"1": 2}

    # The in-progress continuation seam commits exactly one final
    # attempt through the retry marker: 2/3 -> 3/3, never 4.
    resumed = prepare_next_plan_stage(
        state=result_state,
        repository_path=repository,
        task_directory=task_directory,
    )
    assert resumed is not None
    assert resumed.stage_id == "stage-002"
    assert resumed.attempts == 3
    assert result_state.stage_attempt_retry_pending is False

    # A third exhausted failure now escalates through the existing
    # terminal authority — attempt 4 remains impossible.
    result_state.last_stage_result = "max_turns"
    assert enforce_exhausted_stage_attempt_boundary(
        result_state,
        repository,
        task_directory,
    )
    assert result_state.status == "human_required"
    assert result_state.human_required_reason == (
        "development_blocked"
    )


# ──────────────────────────────────────────────────────────────────
# TEST 4 — no commencement seam may launch attempt 4
# ──────────────────────────────────────────────────────────────────


def test_prepare_next_plan_stage_refuses_attempt_four(
    tmp_path: Path,
) -> None:
    repository = _repository(tmp_path)
    task_directory = tmp_path / "task"
    task_directory.mkdir()

    _write_plan(repository)
    state = _exhausted_state(repository)
    save_autonomous_state(state, task_directory)

    assert not development_commencement_authorized(
        state,
        repository,
        task_directory,
    )

    resumed = prepare_next_plan_stage(
        state=state,
        repository_path=repository,
        task_directory=task_directory,
    )

    # The Controller escalated instead of returning a stage to run.
    assert resumed is None
    assert state.status == "human_required"
    assert state.human_required_reason == "development_blocked"

    reloaded = load_autonomous_state(task_directory)
    assert reloaded is not None
    assert reloaded.status == "human_required"

    plan = load_autonomous_plan(
        repository,
        expected_task_id=TASK_ID,
    )
    assert plan.stages[1].attempts == 3


def test_authorized_continuation_shapes_still_pass(
    tmp_path: Path,
) -> None:
    """Only the terminated-exhausted shape loses authorization."""

    repository = _repository(tmp_path)
    task_directory = tmp_path / "task"
    task_directory.mkdir()
    _write_plan(repository)

    base = _exhausted_state(repository)

    # Crash replay of an in-flight committed attempt: the recorded
    # result predates the attempt and never terminated it.
    crash_replay = base.model_copy(deep=True)
    crash_replay.status = "paused"
    crash_replay.handoff_ready = True
    crash_replay.last_stage_result = "stage_complete"
    assert development_commencement_authorized(
        crash_replay,
        repository,
        task_directory,
    )

    # Same-stage retry results keep their own commit seam, including
    # crash replay after that commit cleared the marker.
    retry_replay = base.model_copy(deep=True)
    retry_replay.last_stage_result = (
        "finalizer_stage_acceptance_incomplete"
    )
    assert development_commencement_authorized(
        retry_replay,
        repository,
        task_directory,
    )

    pending_retry = base.model_copy(deep=True)
    pending_retry.stage_attempt_retry_pending = True
    assert development_commencement_authorized(
        pending_retry,
        repository,
        task_directory,
    )

    # A non-terminal recorded result never blocks commencement.
    interrupted = base.model_copy(deep=True)
    interrupted.last_stage_result = "interrupted"
    assert development_commencement_authorized(
        interrupted,
        repository,
        task_directory,
    )

    # Legacy no-PLAN tasks keep the historical resume semantics.
    legacy = base.model_copy(deep=True)
    legacy.plan_required = False
    assert development_commencement_authorized(
        legacy,
        repository,
        task_directory,
    )

    # Missing PLAN stays owned by the plan_invalid seams.
    missing_plan = base.model_copy(deep=True)
    assert development_commencement_authorized(
        missing_plan,
        tmp_path / "absent-repository",
        task_directory,
    )

    # A pending stage goes through begin_plan_stage's own budget
    # enforcement instead.
    _write_plan(repository, current_status="pending")
    pending_stage = base.model_copy(deep=True)
    assert development_commencement_authorized(
        pending_stage,
        repository,
        task_directory,
    )


# ──────────────────────────────────────────────────────────────────
# TEST 5 — available bounded recovery still runs
# ──────────────────────────────────────────────────────────────────


def test_enforcement_helper_escalates_and_settles(
    tmp_path: Path,
) -> None:
    """Direct authority coverage for the shared helper both seams use."""

    repository = _repository(tmp_path)
    task_directory = tmp_path / "task"
    task_directory.mkdir()

    _write_plan(repository)
    state = _exhausted_state(repository)
    save_autonomous_state(state, task_directory)

    assert enforce_exhausted_stage_attempt_boundary(
        state,
        repository,
        task_directory,
    )
    assert state.status == "human_required"
    assert state.human_required_reason == "development_blocked"

    reloaded = load_autonomous_state(task_directory)
    assert reloaded is not None
    assert reloaded.status == "human_required"
    assert reloaded.human_required_reason == "development_blocked"

    # The escalated macro state is itself terminal for the helper: no
    # escalation loop.
    assert not enforce_exhausted_stage_attempt_boundary(
        reloaded,
        repository,
        task_directory,
    )


def test_available_recovery_still_runs_at_exhausted_attempts(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    """3/3 attempts with recovery budget left: recovery, not escalation."""

    repository = _repository(tmp_path)
    task_directory = tmp_path / "task"
    task_directory.mkdir()

    _write_plan(repository)
    state = _exhausted_state(repository)

    # One recovery attempt already spent this stage; one remains.
    state.recovery_attempt_count = 1
    state.recovery_attempt_totals_by_stage = {"1": 1}
    save_autonomous_state(state, task_directory)

    # Development authorization is gone (3/3 over a terminated
    # attempt), but that fact alone must NOT escalate: recovery is a
    # finalizer continuation, never Development, and its own budget
    # still governs. The composition happens at the seams.
    assert not development_commencement_authorized(
        state,
        repository,
        task_directory,
    )
    assert state.status == "paused"

    recovered_calls: list[int] = []

    def scripted_recovery(
        *,
        state: AutonomousState,
        task_directory: Path,
        **_kwargs: object,
    ) -> tuple[AutonomousState, None]:
        recovered_calls.append(1)
        save_autonomous_state(state, task_directory)
        return state, None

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

    # The eligible bounded recovery attempt actually ran.
    assert recovered_calls == [1]
    assert directive == "break"
    assert result_state.status == "paused"
    assert result_state.human_required_reason is None


def test_terminated_result_set_membership() -> None:
    """The boundary targets the retryable Development failure family."""

    assert "max_turns" in TERMINATED_DEVELOPMENT_ATTEMPT_RESULTS
    assert "no_marker" in TERMINATED_DEVELOPMENT_ATTEMPT_RESULTS
    assert (
        "structured_finalizer_invalid"
        in TERMINATED_DEVELOPMENT_ATTEMPT_RESULTS
    )

    # Same-stage retry results keep their own commit seam.
    assert (
        "verification_failed"
        not in TERMINATED_DEVELOPMENT_ATTEMPT_RESULTS
    )
    assert (
        "finalizer_stage_acceptance_incomplete"
        not in TERMINATED_DEVELOPMENT_ATTEMPT_RESULTS
    )
    # Successful and operator shapes never terminate an attempt.
    assert (
        "stage_complete"
        not in TERMINATED_DEVELOPMENT_ATTEMPT_RESULTS
    )
    assert (
        "interrupted"
        not in TERMINATED_DEVELOPMENT_ATTEMPT_RESULTS
    )


# ──────────────────────────────────────────────────────────────────
# TEST 6 — crash/reload keeps the budget exhausted
# ──────────────────────────────────────────────────────────────────


def test_exhausted_state_routes_to_recovery_not_development() -> None:
    """Routing keeps sending the exhausted shape to bounded recovery.

    The escalation lives in the Stage Attempt Controller authority the
    recovery node applies, not in a routing-table change.
    """

    from long_agent_orchestrator.autonomous_routing import (
        decide_autonomous_next_action,
    )

    state = AutonomousState(
        task_id=TASK_ID,
        repository_path="/tmp/absent",
        task_description="routing shape",
        base_commit="abc",
        status="paused",
        plan_required=True,
        handoff_ready=False,
        last_stage_result="max_turns",
    )

    assert (
        decide_autonomous_next_action(
            state,
            stages_started=0,
            max_stages=5,
        )
        == "run_recovery"
    )


def test_exhausted_budget_survives_crash_and_reload(
    tmp_path: Path,
) -> None:
    repository = _repository(tmp_path)
    task_directory = tmp_path / "task"
    task_directory.mkdir()

    _write_plan(repository, total_stages=30)
    save_autonomous_state(
        _exhausted_state(repository, total_stages=30),
        task_directory,
    )

    # Simulate a fresh process: reload every durable fact.
    reloaded = load_autonomous_state(task_directory)
    assert reloaded is not None
    assert reloaded.status == "paused"
    assert reloaded.last_stage_result == "max_turns"
    assert reloaded.stage_attempt_retry_pending is False

    plan = load_autonomous_plan(
        repository,
        expected_task_id=TASK_ID,
    )
    assert plan.stages[29].attempts == 3
    assert plan.stages[29].max_attempts == 3

    # The boundary is re-derived from the reloaded durable facts.
    assert not development_commencement_authorized(
        reloaded,
        repository,
        task_directory,
    )

    result_state, directive = cli_module._run_recovery_once(
        state=reloaded,
        task_directory=task_directory,
        repository_path=repository,
        claude_executable="fake-claude",
        max_turns=10,
        human_wait_minutes=15,
    )
    assert directive == "break"
    assert result_state.status == "human_required"
    assert result_state.human_required_reason == "development_blocked"

    # A repeated resume of the escalated task stays fail closed.
    saved = load_autonomous_state(task_directory)
    assert saved is not None
    assert saved.status == "human_required"
