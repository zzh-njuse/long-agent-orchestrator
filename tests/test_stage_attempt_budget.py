"""Phase 3D tests: stage-local bounded retry + global stage budget.

Core invariant under test:

    LOGICAL_STAGE != DEVELOPMENT_ATTEMPT

- one logical PLAN stage may consume several Development attempts;
- the global ``max_stages`` budget counts only DISTINCT logical stages;
- the stage-local budget (PLAN.json ``attempts`` / ``max_attempts``,
  design default 3) bounds attempts per logical stage;
- exhaustion escalates HUMAN_REQUIRED(development_blocked), never
  attempt N+1, never silent global-budget consumption;
- replay/crash/resume never double-counts a committed attempt;
- stage retries never touch ``repair_round`` and Auditor protocol/API
  retries never consume stage attempts.

Mandated scenarios:

- TEST 1  historical Delta shape (3 attempts, one logical stage)
- TEST 2  exhausted budget -> HUMAN_REQUIRED development_blocked
- TEST 3  next logical stage resets the local budget
- TEST 4  resume does not reset / re-count attempts
- TEST 5  replay safety
- TEST 6  global max_stages counts distinct logical stages only
- TEST 7  third logical stage blocked by the global budget
- TEST 8  repair budget isolation
- TEST 9  Auditor protocol/API retry isolation
- TEST 10 recovery behavior
- TEST 11 successful first attempt (baseline behavior)
- TEST 12 legacy compatibility
- TEST 13 durable state observability
- TEST 14 task-audit repair development isolation
"""

from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import long_agent_orchestrator.cli as cli_module
from long_agent_orchestrator.autonomous_development_stage import (
    DevelopmentStageService,
)
from long_agent_orchestrator.autonomous_graph_handlers import (
    create_autonomous_runtime_action_handlers,
)
from long_agent_orchestrator.autonomous_graph_store import (
    run_autonomous_graph_control_step,
)
from long_agent_orchestrator.autonomous_plan import (
    AutonomousPlanDocument,
    AutonomousPlanStage,
    get_plan_stage,
    load_autonomous_plan,
    save_autonomous_plan,
    save_plan_runtime_snapshot,
)
from long_agent_orchestrator.autonomous_plan_runtime import (
    apply_plan_progress,
    prepare_next_plan_stage,
)
from long_agent_orchestrator.autonomous_recovery import (
    RecoveryService,
    can_attempt_recovery,
)
from long_agent_orchestrator.autonomous_routing import (
    decide_autonomous_next_action,
)
from long_agent_orchestrator.autonomous_runtime import (
    AutonomousInvocationContext,
)
from long_agent_orchestrator.autonomous_stage_outcome import (
    StageOutcomeProcessor,
)
from long_agent_orchestrator.autonomous_state import (
    AutonomousState,
    load_autonomous_state,
    save_autonomous_state,
)
from long_agent_orchestrator.finalizer_result import (
    FinalizerResultDocument,
)
from long_agent_orchestrator.repair_budget import (
    current_repair_round,
)
from long_agent_orchestrator.stage_attempt_budget import (
    SAME_STAGE_RETRY_RESULTS,
    current_stage_attempt_context,
    is_same_stage_retry_result,
    record_retryable_stage_attempt_failure,
)
from long_agent_orchestrator.stage_result import (
    StageResultDocument,
    VerificationResult,
)
from long_agent_orchestrator.stage_runner import (
    STAGE_COMPLETE_RESULT,
    StageResult,
)
from long_agent_orchestrator.structured_finalizer import (
    StructuredFinalizerRunResult,
)
from long_agent_orchestrator.verification import (
    VerificationCommandResult,
    VerificationRunResult,
    save_verification_result,
)

TASK_ID = "phase-3d-task"

STAGE_RESULT_INVALID = StageResult("stage_result_invalid")


# ──────────────────────────────────────────────────────────────────
# Fixtures / fakes
# ──────────────────────────────────────────────────────────────────


def _plan_stage(
    index: int,
    *,
    repair_for: tuple[str, ...] = (),
    **overrides: Any,
) -> AutonomousPlanStage:
    values: dict[str, Any] = {
        "stage_id": f"stage-{index:03d}",
        "title": f"Stage {index:03d}",
        "objective": f"Implement bounded stage {index:03d}",
        "acceptance_criteria": ["External verification passes"],
        "verification_commands": ["uv run pytest"],
        "repair_for": list(repair_for),
    }
    values.update(overrides)
    return AutonomousPlanStage.model_validate(values)


def _write_plan(
    repository: Path,
    stages: list[AutonomousPlanStage],
    *,
    revision: int = 1,
) -> AutonomousPlanDocument:
    plan = AutonomousPlanDocument(
        task_id=TASK_ID,
        objective="Phase 3D bounded retry plan",
        revision=revision,
        stages=stages,
    )
    save_autonomous_plan(repository, plan)
    return plan


def _write_verification(
    task_directory: Path,
    repository: Path,
    *,
    stage_id: str,
    passed: bool,
) -> None:
    status = "passed" if passed else "failed"
    result = VerificationRunResult(
        schema_version=1,
        stage_id=stage_id,
        repository_path=str(repository),
        started_at="2026-08-06T00:00:00+00:00",
        completed_at="2026-08-06T00:01:00+00:00",
        status=status,
        passed=passed,
        commands=(
            VerificationCommandResult(
                command="uv run pytest",
                executed_command="uv run pytest",
                status=("passed" if passed else "failed"),
                exit_code=(0 if passed else 1),
                stdout=(
                    "1450 passed"
                    if passed
                    else "18 passed, 1 failed"
                ),
                stderr=(
                    ""
                    if passed
                    else "acceptance criterion still failing"
                ),
                duration_seconds=1.0,
            ),
        ),
        error=None,
    )
    save_verification_result(task_directory, result)


def _state(
    repository: Path,
    task_directory: Path,
    **overrides: Any,
) -> AutonomousState:
    values: dict[str, Any] = {
        "task_id": TASK_ID,
        "repository_path": str(repository),
        "task_description": "Phase 3D stage-local retry task",
        "base_commit": "81e2e32",
        "status": "paused",
        "plan_required": True,
        "handoff_ready": True,
        "last_stage_result": "stage_complete",
    }
    values.update(overrides)
    state = AutonomousState.model_validate(values)
    save_autonomous_state(state, task_directory)
    return state


def _fake_outcome() -> SimpleNamespace:
    return SimpleNamespace(
        retry_exhausted=False,
        result=SimpleNamespace(
            session_id=None,
            terminal_reason=None,
            subtype=None,
        ),
    )


