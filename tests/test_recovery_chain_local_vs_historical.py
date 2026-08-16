"""The active local Recovery chain is independent of cumulative history.

A live R2 task exposed the combined-semantics regression this file pins:

    PLAN revision 9, stage-032 3/3, recovery_attempt_count = 9

while the configured local Recovery budget is 2. Only six model calls
happened in that invocation, so 9 cannot mean nine Recovery invocations —
``recover_stage_once`` was copying the monotonic per-stage historical
total (``recovery_cumulative_total``) into the LOCAL chain counter
``recovery_attempt_count``. After e4e7629 a retired/exhausted chain is
followed by a fresh Development attempt that owns a NEW bounded chain,
so the first Recovery of that attempt must read 1 — not 7, 9, or any
cumulative value. The bug was functional, not cosmetic: with a bogus
local 7, ``can_attempt_recovery`` denied Recovery #2 of the fresh chain
immediately after Recovery #1.

Two counters, two contracts:

- ``recovery_attempt_count`` — usage of the ACTIVE LOCAL chain: how
  many of the 2 bounded Recovery attempts the current failed
  Development attempt has spent. Reset by chain retirement
  (``retire_exhausted_recovery_epoch``), by accepted finalization, and
  re-scoped by every development commencement.
- ``recovery_attempt_totals_by_stage`` — monotonic per-stage-slot
  history for Operator Intervention epoch baselines and durable
  accounting. May legitimately reach 3, 6, 9, ...; NEVER feeds the
  local chain value.

The single ownership/write seam is
``RecoveryService.recover_stage_once``.
"""

from __future__ import annotations

import subprocess
from pathlib import Path
from types import SimpleNamespace

import pytest

import long_agent_orchestrator.cli as cli_module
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
    RecoveryService,
    can_attempt_recovery,
    retire_exhausted_recovery_epoch,
)
from long_agent_orchestrator.autonomous_runtime import (
    AutonomousInvocationContext,
)
from long_agent_orchestrator.autonomous_state import (
    AutonomousState,
    load_autonomous_state,
    save_autonomous_state,
)
from long_agent_orchestrator.cli import _print_autonomous_outcome
from long_agent_orchestrator.handoff_docs import (
    HandoffValidationResult,
)
from long_agent_orchestrator.operator_intervention import (
    create_operator_intervention_intent,
    make_operator_intervention_activation,
    persist_operator_intervention_activation,
)
from long_agent_orchestrator.operator_intervention_epoch_budget import (
    collect_operator_intervention_budget_baselines,
    recovery_budget_key,
    recovery_cumulative_total,
    recovery_usage_in_epoch,
)
from long_agent_orchestrator.stage_attempt_budget import (
    development_commencement_authorized,
    recovery_exhaustion_development_remaining,
)
from long_agent_orchestrator.stage_result import (
    StageResultDocument,
)
from long_agent_orchestrator.stage_runner import (
    NO_MARKER_RESULT,
    StageResult,
)
from long_agent_orchestrator.verification import (
    VerificationCommandResult,
    VerificationRunResult,
    save_verification_result,
)

TASK_ID = "recovery-chain-vs-history"


# ──────────────────────────────────────────────────────────────────
# Fixtures
# ──────────────────────────────────────────────────────────────────


def _plan_stage(
    stage_id: str = "stage-032",
) -> AutonomousPlanStage:
    return AutonomousPlanStage(
        stage_id=stage_id,
        title="Current stage",
        objective="Finish the planned implementation.",
        dependencies=["stage-031"],
        acceptance_criteria=["External checks pass."],
        verification_commands=["uv run pytest -q"],
        status="in_progress",
        attempts=1,
        max_attempts=3,
        completed_stage_number=None,
    )


def _write_verification(
    task_directory: Path,
    *,
    stage_id: str = "stage-032",
) -> None:
    task_directory.mkdir(
        parents=True,
        exist_ok=True,
    )
    save_verification_result(
        task_directory,
        VerificationRunResult(
            schema_version=1,
            stage_id=stage_id,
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
        ),
    )


def _state(
    repository: Path,
    *,
    stage_count: int = 31,
) -> AutonomousState:
    """The live-R2 durable shape: paused over a failed Development attempt."""

    state = AutonomousState(
        task_id=TASK_ID,
        repository_path=str(repository),
        task_description=(
            "Local recovery chain vs cumulative history."
        ),
        base_commit="abc123",
        plan_required=True,
        plan_revision=1,
        plan_stage_count=33,
        completed_plan_stages=stage_count,
        current_plan_stage_id=f"stage-{stage_count + 1:03d}",
        current_plan_stage_title="Current stage",
        stage_count=stage_count,
    )
    state.status = "paused"
    state.handoff_ready = False
    state.last_stage_result = "max_turns"
    return state


