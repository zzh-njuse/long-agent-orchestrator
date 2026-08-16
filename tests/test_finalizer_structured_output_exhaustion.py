"""Bounded recovery of finalizer StructuredOutput retry exhaustion.

A structured-finalizer model call whose bounded inner StructuredOutput
validation retries exhausted (the CLI reports
``terminal_reason = structured_output_retry_exhausted``) is a
finalizer-protocol failure, not a nonrecoverable task failure:

- the finalizer seam classifies it into the existing recoverable
  invalid-structured-finalizer family instead of propagating
  ``failure_kind = "unknown"`` (which maps to ``blocked``);
- the persisted post-attempt state stays in the recoverable
  ``structured_finalizer_invalid`` form;
- while the two-attempt outer recovery budget remains, the SAME
  autonomous invocation continues into the next recovery attempt;
- after that budget is exhausted no third attempt ever runs: recovery
  exhaustion is not an operator boundary, so while the stage-local
  Development budget remains the SAME invocation reroutes into the
  next authorized Development attempt (Round 2 lifecycle contract),
  and true nonrecoverable ``blocked`` states still stop
  unconditionally;
- the exhaustion reason reaches the next attempt's protocol-correction
  context.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import long_agent_orchestrator.cli as cli_module
from long_agent_orchestrator.autonomous_plan import (
    AutonomousPlanDocument,
    AutonomousPlanStage,
    save_autonomous_plan,
    save_plan_runtime_snapshot,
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
from long_agent_orchestrator.autonomous_stage_execution import (
    StageExecutionService,
)
from long_agent_orchestrator.autonomous_state import (
    AutonomousState,
    load_autonomous_state,
    save_autonomous_state,
)
from long_agent_orchestrator.handoff_docs import (
    HandoffValidationResult,
    handoff_md_path,
)
from long_agent_orchestrator.operator_intervention_epoch_budget import (
    recovery_cumulative_total,
)
from long_agent_orchestrator.stage_result import (
    StageResultDocument,
    stage_result_path,
)
from long_agent_orchestrator.stage_runner import (
    NO_MARKER_RESULT,
    StageResult,
)
from long_agent_orchestrator.structured_finalizer import (
    INVALID_FINALIZER_OUTPUT_PREFIX,
    STRUCTURED_OUTPUT_RETRY_EXHAUSTED_TERMINAL_REASON,
    StructuredFinalizerService,
    protocol_correction_error,
)
from long_agent_orchestrator.verification import (
    VerificationCommandResult,
    VerificationRunResult,
    save_verification_result,
)

TASK_ID = "finalizer-exhaustion-task"

EXHAUSTED_RESULT_TEXT = (
    "Structured output failed schema validation "
    "after 5 attempts."
)


def _plan_stage() -> AutonomousPlanStage:
    return AutonomousPlanStage.model_validate(
        {
            "stage_id": "stage-001",
            "title": "Implementation stage",
            "objective": "Finish the planned implementation.",
            "acceptance_criteria": [
                "The external suite passes.",
            ],
            "verification_commands": ["uv run pytest -q"],
            "status": "in_progress",
            "attempts": 1,
            "max_attempts": 3,
        }
    )


def _create_repository(
    tmp_path: Path,
) -> tuple[Path, Path]:
    repository = tmp_path / "repository"
    task_directory = tmp_path / "task"

    agent_directory = repository / "docs" / "agent"
    agent_directory.mkdir(parents=True)
    task_directory.mkdir()

    (agent_directory / "TASK.md").write_text(
        "# Task\nFinish the planned implementation.\n",
        encoding="utf-8",
    )
    (agent_directory / "HANDOFF.md").write_text(
        "# Handoff\nExisting handoff.\n",
        encoding="utf-8",
    )
    (agent_directory / "DECISIONS.md").write_text(
        "# Decisions\nExisting decision.\n",
        encoding="utf-8",
    )

    plan = AutonomousPlanDocument(
        task_id=TASK_ID,
        objective="Exhaustion recovery plan",
        revision=1,
        stages=[_plan_stage()],
    )
    save_autonomous_plan(repository, plan)
    save_plan_runtime_snapshot(task_directory, plan)

    return repository, task_directory


def _write_verification(
    task_directory: Path,
    repository: Path,
) -> None:
    save_verification_result(
        task_directory,
        VerificationRunResult(
            schema_version=1,
            stage_id="stage-001",
            repository_path=str(repository),
            started_at="2026-08-15T00:00:00+00:00",
            completed_at="2026-08-15T00:01:00+00:00",
            status="failed",
            passed=False,
            commands=(
                VerificationCommandResult(
                    command="uv run pytest -q",
                    executed_command="uv run pytest -q",
                    status="failed",
                    exit_code=1,
                    stdout="",
                    stderr="one test failed",
                    duration_seconds=1.0,
                ),
            ),
            error=None,
        ),
    )


def _verification() -> VerificationRunResult:
    return VerificationRunResult(
        schema_version=1,
        stage_id="stage-001",
        repository_path="/tmp/repository",
        started_at="2026-08-15T00:00:00+00:00",
        completed_at="2026-08-15T00:01:00+00:00",
        status="failed",
        passed=False,
        commands=(
            VerificationCommandResult(
                command="uv run pytest -q",
                executed_command="uv run pytest -q",
                status="failed",
                exit_code=1,
                stdout="",
                stderr="one test failed",
                duration_seconds=1.0,
            ),
        ),
        error=None,
    )


def _state(repository: Path) -> AutonomousState:
    """A persistent-plan stage whose development call needs recovery."""

    state = AutonomousState(
        task_id=TASK_ID,
        repository_path=str(repository),
        task_description=(
            "Recover finalizer structured output exhaustion."
        ),
        base_commit="c7a681c",
        plan_required=True,
        plan_revision=1,
        plan_stage_count=1,
        completed_plan_stages=0,
        current_plan_stage_id="stage-001",
        current_plan_stage_title="Implementation stage",
        stage_count=0,
    )
    state.status = "paused"
    state.handoff_ready = False
    state.last_stage_result = "max_turns"
    state.recovery_required = True
    return state


def _write_exhausted_claude(
    *,
    executable: Path,
    captured_arguments: Path,
) -> None:
    """Emulate the CLI after its inner StructuredOutput retries ran out."""

    payload: dict[str, object] = {
        "is_error": True,
        "terminal_reason": (
            STRUCTURED_OUTPUT_RETRY_EXHAUSTED_TERMINAL_REASON
        ),
        "subtype": "error_structured_output",
        "session_id": "finalizer-exhausted-session",
        "num_turns": 5,
        "total_cost_usd": 0.02,
        "usage": {
            "input_tokens": 900,
            "output_tokens": 400,
        },
        "result": EXHAUSTED_RESULT_TEXT,
    }

    executable.write_text(
        f"""#!/usr/bin/env python3
