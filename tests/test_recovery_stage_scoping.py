"""Recovery attempts are scoped to logical stages.

A live Round-2 run exposed a cross-stage accounting leak: the legacy
local counter ``recovery_attempt_count`` was incremented blindly in
``RecoveryService.recover_stage_once`` and was never rebased when a
stage completed through normal development, so the NEXT stage's first
recovery was treated as its second and final attempt and the
invocation paused one recovery attempt too early.

These tests pin the ownership-layer contract:

- a new logical stage starts a fresh local chain (1/2, not 2/2);
- a same-stage chain accumulates (1/2 -> 2/2) while it stays LIVE;
  a development restart that rebases the chain marker instead opens
  a NEW bounded chain for that Development attempt (its first
  recovery is 1/2 again) — only the monotonic history accumulates;
- the monotonic ``recovery_attempt_totals_by_stage`` remains the
  durable per-stage authority (and migrates a legacy live local
  chain at exactly +1, with no double count);
- bookkeeping is persisted BEFORE the finalizer call, so a crash
  cannot replay the same attempt without consuming budget;
- stages inside one active Operator Intervention epoch keep
  independent per-stage recovery budgets.
"""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace

import pytest

from long_agent_orchestrator.autonomous_plan import (
    AutonomousPlanDocument,
    AutonomousPlanStage,
    save_autonomous_plan,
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
    recovery_usage_in_epoch,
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

_TASK_ID = "recovery-stage-scoping"


def _plan_stage(
    stage_id: str = "stage-002",
    *,
    status: str = "in_progress",
) -> AutonomousPlanStage:
    return AutonomousPlanStage(
        stage_id=stage_id,
        title="Current stage",
        objective="Finish the planned implementation.",
        dependencies=(
            [] if stage_id == "stage-001" else ["stage-001"]
        ),
        acceptance_criteria=["External checks pass."],
        verification_commands=["uv run pytest -q"],
        status=status,  # type: ignore[arg-type]
        attempts=1,
        max_attempts=3,
        completed_stage_number=(
            1 if status == "completed" else None
        ),
    )


def _write_verification(
    task_directory: Path,
    *,
    stage_id: str = "stage-002",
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
    stage_count: int,
) -> AutonomousState:
    state = AutonomousState(
        task_id=_TASK_ID,
        repository_path=str(repository),
        task_description=(
            "Stage-scoped recovery accounting."
        ),
        base_commit="abc123",
        plan_required=True,
        plan_revision=1,
        plan_stage_count=30,
        completed_plan_stages=stage_count,
        current_plan_stage_id="stage-002",
        current_plan_stage_title="Current stage",
        stage_count=stage_count,
    )
    state.status = "paused"
    state.handoff_ready = False
    state.last_stage_result = "max_turns"
    return state


class _LegacyStageExecution:
    def run(self, **_kwargs: object) -> object:
        raise AssertionError(
            "legacy finalizer path must not run"
        )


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
    """Durable recovery effect of starting a development session.

    A fresh development attempt (new stage OR same-stage retry)
    rebases the recovery-chain marker — see
    autonomous_development_stage.py and the CLI resume path. The
    legacy local count is intentionally NOT reset there; scoping it
    to the current logical stage is recover_stage_once's ownership.
    """
    state.recovery_attempted_stage = None


def _complete_stage_via_development(
    state: AutonomousState,
) -> None:
    """Durable effect of a valid development completion.

    Mirrors stage_runner.py: only stage_count advances; neither the
    legacy local count nor the per-stage totals are touched.
    """
    _begin_development_attempt(state)
    state.stage_count += 1


def _fixture(
    tmp_path: Path,
) -> tuple[Path, Path]:
    repository = tmp_path / "repository"
    task_directory = tmp_path / "task"
    repository.mkdir()
    task_directory.mkdir()
    _write_verification(task_directory)
    return repository, task_directory


# ══════════════════════════════════════════════════════════════════
# 1. Cross-stage rebase
# ══════════════════════════════════════════════════════════════════


def test_cross_stage_recovery_rebases_local_count(
    tmp_path: Path,
) -> None:
    repository, task_directory = _fixture(tmp_path)

    finalizer = _RejectedOutputFinalizer()

    # Stage N consumed exactly one recovery before completing; the
    # task now works Stage N+1 (stage_count = N+1).
    state = _state(repository, stage_count=28)
    state.recovery_attempted_stage = 27
    state.recovery_attempt_count = 1
    state.recovery_attempt_totals_by_stage = {"27": 1}
    save_autonomous_state(state, task_directory)

    recovered, document = _service(
        repository=repository,
        task_directory=task_directory,
        structured=finalizer,
    ).recover_stage_once(
        state=state,
        max_turns=20,
    )

    assert document is None
    assert finalizer.calls == 1

    # The new logical stage starts a FRESH local chain: 1, not 2.
    assert recovered.recovery_attempted_stage == 28
    assert recovered.recovery_attempt_count == 1

    # The monotonic per-stage totals keep each stage's own usage.
    assert recovered.recovery_attempt_totals_by_stage == {
        "27": 1,
        "28": 1,
    }


# ══════════════════════════════════════════════════════════════════
# 2. Second recovery on the new stage, then exhaustion
# ══════════════════════════════════════════════════════════════════


def test_new_stage_keeps_second_recovery_then_exhausts(
    tmp_path: Path,
) -> None:
    repository, task_directory = _fixture(tmp_path)

    service = _service(
        repository=repository,
        task_directory=task_directory,
        structured=_RejectedOutputFinalizer(),
    )

    state = _state(repository, stage_count=28)
    state.recovery_attempted_stage = 27
    state.recovery_attempt_count = 1
    state.recovery_attempt_totals_by_stage = {"27": 1}

    first, _ = service.recover_stage_once(
        state=state,
        max_turns=20,
    )
    assert first.recovery_attempt_count == 1

    # Stage N+1 still has budget after its first recovery.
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
    assert second.recovery_attempt_totals_by_stage == {
        "27": 1,
        "28": 2,
    }

    # The per-stage budget is now exhausted.
    assert not can_attempt_recovery(
        state=second,
        stage_result=NO_MARKER_RESULT,
        task_directory=task_directory,
    )


# ══════════════════════════════════════════════════════════════════
# 3. Same-stage chains keep accumulating
# ══════════════════════════════════════════════════════════════════


def test_same_stage_chain_accumulates_without_reset(
    tmp_path: Path,
) -> None:
    repository, task_directory = _fixture(tmp_path)

    state = _state(repository, stage_count=28)
    state.recovery_attempted_stage = 28
    state.recovery_attempt_count = 1
    state.recovery_attempt_totals_by_stage = {"28": 1}

    recovered, _ = _service(
        repository=repository,
        task_directory=task_directory,
        structured=_RejectedOutputFinalizer(),
    ).recover_stage_once(
        state=state,
        max_turns=20,
    )

    # Guards against over-resetting the local chain.
    assert recovered.recovery_attempted_stage == 28
    assert recovered.recovery_attempt_count == 2
    assert recovered.recovery_attempt_totals_by_stage == {
        "28": 2,
    }

    assert not can_attempt_recovery(
        state=recovered,
        stage_result=NO_MARKER_RESULT,
        task_directory=task_directory,
    )


def test_same_stage_development_restart_preserves_budget(
    tmp_path: Path,
) -> None:
    repository, task_directory = _fixture(tmp_path)

    service = _service(
        repository=repository,
        task_directory=task_directory,
        structured=_RejectedOutputFinalizer(),
    )

    state = _state(repository, stage_count=27)

    first, _ = service.recover_stage_once(
        state=state,
        max_turns=20,
    )
    assert first.recovery_attempt_count == 1
    assert first.recovery_attempt_totals_by_stage == {"27": 1}

    # Operator resumes; the SAME stage gets a fresh development
    # attempt (chain marker rebased, legacy count untouched);
    # development fails again.
    _begin_development_attempt(first)
    first.last_stage_result = "max_turns"

    second, _ = service.recover_stage_once(
        state=first,
        max_turns=20,
    )

    # The fresh Development attempt owns a NEW bounded local chain:
    # its FIRST recovery is 1/2 again — never the cumulative 2 the
    # monotonic per-stage history already holds. Only the history
    # continues monotonically (1 -> 2).
    assert second.recovery_attempted_stage == 27
    assert second.recovery_attempt_count == 1
    assert second.recovery_attempt_totals_by_stage == {"27": 2}

    assert can_attempt_recovery(
        state=second,
        stage_result=NO_MARKER_RESULT,
        task_directory=task_directory,
    )

    # The new chain still exhausts on its own SECOND recovery.
    third, _ = service.recover_stage_once(
        state=second,
        max_turns=20,
    )
    assert third.recovery_attempt_count == 2
    assert third.recovery_attempt_totals_by_stage == {"27": 3}
    assert not can_attempt_recovery(
        state=third,
        stage_result=NO_MARKER_RESULT,
        task_directory=task_directory,
    )


def test_legacy_live_chain_migrates_without_double_count(
    tmp_path: Path,
) -> None:
    repository, task_directory = _fixture(tmp_path)

    # Legacy state predating the per-stage totals: a live local chain
    # is the authoritative lower bound for the CURRENT stage.
    state = _state(repository, stage_count=27)
    state.recovery_attempted_stage = 27
    state.recovery_attempt_count = 1
    assert state.recovery_attempt_totals_by_stage == {}

    recovered, _ = _service(
        repository=repository,
        task_directory=task_directory,
        structured=_RejectedOutputFinalizer(),
    ).recover_stage_once(
        state=state,
        max_turns=20,
    )

    # Exactly +1 relative to the live chain — no double count.
    assert recovered.recovery_attempt_count == 2
    assert recovered.recovery_attempt_totals_by_stage == {"27": 2}


# ══════════════════════════════════════════════════════════════════
# 4. Crash/resume durability
# ══════════════════════════════════════════════════════════════════


def test_recovery_bookkeeping_persists_before_finalizer_call(
    tmp_path: Path,
) -> None:
    repository, task_directory = _fixture(tmp_path)

    state = _state(repository, stage_count=28)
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

    # The attempt was durably consumed BEFORE the model call.
    assert crashing.persisted_at_call is not None
    assert (
        crashing.persisted_at_call.recovery_attempt_count == 1
    )
    assert (
        crashing.persisted_at_call.recovery_attempted_stage
        == 28
    )
    assert (
        crashing.persisted_at_call
        .recovery_attempt_totals_by_stage
        == {"28": 1}
    )

    # A crash/resume cannot replay the same attempt for free.
    resumed = load_autonomous_state(task_directory)
    assert resumed is not None
    assert resumed.recovery_attempt_count == 1

    recovered, _ = _service(
        repository=repository,
        task_directory=task_directory,
        structured=_RejectedOutputFinalizer(),
    ).recover_stage_once(
        state=resumed,
        max_turns=20,
    )

    assert recovered.recovery_attempt_count == 2
    assert recovered.recovery_attempt_totals_by_stage == {
        "28": 2,
    }
    assert not can_attempt_recovery(
        state=recovered,
        stage_result=NO_MARKER_RESULT,
        task_directory=task_directory,
    )


# ══════════════════════════════════════════════════════════════════
# 5. Operator-intervention epoch compatibility
# ══════════════════════════════════════════════════════════════════


def test_epoch_stages_have_independent_recovery_budgets(
    tmp_path: Path,
) -> None:
    repository = tmp_path / "repository"
    task_directory = tmp_path / "task"
    (repository / "docs" / "agent").mkdir(parents=True)
    task_directory.mkdir()
    _write_verification(task_directory)

    save_autonomous_plan(
        repository,
        AutonomousPlanDocument(
            task_id=_TASK_ID,
            objective="Two-stage epoch plan",
            revision=1,
            stages=[
                _plan_stage(
                    "stage-001",
                    status="completed",
                ),
                _plan_stage("stage-002"),
            ],
        ),
    )

    # Stage A used one recovery before the operator intervened.
    state = _state(repository, stage_count=27)
    state.recovery_attempted_stage = 27
    state.recovery_attempt_count = 1
    state.recovery_attempt_totals_by_stage = {"27": 1}
    save_autonomous_state(state, task_directory)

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
            recovery_budget_key(stage_count=27)
        ]
        == 1
    )

    intent = create_operator_intervention_intent(
        task_directory=task_directory,
        state=state,
        operator_message="continue",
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

    service = _service(
        repository=repository,
        task_directory=task_directory,
        structured=_RejectedOutputFinalizer(),
    )

    # Stage A spends its two reauthorized epoch attempts.
    first, _ = service.recover_stage_once(
        state=state,
        max_turns=20,
    )
    second, _ = service.recover_stage_once(
        state=first,
        max_turns=20,
    )

    assert second.recovery_attempt_totals_by_stage == {"27": 3}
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
        task_directory=task_directory,
    )

    # Stage A completes through normal development; Stage B begins
    # inside the SAME active epoch.
    _complete_stage_via_development(second)
    second.last_stage_result = "max_turns"

    stage_b, _ = service.recover_stage_once(
        state=second,
        max_turns=20,
    )

    # Stage B's recovery:28 scope did not exist at activation and
    # therefore carries a fresh, independent per-stage budget — the
    # exhausted Stage A epoch budget does not leak into it.
    assert stage_b.recovery_attempted_stage == 28
    assert stage_b.recovery_attempt_count == 1
    assert stage_b.recovery_attempt_totals_by_stage == {
        "27": 3,
        "28": 1,
    }
    assert (
        recovery_usage_in_epoch(
            task_directory=task_directory,
            state=stage_b,
        )
        == 1
    )
    assert can_attempt_recovery(
        state=stage_b,
        stage_result=NO_MARKER_RESULT,
        task_directory=task_directory,
    )