class _RejectedOutputFinalizer:
    """Leave the live-R2 durable shape: rejected structured output.

    The structured-finalizer seam classifies a rejected output as a
    recoverable finalizer-protocol failure; ``_finish_recovery`` then
    persists ``structured_finalizer_invalid`` while keeping the
    recovery bookkeeping written before the call.
    """

    def __init__(self) -> None:
        self.calls = 0

    def run(self, **kwargs: object) -> object:
        self.calls += 1

        state = kwargs["state"]
        assert isinstance(state, AutonomousState)

        state.last_stage_result = "stage_result_invalid"
        state.failure_kind = None
        state.last_error = (
            "invalid structured finalizer output: "
            "schema rejected"
        )

        return SimpleNamespace(
            state=state,
            stage_result=NO_MARKER_RESULT,
            stage_document=None,
            finalizer_document=None,
            outcome=SimpleNamespace(
                result=SimpleNamespace(
                    terminal_reason="completed",
                    subtype="success",
                ),
            ),
        )


class _InnerStructuredRetryFinalizer:
    """ONE Recovery invocation with five INTERNAL StructuredOutput attempts.

    The StructuredFinalizer's inner format/structured retries are part
    of one Recovery invocation: the finalizer call below reports the
    durable shape of five internal StructuredOutput attempts that all
    failed schema validation (``structured_output_retry_exhausted``).
    """

    def __init__(self) -> None:
        self.calls = 0

    def run(self, **kwargs: object) -> object:
        self.calls += 1

        state = kwargs["state"]
        assert isinstance(state, AutonomousState)

        # Inner transient structured-output retry accounting for this
        # single finalizer call: five attempts, four retries, exhausted.
        state.last_call_attempt_count = 5
        state.last_call_retry_count = 4
        state.last_call_retry_exhausted = True
        state.last_call_terminal_reason = (
            "structured_output_retry_exhausted"
        )
        state.last_stage_result = "stage_result_invalid"
        state.failure_kind = None
        state.last_error = (
            "invalid structured finalizer output: structured "
            "output retries exhausted (terminal_reason="
            "structured_output_retry_exhausted): schema rejected"
        )

        return SimpleNamespace(
            state=state,
            stage_result=NO_MARKER_RESULT,
            stage_document=None,
            finalizer_document=None,
            outcome=SimpleNamespace(
                result=SimpleNamespace(
                    terminal_reason=(
                        "structured_output_retry_"
                        "exhausted"
                    ),
                    subtype="schema_rejected",
                ),
            ),
        )


class _CrashingFinalizer:
    """Probe durable storage, then crash like a lost process."""

    def __init__(self, task_directory: Path) -> None:
        self.task_directory = task_directory
        self.persisted_at_call: AutonomousState | None = None

    def run(self, **_kwargs: object) -> object:
        self.persisted_at_call = load_autonomous_state(
            self.task_directory,
        )
        raise RuntimeError(
            "simulated crash after recovery bookkeeping"
        )


class _LegacyStageExecution:
    def run(self, **_kwargs: object) -> object:
        raise AssertionError(
            "legacy finalizer path must not run"
        )


def _service(
    *,
    repository: Path,
    task_directory: Path,
    structured: object,
) -> RecoveryService:
    runtime = AutonomousInvocationContext(
        task_directory=task_directory,
        repository_path=repository,
        claude_executable="fake-claude",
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
        stage_execution=(  # type: ignore[arg-type]
            _LegacyStageExecution()
        ),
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
        structured_finalizer=(  # type: ignore[arg-type]
            structured
        ),
        utc_now_iso=(
            lambda: "2026-08-15T00:02:00+00:00"
        ),
    )


def _begin_development_attempt(
    state: AutonomousState,
) -> None:
    """Durable recovery effect of a development session starting.

    Every development commencement (new stage OR same-stage retry)
    rebases the recovery-chain marker; see
    autonomous_development_stage.py and the CLI resume path.
    """
    state.recovery_attempted_stage = None


def _fixture(tmp_path: Path) -> tuple[Path, Path]:
    repository = tmp_path / "repository"
    task_directory = tmp_path / "task"
    repository.mkdir()
    task_directory.mkdir()
    _write_verification(task_directory)
    return repository, task_directory


# ──────────────────────────────────────────────────────────────────
# 1. Fresh chain, no history: 0 -> 1 -> 2, exactly two attempts
# ──────────────────────────────────────────────────────────────────