import json
import sys
from pathlib import Path

Path({str(captured_arguments)!r}).write_text(
    json.dumps(sys.argv[1:]),
    encoding="utf-8",
)

print(json.dumps({payload!r}))
sys.exit(2)
""",
        encoding="utf-8",
    )
    executable.chmod(0o755)


def _write_corrected_claude(
    *,
    executable: Path,
    captured_arguments: Path,
) -> None:
    """Emulate a successful protocol-correction finalizer call."""

    structured_output: dict[str, object] = {
        "schema_version": 1,
        "summary": (
            "The current stage requires another development attempt."
        ),
        "sections": [
            {
                "target": "known_issues",
                "title": "Verification failure",
                "markdown": (
                    "Authoritative verification did not pass."
                ),
            }
        ],
        "current_stage_acceptance_incomplete": True,
        "acceptance_gap_reason": (
            "The external verification report failed."
        ),
        "human_request": None,
    }

    payload: dict[str, object] = {
        "is_error": False,
        "terminal_reason": "completed",
        "subtype": "success",
        "session_id": "finalizer-correction-session",
        "num_turns": 2,
        "total_cost_usd": 0.01,
        "usage": {
            "input_tokens": 100,
            "output_tokens": 50,
        },
        "result": "completed",
        "structured_output": structured_output,
    }

    executable.write_text(
        f"""#!/usr/bin/env python3