class FakeStageExecution:
    """Scripted Development invocations (no Claude)."""

    def __init__(
        self,
        task_directory: Path,
        repository: Path,
        script: list[str],
    ) -> None:
        self.task_directory = task_directory
        self.repository = repository
        self.script = list(script)
        self.calls: list[dict[str, Any]] = []

    def run(self, **kwargs: Any) -> tuple[Any, Any, Any, Any]:
        state: AutonomousState = kwargs["state"]
        behavior = self.script.pop(0)

        stage_id = state.current_plan_stage_id or "stage-001"
        plan_attempts = None
        try:
            plan = load_autonomous_plan(
                self.repository,
                expected_task_id=TASK_ID,
            )
            for stage in plan.stages:
                if stage.stage_id == stage_id:
                    plan_attempts = stage.attempts
        except Exception:
            plan_attempts = None

        self.calls.append(
            {
                "behavior": behavior,
                "prompt": kwargs["prompt"],
                "stage_id": stage_id,
                "plan_attempts_at_call": plan_attempts,
            }
        )

        if behavior == "succeed":
            state.stage_count += 1
            state.status = "paused"
            state.handoff_ready = True
            state.last_stage_result = "stage_complete"
            state.failure_kind = None
            save_autonomous_state(state, self.task_directory)
            _write_verification(
                self.task_directory,
                self.repository,
                stage_id=stage_id,
                passed=True,
            )
            document = StageResultDocument(
                schema_version=1,
                stage_number=state.stage_count,
                outcome="stage_complete",
                summary=f"Completed {stage_id}",
                verification=VerificationResult(
                    passed=True,
                    commands=["uv run pytest"],
                ),
                human_request=None,
            )
            return state, STAGE_COMPLETE_RESULT, document, _fake_outcome()

        # Failed development invocation: no trustworthy handoff.
        state.status = "paused"
        state.handoff_ready = False
        state.last_stage_result = "stage_result_invalid"
        state.failure_kind = None
        save_autonomous_state(state, self.task_directory)
        _write_verification(
            self.task_directory,
            self.repository,
            stage_id=stage_id,
            passed=False,
        )
        return state, STAGE_RESULT_INVALID, None, _fake_outcome()


class FakeStructuredFinalizer:
    """Scripted structured-finalizer verdicts (no Claude)."""

    def __init__(self, script: list[bool]) -> None:
        # True -> current_stage_acceptance_incomplete verdict.
        self.script = list(script)
        self.calls = 0

    def run(self, **kwargs: Any) -> StructuredFinalizerRunResult:
        self.calls += 1
        acceptance_incomplete = self.script.pop(0)
        state: AutonomousState = kwargs["state"]

        if acceptance_incomplete:
            finalizer_document = FinalizerResultDocument(
                schema_version=1,
                summary="Acceptance criterion still failing",
                sections=(),
                current_stage_acceptance_incomplete=True,
                acceptance_gap_reason=(
                    "External verification reports 18 passed, "
                    "1 failed for the current stage acceptance "
                    "criterion."
                ),
                human_request=None,
            )
            return StructuredFinalizerRunResult(
                state=state,
                stage_result=STAGE_RESULT_INVALID,
                stage_document=None,
                finalizer_document=finalizer_document,
                outcome=_fake_outcome(),
            )

        finalizer_document = FinalizerResultDocument(
            schema_version=1,
            summary="Stage finalized by recovery",
            sections=(),
            current_stage_acceptance_incomplete=False,
            acceptance_gap_reason=None,
            human_request=None,
        )
        stage_document = StageResultDocument(
            schema_version=1,
            stage_number=state.stage_count + 1,
            outcome="stage_complete",
            summary="Recovered stage handoff",
            verification=VerificationResult(
                passed=True,
                commands=["uv run pytest"],
            ),
            human_request=None,
        )
        return StructuredFinalizerRunResult(
            state=state,
            stage_result=STAGE_COMPLETE_RESULT,
            stage_document=stage_document,
            finalizer_document=finalizer_document,
            outcome=_fake_outcome(),
        )


def _runtime(
    repository: Path,
    task_directory: Path,
) -> AutonomousInvocationContext:
    return AutonomousInvocationContext(
        task_directory=task_directory,
        repository_path=repository,
        claude_executable="fake-claude",
    )


def _passed_validation() -> SimpleNamespace:
    return SimpleNamespace(passed=True)


def _make_services(
    repository: Path,
    task_directory: Path,
    *,
    development_script: list[str],
    finalizer_script: list[bool],
) -> tuple[
    DevelopmentStageService,
    FakeStageExecution,
    FakeStructuredFinalizer,
    RecoveryService,
]:
    runtime = _runtime(repository, task_directory)
    fake_execution = FakeStageExecution(
        task_directory,
        repository,
        development_script,
    )
    fake_finalizer = FakeStructuredFinalizer(finalizer_script)

    def validate_stage_handoff(
        repo: Path,
        task_dir: Path,
        stage_result: StageResult,
    ) -> tuple[StageResult, Any]:
        return stage_result, _passed_validation()

    def format_validation_errors(validation: Any) -> str:
        return "handoff invalid"

    def apply_plan_progress_callback(
        state: AutonomousState,
        repo: Path,
        task_dir: Path,
        stage_result: StageResult,
        stage_document: StageResultDocument | None,
    ) -> StageResult:
        return apply_plan_progress(
            state=state,
            repository_path=repo,
            task_directory=task_dir,
            stage_result=stage_result,
            stage_document=stage_document,
        )

    def process_human_requests(
        state: AutonomousState,
        task_dir: Path,
        repo: Path,
        human_wait_minutes: int,
        stage_document: StageResultDocument | None,
    ) -> str:
        return "continue"

    def can_attempt_recovery_callback(
        state: AutonomousState,
        stage_result: StageResult,
        allow_incomplete_result: bool,
    ) -> bool:
        return can_attempt_recovery(
            state=state,
            stage_result=stage_result,
            allow_incomplete_result=allow_incomplete_result,
        )

    recovery_service = RecoveryService(
        runtime=runtime,
        stage_execution=fake_execution,  # type: ignore[arg-type]
        load_current_plan_stage=(
            lambda state, repo: (
                _load_current_plan_stage(state, repo)
            )
        ),
        validate_stage_handoff=validate_stage_handoff,
        format_validation_errors=format_validation_errors,
        apply_plan_progress=apply_plan_progress_callback,
        finalizer_max_turns=30,
        structured_finalizer=fake_finalizer,
    )

    def recover_stage_once_callback(
        state: AutonomousState,
        max_turns: int,
    ) -> tuple[AutonomousState, StageResultDocument | None]:
        return recovery_service.recover_stage_once(
            state=state,
            max_turns=max_turns,
        )

    outcome_processor = StageOutcomeProcessor(
        runtime=runtime,
        validate_stage_handoff=validate_stage_handoff,
        format_validation_errors=format_validation_errors,
        apply_plan_progress=apply_plan_progress_callback,
        process_post_stage_human_requests=(
            process_human_requests
        ),
        can_attempt_recovery=can_attempt_recovery_callback,
        recover_stage_once=recover_stage_once_callback,
        create_pending=(
            lambda state, task_dir, minutes, document: False
        ),
    )

    service = DevelopmentStageService(
        runtime=runtime,
        stage_execution=fake_execution,  # type: ignore[arg-type]
        outcome_processor=outcome_processor,
        prepare_next_plan_stage=(
            lambda state, repo, task_dir: (
                prepare_next_plan_stage(
                    state=state,
                    repository_path=repo,
                    task_directory=task_dir,
                )
            )
        ),
        prepare_stage=(
            lambda repo, task_dir, state: None
        ),
        build_retry_context=(
            lambda *, state, task_directory, plan_stage: (
                current_stage_attempt_context(plan_stage)
            )
        ),
    )

    return (
        service,
        fake_execution,
        fake_finalizer,
        recovery_service,
    )