# ══════════════════════════════════════════════════════════════════
# 6. Live-shape regression
# ══════════════════════════════════════════════════════════════════


def test_live_shape_next_stage_first_recovery_is_one_of_two(
    tmp_path: Path,
) -> None:
    repository, task_directory = _fixture(tmp_path)

    service = _service(
        repository=repository,
        task_directory=task_directory,
        structured=_RejectedOutputFinalizer(),
    )

    # Stage A (stage-028 work, stage_count=27) consumes ONE failed
    # recovery — exactly the live R2 sequence.
    state = _state(repository, stage_count=27)

    stage_a, _ = service.recover_stage_once(
        state=state,
        max_turns=20,
    )
    assert stage_a.recovery_attempt_count == 1
    assert stage_a.recovery_attempted_stage == 27
    assert stage_a.recovery_attempt_totals_by_stage == {"27": 1}

    # Stage A completes through normal development; Stage B begins
    # and its development fails recoverably.
    _complete_stage_via_development(stage_a)
    stage_a.last_stage_result = "max_turns"

    stage_b, _ = service.recover_stage_once(
        state=stage_a,
        max_turns=20,
    )

    # Stage B usage is 1/2, NOT 2/2: the stale Stage A local count
    # must not make this first recovery look like the final one.
    assert stage_b.recovery_attempted_stage == 28
    assert stage_b.recovery_attempt_count == 1
    assert stage_b.recovery_attempt_totals_by_stage == {
        "27": 1,
        "28": 1,
    }

    assert (
        recovery_usage_in_epoch(
            task_directory=task_directory,
            state=stage_b,
        )
        == 1
    )
    assert can_attempt_recovery(
        state=stage_b,
        stage_result=NO_MARKER_RESULT,
        task_directory=task_directory,
    )