def test_fresh_chain_without_history_yields_exactly_two_recoveries(
    tmp_path: Path,
) -> None:
    repository, task_directory = _fixture(tmp_path)

    service = _service(
        repository=repository,
        task_directory=task_directory,
        structured=_RejectedOutputFinalizer(),
    )

    state = _state(repository)
    assert state.recovery_attempt_count == 0
    assert state.recovery_attempt_totals_by_stage == {}

    first, _ = service.recover_stage_once(
        state=state,
        max_turns=20,
    )
    assert first.recovery_attempt_count == 1
    assert first.recovery_attempted_stage == 31
    assert first.recovery_attempt_totals_by_stage == {"31": 1}
    assert can_attempt_recovery(
        state=first,
        stage_result=NO_MARKER_RESULT,
        task_directory=task_directory,
    )

    second, _ = service.recover_stage_once(
        state=first,
        max_turns=20,
    )
    assert second.recovery_attempt_count == 2
    assert second.recovery_attempt_totals_by_stage == {"31": 2}
    # No Recovery #3: the local chain is exhausted.
    assert not can_attempt_recovery(
        state=second,
        stage_result=NO_MARKER_RESULT,
        task_directory=task_directory,
    )


# ──────────────────────────────────────────────────────────────────
# 2. THE live shape: same-stage history 6, RETIRED chain
# ──────────────────────────────────────────────────────────────────


def test_retired_chain_with_history_six_starts_local_one(
    tmp_path: Path,
) -> None:
    """The critical live-shape regression.

    history 6, attempted_stage None, local 0 (the retired-epoch shape
    ``_continue_development_after_recovery_exhaustion`` leaves behind).
    The first Recovery of the new Development attempt MUST be local 1
    / history 7 — never local 7 — or ``can_attempt_recovery`` denies
    Recovery #2 immediately and the bounded autonomy breaks.
    """

    repository, task_directory = _fixture(tmp_path)

    service = _service(
        repository=repository,
        task_directory=task_directory,
        structured=_RejectedOutputFinalizer(),
    )

    state = _state(repository)
    state.recovery_attempt_totals_by_stage = {"31": 6}
    state.recovery_required = False
    state.recovery_attempt_count = 0
    state.recovery_attempted_stage = None

    assert can_attempt_recovery(
        state=state,
        stage_result=NO_MARKER_RESULT,
        allow_incomplete_result=True,
        task_directory=task_directory,
    )

    first, _ = service.recover_stage_once(
        state=state,
        max_turns=20,
    )
    assert first.recovery_attempt_count == 1
    assert first.recovery_attempted_stage == 31
    assert first.recovery_attempt_totals_by_stage == {"31": 7}
    assert recovery_cumulative_total(state=first) == 7

    # The fresh chain keeps its own second attempt — this is exactly
    # what the cumulative copy denied in the live R2.
    assert can_attempt_recovery(
        state=first,
        stage_result=NO_MARKER_RESULT,
        task_directory=task_directory,
    )

    second, _ = service.recover_stage_once(
        state=first,
        max_turns=20,
    )
    assert second.recovery_attempt_count == 2
    assert second.recovery_attempt_totals_by_stage == {"31": 8}

    # Third recovery unavailable: local 2/2, history 8 notwithstanding.
    assert not can_attempt_recovery(
        state=second,
        stage_result=NO_MARKER_RESULT,
        task_directory=task_directory,
    )


# ──────────────────────────────────────────────────────────────────
# 3 + 4. Exhaustion -> retirement -> next Development attempt, three
#        Development attempts -> six Recoveries, local never 3..6
# ──────────────────────────────────────────────────────────────────


def test_three_development_attempts_each_own_an_independent_chain(
    tmp_path: Path,
) -> None:
    repository, task_directory = _fixture(tmp_path)

    service = _service(
        repository=repository,
        task_directory=task_directory,
        structured=_RejectedOutputFinalizer(),
    )

    state = _state(repository)
    observed_local_counts: list[int] = []

    for attempt_index in range(3):
        # A Development attempt starts (the exhaustion reroute already
        # retired any prior chain; the commencement rebases the marker)
        # and fails recoverably.
        _begin_development_attempt(state)
        state.last_stage_result = "max_turns"

        first, _ = service.recover_stage_once(
            state=state,
            max_turns=20,
        )
        assert first.recovery_attempt_count == 1
        assert first.recovery_attempted_stage == 31
        assert can_attempt_recovery(
            state=first,
            stage_result=NO_MARKER_RESULT,
            task_directory=task_directory,
        )

        second, _ = service.recover_stage_once(
            state=first,
            max_turns=20,
        )
        assert second.recovery_attempt_count == 2
        assert not can_attempt_recovery(
            state=second,
            stage_result=NO_MARKER_RESULT,
            task_directory=task_directory,
        )

        observed_local_counts.extend((1, 2))
        state = second

        if attempt_index < 2:
            # The canonical recovery-exhaustion reroute retires the
            # exhausted chain; monotonic history stays untouched.
            retire_exhausted_recovery_epoch(state)
            assert state.recovery_required is False
            assert state.recovery_attempt_count == 0
            assert state.recovery_attempted_stage is None
            assert state.recovery_last_failure is None

    # Historical total is monotonically 6 across the three chains...
    assert state.recovery_attempt_totals_by_stage == {"31": 6}
    assert recovery_cumulative_total(state=state) == 6

    # ...while every observed LOCAL count stayed within the 2-attempt
    # chain budget — never a cumulative 3, 4, 5, or 6.
    assert observed_local_counts == [1, 2, 1, 2, 1, 2]
    assert all(count <= 2 for count in observed_local_counts)