import json
import sys
from pathlib import Path

Path({str(captured_arguments)!r}).write_text(
    json.dumps(sys.argv[1:]),
    encoding="utf-8",
)

print(json.dumps({payload!r}))
""",
        encoding="utf-8",
    )
    executable.chmod(0o755)


def _finalizer_service(
    *,
    repository: Path,
    task_directory: Path,
    fake_claude: Path,
) -> StructuredFinalizerService:
    runtime = AutonomousInvocationContext(
        task_directory=task_directory,
        repository_path=repository,
        claude_executable=str(fake_claude),
    )

    stage_execution = StageExecutionService(
        runtime=runtime,
        utc_now_iso=(
            lambda: "2026-08-15T00:02:00+00:00"
        ),
        seconds_since=lambda _value: 0.0,
        repository_latest_mtime=lambda _path: 0.0,
        development_completed=None,
    )

    return StructuredFinalizerService(
        runtime=runtime,
        stage_execution=stage_execution,
    )


def _recovery_service(
    *,
    repository: Path,
    task_directory: Path,
    fake_claude: Path,
) -> RecoveryService:
    runtime = AutonomousInvocationContext(
        task_directory=task_directory,
        repository_path=repository,
        claude_executable=str(fake_claude),
    )

    stage_execution = StageExecutionService(
        runtime=runtime,
        utc_now_iso=(
            lambda: "2026-08-15T00:02:00+00:00"
        ),
        seconds_since=lambda _value: 0.0,
        repository_latest_mtime=lambda _path: 0.0,
        development_completed=None,
    )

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
        stage_execution=stage_execution,
        load_current_plan_stage=(
            lambda _state, _repository: _plan_stage()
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
        structured_finalizer=_finalizer_service(
            repository=repository,
            task_directory=task_directory,
            fake_claude=fake_claude,
        ),
        utc_now_iso=(
            lambda: "2026-08-15T00:02:00+00:00"
        ),
    )


def _exhaustion_diagnostic(state: AutonomousState) -> str:
    assert state.recovery_last_failure is not None
    return state.recovery_last_failure


# ══════════════════════════════════════════════════════════════════
# 1. Classification at the structured-finalizer seam
# ══════════════════════════════════════════════════════════════════


def test_exhausted_structured_output_retries_classify_recoverable(
    tmp_path: Path,
) -> None:
    repository, task_directory = _create_repository(tmp_path)

    captured_arguments = tmp_path / "arguments-exhausted.json"
    fake_claude = tmp_path / "fake-exhausted.py"

    _write_exhausted_claude(
        executable=fake_claude,
        captured_arguments=captured_arguments,
    )

    original_handoff = handoff_md_path(repository).read_bytes()

    state = _state(repository)

    result = _finalizer_service(
        repository=repository,
        task_directory=task_directory,
        fake_claude=fake_claude,
    ).run(
        state=state,
        plan_stage=_plan_stage(),
        verification=_verification(),
        all_plan_stages_completed=False,
        max_turns=5,
        interruption_context=(
            "Previous development session reached max_turns."
        ),
        recovery_failure=None,
        updated_at="2026-08-15T00:02:00+00:00",
    )

    # The raw CLI result carries the unclassified failure kind that
    # used to propagate as blocked ("error:unknown").
    assert result.outcome.result.failure_kind == "unknown"

    # The seam maps it into the same recoverable invalid-finalizer
    # family used for orchestrator-side invalid structured output.
    assert result.stage_result.is_stage_result_invalid
    assert result.stage_document is None
    assert result.finalizer_document is None

    assert state.status == "paused"
    assert state.handoff_ready is False
    assert state.last_stage_result == "stage_result_invalid"
    assert state.failure_kind is None

    assert state.last_error is not None
    assert state.last_error.startswith(
        INVALID_FINALIZER_OUTPUT_PREFIX
    )
    assert "structured output retries exhausted" in (
        state.last_error
    )
    assert (
        STRUCTURED_OUTPUT_RETRY_EXHAUSTED_TERMINAL_REASON
        in state.last_error
    )
    assert EXHAUSTED_RESULT_TEXT.lower() in state.last_error

    # A failed finalizer call writes no handoff artifacts.
    assert handoff_md_path(repository).read_bytes() == (
        original_handoff
    )
    assert stage_result_path(repository).exists() is False


# ══════════════════════════════════════════════════════════════════
# 2. Durable recovery shape after the attempt fails this way
# ══════════════════════════════════════════════════════════════════


def test_recovery_attempt_records_recoverable_durable_state(
    tmp_path: Path,
) -> None:
    repository, task_directory = _create_repository(tmp_path)
    _write_verification(task_directory, repository)

    captured_arguments = tmp_path / "arguments-durable.json"
    fake_claude = tmp_path / "fake-durable.py"

    _write_exhausted_claude(
        executable=fake_claude,
        captured_arguments=captured_arguments,
    )

    state = _state(repository)
    save_autonomous_state(state, task_directory)

    recovered, document = _recovery_service(
        repository=repository,
        task_directory=task_directory,
        fake_claude=fake_claude,
    ).recover_stage_once(
        state=state,
        max_turns=20,
    )

    assert document is None

    # Recoverable form expected by existing routing — not blocked and
    # not "error:unknown".
    assert recovered.status == "paused"
    assert recovered.handoff_ready is False
    assert recovered.failure_kind is None
    assert recovered.last_stage_result == (
        "structured_finalizer_invalid"
    )

    # Recovery bookkeeping remains meaningful: one attempt spent,
    # budget remains.
    assert recovered.recovery_required is True
    assert recovered.recovery_attempt_count == 1
    assert recovered.recovery_attempted_stage == 0

    diagnostic = _exhaustion_diagnostic(recovered)
    assert diagnostic.startswith(INVALID_FINALIZER_OUTPUT_PREFIX)
    assert (
        STRUCTURED_OUTPUT_RETRY_EXHAUSTED_TERMINAL_REASON
        in diagnostic
    )

    assert can_attempt_recovery(
        state=recovered,
        stage_result=NO_MARKER_RESULT,
        allow_incomplete_result=True,
        task_directory=task_directory,
    )

    # The durable shape survives reload without state surgery.
    reloaded = load_autonomous_state(task_directory)
    assert reloaded is not None
    assert reloaded.status == "paused"
    assert reloaded.last_stage_result == (
        "structured_finalizer_invalid"
    )
    assert reloaded.recovery_attempt_count == 1


# ══════════════════════════════════════════════════════════════════
# 3 + 4. Same-invocation outer retry; budget exhaustion stops
# ══════════════════════════════════════════════════════════════════


class _ExhaustedRecoveryScript:
    """Mirror the fixed pipeline's durable shape for each attempt."""

    def __init__(self) -> None:
        self.calls = 0

    def __call__(
        self,
        *,
        state: AutonomousState,
        task_directory: Path,
        **_kwargs: object,
    ) -> tuple[AutonomousState, StageResultDocument | None]:
        self.calls += 1

        state.recovery_attempted_stage = state.stage_count
        state.recovery_attempt_count += 1
        state.recovery_required = True
        state.recovery_attempt_totals_by_stage[
            str(state.stage_count)
        ] = state.recovery_attempt_count

        state.status = "paused"
        state.handoff_ready = False
        state.failure_kind = None
        state.last_stage_result = "structured_finalizer_invalid"
        state.recovery_last_failure = (
            INVALID_FINALIZER_OUTPUT_PREFIX
            + "structured output retries exhausted (terminal_reason="
            + STRUCTURED_OUTPUT_RETRY_EXHAUSTED_TERMINAL_REASON
            + "): "
            + EXHAUSTED_RESULT_TEXT.lower()
        )
        state.last_error = state.recovery_last_failure

        save_autonomous_state(state, task_directory)
        return state, None