def _load_current_plan_stage(
    state: AutonomousState,
    repository: Path,
) -> AutonomousPlanStage | None:
    from long_agent_orchestrator.autonomous_plan import (
        get_plan_stage,
    )

    if not state.plan_required or state.current_plan_stage_id is None:
        return None
    try:
        plan = load_autonomous_plan(
            repository,
            expected_task_id=state.task_id,
        )
        return get_plan_stage(plan, state.current_plan_stage_id)
    except FileNotFoundError:
        return None


def _run_loop(
    *,
    state: AutonomousState,
    task_directory: Path,
    repository: Path,
    service: DevelopmentStageService,
    max_stages: int,
    stages_started: int,
    recovery_service: RecoveryService | None = None,
) -> tuple[AutonomousState, int]:
    """Drive the real persisted graph control loop with one service."""

    def development_handler(
        *,
        state: AutonomousState,
        stages_started: int,
        task_directory: Path,
        repository_path: Path,
        claude_executable: str,
        max_turns: int,
        human_wait_minutes: int,
    ) -> tuple[AutonomousState, int, Any]:
        return service.run_once(
            state=state,
            stages_started=stages_started,
            max_turns=max_turns,
            human_wait_minutes=human_wait_minutes,
        )

    def recovery_handler(
        *,
        state: AutonomousState,
        task_directory: Path,
        repository_path: Path,
        claude_executable: str,
        max_turns: int,
        human_wait_minutes: int,
    ) -> tuple[AutonomousState, Any]:
        assert recovery_service is not None
        updated, _document = recovery_service.recover_stage_once(
            state=state,
            max_turns=max_turns,
        )
        if (
            updated.handoff_ready
            and updated.last_stage_result
            in ("stage_complete", "task_complete")
        ):
            return updated, "continue"
        updated.status = "paused"
        save_autonomous_state(updated, task_directory)
        return updated, "break"

    def waiting_input_handler(**kwargs: Any) -> Any:
        raise AssertionError("waiting_input was not expected")

    handlers = create_autonomous_runtime_action_handlers(
        task_directory=task_directory,
        repository_path=repository,
        waiting_input_handler=waiting_input_handler,
        development_stage_handler=development_handler,
        recovery_handler=recovery_handler,
        claude_executable="fake-claude",
        max_turns=40,
        human_wait_minutes=15,
    )

    while True:
        step = run_autonomous_graph_control_step(
            autonomous_state=state,
            stages_started=stages_started,
            max_stages=max_stages,
            task_directory=task_directory,
            action_handlers=handlers,
        )
        state = step.autonomous_state
        stages_started = step.stages_started

        if step.loop_directive == "break":
            break
        assert step.loop_directive == "continue"

    return state, stages_started


def _setup_two_stage_plan(
    repository: Path,
    task_directory: Path,
    *,
    first_completed: bool = True,
) -> None:
    stages = [
        _plan_stage(
            1,
            status=("completed" if first_completed else "pending"),
            attempts=(1 if first_completed else 0),
            completed_stage_number=(1 if first_completed else None),
            last_summary=(
                "Stage 001 completed" if first_completed else None
            ),
        ),
        _plan_stage(2),
    ]
    _write_plan(repository, stages)


# ──────────────────────────────────────────────────────────────────
# TEST 1 — historical Delta shape
# ──────────────────────────────────────────────────────────────────


def test_delta_shape_three_attempts_consume_one_global_stage(
    tmp_path: Path,
) -> None:
    repository = tmp_path / "repo"
    repository.mkdir()
    task_directory = tmp_path / "task"
    task_directory.mkdir()

    _setup_two_stage_plan(repository, task_directory)
    state = _state(
        repository,
        task_directory,
        stage_count=1,
        completed_plan_stages=1,
        current_plan_stage_id=None,
    )

    service, fake_execution, fake_finalizer, _recovery = (
        _make_services(
            repository,
            task_directory,
            development_script=[
                "fail",
                "fail",
                "succeed",
            ],
            finalizer_script=[True, True],
        )
    )

    final_state, stages_started = _run_loop(
        state=state,
        task_directory=task_directory,
        repository=repository,
        service=service,
        max_stages=3,
        stages_started=1,
    )

    # Three automatic development attempts, no manual resume.
    assert len(fake_execution.calls) == 3
    assert fake_finalizer.calls == 2

    # Same logical stage identity for every attempt.
    assert all(
        call["stage_id"] == "stage-002"
        for call in fake_execution.calls
    )

    # Global stage budget: stage-001 (pre-loop) + stage-002 once.
    assert stages_started == 2

    # PLAN advanced exactly once; attempts durably recorded.
    plan = load_autonomous_plan(
        repository,
        expected_task_id=TASK_ID,
    )
    stage_two = plan.stages[1]
    assert stage_two.status == "completed"
    assert stage_two.attempts == 3
    assert stage_two.completed_stage_number == 2
    assert final_state.completed_plan_stages == 2
    assert final_state.status == "paused"
    assert final_state.last_stage_result == "plan_exhausted"

    # Retry prompts carried attempt context for attempts 2 and 3.
    assert "Stage attempt: 2 of 3" in fake_execution.calls[1]["prompt"]
    assert "Stage attempt: 3 of 3" in fake_execution.calls[2]["prompt"]


# ──────────────────────────────────────────────────────────────────
# TEST 2 — exhausted budget
# ──────────────────────────────────────────────────────────────────