def test_retired_epoch_then_next_development_recovery_is_local_one(
    tmp_path: Path,
) -> None:
    """Invariant C compressed: 2/2 -> retire -> next attempt -> 1/2."""

    repository, task_directory = _fixture(tmp_path)

    service = _service(
        repository=repository,
        task_directory=task_directory,
        structured=_RejectedOutputFinalizer(),
    )

    state = _state(repository)

    chain_one, _ = service.recover_stage_once(
        state=state,
        max_turns=20,
    )
    chain_one, _ = service.recover_stage_once(
        state=chain_one,
        max_turns=20,
    )
    assert chain_one.recovery_attempt_count == 2
    assert chain_one.recovery_attempt_totals_by_stage == {"31": 2}

    retire_exhausted_recovery_epoch(chain_one)
    assert chain_one.recovery_attempt_count == 0
    assert chain_one.recovery_attempted_stage is None
    assert chain_one.recovery_attempt_totals_by_stage == {"31": 2}

    # The next Development attempt fails; its Recovery chain is fresh.
    _begin_development_attempt(chain_one)
    chain_one.last_stage_result = "max_turns"

    chain_two_first, _ = service.recover_stage_once(
        state=chain_one,
        max_turns=20,
    )
    assert chain_two_first.recovery_attempt_count == 1
    assert chain_two_first.recovery_attempt_totals_by_stage == {
        "31": 3,
    }

    chain_two_second, _ = service.recover_stage_once(
        state=chain_two_first,
        max_turns=20,
    )
    assert chain_two_second.recovery_attempt_count == 2
    assert chain_two_second.recovery_attempt_totals_by_stage == {
        "31": 4,
    }
    assert not can_attempt_recovery(
        state=chain_two_second,
        stage_result=NO_MARKER_RESULT,
        task_directory=task_directory,
    )


# ──────────────────────────────────────────────────────────────────
# 5. Approved PLAN revision reusing the same numeric stage slot
# ──────────────────────────────────────────────────────────────────


def test_plan_revision_same_slot_history_does_not_poison_fresh_chain(
    tmp_path: Path,
) -> None:
    """Current-stage replacement keeps the numeric slot's old history.

    The live task repeatedly replaced stage-032 through approved PLAN
    revisions while ``stage_count`` stayed 31, so
    ``recovery_attempt_totals_by_stage["31"]`` legitimately contains
    Recovery history from older stage-032 incarnations. The fresh
    replacement runtime must still open its own chain at local 1 while
    the historical total keeps growing monotonically — no deleting
    history, no leaking it into the local budget.
    """

    repository, task_directory = _fixture(tmp_path)

    service = _service(
        repository=repository,
        task_directory=task_directory,
        structured=_RejectedOutputFinalizer(),
    )

    state = _state(repository)
    # Revision 9 replaced the stage; slot "31" carries history from
    # incarnations under revisions 1..8; the replacement runtime reset
    # its recovery bookkeeping.
    state.plan_revision = 9
    state.recovery_attempt_totals_by_stage = {"31": 6}
    state.recovery_required = False
    state.recovery_attempt_count = 0
    state.recovery_attempted_stage = None

    first, _ = service.recover_stage_once(
        state=state,
        max_turns=20,
    )
    assert first.plan_revision == 9
    assert first.recovery_attempt_count == 1
    assert first.recovery_attempt_totals_by_stage == {"31": 7}

    second, _ = service.recover_stage_once(
        state=first,
        max_turns=20,
    )
    assert second.recovery_attempt_count == 2
    assert second.recovery_attempt_totals_by_stage == {"31": 8}
    assert not can_attempt_recovery(
        state=second,
        stage_result=NO_MARKER_RESULT,
        task_directory=task_directory,
    )


# ──────────────────────────────────────────────────────────────────
# 6. Cross-stage isolation (06f8a35) with heavy same-slot history
# ──────────────────────────────────────────────────────────────────