def test_second_recovery_runs_then_development_continues(
    monkeypatch: Any,
    tmp_path: Path,
) -> None:
    repository, task_directory = _create_repository(tmp_path)

    recovery = _ExhaustedRecoveryScript()
    monkeypatch.setattr(
        cli_module,
        "_recover_stage_once",
        recovery,
    )

    development_inputs: list[AutonomousState] = []

    def scripted_development(
        *,
        state: AutonomousState,
        task_directory: Path,
        **_kwargs: object,
    ) -> Any:
        development_inputs.append(state)
        updated = state.model_copy(deep=True)
        updated.status = "completed"
        updated.handoff_ready = True
        updated.last_stage_result = "task_complete"
        save_autonomous_state(updated, task_directory)
        return updated, 0, "break"

    monkeypatch.setattr(
        cli_module,
        "_run_development_stage_once",
        scripted_development,
    )

    state = _state(repository)
    save_autonomous_state(state, task_directory)

    final = cli_module._continuous_loop(
        state=state,
        task_directory=task_directory,
        repository_path=repository,
        claude_executable="fake-claude",
        max_turns=10,
        max_stages=5,
        lock_fd=-1,
        stages_started=0,
    )

    # Attempt 2 ran inside the SAME autonomous invocation — no second
    # operator resume was required between attempts.
    assert recovery.calls == 2

    # The two-attempt outer budget is exhausted: NO third recovery
    # attempt, no unbounded loop. Recovery exhaustion is not an
    # operator boundary, so the SAME invocation then rerouted into the
    # next authorized Development attempt (stage-001 still had budget:
    # 1/3 attempts used) — again without a manual resume.
    assert len(development_inputs) == 1
    rerouted = development_inputs[0]
    assert rerouted.stage_attempt_retry_pending is True
    assert rerouted.recovery_attempt_count == 0
    assert rerouted.recovery_attempted_stage is None
    assert rerouted.recovery_attempt_totals_by_stage == {"0": 2}

    # The stop follows the existing recoverable-budget-exhaustion
    # policy (the scripted attempt completed the task), NOT generic
    # nonrecoverable blocked merely because the inner StructuredOutput
    # loop exhausted.
    assert final.status == "completed"
    assert final.last_stage_result == "task_complete"

    saved = load_autonomous_state(task_directory)
    assert saved is not None
    assert saved.status == "completed"