def test_exhausted_budget_escalates_human_required(
    tmp_path: Path,
) -> None:
    repository = tmp_path / "repo"
    repository.mkdir()
    task_directory = tmp_path / "task"
    task_directory.mkdir()

    _setup_two_stage_plan(repository, task_directory)
    state = _state(
        repository,
        task_directory,
        stage_count=1,
        completed_plan_stages=1,
        current_plan_stage_id=None,
    )

    service, fake_execution, _finalizer, _recovery = _make_services(
        repository,
        task_directory,
        development_script=["fail", "fail", "fail", "fail"],
        finalizer_script=[True, True, True],
    )

    final_state, stages_started = _run_loop(
        state=state,
        task_directory=task_directory,
        repository=repository,
        service=service,
        max_stages=5,
        stages_started=1,
    )

    # No attempt 4.
    assert len(fake_execution.calls) == 3

    # Durable fail closed: HUMAN_REQUIRED development_blocked.
    assert final_state.status == "human_required"
    assert final_state.human_required_reason == "development_blocked"
    detail = final_state.human_required_detail or ""
    assert "stage-002" in detail
    assert "3/3" in detail
    assert "acceptance" in detail.casefold() or "failure" in (
        detail.casefold()
    )

    # Global budget: only the first attempt consumed a slot.
    assert stages_started == 2

    # PLAN stage is not marked completed; attempts exhausted.
    plan = load_autonomous_plan(
        repository,
        expected_task_id=TASK_ID,
    )
    stage_two = plan.stages[1]
    assert stage_two.status == "in_progress"
    assert stage_two.attempts == 3

    # Persisted state survives reload.
    reloaded = load_autonomous_state(task_directory)
    assert reloaded is not None
    assert reloaded.status == "human_required"
    assert reloaded.human_required_reason == "development_blocked"


# ──────────────────────────────────────────────────────────────────
# TEST 3 — next logical stage resets the local budget
# ──────────────────────────────────────────────────────────────────


def test_next_logical_stage_starts_with_fresh_budget(
    tmp_path: Path,
) -> None:
    repository = tmp_path / "repo"
    repository.mkdir()
    task_directory = tmp_path / "task"
    task_directory.mkdir()

    stages = [
        _plan_stage(1),
        _plan_stage(2),
    ]
    _write_plan(repository, stages)
    state = _state(
        repository,
        task_directory,
        stage_count=0,
        completed_plan_stages=0,
        current_plan_stage_id=None,
    )

    service, fake_execution, _finalizer, _recovery = _make_services(
        repository,
        task_directory,
        development_script=[
            "fail",
            "fail",
            "succeed",
            "succeed",
        ],
        finalizer_script=[True, True],
    )

    final_state, stages_started = _run_loop(
        state=state,
        task_directory=task_directory,
        repository=repository,
        service=service,
        max_stages=4,
        stages_started=0,
    )

    plan = load_autonomous_plan(
        repository,
        expected_task_id=TASK_ID,
    )
    stage_one, stage_two = plan.stages

    # Stage A used all three attempts; stage B restarted at attempt 1.
    assert stage_one.status == "completed"
    assert stage_one.attempts == 3
    assert stage_two.status == "completed"
    assert stage_two.attempts == 1

    # Stage B's invocation saw attempt 1 of 3, not attempt 4.
    stage_b_call = fake_execution.calls[3]
    assert stage_b_call["stage_id"] == "stage-002"
    assert stage_b_call["plan_attempts_at_call"] == 1

    assert final_state.completed_plan_stages == 2
    assert stages_started == 2


# ──────────────────────────────────────────────────────────────────
# TEST 4 — resume does not reset attempts
# ──────────────────────────────────────────────────────────────────


def test_resume_after_verification_failures_continues_attempt_three(
    tmp_path: Path,
) -> None:
    repository = tmp_path / "repo"
    repository.mkdir()
    task_directory = tmp_path / "task"
    task_directory.mkdir()

    stages = [
        _plan_stage(
            1,
            status="completed",
            attempts=1,
            completed_stage_number=1,
            last_summary="done",
        ),
        _plan_stage(2, attempts=2),
    ]
    plan = _write_plan(repository, stages)
    _state(
        repository,
        task_directory,
        stage_count=1,
        completed_plan_stages=1,
        current_plan_stage_id=None,
        handoff_ready=False,
        last_stage_result="verification_failed",
    )

    # Simulated crash: reload state from disk, then resume through the
    # same prepare seam the CLI resume path uses.
    reloaded = load_autonomous_state(task_directory)
    assert reloaded is not None

    resumed_stage = prepare_next_plan_stage(
        state=reloaded,
        repository_path=repository,
        task_directory=task_directory,
    )

    assert resumed_stage is not None
    assert resumed_stage.stage_id == "stage-002"
    # Two attempts already used; resume commits attempt 3, not 1 or 4.
    assert resumed_stage.attempts == 3

    reloaded_plan = load_autonomous_plan(
        repository,
        expected_task_id=TASK_ID,
    )
    assert reloaded_plan.stages[1].attempts == 3
    assert reloaded_plan.stages[1].status == "in_progress"
    assert plan.stages[1].max_attempts == 3


def test_resume_after_acceptance_failure_commits_pending_attempt(
    tmp_path: Path,
) -> None:
    repository = tmp_path / "repo"
    repository.mkdir()
    task_directory = tmp_path / "task"
    task_directory.mkdir()

    stages = [
        _plan_stage(
            1,
            status="completed",
            attempts=1,
            completed_stage_number=1,
            last_summary="done",
        ),
        _plan_stage(2, status="in_progress", attempts=2),
    ]
    plan = _write_plan(repository, stages)
    save_plan_runtime_snapshot(task_directory, plan)

    _state(
        repository,
        task_directory,
        stage_count=1,
        completed_plan_stages=1,
        current_plan_stage_id="stage-002",
        handoff_ready=False,
        last_stage_result=(
            "finalizer_stage_acceptance_incomplete"
        ),
        stage_attempt_retry_pending=True,
    )

    reloaded = load_autonomous_state(task_directory)
    assert reloaded is not None
    assert reloaded.stage_attempt_retry_pending is True

    resumed_stage = prepare_next_plan_stage(
        state=reloaded,
        repository_path=repository,
        task_directory=task_directory,
    )

    assert resumed_stage is not None
    assert resumed_stage.stage_id == "stage-002"
    assert resumed_stage.attempts == 3

    reloaded_after = load_autonomous_state(task_directory)
    assert reloaded_after is not None
    assert reloaded_after.stage_attempt_retry_pending is False


# ──────────────────────────────────────────────────────────────────
# TEST 5 — replay safety
# ──────────────────────────────────────────────────────────────────


def test_replay_does_not_recount_committed_attempt(
    tmp_path: Path,
) -> None:
    repository = tmp_path / "repo"
    repository.mkdir()
    task_directory = tmp_path / "task"
    task_directory.mkdir()

    stages = [
        _plan_stage(1, status="in_progress", attempts=2),
    ]
    plan = _write_plan(repository, stages)
    save_plan_runtime_snapshot(task_directory, plan)

    _state(
        repository,
        task_directory,
        current_plan_stage_id="stage-001",
        handoff_ready=False,
        last_stage_result=(
            "finalizer_stage_acceptance_incomplete"
        ),
        stage_attempt_retry_pending=True,
    )

    # First resume commits attempt 3.
    first = load_autonomous_state(task_directory)
    assert first is not None
    resumed = prepare_next_plan_stage(
        state=first,
        repository_path=repository,
        task_directory=task_directory,
    )
    assert resumed is not None
    assert resumed.attempts == 3

    # Repeated resume/replay of the same physical attempt must not
    # increment again.
    for _ in range(3):
        replayed = load_autonomous_state(task_directory)
        assert replayed is not None
        replayed_stage = prepare_next_plan_stage(
            state=replayed,
            repository_path=repository,
            task_directory=task_directory,
        )
        assert replayed_stage is not None
        assert replayed_stage.attempts == 3

    final_plan = load_autonomous_plan(
        repository,
        expected_task_id=TASK_ID,
    )
    assert final_plan.stages[0].attempts == 3