def test_cross_stage_history_never_leaks_into_next_stage_chain(
    tmp_path: Path,
) -> None:
    repository, task_directory = _fixture(tmp_path)

    service = _service(
        repository=repository,
        task_directory=task_directory,
        structured=_RejectedOutputFinalizer(),
    )

    # Stage A consumed and retired two full chains (four attempts).
    state = _state(repository, stage_count=27)
    state.recovery_attempt_totals_by_stage = {"27": 4}
    state.recovery_attempted_stage = None
    state.recovery_attempt_count = 0

    # Stage A completes through normal development; Stage B begins.
    state.stage_count = 28
    state.current_plan_stage_id = "stage-029"
    state.last_stage_result = "max_turns"

    stage_b_first, _ = service.recover_stage_once(
        state=state,
        max_turns=20,
    )
    # Stage B's local chain starts at 1 with its OWN total — Stage A's
    # local usage and history never leak into it.
    assert stage_b_first.recovery_attempted_stage == 28
    assert stage_b_first.recovery_attempt_count == 1
    assert stage_b_first.recovery_attempt_totals_by_stage == {
        "27": 4,
        "28": 1,
    }
    assert recovery_cumulative_total(state=stage_b_first) == 1
    assert can_attempt_recovery(
        state=stage_b_first,
        stage_result=NO_MARKER_RESULT,
        task_directory=task_directory,
    )


# ──────────────────────────────────────────────────────────────────
# 7. An UNRETIRED same-stage live chain is never over-reset
# ──────────────────────────────────────────────────────────────────


def test_live_same_stage_chain_accumulates_despite_heavy_history(
    tmp_path: Path,
) -> None:
    repository, task_directory = _fixture(tmp_path)

    service = _service(
        repository=repository,
        task_directory=task_directory,
        structured=_RejectedOutputFinalizer(),
    )

    # A live chain at 1/2 over a slot that already holds six retired
    # attempts from earlier Development attempts in this stage.
    state = _state(repository)
    state.recovery_attempt_totals_by_stage = {"31": 7}
    state.recovery_attempted_stage = 31
    state.recovery_attempt_count = 1
    state.recovery_required = True

    recovered, _ = service.recover_stage_once(
        state=state,
        max_turns=20,
    )

    # The live chain accumulates 1 -> 2 exactly once; the heavy
    # history does NOT restart it at 1 (over-reset) and does NOT
    # inflate it to a cumulative value.
    assert recovered.recovery_attempted_stage == 31
    assert recovered.recovery_attempt_count == 2
    assert recovered.recovery_attempt_totals_by_stage == {"31": 8}
    assert not can_attempt_recovery(
        state=recovered,
        stage_result=NO_MARKER_RESULT,
        task_directory=task_directory,
    )


# ──────────────────────────────────────────────────────────────────
# 8. Crash/reload: no free replay of the same physical attempt
# ──────────────────────────────────────────────────────────────────


def test_crash_after_first_recovery_reloads_local_one_not_zero(
    tmp_path: Path,
) -> None:
    repository, task_directory = _fixture(tmp_path)

    service = _service(
        repository=repository,
        task_directory=task_directory,
        structured=_RejectedOutputFinalizer(),
    )

    state = _state(repository)
    state.recovery_attempt_totals_by_stage = {"31": 6}
    state.recovery_attempted_stage = None
    state.recovery_attempt_count = 0
    save_autonomous_state(state, task_directory)

    crashing = _CrashingFinalizer(task_directory)

    with pytest.raises(
        RuntimeError,
        match="simulated crash",
    ):
        _service(
            repository=repository,
            task_directory=task_directory,
            structured=crashing,
        ).recover_stage_once(
            state=state,
            max_turns=20,
        )

    # Recovery #1 was durably committed BEFORE the finalizer call:
    # local 1, history 7, live chain marker for the current stage.
    assert crashing.persisted_at_call is not None
    assert crashing.persisted_at_call.recovery_attempt_count == 1
    assert crashing.persisted_at_call.recovery_attempted_stage == 31
    assert (
        crashing.persisted_at_call
        .recovery_attempt_totals_by_stage
        == {"31": 7}
    )

    # Reload preserves exactly that: no free replay into local 1 again.
    resumed = load_autonomous_state(task_directory)
    assert resumed is not None
    assert resumed.recovery_attempt_count == 1
    assert resumed.recovery_attempt_totals_by_stage == {"31": 7}
    assert can_attempt_recovery(
        state=resumed,
        stage_result=NO_MARKER_RESULT,
        task_directory=task_directory,
    )

    recovered, _ = service.recover_stage_once(
        state=resumed,
        max_turns=20,
    )
    # The next REAL Recovery is local 2 / history 8.
    assert recovered.recovery_attempt_count == 2
    assert recovered.recovery_attempt_totals_by_stage == {"31": 8}
    assert not can_attempt_recovery(
        state=recovered,
        stage_result=NO_MARKER_RESULT,
        task_directory=task_directory,
    )


