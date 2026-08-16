"""Cross-module invariant: PLAN stage Development attempts are a hard
lifetime budget.

Live R2 incident this suite pins (INT-000016, PLAN revision 9):

    stage-032 in_progress 3/3
    + HUMAN_REQUIRED(development_blocked) over structured_finalizer_invalid
    + Operator Intervention anchor=stage_recovery
      (operator message explicitly forbade Development attempt 4)

produced, after one autonomous-resume:

    stage-032 completed attempts=4 max_attempts=3
    stage-033 in_progress 3/3 -> HUMAN_REQUIRED

Root cause: the universal Operator Intervention runtime treated stage
Development attempts as an epoch-renewable counter. Activation snapshotted
``stage_attempt:<revision>:<stage_id>`` baselines for every stage, and every
Stage Attempt Controller check read usage as
``cumulative_plan_attempts - baseline``. A ``stage_recovery`` anchor therefore
silently reopened an exhausted 3/3 stage (3 - 3 = 0 < 3), and the
recovery-exhaustion reroute committed attempt 4 through
``commit_pending_stage_attempt`` before the model call.

Architectural ruling enforced here:

- PLAN ``attempts`` / ``max_attempts`` is a HARD LIFETIME budget for one
  logical PLAN-stage incarnation. Controller code never persists
  ``attempts > max_attempts``.
- HUMAN_REQUIRED(development_blocked) means the logical stage's
  Controller-owned Development budget is exhausted. No Recovery Anchor, no
  Autonomy Epoch, and no operator guidance text renews it.
- Recovery windows (2 per failed Development attempt), Auditor protocol
  correction windows, and Audit Repair rounds REMAIN legitimately
  epoch-renewable: they are per-failure-point protocol windows, not
  logical-stage lifetime budgets.
- The explicit human mechanism for more Development on an exhausted stage
  is an approved PLAN revision whose replacement stage is a fresh
  incarnation (``attempts = 0``).
"""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace

import pytest

from long_agent_orchestrator.autonomous_plan import (
    AutonomousPlanDocument,
    AutonomousPlanStage,
    begin_plan_stage,
    finish_plan_stage,
    get_plan_stage,
    load_autonomous_plan,
    save_autonomous_plan,
    save_plan_runtime_snapshot,
)
from long_agent_orchestrator.autonomous_plan_runtime import (
    apply_plan_progress,
    load_current_plan_stage,
    prepare_next_plan_stage,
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
)
from long_agent_orchestrator.handoff_docs import (
    HandoffValidationResult,
)
from long_agent_orchestrator.human_required_escalation import (
    escalate_to_human_required,
)
from long_agent_orchestrator.operator_intervention_epoch_budget import (
    collect_operator_intervention_budget_baselines,
    recovery_usage_in_epoch,
)
from long_agent_orchestrator.operator_intervention_runtime import (
    activate_operator_intervention,
)
from long_agent_orchestrator.plan_revision_resolution import (
    merge_approved_plan,
)
from long_agent_orchestrator.stage_attempt_budget import (
    commit_pending_stage_attempt,
    development_commencement_authorized,
    enforce_exhausted_stage_attempt_boundary,
    record_retryable_stage_attempt_failure,
    recovery_exhaustion_development_remaining,
)
from long_agent_orchestrator.stage_result import (
    StageResultDocument,
    VerificationResult,
)
from long_agent_orchestrator.stage_runner import (
    NO_MARKER_RESULT,
    STAGE_COMPLETE_RESULT,
)
from long_agent_orchestrator.verification import (
    VerificationCommandResult,
    VerificationRunResult,
    save_verification_result,
)

TASK_ID = "hard-budget-invariant"

# The live R2 shape: stage-032 is the 32nd stage, so the durable
# stage_count slot is 31 and the recovery history key is "31".
LIVE_STAGE_ID = "stage-032"
LIVE_STAGE_COUNT = 31
LIVE_RECOVERY_HISTORY = 9


# ──────────────────────────────────────────────────────────────────
# Fixtures
# ──────────────────────────────────────────────────────────────────


def _plan_stage(
    stage_id: str,
    *,
    dependencies: list[str] | None = None,
    **overrides: object,
) -> AutonomousPlanStage:
    values: dict[str, object] = {
        "stage_id": stage_id,
        "title": f"Stage {stage_id}",
        "objective": "Implement the planned stage.",
        "dependencies": dependencies or [],
        "acceptance_criteria": ["External checks pass."],
        "verification_commands": ["uv run pytest -q"],
    }
    values.update(overrides)
    return AutonomousPlanStage.model_validate(values)