def test_replay_after_begin_does_not_recount(
    tmp_path: Path,
) -> None:
    repository = tmp_path / "repo"
    repository.mkdir()
    task_directory = tmp_path / "task"
    task_directory.mkdir()

    stages = [
        _plan_stage(1, attempts=2),
    ]
    _write_plan(repository, stages)

    _state(
        repository,
        task_directory,
        current_plan_stage_id=None,
        handoff_ready=False,
        last_stage_result="verification_failed",
    )

    first = load_autonomous_state(task_directory)
    assert first is not None
    resumed = prepare_next_plan_stage(
        state=first,
        repository_path=repository,
        task_directory=task_directory,
    )
    assert resumed is not None
    assert resumed.attempts == 3

    replayed = load_autonomous_state(task_directory)
    assert replayed is not None
    replayed_stage = prepare_next_plan_stage(
        state=replayed,
        repository_path=repository,
        task_directory=task_directory,
    )
    assert replayed_stage is not None
    assert replayed_stage.attempts == 3


# ──────────────────────────────────────────────────────────────────
# TEST 6 + TEST 7 — global max_stages over retried stages
# ──────────────────────────────────────────────────────────────────


def test_global_budget_counts_distinct_logical_stages(
    tmp_path: Path,
) -> None:
    repository = tmp_path / "repo"
    repository.mkdir()
    task_directory = tmp_path / "task"
    task_directory.mkdir()

    stages = [
        _plan_stage(1),
        _plan_stage(2),
        _plan_stage(3),
    ]
    _write_plan(repository, stages)
    state = _state(
        repository,
        task_directory,
        stage_count=0,
        completed_plan_stages=0,
        current_plan_stage_id=None,
    )

    service, fake_execution, _finalizer, _recovery = _make_services(
        repository,
        task_directory,
        development_script=[
            # Stage A: three attempts (two acceptance failures).
            "fail",
            "fail",
            "succeed",
            # Stage B: two attempts (one acceptance failure).
            "fail",
            "succeed",
        ],
        finalizer_script=[True, True, True],
    )

    final_state, stages_started = _run_loop(
        state=state,
        task_directory=task_directory,
        repository=repository,
        service=service,
        max_stages=2,
        stages_started=0,
    )

    # Five development invocations, but only two logical stages.
    assert len(fake_execution.calls) == 5
    assert stages_started == 2

    plan = load_autonomous_plan(
        repository,
        expected_task_id=TASK_ID,
    )
    assert plan.stages[0].status == "completed"
    assert plan.stages[0].attempts == 3
    assert plan.stages[1].status == "completed"
    assert plan.stages[1].attempts == 2

    # TEST 7: stage C is blocked by the GLOBAL budget, not by its local
    # budget. Its local attempt budget is untouched.
    assert final_state.status == "paused"
    assert final_state.status != "human_required"
    stage_three = plan.stages[2]
    assert stage_three.status == "pending"
    assert stage_three.attempts == 0
    assert len(fake_execution.calls) == 5  # no stage-C invocation

    # With the historical bug, five invocations would have exhausted a
    # max_stages=2 budget long before stage B completed.
    assert final_state.completed_plan_stages == 2


def test_same_stage_retry_precedes_pause_check_in_routing() -> None:
    state = AutonomousState.model_validate(
        {
            "task_id": TASK_ID,
            "repository_path": "/tmp/repo",
            "task_description": "routing",
            "base_commit": "abc",
            "status": "paused",
            "plan_required": True,
            "handoff_ready": False,
            "last_stage_result": (
                "finalizer_stage_acceptance_incomplete"
            ),
        }
    )

    assert (
        decide_autonomous_next_action(
            state,
            stages_started=5,
            max_stages=2,
        )
        == "run_development_stage"
    )

    state_verification = state.model_copy(
        update={"last_stage_result": "verification_failed"}
    )
    assert (
        decide_autonomous_next_action(
            state_verification,
            stages_started=2,
            max_stages=2,
        )
        == "run_development_stage"
    )

    state_legacy = state.model_copy(
        update={"last_stage_result": "finalizer_development_required"}
    )
    assert (
        decide_autonomous_next_action(
            state_legacy,
            stages_started=2,
            max_stages=2,
        )
        == "run_development_stage"
    )


def test_new_stage_still_pauses_at_global_budget() -> None:
    state = AutonomousState.model_validate(
        {
            "task_id": TASK_ID,
            "repository_path": "/tmp/repo",
            "task_description": "routing",
            "base_commit": "abc",
            "status": "paused",
            "plan_required": True,
            "handoff_ready": True,
            "last_stage_result": "stage_complete",
        }
    )

    assert (
        decide_autonomous_next_action(
            state,
            stages_started=2,
            max_stages=2,
        )
        == "pause_max_stages"
    )


# ──────────────────────────────────────────────────────────────────
# TEST 8 — repair budget isolation
# ──────────────────────────────────────────────────────────────────


def test_stage_retries_do_not_touch_repair_round(
    tmp_path: Path,
) -> None:
    repository = tmp_path / "repo"
    repository.mkdir()
    task_directory = tmp_path / "task"
    task_directory.mkdir()

    _setup_two_stage_plan(repository, task_directory)
    state = _state(
        repository,
        task_directory,
        stage_count=1,
        completed_plan_stages=1,
        current_plan_stage_id=None,
    )

    assert (
        current_repair_round(
            task_directory=task_directory,
            expected_task_id=TASK_ID,
        )
        == 0
    )

    service, fake_execution, _finalizer, _recovery = _make_services(
        repository,
        task_directory,
        development_script=["fail", "fail", "fail", "fail"],
        finalizer_script=[True, True, True],
    )

    final_state, _stages_started = _run_loop(
        state=state,
        task_directory=task_directory,
        repository=repository,
        service=service,
        max_stages=5,
        stages_started=1,
    )

    # Exhausting the stage-local budget via same-stage retries never
    # creates a Repair Request and never increments repair_round.
    assert final_state.status == "human_required"
    assert (
        current_repair_round(
            task_directory=task_directory,
            expected_task_id=TASK_ID,
        )
        == 0
    )
    assert not list(task_directory.glob("repair-request*.json"))
    assert not list(task_directory.glob("RRQ-*"))
    assert len(fake_execution.calls) == 3