# ──────────────────────────────────────────────────────────────────
# 9. Inner StructuredOutput retries are ONE Recovery invocation
# ──────────────────────────────────────────────────────────────────


def test_inner_structured_output_retries_consume_exactly_one_attempt(
    tmp_path: Path,
) -> None:
    repository, task_directory = _fixture(tmp_path)

    finalizer = _InnerStructuredRetryFinalizer()

    service = _service(
        repository=repository,
        task_directory=task_directory,
        structured=finalizer,
    )

    state = _state(repository)
    state.recovery_attempt_totals_by_stage = {"31": 6}
    state.recovery_attempted_stage = None
    state.recovery_attempt_count = 0

    recovered, _ = service.recover_stage_once(
        state=state,
        max_turns=20,
    )

    # Five internal StructuredOutput attempts happened inside ONE
    # finalizer invocation...
    assert finalizer.calls == 1
    assert recovered.last_call_attempt_count == 5
    assert recovered.last_call_retry_count == 4
    assert recovered.last_call_terminal_reason == (
        "structured_output_retry_exhausted"
    )

    # ...yet exactly ONE local attempt and ONE historical total were
    # consumed — inner retries never touch either counter.
    assert recovered.recovery_attempt_count == 1
    assert recovered.recovery_attempt_totals_by_stage == {"31": 7}

    assert can_attempt_recovery(
        state=recovered,
        stage_result=NO_MARKER_RESULT,
        task_directory=task_directory,
    )


# ──────────────────────────────────────────────────────────────────
# Plan-backed lifecycle seams (reroute, Development budget, 3/3)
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


def _git_repository(tmp_path: Path) -> Path:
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