def test_exhausted_budget_recovery_node_reroutes_without_new_attempt(
    monkeypatch: Any,
    tmp_path: Path,
) -> None:
    """With the budget already spent, no third finalizer attempt runs.

    Recovery exhaustion reroutes the same invocation into the next
    authorized Development attempt instead of stopping paused.
    """

    repository, task_directory = _create_repository(tmp_path)

    state = _state(repository)
    state.last_stage_result = "structured_finalizer_invalid"
    state.recovery_attempt_count = 2
    state.recovery_attempted_stage = 0
    # The durable per-stage monotonic history the real recovery seam
    # maintains (the live R2 checkpoint shape).
    state.recovery_attempt_totals_by_stage = {"0": 2}
    save_autonomous_state(state, task_directory)

    def unexpected_recovery(**_kwargs: object) -> Any:
        raise AssertionError(
            "an exhausted recovery budget must not start "
            "another finalizer attempt"
        )

    monkeypatch.setattr(
        cli_module,
        "_recover_stage_once",
        unexpected_recovery,
    )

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

    # The exhausted recovery epoch is retired and the next Development
    # attempt is authorized through the stage-attempt commit marker.
    assert result_state.stage_attempt_retry_pending is True
    assert result_state.recovery_attempt_count == 0
    assert result_state.recovery_attempted_stage is None
    assert result_state.recovery_attempt_totals_by_stage == {"0": 2}

    # The retired epoch opens a fresh bounded chain for the NEXT
    # Development attempt (matching the accepted-finalization reset),
    # while the monotonic per-stage history keeps every attempt ever
    # spent — a later recover_stage_once rebases onto it.
    assert can_attempt_recovery(
        state=result_state,
        stage_result=NO_MARKER_RESULT,
        allow_incomplete_result=True,
        task_directory=task_directory,
    )
    assert recovery_cumulative_total(state=result_state) == 2

    # Routing sends the rerouted shape to Development — never back to
    # the already exhausted Recovery node.
    assert decide_autonomous_next_action(
        result_state,
        stages_started=0,
        max_stages=5,
    ) == "run_development_stage"


