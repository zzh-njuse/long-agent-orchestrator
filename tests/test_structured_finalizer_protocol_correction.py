"""Bounded structured-finalizer protocol-correction semantics.

A rejected structured-finalizer output (``structured_finalizer_invalid``)
is a finalizer-protocol failure, not Development:

- it is eligible for exactly one fresh read-only finalizer
  protocol-correction attempt within the existing bounded recovery
  budget (maximum two recovery/finalizer attempts for the same stage);
- the correction prompt carries the exact prior validation error;
- protocol correction never increments PLAN stage attempts, logical
  ``stage_count``, or Task Audit ``repair_round``;
- an exhausted stage-local Development budget still escalates
  HUMAN_REQUIRED(development_blocked) instead of attempt N+1;
- a second rejected result is fail-closed: no unbounded loop.
"""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace
from typing import Any

import long_agent_orchestrator.cli as cli_module
from long_agent_orchestrator.autonomous_plan import (
    AutonomousPlanDocument,
    AutonomousPlanStage,
    load_autonomous_plan,
    save_autonomous_plan,
    save_plan_runtime_snapshot,
)
from long_agent_orchestrator.autonomous_recovery import (
    RecoveryService,
    can_attempt_recovery,
)
from long_agent_orchestrator.autonomous_runtime import (
    AutonomousInvocationContext,
)
from long_agent_orchestrator.autonomous_state import (
    AutonomousState,
    load_autonomous_state,
    save_autonomous_state,
)
from long_agent_orchestrator.finalizer_result import (
    FinalizerResultDocument,
)
from long_agent_orchestrator.handoff_docs import (
    HandoffValidationResult,
)
from long_agent_orchestrator.repair_request import (
    list_repair_requests,
)
from long_agent_orchestrator.stage_result import (
    StageResultDocument,
    VerificationResult,
)
from long_agent_orchestrator.stage_runner import (
    NO_MARKER_RESULT,
    STAGE_RESULT_INVALID,
    StageResult,
)
from long_agent_orchestrator.structured_finalizer import (
    StructuredFinalizerRunResult,
    protocol_correction_error,
)
from long_agent_orchestrator.verification import (
    VerificationCommandResult,
    VerificationRunResult,
    save_verification_result,
)

TASK_ID = "protocol-correction-task"

PRIOR_REJECTION = (
    "human_request must be null when "
    "current_stage_acceptance_incomplete is true"
)


def _plan_stage(
    *,
    attempts: int = 1,
    max_attempts: int = 3,
) -> AutonomousPlanStage:
    return AutonomousPlanStage.model_validate(
        {
            "stage_id": "stage-001",
            "title": "Implementation stage",
            "objective": "Finish the integration work.",
            "acceptance_criteria": [
                "The E2E suite passes.",
            ],
            "verification_commands": ["uv run pytest -q"],
            "status": "in_progress",
            "attempts": attempts,
            "max_attempts": max_attempts,
        }
    )


def _write_plan(
    repository: Path,
    task_directory: Path,
    *,
    attempts: int,
    max_attempts: int,
) -> AutonomousPlanDocument:
    plan = AutonomousPlanDocument(
        task_id=TASK_ID,
        objective="Protocol correction plan",
        revision=1,
        stages=[
            _plan_stage(
                attempts=attempts,
                max_attempts=max_attempts,
            )
        ],
    )
    save_autonomous_plan(repository, plan)
    save_plan_runtime_snapshot(task_directory, plan)
    return plan