def _two_stage_plan_stage(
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


def _write_two_stage_plan(
    repository: Path,
    *,
    current_attempts: int,
) -> None:
    save_autonomous_plan(
        repository,
        AutonomousPlanDocument(
            task_id=TASK_ID,
            objective="Complete the planned work.",
            revision=1,
            stages=[
                _two_stage_plan_stage(
                    1,
                    status="completed",
                    attempts=1,
                ),
                _two_stage_plan_stage(
                    2,
                    status="in_progress",
                    attempts=current_attempts,
                ),
            ],
        ),
    )


def _plan_fixture(
    tmp_path: Path,
    *,
    current_attempts: int = 1,
    recovery_count: int = 2,
) -> tuple[Path, Path, AutonomousState]:
    repository = _git_repository(tmp_path)
    task_directory = tmp_path / "task"
    task_directory.mkdir()
    _write_verification(
        task_directory,
        stage_id="stage-032",
    )

    _write_two_stage_plan(
        repository,
        current_attempts=current_attempts,
    )

    state = AutonomousState(
        task_id=TASK_ID,
        repository_path=str(repository),
        task_description="Complete the planned work.",
        base_commit=_git(repository, "rev-parse", "HEAD"),
        plan_required=True,
        plan_revision=1,
        plan_stage_count=2,
        completed_plan_stages=1,
        current_plan_stage_id="stage-002",
        current_plan_stage_title="Stage 2",
        stage_count=1,
    )
    state.status = "paused"
    state.handoff_ready = False
    state.last_stage_result = "structured_finalizer_invalid"
    state.last_error = (
        "Invalid structured finalizer output: structured output "
        "retries exhausted (terminal_reason="
        "structured_output_retry_exhausted): schema validation failed"
    )
    state.failure_kind = None
    state.recovery_required = True
    state.recovery_attempted_stage = 1
    state.recovery_attempt_count = recovery_count
    state.recovery_attempt_totals_by_stage = {
        "1": recovery_count,
    }
    state.recovery_last_failure = state.last_error
    save_autonomous_state(state, task_directory)
    save_plan_runtime_snapshot(
        task_directory,
        load_autonomous_plan(
            repository,
            expected_task_id=TASK_ID,
        ),
    )
    return repository, task_directory, state


def _current_plan_attempts(
    repository: Path,
) -> int:
    plan = load_autonomous_plan(
        repository,
        expected_task_id=TASK_ID,
    )
    stage = next(
        stage
        for stage in plan.stages
        if stage.stage_id == "stage-002"
    )
    return stage.attempts


def test_reroute_retires_chain_and_next_development_gets_fresh_one(
    tmp_path: Path,
) -> None:
    """e4e7629 continuation + fresh chain, through the real seams.

    Recovery 2/2 exhausted -> the recovery node reroutes (retire +
    authorize) instead of pausing -> the attempt-commencement seam
    commits Development 2/3 -> that attempt's own failure receives a
    FRESH local Recovery chain starting at 1/2.
    """

    repository, task_directory, state = _plan_fixture(tmp_path)

    # Recovery never consumes a Development attempt: PLAN still 1/3
    # after the two spent Recoveries.
    assert _current_plan_attempts(repository) == 1

    result_state, directive = cli_module._run_recovery_once(
        state=state,
        task_directory=task_directory,
        repository_path=repository,
        claude_executable="fake-claude",
        max_turns=10,
        human_wait_minutes=15,
    )

    # The SAME invocation rerouted into the next Development attempt.
    assert directive == "continue"
    assert result_state.stage_attempt_retry_pending is True

    # The exhausted local chain is fully retired; history preserved.
    assert result_state.recovery_required is False
    assert result_state.recovery_attempt_count == 0
    assert result_state.recovery_attempted_stage is None
    assert result_state.recovery_attempt_totals_by_stage == {"1": 2}

    # The authorized attempt is committed by the commencement seam
    # (never by Recovery): PLAN advances 1/3 -> 2/3 exactly once.
    resumed_stage = prepare_next_plan_stage(
        state=result_state,
        repository_path=repository,
        task_directory=task_directory,
    )
    assert resumed_stage is not None
    assert resumed_stage.attempts == 2
    assert result_state.stage_attempt_retry_pending is False
    assert _current_plan_attempts(repository) == 2

    # That Development attempt fails recoverably; the development
    # seam rebased the chain marker.
    result_state.last_stage_result = "max_turns"
    result_state.recovery_attempted_stage = None

    service = _service(
        repository=repository,
        task_directory=task_directory,
        structured=_RejectedOutputFinalizer(),
    )

    fresh_first, _ = service.recover_stage_once(
        state=result_state,
        max_turns=20,
    )
    # The fresh chain for Development attempt 2/3 starts at local 1 —
    # not cumulative 3 — while history continues monotonically.
    assert fresh_first.recovery_attempt_count == 1
    assert fresh_first.recovery_attempt_totals_by_stage == {"1": 3}
    assert can_attempt_recovery(
        state=fresh_first,
        stage_result=NO_MARKER_RESULT,
        task_directory=task_directory,
    )

    fresh_second, _ = service.recover_stage_once(
        state=fresh_first,
        max_turns=20,
    )
    assert fresh_second.recovery_attempt_count == 2
    assert fresh_second.recovery_attempt_totals_by_stage == {"1": 4}
    assert not can_attempt_recovery(
        state=fresh_second,
        stage_result=NO_MARKER_RESULT,
        task_directory=task_directory,
    )

    # Recovery still never touched the Development budget.
    assert _current_plan_attempts(repository) == 2


def test_development_budget_three_of_three_remains_hard_boundary(
    tmp_path: Path,
) -> None:
    """3/3: no reroute, no attempt 4 — even with recovery history."""

    repository, task_directory, state = _plan_fixture(
        tmp_path,
        current_attempts=3,
        recovery_count=2,
    )

    assert not can_attempt_recovery(
        state=state,
        stage_result=NO_MARKER_RESULT,
        allow_incomplete_result=True,
        task_directory=task_directory,
    )
    assert not recovery_exhaustion_development_remaining(
        state,
        repository,
        task_directory,
    )
    assert not development_commencement_authorized(
        state,
        repository,
        task_directory,
    )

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
    assert result_state.human_required_reason == (
        "development_blocked"
    )
    assert result_state.stage_attempt_retry_pending is False

    # No attempt 4 was ever committed.
    assert _current_plan_attempts(repository) == 3


# ──────────────────────────────────────────────────────────────────
# 15. Status output shows the active local chain, never 9/2
# ──────────────────────────────────────────────────────────────────


def test_status_reports_local_chain_never_cumulative_history(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    repository, task_directory = _fixture(tmp_path)

    service = _service(
        repository=repository,
        task_directory=task_directory,
        structured=_RejectedOutputFinalizer(),
    )

    state = _state(repository)
    state.recovery_attempt_totals_by_stage = {"31": 6}
    state.recovery_attempted_stage = None
    state.recovery_attempt_count = 0

    first, _ = service.recover_stage_once(
        state=state,
        max_turns=20,
    )

    _print_autonomous_outcome(
        first,
        json_output=False,
        task_directory=task_directory,
    )
    text = capsys.readouterr().out

    # The active local chain reads 1/2 — never the cumulative 7/2 or
    # the live-R2 9/2 shape.
    assert "Recovery attempts: 1/2" in text
    assert "Recovery attempts: 7/2" not in text
    assert "Recovery attempts: 9/2" not in text

    second, _ = service.recover_stage_once(
        state=first,
        max_turns=20,
    )

    _print_autonomous_outcome(
        second,
        json_output=False,
        task_directory=task_directory,
    )
    text = capsys.readouterr().out
    assert "Recovery attempts: 2/2" in text
    assert "Recovery attempts: 8/2" not in text

    retire_exhausted_recovery_epoch(second)
    _print_autonomous_outcome(
        second,
        json_output=False,
        task_directory=task_directory,
    )
    text = capsys.readouterr().out
    # Retired chain with history 8 displays its own 0/2.
    assert "Recovery attempts: 0/2" in text
    assert "Recovery attempts: 8/2" not in text


# ──────────────────────────────────────────────────────────────────
# Operator Intervention epoch: reauthorization vs display
# ──────────────────────────────────────────────────────────────────


def test_intervention_reauthorization_displays_epoch_window_usage(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """Reauthorized recovery keeps bounded DISPLAY + bounded window.

    An Operator Intervention may legitimately reauthorize recovery
    past a locally exhausted chain: with a baseline taken at history
    2, the epoch window reopens while the raw local counter would read
    3. The status line must show the TRUE effective bounded-chain
    usage from the canonical authority (``recovery_usage_in_epoch``),
    never a raw 3/2 — without changing the intervention's own
    semantics or clamping anything.
    """

    repository, task_directory, state = _plan_fixture(
        tmp_path,
        current_attempts=1,
        recovery_count=2,
    )

    # Real Controller flow: snapshot baselines, activate the epoch.
    baselines = (
        collect_operator_intervention_budget_baselines(
            task_directory=task_directory,
            repository_path=repository,
            state=state,
        )
    )
    assert (
        baselines[
            recovery_budget_key(stage_count=1)
        ]
        == 2
    )

    intent = create_operator_intervention_intent(
        task_directory=task_directory,
        state=state,
        operator_message="continue with reauthorized recovery",
        budget_baselines=baselines,
        created_at="intent-time",
    )
    persist_operator_intervention_activation(
        task_directory=task_directory,
        document=(
            make_operator_intervention_activation(
                intent=intent,
                recovery_anchor="ordinary_resume",
                activated_at="activation-time",
            )
        ),
    )
    state.active_operator_intervention_id = (
        intent.intervention_id
    )

    # The epoch window reauthorized two attempts over the baseline.
    assert (
        recovery_usage_in_epoch(
            task_directory=task_directory,
            state=state,
        )
        == 0
    )
    assert can_attempt_recovery(
        state=state,
        stage_result=NO_MARKER_RESULT,
        allow_incomplete_result=True,
        task_directory=task_directory,
    )

    service = _service(
        repository=repository,
        task_directory=task_directory,
        structured=_RejectedOutputFinalizer(),
    )

    reauthorized, _ = service.recover_stage_once(
        state=state,
        max_turns=20,
    )

    # The write seam kept its two contracts independently: the live
    # chain's raw local counter continues past 2 (3), while history
    # grows monotonically (3) and the epoch window spent exactly one.
    assert reauthorized.recovery_attempt_count == 3
    assert reauthorized.recovery_attempt_totals_by_stage == {"1": 3}
    assert (
        recovery_usage_in_epoch(
            task_directory=task_directory,
            state=reauthorized,
        )
        == 1
    )

    # The status line reports the canonical bounded window (1/2),
    # never the raw local 3/2.
    _print_autonomous_outcome(
        reauthorized,
        json_output=False,
        task_directory=task_directory,
    )
    text = capsys.readouterr().out
    assert "Recovery attempts: 1/2" in text
    assert "Recovery attempts: 3/2" not in text

    # The epoch window itself stays bounded: one attempt remains.
    assert can_attempt_recovery(
        state=reauthorized,
        stage_result=NO_MARKER_RESULT,
        allow_incomplete_result=True,
        task_directory=task_directory,
    )

    second, _ = service.recover_stage_once(
        state=reauthorized,
        max_turns=20,
    )
    assert (
        recovery_usage_in_epoch(
            task_directory=task_directory,
            state=second,
        )
        == 2
    )
    assert not can_attempt_recovery(
        state=second,
        stage_result=NO_MARKER_RESULT,
        allow_incomplete_result=True,
        task_directory=task_directory,
    )

    _print_autonomous_outcome(
        second,
        json_output=False,
        task_directory=task_directory,
    )
    text = capsys.readouterr().out
    assert "Recovery attempts: 2/2" in text
    assert "Recovery attempts: 4/2" not in text