def _write_plan(
    repository: Path,
    stages: list[AutonomousPlanStage],
    *,
    revision: int = 9,
) -> AutonomousPlanDocument:
    plan = AutonomousPlanDocument(
        task_id=TASK_ID,
        objective="Hard budget invariant plan",
        revision=revision,
        stages=stages,
    )
    save_autonomous_plan(repository, plan)
    return plan


def _live_r2_plan(repository: Path) -> AutonomousPlanDocument:
    """The incident's PLAN shape: stage-032 in_progress at 3/3."""

    fillers = [
        _plan_stage(
            f"stage-{number:03d}",
            dependencies=(
                [f"stage-{number - 1:03d}"] if number > 1 else []
            ),
            status="completed",
            attempts=1,
            completed_stage_number=number,
            last_summary="done",
        )
        for number in range(1, 32)
    ]

    return _write_plan(
        repository,
        [
            *fillers,
            _plan_stage(
                LIVE_STAGE_ID,
                dependencies=["stage-031"],
                status="in_progress",
                attempts=3,
                max_attempts=3,
            ),
            _plan_stage(
                "stage-033",
                dependencies=[LIVE_STAGE_ID],
                status="pending",
                attempts=0,
                max_attempts=3,
            ),
        ],
    )


def _write_verification(
    task_directory: Path,
    repository: Path,
    *,
    stage_id: str,
    passed: bool,
) -> None:
    save_verification_result(
        task_directory,
        VerificationRunResult(
            schema_version=1,
            stage_id=stage_id,
            repository_path=str(repository),
            started_at="2026-08-16T00:00:00+00:00",
            completed_at="2026-08-16T00:01:00+00:00",
            status="passed" if passed else "failed",
            passed=passed,
            commands=(
                VerificationCommandResult(
                    command="uv run pytest -q",
                    executed_command="uv run pytest -q",
                    status="passed" if passed else "failed",
                    exit_code=0 if passed else 1,
                    stdout="",
                    stderr="",
                    duration_seconds=1.0,
                ),
            ),
            error=None,
        ),
    )


def _live_r2_state(
    repository: Path,
    task_directory: Path,
    **overrides: object,
) -> AutonomousState:
    """The incident's pre-intervention durable shape."""

    values: dict[str, object] = {
        "task_id": TASK_ID,
        "repository_path": str(repository),
        "task_description": "Hard budget invariant task.",
        "base_commit": "abc123",
        "status": "paused",
        "plan_required": True,
        "plan_revision": 9,
        "plan_stage_count": 36,
        "completed_plan_stages": LIVE_STAGE_COUNT,
        "current_plan_stage_id": LIVE_STAGE_ID,
        "current_plan_stage_title": "Stage stage-032",
        "stage_count": LIVE_STAGE_COUNT,
        "handoff_ready": False,
        "last_stage_result": "structured_finalizer_invalid",
        "recovery_required": True,
        "recovery_attempted_stage": LIVE_STAGE_COUNT,
        "recovery_attempt_count": LIVE_RECOVERY_HISTORY,
        "recovery_last_failure": (
            "invalid structured finalizer output: "
            "structured output retries exhausted"
        ),
    }
    values.update(overrides)
    state = AutonomousState.model_validate(values)
    state.recovery_attempt_totals_by_stage = {
        str(LIVE_STAGE_COUNT): LIVE_RECOVERY_HISTORY,
    }
    return state


def _activate_stage_recovery_intervention(
    *,
    repository: Path,
    task_directory: Path,
    state: AutonomousState,
    operator_message: str = (
        "The current durable workflow should recover/finalize "
        "stage-032 from the existing repository state. Do NOT run "
        "another Development attempt."
    ),
) -> AutonomousState:
    """Walk the real HUMAN_REQUIRED -> autonomous-intervene chain."""

    escalated = escalate_to_human_required(
        state,
        task_directory,
        reason="development_blocked",
        detail=(
            f"Stage {LIVE_STAGE_ID} exhausted its stage-local "
            f"Development attempt budget: 3/3 attempts used."
        ),
    )

    result = activate_operator_intervention(
        task_directory=task_directory,
        state=escalated,
        repository_path=repository,
        operator_message=operator_message,
    )

    return result.state