# ──────────────────────────────────────────────────────────────────
# TEST 9 — Auditor protocol/API retry isolation
# ──────────────────────────────────────────────────────────────────


def test_api_retry_exhausted_routes_to_recovery_not_new_attempt(
    tmp_path: Path,
) -> None:
    repository = tmp_path / "repo"
    repository.mkdir()
    task_directory = tmp_path / "task"
    task_directory.mkdir()

    stages = [
        _plan_stage(1, status="in_progress", attempts=1),
    ]
    plan = _write_plan(repository, stages)
    save_plan_runtime_snapshot(task_directory, plan)

    state = _state(
        repository,
        task_directory,
        current_plan_stage_id="stage-001",
        handoff_ready=False,
        last_stage_result="api_retry_exhausted",
    )

    # Transient API retries are internal to one invocation: the control
    # loop routes to the recovery finalizer, not a new development
    # attempt, and no stage attempt is committed.
    assert (
        decide_autonomous_next_action(
            state,
            stages_started=0,
            max_stages=3,
        )
        == "run_recovery"
    )

    reloaded = load_autonomous_state(task_directory)
    assert reloaded is not None
    resumed_stage = prepare_next_plan_stage(
        state=reloaded,
        repository_path=repository,
        task_directory=task_directory,
    )
    assert resumed_stage is not None
    assert resumed_stage.attempts == 1


def test_auditor_protocol_retry_does_not_consume_stage_attempt(
    tmp_path: Path,
) -> None:
    from long_agent_orchestrator.audit_protocol_budget import (
        load_protocol_correction_record,
        protocol_correction_record_path,
        record_phase_a_protocol_correction,
    )

    repository = tmp_path / "repo"
    repository.mkdir()
    task_directory = tmp_path / "task"
    task_directory.mkdir()

    stages = [
        _plan_stage(1, status="in_progress", attempts=2),
    ]
    _write_plan(repository, stages)

    # Auditor protocol corrections live in their own budget module.
    record_path = protocol_correction_record_path(
        task_directory,
        audit_cycle=1,
    )
    record_path.parent.mkdir(parents=True, exist_ok=True)

    record_phase_a_protocol_correction(
        task_directory,
        audit_cycle=1,
        expected_task_id=TASK_ID,
    )
    record = load_protocol_correction_record(
        task_directory,
        audit_cycle=1,
        expected_task_id=TASK_ID,
    )
    assert record is not None
    assert record.phase_a_protocol_corrections == 1

    plan = load_autonomous_plan(
        repository,
        expected_task_id=TASK_ID,
    )
    assert plan.stages[0].attempts == 2
    assert plan.stages[0].max_attempts == 3


# ──────────────────────────────────────────────────────────────────
# TEST 10 — recovery behavior
# ──────────────────────────────────────────────────────────────────


def test_recovery_finalizer_is_not_a_development_attempt(
    tmp_path: Path,
) -> None:
    repository = tmp_path / "repo"
    repository.mkdir()
    task_directory = tmp_path / "task"
    task_directory.mkdir()

    stages = [
        _plan_stage(1, status="in_progress", attempts=1),
    ]
    plan = _write_plan(repository, stages)
    save_plan_runtime_snapshot(task_directory, plan)
    _write_verification(
        task_directory,
        repository,
        stage_id="stage-001",
        passed=True,
    )

    state = _state(
        repository,
        task_directory,
        stage_count=0,
        current_plan_stage_id="stage-001",
        handoff_ready=False,
        last_stage_result="max_turns",
    )

    service, fake_execution, fake_finalizer, recovery_service = (
        _make_services(
            repository,
            task_directory,
            development_script=[],
            finalizer_script=[False],
        )
    )

    final_state, stages_started = _run_loop(
        state=state,
        task_directory=task_directory,
        repository=repository,
        service=service,
        max_stages=2,
        stages_started=1,
        recovery_service=recovery_service,
    )

    # The recovery finalizer closed the stage; it consumed neither a
    # stage attempt nor a global stage slot.
    assert fake_finalizer.calls == 1
    assert len(fake_execution.calls) == 0

    final_plan = load_autonomous_plan(
        repository,
        expected_task_id=TASK_ID,
    )
    stage_one = final_plan.stages[0]
    assert stage_one.status == "completed"
    assert stage_one.attempts == 1
    assert stages_started == 1
    assert final_state.status == "paused"
    assert final_state.last_stage_result == "plan_exhausted"


# ──────────────────────────────────────────────────────────────────
# TEST 11 — successful first attempt (baseline behavior)
# ──────────────────────────────────────────────────────────────────


def test_successful_first_attempt_matches_baseline(
    tmp_path: Path,
) -> None:
    repository = tmp_path / "repo"
    repository.mkdir()
    task_directory = tmp_path / "task"
    task_directory.mkdir()

    stages = [_plan_stage(1)]
    _write_plan(repository, stages)
    state = _state(
        repository,
        task_directory,
        stage_count=0,
        completed_plan_stages=0,
        current_plan_stage_id=None,
    )

    service, fake_execution, fake_finalizer, _recovery = (
        _make_services(
            repository,
            task_directory,
            development_script=["succeed"],
            finalizer_script=[],
        )
    )

    final_state, stages_started = _run_loop(
        state=state,
        task_directory=task_directory,
        repository=repository,
        service=service,
        max_stages=3,
        stages_started=0,
    )

    assert len(fake_execution.calls) == 1
    assert fake_finalizer.calls == 0
    assert stages_started == 1

    plan = load_autonomous_plan(
        repository,
        expected_task_id=TASK_ID,
    )
    assert plan.stages[0].status == "completed"
    assert plan.stages[0].attempts == 1

    assert final_state.status == "paused"
    assert final_state.last_stage_result == "plan_exhausted"
    assert final_state.stage_count == 1
    assert final_state.human_required_reason is None

    reloaded = load_autonomous_state(task_directory)
    assert reloaded is not None
    assert reloaded.stage_attempt_retry_pending is False


# ──────────────────────────────────────────────────────────────────
# TEST 12 — legacy compatibility
# ──────────────────────────────────────────────────────────────────