def _write_verification(
    task_directory: Path,
    repository: Path,
    *,
    passed: bool = False,
) -> None:
    status = "passed" if passed else "failed"
    result = VerificationRunResult(
        schema_version=1,
        stage_id="stage-001",
        repository_path=str(repository),
        started_at="2026-08-08T00:00:00+00:00",
        completed_at="2026-08-08T00:01:00+00:00",
        status=status,
        passed=passed,
        commands=(
            VerificationCommandResult(
                command="uv run pytest -q",
                executed_command="uv run pytest -q",
                status=(
                    "passed" if passed else "failed"
                ),
                exit_code=(0 if passed else 1),
                stdout=(
                    "all passed"
                    if passed
                    else "18 passed, 1 failed"
                ),
                stderr=(
                    ""
                    if passed
                    else "E2E suite still red"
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
        "task_description": (
            "Structured finalizer protocol correction task"
        ),
        "base_commit": "c7a681c",
        "status": "paused",
        "plan_required": True,
        "plan_stage_count": 1,
        "completed_plan_stages": 0,
        "current_plan_stage_id": "stage-001",
        "current_plan_stage_title": "Implementation stage",
        "stage_count": 0,
        "handoff_ready": False,
        "last_stage_result": "structured_finalizer_invalid",
        "recovery_required": True,
        "recovery_attempt_count": 1,
        "recovery_attempted_stage": 0,
        "recovery_last_failure": (
            "invalid structured finalizer output: "
            + PRIOR_REJECTION
        ),
        "last_error": (
            "invalid structured finalizer output: "
            + PRIOR_REJECTION
        ),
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
            terminal_reason="completed",
            subtype="success",
        ),
    )


def _stage_document() -> StageResultDocument:
    return StageResultDocument(
        schema_version=1,
        stage_number=1,
        outcome="stage_complete",
        summary="Finalizer narrative persisted.",
        verification=VerificationResult(
            passed=False,
            commands=["uv run pytest -q"],
        ),
        human_request=None,
    )


class _ScriptedFinalizer:
    """Scripted structured finalizer (no Claude)."""

    def __init__(self, script: list[str]) -> None:
        # "invalid" -> schema/semantic validation rejection.
        # "acceptance_incomplete" -> valid incomplete verdict.
        self.script = list(script)
        self.calls: list[dict[str, Any]] = []

    def run(
        self,
        **kwargs: Any,
    ) -> StructuredFinalizerRunResult:
        self.calls.append(kwargs)
        behavior = self.script.pop(0)
        state = kwargs["state"]
        assert isinstance(state, AutonomousState)

        if behavior == "invalid":
            state.status = "paused"
            state.handoff_ready = False
            state.last_stage_result = "stage_result_invalid"
            state.last_error = (
                "invalid structured finalizer output: "
                + PRIOR_REJECTION
            )
            return StructuredFinalizerRunResult(
                state=state,
                stage_result=STAGE_RESULT_INVALID,
                stage_document=None,
                finalizer_document=None,
                outcome=_fake_outcome(),
            )

        finalizer_document = FinalizerResultDocument(
            schema_version=1,
            summary="The E2E suite remains red.",
            sections=(),
            current_stage_acceptance_incomplete=True,
            acceptance_gap_reason=(
                "Authoritative external verification reports the "
                "E2E suite is still failing for the current stage "
                "acceptance criteria."
            ),
            human_request=None,
        )
        state.status = "paused"
        state.handoff_ready = False
        state.last_stage_result = "no_marker"
        return StructuredFinalizerRunResult(
            state=state,
            stage_result=NO_MARKER_RESULT,
            stage_document=_stage_document(),
            finalizer_document=finalizer_document,
            outcome=_fake_outcome(),
        )


class _LegacyStageExecution:
    def run(self, **_kwargs: object) -> Any:
        raise AssertionError(
            "legacy finalizer path must not run"
        )


def _service(
    *,
    repository: Path,
    task_directory: Path,
    finalizer: _ScriptedFinalizer,
) -> RecoveryService:
    runtime = AutonomousInvocationContext(
        task_directory=task_directory,
        repository_path=repository,
        claude_executable="fake-claude",
    )

    current_stage = _plan_stage()

    def apply_progress(
        state: AutonomousState,
        _repository: Path,
        _task_directory: Path,
        result: StageResult,
        _document: StageResultDocument | None,
    ) -> StageResult:
        state.last_stage_result = result.kind
        state.handoff_ready = True
        return result

    return RecoveryService(
        runtime=runtime,
        stage_execution=_LegacyStageExecution(),  # type: ignore[arg-type]
        load_current_plan_stage=(
            lambda _state, _repository: current_stage
        ),
        validate_stage_handoff=(
            lambda _repository, _task, result: (
                result,
                HandoffValidationResult(
                    passed=True,
                    errors=[],
                ),
            )
        ),
        format_validation_errors=lambda _result: "",
        apply_plan_progress=apply_progress,
        finalizer_max_turns=8,
        structured_finalizer=finalizer,  # type: ignore[arg-type]
        utc_now_iso=(
            lambda: "2026-08-08T00:02:00+00:00"
        ),
    )


def test_protocol_correction_error_strips_orchestrator_prefix() -> None:
    assert protocol_correction_error(
        "invalid structured finalizer output: "
        + PRIOR_REJECTION
    ) == PRIOR_REJECTION
    assert protocol_correction_error(None) is None
    assert protocol_correction_error("") is None
    assert protocol_correction_error("other failure") == (
        "other failure"
    )


def test_protocol_correction_carries_prior_validation_error(
    tmp_path: Path,
) -> None:
    repository = tmp_path / "repository"
    task_directory = tmp_path / "task"
    repository.mkdir()

    _write_plan(
        repository,
        task_directory,
        attempts=1,
        max_attempts=3,
    )
    _write_verification(task_directory, repository)

    state = _state(repository, task_directory)

    assert can_attempt_recovery(
        state=state,
        stage_result=NO_MARKER_RESULT,
    )

    finalizer = _ScriptedFinalizer(["acceptance_incomplete"])

    _service(
        repository=repository,
        task_directory=task_directory,
        finalizer=finalizer,
    ).recover_stage_once(
        state=state,
        max_turns=20,
    )

    assert len(finalizer.calls) == 1
    call = finalizer.calls[0]
    assert call["protocol_correction_error"] == PRIOR_REJECTION
    # Read-only finalizer call semantics are unchanged.
    assert call["max_turns"] == 8


def test_protocol_correction_consumes_recovery_budget_only(
    tmp_path: Path,
) -> None:
    repository = tmp_path / "repository"
    task_directory = tmp_path / "task"
    repository.mkdir()

    _write_plan(
        repository,
        task_directory,
        attempts=1,
        max_attempts=3,
    )
    _write_verification(task_directory, repository)

    state = _state(
        repository,
        task_directory,
        stage_count=0,
        recovery_attempted_stage=0,
    )

    finalizer = _ScriptedFinalizer(["acceptance_incomplete"])

    recovered, _document = _service(
        repository=repository,
        task_directory=task_directory,
        finalizer=finalizer,
    ).recover_stage_once(
        state=state,
        max_turns=20,
    )

    # Protocol correction is not Development: no PLAN stage attempt,
    # no logical stage, and no Task Audit repair round are consumed.
    plan = load_autonomous_plan(
        repository,
        expected_task_id=TASK_ID,
    )
    stage = plan.stages[0]
    assert stage.attempts == 1
    assert stage.status == "in_progress"
    assert recovered.stage_count == 0
    assert list(
        list_repair_requests(
            task_directory=task_directory,
            expected_task_id=TASK_ID,
        )
    ) == []

    # The failure is recorded as retryable; the attempt itself is only
    # committed at the next development commencement.
    assert recovered.stage_attempt_retry_pending is True
    assert recovered.last_stage_result == (
        "finalizer_stage_acceptance_incomplete"
    )

    # A successful finalizer verdict resolves the recovery: recovery
    # accounting resets exactly like every other accepted finalization.
    # The bounded recovery budget was consumed by the attempt itself,
    # never by Development bookkeeping.
    assert recovered.recovery_required is False
    assert recovered.recovery_attempt_count == 0
    assert recovered.recovery_attempted_stage is None


def test_exhausted_stage_escalates_human_required_after_correction(
    tmp_path: Path,
) -> None:
    repository = tmp_path / "repository"
    task_directory = tmp_path / "task"
    repository.mkdir()

    # Generic exhausted stage: attempts == max_attempts.
    _write_plan(
        repository,
        task_directory,
        attempts=3,
        max_attempts=3,
    )
    _write_verification(task_directory, repository)

    state = _state(
        repository,
        task_directory,
        stage_count=0,
        recovery_attempted_stage=0,
    )

    finalizer = _ScriptedFinalizer(["acceptance_incomplete"])

    recovered, _document = _service(
        repository=repository,
        task_directory=task_directory,
        finalizer=finalizer,
    ).recover_stage_once(
        state=state,
        max_turns=20,
    )

    # The stage-local Development budget is exhausted, so the existing
    # record_retryable_stage_attempt_failure seam escalates fail closed.
    assert recovered.status == "human_required"
    assert recovered.human_required_reason == (
        "development_blocked"
    )
    detail = recovered.human_required_detail or ""
    assert "stage-001" in detail
    assert "3/3" in detail

    # No attempt 4: PLAN attempts remain exhausted, never incremented.
    plan = load_autonomous_plan(
        repository,
        expected_task_id=TASK_ID,
    )
    stage = plan.stages[0]
    assert stage.attempts == 3
    assert stage.max_attempts == 3
    assert stage.status == "in_progress"
    assert recovered.stage_attempt_retry_pending is False

    # Durable: the escalation survives reload.
    reloaded = load_autonomous_state(task_directory)
    assert reloaded is not None
    assert reloaded.status == "human_required"
    assert reloaded.human_required_reason == (
        "development_blocked"
    )


def test_second_invalid_result_is_bounded_fail_closed(
    tmp_path: Path,
) -> None:
    repository = tmp_path / "repository"
    task_directory = tmp_path / "task"
    repository.mkdir()

    _write_plan(
        repository,
        task_directory,
        attempts=1,
        max_attempts=3,
    )
    _write_verification(task_directory, repository)

    state = _state(
        repository,
        task_directory,
        stage_count=0,
        recovery_attempted_stage=0,
    )

    finalizer = _ScriptedFinalizer(["invalid"])

    recovered, document = _service(
        repository=repository,
        task_directory=task_directory,
        finalizer=finalizer,
    ).recover_stage_once(
        state=state,
        max_turns=20,
    )

    # The second rejection stays diagnosable and paused: no fabricated
    # completion, no Development escape hatch.
    assert document is None
    assert recovered.status == "paused"
    assert recovered.handoff_ready is False
    assert recovered.last_stage_result == (
        "structured_finalizer_invalid"
    )
    assert PRIOR_REJECTION in (
        recovered.recovery_last_failure or ""
    )

    # The bounded budget is now exhausted: no third attempt can start,
    # so an unbounded protocol-correction loop is impossible.
    assert recovered.recovery_attempt_count == 2
    assert (
        can_attempt_recovery(
            state=recovered,
            stage_result=NO_MARKER_RESULT,
        )
        is False
    )

    # PLAN attempts were never touched by protocol correction.
    plan = load_autonomous_plan(
        repository,
        expected_task_id=TASK_ID,
    )
    assert plan.stages[0].attempts == 1


def test_cli_recovery_seam_preserves_human_required(
    tmp_path: Path,
    monkeypatch: Any,
) -> None:
    repository = tmp_path / "repository"
    task_directory = tmp_path / "task"
    repository.mkdir()

    _write_plan(
        repository,
        task_directory,
        attempts=3,
        max_attempts=3,
    )
    _write_verification(task_directory, repository)

    input_state = _state(
        repository,
        task_directory,
        stage_count=0,
        recovery_attempted_stage=0,
    )

    escalated = input_state.model_copy(deep=True)
    escalated.status = "human_required"
    escalated.human_required_reason = "development_blocked"
    escalated.human_required_detail = (
        "Stage stage-001 exhausted its stage-local Development "
        "attempt budget: 3/3 attempts used."
    )
    escalated.human_required_at = "2026-08-08T00:02:00+00:00"
    escalated.handoff_ready = False

    def fake_recover_stage_once(
        *,
        state: AutonomousState,
        task_directory: Path,
        repository_path: Path,
        claude_executable: str,
        max_turns: int,
    ) -> tuple[
        AutonomousState,
        StageResultDocument | None,
    ]:
        save_autonomous_state(escalated, task_directory)
        return escalated, None

    monkeypatch.setattr(
        cli_module,
        "_recover_stage_once",
        fake_recover_stage_once,
    )

    result_state, directive = cli_module._run_recovery_once(
        state=input_state,
        task_directory=task_directory,
        repository_path=repository,
        claude_executable="fake-claude",
        max_turns=20,
        human_wait_minutes=15,
    )

    # The recovery seam must preserve the HUMAN_REQUIRED macro state
    # durably instead of downgrading it to paused.
    assert directive == "break"
    assert result_state.status == "human_required"
    assert result_state.human_required_reason == (
        "development_blocked"
    )

    reloaded = load_autonomous_state(task_directory)
    assert reloaded is not None
    assert reloaded.status == "human_required"
    assert reloaded.human_required_reason == (
        "development_blocked"
    )


def test_graph_control_step_dispatches_protocol_correction(
    tmp_path: Path,
) -> None:
    from long_agent_orchestrator.autonomous_graph_handlers import (
        create_autonomous_runtime_action_handlers,
    )
    from long_agent_orchestrator.autonomous_graph_store import (
        run_autonomous_graph_control_step,
    )

    repository = tmp_path / "repository"
    task_directory = tmp_path / "task"
    repository.mkdir()

    _write_plan(
        repository,
        task_directory,
        attempts=1,
        max_attempts=3,
    )
    _write_verification(task_directory, repository)

    state = _state(
        repository,
        task_directory,
        stage_count=0,
        recovery_attempted_stage=0,
    )

    finalizer = _ScriptedFinalizer(["acceptance_incomplete"])
    service = _service(
        repository=repository,
        task_directory=task_directory,
        finalizer=finalizer,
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
        updated, _document = service.recover_stage_once(
            state=state,
            max_turns=max_turns,
        )
        if not updated.handoff_ready:
            updated.status = "paused"
            save_autonomous_state(updated, task_directory)
            return updated, "break"
        return updated, "continue"

    def development_handler(**kwargs: Any) -> Any:
        raise AssertionError(
            "protocol correction must not start Development"
        )

    handlers = create_autonomous_runtime_action_handlers(
        task_directory=task_directory,
        repository_path=repository,
        waiting_input_handler=(
            lambda **kwargs: (
                (_ for _ in ()).throw(
                    AssertionError(
                        "waiting_input was not expected"
                    )
                )
            )
        ),
        development_stage_handler=development_handler,
        recovery_handler=recovery_handler,
        claude_executable="fake-claude",
        max_turns=20,
        human_wait_minutes=15,
    )

    step = run_autonomous_graph_control_step(
        autonomous_state=state,
        stages_started=1,
        max_stages=3,
        task_directory=task_directory,
        action_handlers=handlers,
    )

    # The durable structured_finalizer_invalid state routes to the
    # bounded recovery seam, which performs exactly one read-only
    # finalizer protocol-correction attempt carrying the prior error.
    assert step.next_action == "run_recovery"
    assert len(finalizer.calls) == 1
    assert finalizer.calls[0]["protocol_correction_error"] == (
        PRIOR_REJECTION
    )
    assert step.autonomous_state.last_stage_result == (
        "finalizer_stage_acceptance_incomplete"
    )
    # No Development attempt was started by the correction.
    plan = load_autonomous_plan(
        repository,
        expected_task_id=TASK_ID,
    )
    assert plan.stages[0].attempts == 1