def _recovery_service(
    *,
    repository: Path,
    task_directory: Path,
    structured: object,
    real_apply_progress: bool = False,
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
        result: object,
        document: StageResultDocument | None,
    ) -> object:
        if not real_apply_progress:
            state.last_stage_result = getattr(
                result,
                "kind",
                "stage_complete",
            )
            state.handoff_ready = True
            return result

        return apply_plan_progress(
            state=state,
            repository_path=repository,
            task_directory=task_directory,
            stage_result=result,  # type: ignore[arg-type]
            stage_document=document,
        )

    class _NoLegacyExecution:
        def run(self, **_kwargs: object) -> object:
            raise AssertionError(
                "legacy finalizer path must not run"
            )

    return RecoveryService(
        runtime=runtime,
        stage_execution=_NoLegacyExecution(),  # type: ignore[arg-type]
        load_current_plan_stage=(
            lambda state, repository_path: (
                load_current_plan_stage(
                    state=state,
                    repository_path=repository_path,
                )
            )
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
        apply_plan_progress=apply_progress,  # type: ignore[arg-type]
        finalizer_max_turns=8,
        structured_finalizer=structured,  # type: ignore[arg-type]
        utc_now_iso=lambda: "2026-08-16T00:02:00+00:00",
    )


class _CompletingFinalizer:
    """A Recovery finalizer whose structured output completes the stage."""

    def __init__(self) -> None:
        self.calls = 0

    def run(self, **kwargs: object) -> object:
        self.calls += 1

        state = kwargs["state"]
        assert isinstance(state, AutonomousState)

        stage_document = StageResultDocument(
            schema_version=1,
            stage_number=state.stage_count + 1,
            outcome="stage_complete",
            summary="Recovery finalized the verified stage.",
            verification=VerificationResult(
                passed=True,
                commands=["uv run pytest -q"],
            ),
            human_request=None,
        )

        return SimpleNamespace(
            state=state,
            stage_result=STAGE_COMPLETE_RESULT,
            stage_document=stage_document,
            finalizer_document=None,
            outcome=SimpleNamespace(
                result=SimpleNamespace(
                    terminal_reason="completed",
                    subtype="success",
                ),
            ),
        )


class _RejectedOutputFinalizer:
    """The live 288/289 shape: rejected structured finalizer output.

    ``_finish_recovery`` persists ``structured_finalizer_invalid``
    while keeping the recovery bookkeeping written before the call,
    so consecutive attempts accumulate against the epoch window.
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
            "invalid structured finalizer output: schema rejected"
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


class _AcceptanceIncompleteFinalizer:
    """A Recovery finalizer that still finds acceptance incomplete."""

    from long_agent_orchestrator.finalizer_result import (
        FinalizerResultDocument,
        FinalizerSection,
    )

    def __init__(self) -> None:
        self.calls = 0

    def run(self, **kwargs: object) -> object:
        self.calls += 1

        state = kwargs["state"]
        assert isinstance(state, AutonomousState)

        finalizer_document = self.FinalizerResultDocument(
            schema_version=1,
            summary="Acceptance is still incomplete.",
            sections=(
                self.FinalizerSection(
                    target="known_issues",
                    title=None,
                    markdown="An acceptance criterion is still unmet.",
                ),
            ),
            current_stage_acceptance_incomplete=True,
            acceptance_gap_reason=(
                "An acceptance criterion is still unmet."
            ),
            human_request=None,
        )

        return SimpleNamespace(
            state=state,
            stage_result=NO_MARKER_RESULT,
            stage_document=None,
            finalizer_document=finalizer_document,
            outcome=SimpleNamespace(
                result=SimpleNamespace(
                    terminal_reason="completed",
                    subtype="success",
                ),
            ),
        )


def _fixture(tmp_path: Path) -> tuple[Path, Path]:
    repository = tmp_path / "repository"
    task_directory = tmp_path / "task"
    repository.mkdir()
    task_directory.mkdir()
    return repository, task_directory


def _live_fixture(
    tmp_path: Path,
    *,
    verification_passed: bool = False,
) -> tuple[Path, Path, AutonomousState]:
    repository, task_directory = _fixture(tmp_path)
    plan = _live_r2_plan(repository)
    # The production commencement seams always persist the pre-call
    # snapshot; recovery restores PLAN.json from it before finalizing.
    save_plan_runtime_snapshot(task_directory, plan)
    _write_verification(
        task_directory,
        repository,
        stage_id=LIVE_STAGE_ID,
        passed=verification_passed,
    )
    state = _live_r2_state(repository, task_directory)
    return repository, task_directory, state


def _plan_attempts(
    repository: Path,
    stage_id: str,
) -> tuple[int, int, str]:
    plan = load_autonomous_plan(
        repository,
        expected_task_id=TASK_ID,
    )
    stage = get_plan_stage(plan, stage_id)
    return stage.attempts, stage.max_attempts, stage.status


# ──────────────────────────────────────────────────────────────────
# 1. Baseline ordinary execution: 1/3 -> 2/3 -> 3/3, no attempt 4
# ──────────────────────────────────────────────────────────────────


def test_ordinary_execution_is_one_two_three_then_boundary(
    tmp_path: Path,
) -> None:
    repository, task_directory = _fixture(tmp_path)
    _write_plan(
        repository,
        [
            _plan_stage(
                "stage-001",
                status="pending",
                attempts=0,
            )
        ],
    )

    state = AutonomousState.model_validate(
        {
            "task_id": TASK_ID,
            "repository_path": str(repository),
            "task_description": "d",
            "base_commit": "abc123",
            "status": "paused",
            "plan_required": True,
            "plan_revision": 1,
            "handoff_ready": False,
        }
    )

    # Attempt 1: pending -> in_progress.
    first = prepare_next_plan_stage(
        state=state,
        repository_path=repository,
        task_directory=task_directory,
    )
    assert first is not None
    assert _plan_attempts(repository, "stage-001") == (1, 3, "in_progress")

    # Attempt 2: retryable failure -> marker -> commit seam.
    state.current_plan_stage_id = "stage-001"
    state.last_stage_result = "finalizer_stage_acceptance_incomplete"
    state.last_error = "gap"
    state = record_retryable_stage_attempt_failure(
        state,
        repository,
        task_directory,
    )
    assert state.stage_attempt_retry_pending is True
    plan = load_autonomous_plan(repository, expected_task_id=TASK_ID)
    plan, state = commit_pending_stage_attempt(
        state=state,
        plan=plan,
        stage_id="stage-001",
        repository_path=repository,
        task_directory=task_directory,
    )
    assert _plan_attempts(repository, "stage-001") == (2, 3, "in_progress")

    # Attempt 3: same shape.
    state.last_stage_result = "finalizer_stage_acceptance_incomplete"
    state = record_retryable_stage_attempt_failure(
        state,
        repository,
        task_directory,
    )
    assert state.stage_attempt_retry_pending is True
    plan = load_autonomous_plan(repository, expected_task_id=TASK_ID)
    plan, state = commit_pending_stage_attempt(
        state=state,
        plan=plan,
        stage_id="stage-001",
        repository_path=repository,
        task_directory=task_directory,
    )
    assert _plan_attempts(repository, "stage-001") == (3, 3, "in_progress")

    # The fourth retryable failure escalates instead of committing 4.
    state.last_stage_result = "finalizer_stage_acceptance_incomplete"
    state = record_retryable_stage_attempt_failure(
        state,
        repository,
        task_directory,
    )
    assert state.status == "human_required"
    assert state.human_required_reason == "development_blocked"

    plan = load_autonomous_plan(repository, expected_task_id=TASK_ID)
    plan, state = commit_pending_stage_attempt(
        state=state,
        plan=plan,
        stage_id="stage-001",
        repository_path=repository,
        task_directory=task_directory,
    )
    assert state.status == "human_required"
    assert _plan_attempts(repository, "stage-001") == (3, 3, "in_progress")


# ──────────────────────────────────────────────────────────────────
# 2. HUMAN_REQUIRED(development_blocked) at 3/3, NO intervention
# ──────────────────────────────────────────────────────────────────


def test_exhausted_stage_without_intervention_denies_development(
    tmp_path: Path,
) -> None:
    repository, task_directory, state = _live_fixture(tmp_path)

    assert not development_commencement_authorized(
        state,
        repository,
        task_directory,
    )

    assert enforce_exhausted_stage_attempt_boundary(
        state,
        repository,
        task_directory,
    )
    assert state.status == "human_required"
    assert state.human_required_reason == "development_blocked"
    assert "3/3 attempts used" in (state.human_required_detail or "")
    assert _plan_attempts(repository, LIVE_STAGE_ID) == (3, 3, "in_progress")


# ──────────────────────────────────────────────────────────────────
# 3./6. stage_recovery intervention (and any guidance text) restores
#        Recovery only — never Development attempt 4
# ──────────────────────────────────────────────────────────────────


@pytest.mark.parametrize(
    "operator_message",
    [
        (
            "The current durable workflow should recover/finalize "
            "stage-032 from the existing repository state. Do NOT run "
            "another Development attempt."
        ),
        # Guidance text asking for more implementation cannot grant
        # Development authority: operator guidance is non-authoritative
        # by construction, and no anchor renews the hard budget.
        "please implement more code",
    ],
)
def test_stage_recovery_intervention_restores_recovery_not_development(
    tmp_path: Path,
    operator_message: str,
) -> None:
    repository, task_directory, state = _live_fixture(tmp_path)

    activated = _activate_stage_recovery_intervention(
        repository=repository,
        task_directory=task_directory,
        state=state,
        operator_message=operator_message,
    )

    # Activation itself is a pure Controller transition.
    assert activated.status == "paused"
    assert activated.active_operator_intervention_id is not None

    # The new Autonomy Epoch reauthorized the Recovery window...
    assert (
        recovery_usage_in_epoch(
            task_directory=task_directory,
            state=activated,
        )
        == 0
    )
    assert can_attempt_recovery(
        state=activated,
        stage_result=NO_MARKER_RESULT,
        allow_incomplete_result=True,
        task_directory=task_directory,
    )

    # ...and nothing else: Development stays mechanically refused.
    assert not development_commencement_authorized(
        activated,
        repository,
        task_directory,
    )
    assert not recovery_exhaustion_development_remaining(
        activated,
        repository,
        task_directory,
    )

    # No stage-attempt baselines exist to renew: PLAN keeps 3/3.
    intent_baselines = (
        collect_operator_intervention_budget_baselines(
            task_directory=task_directory,
            repository_path=repository,
            state=activated,
        )
    )
    assert not any(
        key.startswith("stage_attempt:")
        for key in intent_baselines
    )
    assert _plan_attempts(repository, LIVE_STAGE_ID) == (3, 3, "in_progress")


# ──────────────────────────────────────────────────────────────────
# 4. Exact live shape: finalizer completes the stage at exactly 3/3
# ──────────────────────────────────────────────────────────────────


def test_live_shape_finalizer_completes_stage_at_exactly_three_of_three(
    tmp_path: Path,
) -> None:
    repository, task_directory, state = _live_fixture(
        tmp_path,
        verification_passed=True,
    )

    activated = _activate_stage_recovery_intervention(
        repository=repository,
        task_directory=task_directory,
        state=state,
    )

    service = _recovery_service(
        repository=repository,
        task_directory=task_directory,
        structured=_CompletingFinalizer(),
        real_apply_progress=True,
    )

    recovered, _document = service.recover_stage_once(
        state=activated,
        max_turns=20,
    )

    # The Recovery path completed the stage without any Development
    # commencement: exactly 3/3, never 4/3.
    assert recovered.last_stage_result != "human_required"
    assert _plan_attempts(repository, LIVE_STAGE_ID) == (
        3,
        3,
        "completed",
    )


# ──────────────────────────────────────────────────────────────────
# 5. Same live shape, acceptance still incomplete: bounded boundary
# ──────────────────────────────────────────────────────────────────


def test_live_shape_incomplete_acceptance_returns_to_human_boundary(
    tmp_path: Path,
) -> None:
    repository, task_directory, state = _live_fixture(tmp_path)

    activated = _activate_stage_recovery_intervention(
        repository=repository,
        task_directory=task_directory,
        state=state,
    )

    service = _recovery_service(
        repository=repository,
        task_directory=task_directory,
        structured=_AcceptanceIncompleteFinalizer(),
    )

    recovered, _document = service.recover_stage_once(
        state=activated,
        max_turns=20,
    )

    # Recording the retryable failure over a 3/3 stage escalates the
    # bounded human boundary — it does not authorize attempt 4.
    assert recovered.status == "human_required"
    assert recovered.human_required_reason == "development_blocked"
    assert "3/3 attempts used" in (
        recovered.human_required_detail or ""
    )
    assert _plan_attempts(repository, LIVE_STAGE_ID) == (3, 3, "in_progress")

    # The recovery-exhaustion reroute agrees: no Development remains.
    assert not recovery_exhaustion_development_remaining(
        recovered,
        repository,
        task_directory,
    )


# ──────────────────────────────────────────────────────────────────
# 7. Recovery epoch reauthorization stays correct and bounded
# ──────────────────────────────────────────────────────────────────


def test_recovery_epoch_reauthorization_remains_bounded(
    tmp_path: Path,
) -> None:
    repository, task_directory, state = _live_fixture(tmp_path)

    activated = _activate_stage_recovery_intervention(
        repository=repository,
        task_directory=task_directory,
        state=state,
    )

    # Historical totals (9) legitimately exceed the local chain max (2);
    # the reauthorized epoch window starts at 0 and stays bounded.
    assert (
        activated.recovery_attempt_totals_by_stage[
            str(LIVE_STAGE_COUNT)
        ]
        == LIVE_RECOVERY_HISTORY
    )
    assert (
        recovery_usage_in_epoch(
            task_directory=task_directory,
            state=activated,
        )
        == 0
    )

    service = _recovery_service(
        repository=repository,
        task_directory=task_directory,
        structured=_RejectedOutputFinalizer(),
    )

    first, _ = service.recover_stage_once(
        state=activated,
        max_turns=20,
    )
    second, _ = service.recover_stage_once(
        state=first,
        max_turns=20,
    )

    assert (
        second.recovery_attempt_totals_by_stage[
            str(LIVE_STAGE_COUNT)
        ]
        == LIVE_RECOVERY_HISTORY + 2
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

    # Recovery exhaustion over the hard 3/3 budget escalates instead of
    # rerouting into a fourth Development attempt.
    assert enforce_exhausted_stage_attempt_boundary(
        second,
        repository,
        task_directory,
    )
    assert second.status == "human_required"
    assert _plan_attempts(repository, LIVE_STAGE_ID) == (3, 3, "in_progress")


# ──────────────────────────────────────────────────────────────────
# 8. Audit protocol / repair epoch reauthorization stays correct
# ──────────────────────────────────────────────────────────────────


def test_audit_and_protocol_epochs_still_reauthorize(
    tmp_path: Path,
) -> None:
    from long_agent_orchestrator.audit_protocol_budget import (
        protocol_correction_record_path,
        record_phase_b_protocol_correction,
    )
    from long_agent_orchestrator.operator_intervention import (
        create_operator_intervention_intent,
    )
    from long_agent_orchestrator.operator_intervention_epoch_budget import (
        audit_protocol_budget_key,
        audit_repair_usage_in_epoch,
        protocol_correction_usage_in_epoch,
    )

    repository, task_directory = _fixture(tmp_path)
    state = AutonomousState.model_validate(
        {
            "task_id": TASK_ID,
            "repository_path": str(repository),
            "task_description": "d",
            "base_commit": "abc123",
            "status": "paused",
        }
    )

    record_path = protocol_correction_record_path(
        task_directory,
        audit_cycle=2,
    )
    record_path.parent.mkdir(parents=True, exist_ok=True)

    record_phase_b_protocol_correction(
        task_directory,
        audit_cycle=2,
        expected_task_id=TASK_ID,
    )

    baselines = collect_operator_intervention_budget_baselines(
        task_directory=task_directory,
        repository_path=repository,
        state=state,
    )
    intent = create_operator_intervention_intent(
        task_directory=task_directory,
        state=state,
        operator_message="audit epoch",
        budget_baselines=baselines,
        created_at="intent-time",
    )
    state.active_operator_intervention_id = intent.intervention_id

    # A protocol correction recorded before activation was baselined...
    assert (
        protocol_correction_usage_in_epoch(
            task_directory=task_directory,
            state=state,
            audit_cycle=2,
            phase="phase_b",
            cumulative_total=1,
        )
        == 0
    )
    # ...new usage after activation counts against the window.
    assert (
        protocol_correction_usage_in_epoch(
            task_directory=task_directory,
            state=state,
            audit_cycle=2,
            phase="phase_b",
            cumulative_total=2,
        )
        == 1
    )
    assert (
        audit_repair_usage_in_epoch(
            task_directory=task_directory,
            state=state,
            cumulative_total=1,
        )
        == 1
    )
    assert baselines[
        audit_protocol_budget_key(
            audit_cycle=2,
            phase="phase_b",
        )
    ] == 1


# ──────────────────────────────────────────────────────────────────
# 9. Plan Revision: replacement stage gets a fresh budget
# ──────────────────────────────────────────────────────────────────


def test_approved_revision_replaces_exhausted_stage_with_fresh_budget(
    tmp_path: Path,
) -> None:
    repository, _task_directory = _fixture(tmp_path)
    current = _write_plan(
        repository,
        [
            _plan_stage(
                "stage-001",
                status="blocked",
                attempts=3,
                max_attempts=3,
            ),
            _plan_stage(
                "stage-002",
                status="pending",
                attempts=1,
            ),
        ],
    )

    # The human-approved proposal replaces the exhausted stage's
    # semantics and keeps stage-002 identical.
    proposed = AutonomousPlanDocument(
        task_id=TASK_ID,
        objective="Hard budget invariant plan",
        revision=10,
        stages=[
            _plan_stage(
                "stage-001",
                acceptance_criteria=[
                    "Revised acceptance criteria pass.",
                ],
                status="pending",
                attempts=3,
                max_attempts=3,
            ),
            _plan_stage(
                "stage-002",
                status="pending",
                attempts=1,
            ),
        ],
    )

    merged = merge_approved_plan(current, proposed)

    replaced = get_plan_stage(merged, "stage-001")
    assert replaced.status == "pending"
    assert replaced.attempts == 0
    assert replaced.max_attempts == 3

    preserved = get_plan_stage(merged, "stage-002")
    assert preserved.attempts == 1

    # No stage was mutated past its budget.
    for stage in merged.stages:
        assert stage.attempts <= stage.max_attempts

    # The durable current plan keeps its historical evidence untouched.
    persisted = load_autonomous_plan(
        repository,
        expected_task_id=TASK_ID,
    )
    assert get_plan_stage(persisted, "stage-001").attempts == 3


# ──────────────────────────────────────────────────────────────────
# 10. Cross-stage: the next legitimate stage starts 1/3 normally
# ──────────────────────────────────────────────────────────────────


def test_next_legitimate_stage_starts_fresh_budget(
    tmp_path: Path,
) -> None:
    repository, task_directory, state = _live_fixture(
        tmp_path,
        verification_passed=True,
    )

    # Complete the current stage through the ordinary progress seam.
    stage_document = StageResultDocument(
        schema_version=1,
        stage_number=state.stage_count + 1,
        outcome="stage_complete",
        summary="done",
        verification=VerificationResult(
            passed=True,
            commands=["uv run pytest -q"],
        ),
        human_request=None,
    )
    apply_plan_progress(
        state=state,
        repository_path=repository,
        task_directory=task_directory,
        stage_result=STAGE_COMPLETE_RESULT,
        stage_document=stage_document,
    )
    assert _plan_attempts(repository, LIVE_STAGE_ID) == (
        3,
        3,
        "completed",
    )

    resumed = prepare_next_plan_stage(
        state=state,
        repository_path=repository,
        task_directory=task_directory,
    )
    assert resumed is not None
    assert resumed.stage_id == "stage-033"
    assert _plan_attempts(repository, "stage-033") == (1, 3, "in_progress")


# ──────────────────────────────────────────────────────────────────
# 11. Crash/reload after intervention activation
# ──────────────────────────────────────────────────────────────────


def test_crash_reload_after_activation_denies_attempt_four(
    tmp_path: Path,
) -> None:
    repository, task_directory, state = _live_fixture(tmp_path)

    _activate_stage_recovery_intervention(
        repository=repository,
        task_directory=task_directory,
        state=state,
    )

    # Simulate the crash: everything durable is exactly what sits on
    # disk. Replay reconstructs the state from disk alone.
    reloaded = load_autonomous_state(task_directory)
    assert reloaded is not None
    assert reloaded.active_operator_intervention_id is not None

    assert not development_commencement_authorized(
        reloaded,
        repository,
        task_directory,
    )
    assert not recovery_exhaustion_development_remaining(
        reloaded,
        repository,
        task_directory,
    )

    resumed = prepare_next_plan_stage(
        state=reloaded,
        repository_path=repository,
        task_directory=task_directory,
    )
    assert resumed is None
    assert reloaded.status == "human_required"
    assert _plan_attempts(repository, LIVE_STAGE_ID) == (3, 3, "in_progress")


# ──────────────────────────────────────────────────────────────────
# 12. Crash after Recovery success before completion persistence
# ──────────────────────────────────────────────────────────────────


def test_crash_after_recovery_success_never_commits_extra_attempt(
    tmp_path: Path,
) -> None:
    repository, task_directory, state = _live_fixture(
        tmp_path,
        verification_passed=True,
    )

    activated = _activate_stage_recovery_intervention(
        repository=repository,
        task_directory=task_directory,
        state=state,
    )

    # Durable shape after a crash between the accepted Recovery call
    # and the completion write: the epoch window is spent, the stage is
    # still in_progress 3/3, and the terminated-result routing value is
    # back on the state.
    crashed = activated.model_copy(deep=True)
    crashed.recovery_attempt_totals_by_stage[
        str(LIVE_STAGE_COUNT)
    ] = LIVE_RECOVERY_HISTORY + 2
    crashed.recovery_attempt_count = 2
    crashed.last_stage_result = "structured_finalizer_invalid"

    assert not can_attempt_recovery(
        state=crashed,
        stage_result=NO_MARKER_RESULT,
        allow_incomplete_result=True,
        task_directory=task_directory,
    )
    assert not development_commencement_authorized(
        crashed,
        repository,
        task_directory,
    )
    assert not recovery_exhaustion_development_remaining(
        crashed,
        repository,
        task_directory,
    )

    # Even the crash window between the reroute marker write and its
    # commit cannot push the count past the budget: the commit seam is
    # the refusal point.
    marker_state = crashed.model_copy(deep=True)
    marker_state.stage_attempt_retry_pending = True
    plan = load_autonomous_plan(repository, expected_task_id=TASK_ID)
    plan, marker_state = commit_pending_stage_attempt(
        state=marker_state,
        plan=plan,
        stage_id=LIVE_STAGE_ID,
        repository_path=repository,
        task_directory=task_directory,
    )
    assert marker_state.status == "human_required"
    assert _plan_attempts(repository, LIVE_STAGE_ID) == (3, 3, "in_progress")


# ──────────────────────────────────────────────────────────────────
# 15. Global invariant scan over PLAN runtime mutation helpers
# ──────────────────────────────────────────────────────────────────


def test_plan_mutation_helpers_never_persist_attempts_over_max(
    tmp_path: Path,
) -> None:
    repository, task_directory = _fixture(tmp_path)

    # begin_plan_stage refuses even a caller-provided False flag at 3/3.
    plan = _write_plan(
        repository,
        [
            _plan_stage(
                "stage-001",
                status="pending",
                attempts=3,
                max_attempts=3,
            )
        ],
    )

    with pytest.raises(
        Exception,
        match="maximum attempts reached",
    ):
        begin_plan_stage(
            plan,
            "stage-001",
            attempts_exhausted=False,
        )

    persisted = load_autonomous_plan(
        repository,
        expected_task_id=TASK_ID,
    )
    # The refused transition persists nothing: no fourth attempt, no
    # in_progress 4/3.
    stage = get_plan_stage(persisted, "stage-001")
    assert stage.attempts == 3
    assert stage.max_attempts == 3

    # commit_pending_stage_attempt never increments a legacy over-budget
    # stage either (4/3 historical evidence must not grow to 5/3).
    legacy = plan.model_copy(deep=True)
    legacy_stage = get_plan_stage(legacy, "stage-001")
    legacy_stage.attempts = 4
    legacy_stage.status = "in_progress"
    save_autonomous_plan(repository, legacy)

    legacy_state = AutonomousState.model_validate(
        {
            "task_id": TASK_ID,
            "repository_path": str(repository),
            "task_description": "d",
            "base_commit": "abc123",
            "status": "paused",
            "plan_required": True,
            "plan_revision": 1,
            "current_plan_stage_id": "stage-001",
            "handoff_ready": False,
            "last_stage_result": "verification_failed",
            "stage_attempt_retry_pending": True,
        }
    )

    plan, legacy_state = commit_pending_stage_attempt(
        state=legacy_state,
        plan=legacy,
        stage_id="stage-001",
        repository_path=repository,
        task_directory=task_directory,
    )
    assert legacy_state.status == "human_required"
    assert get_plan_stage(plan, "stage-001").attempts == 4

    # finish_plan_stage only bootstraps 0 -> 1 and never exceeds max.
    fresh = plan.model_copy(deep=True)
    fresh_stage = get_plan_stage(fresh, "stage-001")
    fresh_stage.status = "in_progress"
    fresh_stage.attempts = 0
    finished = finish_plan_stage(
        fresh,
        stage_id="stage-001",
        stage_number=1,
        summary="bootstrap",
        verification_passed=True,
    )
    assert get_plan_stage(finished, "stage-001").attempts == 1

    # Fresh Controller-produced documents satisfy the invariant outright.
    for stage in [*persisted.stages, *finished.stages]:
        assert stage.attempts <= stage.max_attempts

    # The deliberately-constructed legacy 4/3 document was not grown:
    # verbatim preservation of historical evidence is the compatibility
    # path; creating new over-budget state is not.
    assert get_plan_stage(plan, "stage-001").attempts == 4