def test_legacy_task_keeps_supported_semantics(
    tmp_path: Path,
) -> None:
    repository = tmp_path / "repo"
    repository.mkdir()
    task_directory = tmp_path / "task"
    task_directory.mkdir()

    state = _state(
        repository,
        task_directory,
        plan_required=False,
        current_plan_stage_id=None,
    )

    # The attempt-budget recording seam is a no-op without a persistent
    # PLAN: no marker, no escalation.
    recorded = record_retryable_stage_attempt_failure(
        state,
        repository,
        task_directory,
    )
    assert recorded.stage_attempt_retry_pending is False
    assert recorded.status == "paused"

    # Legacy continuous development keeps the historical counting: a new
    # stage invocation consumes one global slot.
    runtime = _runtime(repository, task_directory)
    fake_execution = FakeStageExecution(
        task_directory,
        repository,
        ["succeed"],
    )

    def noop_outcome(**kwargs: Any) -> Any:
        from long_agent_orchestrator.autonomous_stage_outcome import (
            StageOutcome,
        )

        return StageOutcome(
            state=kwargs["state"],
            effective_result=STAGE_COMPLETE_RESULT,
            action="continue",
        )

    service = DevelopmentStageService(
        runtime=runtime,
        stage_execution=fake_execution,  # type: ignore[arg-type]
        outcome_processor=SimpleNamespace(process=noop_outcome),  # type: ignore[arg-type]
        prepare_next_plan_stage=(
            lambda state, repo, task_dir: None
        ),
        prepare_stage=(
            lambda repo, task_dir, state: None
        ),
    )

    _updated, stages_started, directive = service.run_once(
        state=state,
        stages_started=0,
        max_turns=40,
        human_wait_minutes=15,
    )
    assert directive == "continue"
    assert stages_started == 1

    # A legacy same-stage redevelopment entry (legacy persisted
    # finalizer_development_required) gets the same mechanical fix.
    state_two = _state(
        repository,
        task_directory,
        plan_required=False,
        current_plan_stage_id=None,
        handoff_ready=False,
        last_stage_result="finalizer_development_required",
    )
    fake_execution_two = FakeStageExecution(
        task_directory,
        repository,
        ["succeed"],
    )
    service_two = DevelopmentStageService(
        runtime=runtime,
        stage_execution=fake_execution_two,  # type: ignore[arg-type]
        outcome_processor=SimpleNamespace(process=noop_outcome),  # type: ignore[arg-type]
        prepare_next_plan_stage=(
            lambda state, repo, task_dir: None
        ),
        prepare_stage=(
            lambda repo, task_dir, state: None
        ),
    )
    _updated_two, stages_started_two, _directive_two = (
        service_two.run_once(
            state=state_two,
            stages_started=0,
            max_turns=40,
            human_wait_minutes=15,
        )
    )
    assert stages_started_two == 0

    assert is_same_stage_retry_result("finalizer_development_required")


# ──────────────────────────────────────────────────────────────────
# TEST 13 — durable state observability
# ──────────────────────────────────────────────────────────────────


def test_durable_budget_state_is_mechanically_checkable(
    tmp_path: Path,
) -> None:
    repository = tmp_path / "repo"
    repository.mkdir()
    task_directory = tmp_path / "task"
    task_directory.mkdir()

    stages = [
        _plan_stage(1, status="in_progress", attempts=1),
    ]
    plan = _write_plan(repository, stages)
    save_plan_runtime_snapshot(task_directory, plan)

    state = _state(
        repository,
        task_directory,
        current_plan_stage_id="stage-001",
        handoff_ready=False,
        last_stage_result=(
            "finalizer_stage_acceptance_incomplete"
        ),
        last_error="acceptance criterion not met",
    )

    recorded = record_retryable_stage_attempt_failure(
        state,
        repository,
        task_directory,
    )
    save_autonomous_state(recorded, task_directory)

    # autonomous-state.json carries the durable retry marker.
    raw_state = json.loads(
        (task_directory / "autonomous-state.json").read_text(
            encoding="utf-8"
        )
    )
    # v2 权威持久格式（D5 步骤 C）：字段按语义块嵌套
    assert raw_state["handoff"]["stage_attempt_retry_pending"] is True

    # PLAN.json carries the durable attempts/max_attempts budget.
    raw_plan = json.loads(
        (repository / "docs" / "agent" / "PLAN.json").read_text(
            encoding="utf-8"
        )
    )
    assert raw_plan["stages"][0]["attempts"] == 1
    assert raw_plan["stages"][0]["max_attempts"] == 3

    reloaded = load_autonomous_state(task_directory)
    assert reloaded is not None
    assert reloaded.stage_attempt_retry_pending is True

    # Exhaustion detail is structured and machine-readable.
    from long_agent_orchestrator.stage_attempt_budget import (
        stage_attempts_exhausted_detail,
    )

    detail = stage_attempts_exhausted_detail(
        stage_id="stage-001",
        attempts_used=3,
        max_attempts=3,
        last_failure="acceptance criterion not met",
    )
    assert "stage-001" in detail
    assert "3/3" in detail
    assert "acceptance criterion not met" in detail


def test_exhausted_verification_path_escalates_from_apply_progress(
    tmp_path: Path,
) -> None:
    repository = tmp_path / "repo"
    repository.mkdir()
    task_directory = tmp_path / "task"
    task_directory.mkdir()

    stages = [
        _plan_stage(
            1,
            status="in_progress",
            attempts=3,
        ),
    ]
    plan = _write_plan(repository, stages)
    save_plan_runtime_snapshot(task_directory, plan)
    _write_verification(
        task_directory,
        repository,
        stage_id="stage-001",
        passed=False,
    )

    state = _state(
        repository,
        task_directory,
        stage_count=1,
        current_plan_stage_id="stage-001",
        handoff_ready=True,
        last_stage_result="stage_complete",
    )

    document = StageResultDocument(
        schema_version=1,
        stage_number=1,
        outcome="stage_complete",
        summary="Claimed completion",
        verification=VerificationResult(
            passed=True,
            commands=["uv run pytest"],
        ),
        human_request=None,
    )

    apply_plan_progress(
        state=state,
        repository_path=repository,
        task_directory=task_directory,
        stage_result=STAGE_COMPLETE_RESULT,
        stage_document=document,
    )

    assert state.status == "human_required"
    assert state.human_required_reason == "development_blocked"
    detail = state.human_required_detail or ""
    assert "stage-001" in detail
    assert "3/3" in detail

    provenance = state.failure_signal_provenance
    assert provenance is not None
    assert provenance.signal == "development_blocked"
    assert provenance.producer_domain == "stage_attempt_budget"
    assert provenance.cause == "stage_attempt_exhausted"
    assert provenance.stage_id == "stage-001"
    assert provenance.attempts_used == 3
    assert provenance.max_attempts == 3

    reloaded_state = load_autonomous_state(task_directory)
    assert reloaded_state is not None
    assert (
        reloaded_state.failure_signal_provenance
        == provenance
    )

    plan_after = load_autonomous_plan(
        repository,
        expected_task_id=TASK_ID,
    )
    assert plan_after.stages[0].status == "blocked"
    assert plan_after.stages[0].attempts == 3


# ──────────────────────────────────────────────────────────────────
# TEST 14 — task-audit repair development isolation
# ──────────────────────────────────────────────────────────────────