# ══════════════════════════════════════════════════════════════════
# 5. True nonrecoverable blocked remains an unconditional stop
# ══════════════════════════════════════════════════════════════════


def test_true_blocked_state_still_stops_unconditionally(
    monkeypatch: Any,
    tmp_path: Path,
) -> None:
    repository, task_directory = _create_repository(tmp_path)

    # The exact durable shape the live regression used to leave behind.
    state = _state(repository)
    state.status = "blocked"
    state.failure_kind = "unknown"
    state.last_stage_result = "error:unknown"

    assert decide_autonomous_next_action(
        state,
        stages_started=0,
        max_stages=5,
    ) == "stop"

    def unexpected_recovery(**_kwargs: object) -> Any:
        raise AssertionError(
            "a nonrecoverable blocked state must never route "
            "into recovery"
        )

    def unexpected_development(**_kwargs: object) -> Any:
        raise AssertionError(
            "a nonrecoverable blocked state must never route "
            "into development"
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

    final = cli_module._continuous_loop(
        state=state,
        task_directory=task_directory,
        repository_path=repository,
        claude_executable="fake-claude",
        max_turns=10,
        max_stages=5,
        lock_fd=-1,
        stages_started=0,
    )

    assert final.status == "blocked"
    assert final.last_stage_result == "error:unknown"


# ══════════════════════════════════════════════════════════════════
# 6. Exhaustion reason reaches attempt 2's protocol correction
# ══════════════════════════════════════════════════════════════════


def test_exhaustion_reason_reaches_second_attempt_correction(
    tmp_path: Path,
) -> None:
    repository, task_directory = _create_repository(tmp_path)
    _write_verification(task_directory, repository)

    captured_arguments = tmp_path / "arguments-correction.json"
    fake_claude = tmp_path / "fake-correction.py"

    _write_exhausted_claude(
        executable=fake_claude,
        captured_arguments=captured_arguments,
    )

    service = _recovery_service(
        repository=repository,
        task_directory=task_directory,
        fake_claude=fake_claude,
    )

    state = _state(repository)
    save_autonomous_state(state, task_directory)

    # Attempt 1: the finalizer call exhausts its inner StructuredOutput
    # retries and leaves the recoverable invalid-finalizer state.
    after_first, _document = service.recover_stage_once(
        state=state,
        max_turns=20,
    )

    assert after_first.last_stage_result == (
        "structured_finalizer_invalid"
    )

    diagnostic = _exhaustion_diagnostic(after_first)

    # The orchestrator prefix is stripped so the correction prompt
    # carries the exact exhaustion reason.
    correction = protocol_correction_error(diagnostic)
    assert correction is not None
    assert not correction.startswith(
        INVALID_FINALIZER_OUTPUT_PREFIX
    )
    assert "structured output retries exhausted" in correction
    assert (
        STRUCTURED_OUTPUT_RETRY_EXHAUSTED_TERMINAL_REASON
        in correction
    )

    # Attempt 2: a protocol-correcting finalizer call receives the
    # exhaustion reason as structured-protocol-correction context.
    _write_corrected_claude(
        executable=fake_claude,
        captured_arguments=captured_arguments,
    )

    after_second, _document = service.recover_stage_once(
        state=after_first,
        max_turns=20,
    )

    # The corrected verdict was accepted, so recovery bookkeeping
    # resets exactly like every other accepted finalization.
    assert after_second.last_stage_result == (
        "finalizer_stage_acceptance_incomplete"
    )
    assert after_second.recovery_attempt_count == 0

    arguments = json.loads(
        captured_arguments.read_text(encoding="utf-8")
    )
    prompt = arguments[arguments.index("-p") + 1]

    assert "## Structured protocol correction" in prompt
    assert "Previous structured output was rejected:" in prompt
    assert "structured output retries exhausted" in prompt
    assert (
        STRUCTURED_OUTPUT_RETRY_EXHAUSTED_TERMINAL_REASON
        in prompt
    )