def test_repair_plan_stage_has_independent_budget(
    tmp_path: Path,
) -> None:
    repository = tmp_path / "repo"
    repository.mkdir()
    task_directory = tmp_path / "task"
    task_directory.mkdir()

    # Repair PLAN revision 2: stage-002 is a supplemental repair stage.
    stages = [
        _plan_stage(
            1,
            status="completed",
            attempts=1,
            completed_stage_number=1,
            last_summary="done",
        ),
        _plan_stage(2, repair_for=("REQ-1",)),
    ]
    _write_plan(repository, stages, revision=2)

    state = _state(
        repository,
        task_directory,
        plan_revision=2,
        stage_count=1,
        completed_plan_stages=1,
        current_plan_stage_id=None,
    )

    assert (
        current_repair_round(
            task_directory=task_directory,
            expected_task_id=TASK_ID,
        )
        == 0
    )

    service, fake_execution, _finalizer, _recovery = _make_services(
        repository,
        task_directory,
        development_script=["fail", "fail", "fail", "fail"],
        finalizer_script=[True, True, True],
    )

    final_state, stages_started = _run_loop(
        state=state,
        task_directory=task_directory,
        repository=repository,
        service=service,
        max_stages=4,
        stages_started=1,
    )

    # The repair stage's local budget works like any logical stage:
    # three attempts, then HUMAN_REQUIRED development_blocked.
    assert len(fake_execution.calls) == 3
    assert final_state.status == "human_required"
    assert final_state.human_required_reason == "development_blocked"
    assert "stage-002" in (final_state.human_required_detail or "")

    # Stage-local retries inside repair development never consume or
    # create repair rounds.
    assert (
        current_repair_round(
            task_directory=task_directory,
            expected_task_id=TASK_ID,
        )
        == 0
    )
    assert not list(task_directory.glob("RRQ-*"))
    assert stages_started == 2

    plan = load_autonomous_plan(
        repository,
        expected_task_id=TASK_ID,
    )
    assert plan.stages[1].attempts == 3
    assert plan.stages[1].repair_for == ["REQ-1"]


# ──────────────────────────────────────────────────────────────────
# Policy constant coverage
# ──────────────────────────────────────────────────────────────────


def test_same_stage_retry_result_set() -> None:
    assert SAME_STAGE_RETRY_RESULTS == frozenset(
        {
            "verification_failed",
            "verification_timeout",
            "verification_setup_error",
            "verification_rejected",
            "finalizer_stage_acceptance_incomplete",
            "finalizer_development_required",
        }
    )
    assert cli_module._VERIFICATION_RETRY_RESULTS == (
        SAME_STAGE_RETRY_RESULTS
    )
    assert not is_same_stage_retry_result("stage_complete")
    assert not is_same_stage_retry_result(None)
    assert not is_same_stage_retry_result("api_retry_exhausted")
    assert not is_same_stage_retry_result("max_turns")


def test_intervention_reauthorized_blocked_stage_refuses_attempt_four(
    tmp_path: Path,
) -> None:
    """An intervention-reauthorized blocked 3/3 stage cannot reach 4/3.

    This test replaced ``test_authorized_blocked_stage_commits_
    historical_attempt_four``, which intentionally asserted the persisted
    4/3 state (``resumed.attempts == 4`` over ``max_attempts == 3``) by
    monkeypatching ``stage_attempt_usage_in_epoch`` to 0. That pinned the
    epoch-renewal contract introduced with the universal Operator
    Intervention runtime: any active Autonomy Epoch subtracted its
    stage-attempt baseline, so an exhausted logical stage read as 0/3
    and the commencement seam committed attempt 4.

    The contract was wrong, and the live R2 INT-000016 incident proved
    it operationally: a ``stage_recovery`` anchor (which only
    reauthorizes the bounded Recovery/finalizer window) silently
    renewed stage-032's exhausted 3/3 Development budget, and the task
    persisted ``stage-032 completed 4/3`` over an explicit operator
    instruction not to run another Development attempt. PLAN
    ``attempts``/``max_attempts`` is a hard lifetime budget; the
    supported way to obtain more Development on an exhausted stage is
    an explicit human-approved PLAN revision, whose replacement stage
    is a fresh incarnation. The seam must therefore refuse the
    commencement BEFORE any model call and keep PLAN at exactly 3/3.
    """

    repository = tmp_path / "repo"
    repository.mkdir()

    task_directory = tmp_path / "task"
    task_directory.mkdir()

    plan = _write_plan(
        repository,
        [
            _plan_stage(
                1,
                status="blocked",
                attempts=3,
            )
        ],
    )

    save_plan_runtime_snapshot(
        task_directory,
        plan,
    )

    # The exact durable shape the removed test authorized: an active
    # intervention epoch whose baseline renewed the stage window (the
    # development_stage anchor for a blocked stage sets exactly this
    # retry marker through authorize_operator_recovery_anchor_state).
    state = _state(
        repository,
        task_directory,
        current_plan_stage_id="stage-001",
        handoff_ready=False,
        last_stage_result="verification_failed",
        stage_attempt_retry_pending=True,
        active_operator_intervention_id="INT-000001",
    )

    resumed = prepare_next_plan_stage(
        state=state,
        repository_path=repository,
        task_directory=task_directory,
    )

    # No Development commencement: the seam escalates fail closed.
    assert resumed is None
    assert state.status == "human_required"
    assert (
        state.human_required_reason
        == "development_blocked"
    )
    assert "3/3 attempts used" in (
        state.human_required_detail or ""
    )

    # PLAN keeps the hard invariant: exactly 3/3, never 4/3.
    reloaded_plan = load_autonomous_plan(
        repository,
        expected_task_id=state.task_id,
    )
    stage = get_plan_stage(
        reloaded_plan,
        "stage-001",
    )
    assert stage.status == "blocked"
    assert stage.attempts == 3
    assert stage.max_attempts == 3

    reloaded = load_autonomous_state(
        task_directory
    )
    assert reloaded is not None
    assert reloaded.status == "human_required"


def test_retry_prompt_reports_lifetime_attempts_only(
    tmp_path: Path,
) -> None:
    """Retry prompts describe the hard lifetime budget only.

    Replaces ``test_retry_prompt_separates_epoch_attempt_from_history``,
    which pinned the epoch-renewal display "Current Autonomy Epoch
    stage attempt: 1 of 3 / Historical committed attempt: 4." Stage
    Development attempts have no Autonomy Epoch semantics anymore, so
    a prompt can only ever truthfully report ``N of max`` — an
    epoch-local "1 of 3" over a historical 4 would describe a state
    the Controller must never persist.
    """

    repository = tmp_path / "repository"
    repository.mkdir()

    stage = _plan_stage(
        1,
        status="in_progress",
        attempts=2,
    )

    text = current_stage_attempt_context(
        stage,
    )

    assert text == (
        "Stage attempt: 2 of 3 for stage-001."
    )
    assert "Autonomy Epoch" not in text
