"""The final authorized Development attempt keeps its Finalizer window.

Live R2 stage-033 incident this suite pins (PLAN revision 9,
2026-08-16 12:20-12:28 UTC):

    stage-033 in_progress, Development attempts 1/3 and 2/3 each
    terminated with ``max_turns`` and were closed by their own ordinary
    read-only structured finalizers (calls 292 / 294 — each an ACCEPTED
    finalization, so each retired its local Recovery chain while the
    monotonic per-stage history grew to 2).

    Development attempt 3/3 then ran, did the work, and terminated with
    ``max_turns`` — and received NO finalizer. An Operator Intervention
    activated one logical stage earlier (INT-000016, anchor
    ``stage_recovery`` on stage-032) was still active; its immutable
    baselines predate stage slot 32, so ``recovery_usage_in_epoch`` read
    the epoch window from the monotonic history alone (2 - 0 >= 2) and
    wrongly deemed Recovery unavailable for the fresh local chain of
    attempt 3. ``_run_recovery_once`` then consulted
    ``enforce_exhausted_stage_attempt_boundary`` — a Development-
    commencement authority — which escalated
    ``HUMAN_REQUIRED(development_blocked)`` BEFORE the already-committed
    attempt received its ordinary finalizer, 23 ms after external
    verification of the stage had passed.

Architectural ruling enforced here:

- Stage-local Development budget exhaustion guards future Development
  COMMENCEMENT (``development_commencement_authorized``,
  ``commit_pending_stage_attempt``, ``begin_plan_stage``). Development
  attempt 4 and ``completed 4/3`` stay impossible.
- FINALIZATION entitlement belongs to the already-run attempt: it is
  measured by THAT attempt's local Recovery chain
  (``recovery_local_chain_usage``), never by the finalizers that closed
  earlier attempts of the same stage. An active Operator Intervention
  epoch may RENEW finalization past a locally exhausted chain, but may
  never deny an already-run attempt its ordinary per-attempt window.
- A stage may therefore legitimately become ``completed 3/3`` through
  the finalizer of Development attempt 3; it may never become
  ``completed 4/3``.

Scenario 14 of the incident review (the ad0b590 hard-budget invariant
suite stays fully green) is enforced by
``test_stage_attempt_hard_budget_invariant.py`` continuing to pass
unchanged alongside this file.
"""

from __future__ import annotations

import json
import subprocess
from pathlib import Path
from types import SimpleNamespace
from typing import Any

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
    apply_plan_progress,
    load_current_plan_stage,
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
from long_agent_orchestrator.autonomous_state import (
    AutonomousState,
    save_autonomous_state,
)
from long_agent_orchestrator.finalizer_result import (
    FinalizerResultDocument,
    FinalizerSection,
)
from long_agent_orchestrator.handoff_docs import (
    HandoffValidationResult,
)
from long_agent_orchestrator.human_required_escalation import (
    escalate_to_human_required,
)
from long_agent_orchestrator.operator_intervention_epoch_budget import (
    recovery_local_chain_usage,
    recovery_usage_in_epoch,
)
from long_agent_orchestrator.operator_intervention_runtime import (
    activate_operator_intervention,
)
from long_agent_orchestrator.plan_revision_resolution import (
    merge_approved_plan,
)
from long_agent_orchestrator.stage_attempt_budget import (
    development_commencement_authorized,
    enforce_exhausted_stage_attempt_boundary,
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

TASK_ID = "final-attempt-finalizer-entitlement"
STAGE_ID = "stage-003"
# Two logical stages completed: stage-003 is the current stage and the
# Recovery slot key is stage_count (2), exactly like live R2's slot 32
# for stage-033.
STAGE_COUNT = 2
INT_ID = "INT-000017"


# ──────────────────────────────────────────────────────────────────
# Fixtures: the durable live-R2 shape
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
        "# Handoff\n\n_Updated: 2026-08-16T00:00:00+00:00_\n",
        encoding="utf-8",
    )
    (agent_docs / "STAGE_RESULT.json").write_text(
        "{}\n",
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
    current_attempts: int,
) -> None:
    stages = [
        _plan_stage(1, status="completed", attempts=1),
        _plan_stage(2, status="completed", attempts=1),
        _plan_stage(
            3,
            status="in_progress",
            attempts=current_attempts,
        ),
        _plan_stage(4, status="pending", attempts=0),
    ]
    save_autonomous_plan(
        repository,
        AutonomousPlanDocument(
            task_id=TASK_ID,
            objective="Complete the planned work.",
            revision=1,
            stages=stages,
        ),
    )


def _write_verification(
    task_directory: Path,
    repository: Path,
    *,
    passed: bool,
) -> None:
    save_verification_result(
        task_directory,
        VerificationRunResult(
            schema_version=1,
            stage_id=STAGE_ID,
            repository_path=str(repository),
            started_at="2026-08-16T12:28:14.999776+00:00",
            completed_at="2026-08-16T12:28:54.122173+00:00",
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


def _activate_live_int(
    task_directory: Path,
    *,
    prior_slot_history: int = 9,
    current_slot_baseline: int | None = None,
) -> None:
    """Persist the live INT-000016 shape.

    The intervention was activated while the PREVIOUS logical stage
    slot was current, so its immutable baselines contain
    ``recovery:<prior slot>`` but NOT ``recovery:<current slot>`` — the
    missing-baseline fallback that made the epoch read the cumulative
    history of the current slot. ``current_slot_baseline`` optionally
    adds a baseline taken over the current slot (a fresh renewal epoch
    activated while this slot is current).
    """

    baselines: dict[str, int] = {
        "audit_repair_round": 4,
        f"recovery:{STAGE_COUNT - 1}": prior_slot_history,
    }
    if current_slot_baseline is not None:
        baselines[f"recovery:{STAGE_COUNT}"] = (
            current_slot_baseline
        )

    interventions = (
        task_directory / "operator-interventions" / INT_ID
    )
    interventions.mkdir(parents=True)
    (interventions / "intent.json").write_text(
        json.dumps(
            {
                "schema_version": 1,
                "task_id": TASK_ID,
                "intervention_id": INT_ID,
                "created_at": (
                    "2026-08-16T11:22:28.838025+00:00"
                ),
                "operator_message": (
                    "recover/finalize the current stage from "
                    "the existing repository state; do NOT run "
                    "another Development attempt"
                ),
                "source_status": "human_required",
                "source_last_stage_result": "max_turns",
                "source_failure_kind": None,
                "source_human_required_reason": (
                    "development_blocked"
                ),
                "source_human_required_detail": None,
                "source_human_required_at": None,
                "workflow_identities": {
                    "plan_revision": 1,
                    "stage_id": "stage-002",
                    "stage_attempts": 3,
                },
                "budget_baselines": baselines,
            }
        ),
        encoding="utf-8",
    )
    (interventions / "activation.json").write_text(
        json.dumps(
            {
                "schema_version": 1,
                "task_id": TASK_ID,
                "intervention_id": INT_ID,
                "activated_at": (
                    "2026-08-16T11:22:28.844076+00:00"
                ),
                "recovery_anchor": "stage_recovery",
                "recovery_identities": {
                    "plan_revision": 1,
                    "stage_id": "stage-002",
                    "stage_attempts": 3,
                },
            }
        ),
        encoding="utf-8",
    )


def _state(
    repository: Path,
    *,
    current_attempts: int,
    prior_finalizers: int,
    active_int: bool,
    chain_opened: int = 0,
) -> AutonomousState:
    """The durable shape after Development attempt N terminated."""

    state = AutonomousState(
        task_id=TASK_ID,
        repository_path=str(repository),
        task_description="Complete the planned work.",
        base_commit=_git(repository, "rev-parse", "HEAD"),
        plan_required=True,
        plan_revision=1,
        plan_stage_count=4,
        completed_plan_stages=2,
        current_plan_stage_id=STAGE_ID,
        current_plan_stage_title="Stage 3",
        stage_count=STAGE_COUNT,
    )
    state.status = "paused"
    state.handoff_ready = False
    state.last_stage_result = "max_turns"
    state.last_error = None
    state.stage_attempt_retry_pending = False
    state.recovery_required = False
    state.recovery_attempted_stage = (
        STAGE_COUNT if chain_opened else None
    )
    state.recovery_attempt_count = chain_opened
    state.recovery_attempt_totals_by_stage = {
        str(STAGE_COUNT): prior_finalizers,
    }
    state.claude_session_id = None
    state.current_stage_session_id = None
    if active_int:
        state.active_operator_intervention_id = INT_ID
    return state


def _setup(
    tmp_path: Path,
    *,
    current_attempts: int,
    prior_finalizers: int = 0,
    active_int: bool = False,
    chain_opened: int = 0,
    current_slot_baseline: int | None = None,
) -> tuple[Path, Path, AutonomousState]:
    repository = _repository(tmp_path)
    task_directory = tmp_path / "task"
    task_directory.mkdir()

    _write_plan(repository, current_attempts=current_attempts)
    _write_verification(
        task_directory,
        repository,
        passed=True,
    )
    state = _state(
        repository,
        current_attempts=current_attempts,
        prior_finalizers=prior_finalizers,
        active_int=active_int,
        chain_opened=chain_opened,
    )
    if active_int:
        _activate_live_int(
            task_directory,
            current_slot_baseline=current_slot_baseline,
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


def _stage_attempts(
    repository: Path,
    stage_id: str = STAGE_ID,
) -> tuple[int, int, str]:
    plan = load_autonomous_plan(
        repository,
        expected_task_id=TASK_ID,
    )
    stage = next(
        stage
        for stage in plan.stages
        if stage.stage_id == stage_id
    )
    return stage.attempts, stage.max_attempts, stage.status


# ──────────────────────────────────────────────────────────────────
# Finalizer doubles bound to the real RecoveryService
# ──────────────────────────────────────────────────────────────────


class _CompletingFinalizer:
    """Structured output that completes the current stage."""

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


class _AcceptanceIncompleteFinalizer:
    """Structured output that still finds acceptance incomplete."""

    def __init__(self) -> None:
        self.calls = 0

    def run(self, **kwargs: object) -> object:
        self.calls += 1

        state = kwargs["state"]
        assert isinstance(state, AutonomousState)

        finalizer_document = FinalizerResultDocument(
            schema_version=1,
            summary="Acceptance is still incomplete.",
            sections=(
                FinalizerSection(
                    target="known_issues",
                    title=None,
                    markdown="A criterion is still unmet.",
                ),
            ),
            current_stage_acceptance_incomplete=True,
            acceptance_gap_reason=(
                "A criterion is still unmet."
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


class _RejectedOutputFinalizer:
    """Structured output rejected by the protocol (exhausted retries)."""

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


def _recovery_service(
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
        result: object,
        document: StageResultDocument | None,
    ) -> object:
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
        utc_now_iso=lambda: "2026-08-16T12:28:54+00:00",
    )


def _patch_finalizer(
    monkeypatch: pytest.MonkeyPatch,
    service: RecoveryService,
) -> None:
    def recover(
        *,
        state: AutonomousState,
        max_turns: int,
        **_kwargs: object,
    ) -> tuple[AutonomousState, object]:
        return service.recover_stage_once(
            state=state,
            max_turns=max_turns,
        )

    monkeypatch.setattr(
        cli_module,
        "_recover_stage_once",
        recover,
    )


def _forbid_development(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def unexpected_development(**_kwargs: object) -> Any:
        raise AssertionError(
            "no Development attempt 4 may ever start"
        )

    monkeypatch.setattr(
        cli_module,
        "_run_development_stage_once",
        unexpected_development,
    )


# ──────────────────────────────────────────────────────────────────
# 1.-3. A terminated attempt keeps its finalizer at 1/3, 2/3 AND 3/3
# ──────────────────────────────────────────────────────────────────


@pytest.mark.parametrize(
    ("current_attempts", "prior_finalizers", "active_int"),
    [
        (1, 0, False),
        (2, 1, False),
        (3, 2, False),
        (1, 0, True),
        (2, 1, True),
        (3, 2, True),
    ],
)
def test_terminated_attempt_keeps_its_finalizer_window(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    current_attempts: int,
    prior_finalizers: int,
    active_int: bool,
) -> None:
    """max_turns routes to the finalizer before any exhaustion verdict.

    Prior attempts' accepted finalizers live only in the monotonic
    history; they never consume the current attempt's local chain —
    with or without an active intervention epoch (the live incident
    shape is ``current_attempts=3, prior_finalizers=2,
    active_int=True``).
    """

    repository, task_directory, state = _setup(
        tmp_path,
        current_attempts=current_attempts,
        prior_finalizers=prior_finalizers,
        active_int=active_int,
    )

    assert decide_autonomous_next_action(
        state,
        stages_started=1,
        max_stages=20,
    ) == "run_recovery"

    assert recovery_local_chain_usage(state=state) == 0

    finalizer = _CompletingFinalizer()
    _patch_finalizer(
        monkeypatch,
        _recovery_service(
            repository=repository,
            task_directory=task_directory,
            structured=finalizer,
        ),
    )

    result_state, directive = cli_module._run_recovery_once(
        state=state,
        task_directory=task_directory,
        repository_path=repository,
        claude_executable="fake-claude",
        max_turns=10,
        human_wait_minutes=15,
    )

    assert finalizer.calls == 1
    assert directive == "break"
    assert result_state.status != "human_required"
    assert result_state.human_required_reason is None

    # The already-run attempt closed itself: completed at exactly the
    # committed attempt count.
    assert _stage_attempts(repository) == (
        current_attempts,
        3,
        "completed",
    )


# ──────────────────────────────────────────────────────────────────
# 4. + 7. Live-style: third attempt max_turns, acceptance already
#        satisfied, finalizer closes the stage at exactly 3/3
# ──────────────────────────────────────────────────────────────────


def test_live_shape_finalizer_completes_exactly_three_of_three(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    repository, task_directory, state = _setup(
        tmp_path,
        current_attempts=3,
        prior_finalizers=2,
        active_int=True,
    )

    # The exact pre-fix failure mode is gone: the epoch window (2)
    # no longer denies the fresh local chain (0).
    assert (
        recovery_usage_in_epoch(
            task_directory=task_directory,
            state=state,
        )
        == 2
    )
    assert can_attempt_recovery(
        state=state,
        stage_result=NO_MARKER_RESULT,
        allow_incomplete_result=True,
        task_directory=task_directory,
    )

    finalizer = _CompletingFinalizer()
    _patch_finalizer(
        monkeypatch,
        _recovery_service(
            repository=repository,
            task_directory=task_directory,
            structured=finalizer,
        ),
    )
    _forbid_development(monkeypatch)

    final = cli_module._continue_autonomous_lifecycle(
        state=state,
        task_directory=task_directory,
        repository_path=repository,
        claude_executable="fake-claude",
        max_turns=10,
        max_stages=20,
        lock_fd=-1,
        stages_started=0,
        human_wait_minutes=15,
        wait_for_human_input=True,
    )

    assert finalizer.calls == 1
    assert final.status != "human_required"
    assert final.human_required_reason is None
    assert _stage_attempts(repository) == (3, 3, "completed")


# ──────────────────────────────────────────────────────────────────
# 5. Finalizer verdict incomplete at 3/3: HUMAN_REQUIRED, 3/3 stays
# ──────────────────────────────────────────────────────────────────


def test_incomplete_finalizer_at_three_of_three_escalates(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    repository, task_directory, state = _setup(
        tmp_path,
        current_attempts=3,
        prior_finalizers=2,
        active_int=True,
    )

    finalizer = _AcceptanceIncompleteFinalizer()
    _patch_finalizer(
        monkeypatch,
        _recovery_service(
            repository=repository,
            task_directory=task_directory,
            structured=finalizer,
        ),
    )
    _forbid_development(monkeypatch)

    final = cli_module._continue_autonomous_lifecycle(
        state=state,
        task_directory=task_directory,
        repository_path=repository,
        claude_executable="fake-claude",
        max_turns=10,
        max_stages=20,
        lock_fd=-1,
        stages_started=0,
        human_wait_minutes=15,
        wait_for_human_input=True,
    )

    assert finalizer.calls == 1
    assert final.status == "human_required"
    assert final.human_required_reason == "development_blocked"
    assert final.stage_attempt_retry_pending is False

    # PLAN keeps the exhausted in-progress budget untouched.
    assert _stage_attempts(repository) == (3, 3, "in_progress")


# ──────────────────────────────────────────────────────────────────
# 6. Finalizer protocol exhaustion: bounded chain, then boundary
# ──────────────────────────────────────────────────────────────────


def test_finalizer_exhaustion_is_bounded_then_human_required(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    repository, task_directory, state = _setup(
        tmp_path,
        current_attempts=3,
        prior_finalizers=2,
        active_int=True,
    )

    finalizer = _RejectedOutputFinalizer()
    _patch_finalizer(
        monkeypatch,
        _recovery_service(
            repository=repository,
            task_directory=task_directory,
            structured=finalizer,
        ),
    )
    _forbid_development(monkeypatch)

    # The same invocation spends the attempt's own bounded chain
    # (protocol corrections), then stops without a third finalizer.
    intermediate = cli_module._continue_autonomous_lifecycle(
        state=state,
        task_directory=task_directory,
        repository_path=repository,
        claude_executable="fake-claude",
        max_turns=10,
        max_stages=20,
        lock_fd=-1,
        stages_started=0,
        human_wait_minutes=15,
        wait_for_human_input=True,
    )

    assert finalizer.calls == 2
    assert intermediate.status == "paused"
    assert (
        intermediate.last_stage_result
        == "structured_finalizer_invalid"
    )
    assert intermediate.recovery_attempt_count == 2

    # Both windows are now spent: the next recovery seam escalates
    # through the exhaustion boundary instead of finalizing again.
    assert not can_attempt_recovery(
        state=intermediate,
        stage_result=NO_MARKER_RESULT,
        allow_incomplete_result=True,
        task_directory=task_directory,
    )

    escalated, directive = cli_module._run_recovery_once(
        state=intermediate,
        task_directory=task_directory,
        repository_path=repository,
        claude_executable="fake-claude",
        max_turns=10,
        human_wait_minutes=15,
    )

    assert finalizer.calls == 2
    assert directive == "break"
    assert escalated.status == "human_required"
    assert escalated.human_required_reason == "development_blocked"
    assert _stage_attempts(repository) == (3, 3, "in_progress")


# ──────────────────────────────────────────────────────────────────
# 8. The commencement gate itself stays hard
# ──────────────────────────────────────────────────────────────────


def test_commencement_gate_remains_hard_at_three_of_three(
    tmp_path: Path,
) -> None:
    repository, task_directory, state = _setup(
        tmp_path,
        current_attempts=3,
        prior_finalizers=2,
    )

    assert not development_commencement_authorized(
        state,
        repository,
        task_directory,
    )
    assert not recovery_exhaustion_development_remaining(
        state,
        repository,
        task_directory,
    )

    # The routing-driven commencement seam escalates before any model
    # call and never returns the exhausted stage.
    refused = prepare_next_plan_stage(
        state=state,
        repository_path=repository,
        task_directory=task_directory,
    )
    assert refused is None
    assert state.status == "human_required"
    assert state.human_required_reason == "development_blocked"
    assert _stage_attempts(repository) == (3, 3, "in_progress")

    # A pending retry marker over an exhausted budget is refused by
    # the commit seam with the same authority.
    marker_state = state.model_copy(deep=True)
    marker_state.status = "paused"
    marker_state.stage_attempt_retry_pending = True
    marker_state.last_stage_result = (
        "finalizer_stage_acceptance_incomplete"
    )
    refused_marker = prepare_next_plan_stage(
        state=marker_state,
        repository_path=repository,
        task_directory=task_directory,
    )
    assert refused_marker is None
    assert marker_state.status == "human_required"
    assert _stage_attempts(repository) == (3, 3, "in_progress")

    # Budget remaining keeps the ordinary recovery-exhaustion reroute
    # alive — the boundary is about commencement, not finalization.
    _write_plan(repository, current_attempts=2)
    remaining = _state(
        repository,
        current_attempts=2,
        prior_finalizers=1,
        active_int=False,
    )
    assert recovery_exhaustion_development_remaining(
        remaining,
        repository,
        task_directory,
    )


# ──────────────────────────────────────────────────────────────────
# 9. Resume from development_blocked manufactures no entitlement
# ──────────────────────────────────────────────────────────────────


def test_resume_from_development_blocked_manufactures_nothing(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    repository, task_directory, state = _setup(
        tmp_path,
        current_attempts=3,
        prior_finalizers=2,
        active_int=True,
    )

    escalated = escalate_to_human_required(
        state,
        task_directory,
        reason="development_blocked",
        detail=(
            "Stage stage-003 exhausted its stage-local Development "
            "attempt budget: 3/3 attempts used. Last failure: "
            "max_turns"
        ),
    )

    # The escalation itself broke the terminated-attempt shape: no
    # finalizer eligibility and no routing continuation remain.
    assert escalated.last_stage_result == "human_required"
    assert not can_attempt_recovery(
        state=escalated,
        stage_result=NO_MARKER_RESULT,
        allow_incomplete_result=True,
        task_directory=task_directory,
    )
    assert decide_autonomous_next_action(
        escalated,
        stages_started=0,
        max_stages=20,
    ) == "stop"

    def unexpected_recovery(**_kwargs: object) -> Any:
        raise AssertionError(
            "a development_blocked checkpoint must not "
            "manufacture a finalizer entitlement"
        )

    monkeypatch.setattr(
        cli_module,
        "_recover_stage_once",
        unexpected_recovery,
    )
    _forbid_development(monkeypatch)

    final = cli_module._continue_autonomous_lifecycle(
        state=escalated,
        task_directory=task_directory,
        repository_path=repository,
        claude_executable="fake-claude",
        max_turns=10,
        max_stages=20,
        lock_fd=-1,
        stages_started=0,
        human_wait_minutes=15,
        wait_for_human_input=True,
    )

    assert final.status == "human_required"
    assert final.human_required_reason == "development_blocked"
    assert _stage_attempts(repository) == (3, 3, "in_progress")


# ──────────────────────────────────────────────────────────────────
# 10. Operator Intervention stage_recovery: renewal, never Development
# ──────────────────────────────────────────────────────────────────


def test_stage_recovery_intervention_renews_finalizer_only(
    tmp_path: Path,
) -> None:
    repository = _repository(tmp_path)
    task_directory = tmp_path / "task"
    task_directory.mkdir()

    _write_plan(repository, current_attempts=3)
    _write_verification(
        task_directory,
        repository,
        passed=True,
    )

    # The exhausted-chain checkpoint an operator intervenes on.
    state = _state(
        repository,
        current_attempts=3,
        prior_finalizers=2,
        active_int=False,
        chain_opened=2,
    )
    state.recovery_required = True
    state.last_stage_result = "structured_finalizer_invalid"
    state.recovery_last_failure = (
        "invalid structured finalizer output: retries exhausted"
    )
    save_autonomous_state(state, task_directory)
    save_plan_runtime_snapshot(
        task_directory,
        load_autonomous_plan(
            repository,
            expected_task_id=TASK_ID,
        ),
    )

    # Locally exhausted: no ordinary window remains...
    assert recovery_local_chain_usage(state=state) == 2
    assert not can_attempt_recovery(
        state=state,
        stage_result=NO_MARKER_RESULT,
        allow_incomplete_result=True,
        task_directory=task_directory,
    )

    escalated = escalate_to_human_required(
        state,
        task_directory,
        reason="development_blocked",
        detail=(
            "Stage stage-003 exhausted its stage-local Development "
            "attempt budget: 3/3 attempts used."
        ),
    )

    activated = activate_operator_intervention(
        task_directory=task_directory,
        state=escalated,
        repository_path=repository,
        operator_message=(
            "recover/finalize the current stage from the existing "
            "repository state; do NOT run another Development attempt"
        ),
    ).state

    # ...and the fresh epoch RENEWS the finalizer window.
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

    # Development stays mechanically refused at 3/3.
    assert not development_commencement_authorized(
        activated,
        repository,
        task_directory,
    )

    finalizer = _RejectedOutputFinalizer()
    service = _recovery_service(
        repository=repository,
        task_directory=task_directory,
        structured=finalizer,
    )
    first, _ = service.recover_stage_once(state=activated, max_turns=8)
    second, _ = service.recover_stage_once(state=first, max_turns=8)
    assert finalizer.calls == 2

    # The renewed epoch window is itself bounded: two attempts, then
    # the exhaustion boundary owns the stop.
    assert not can_attempt_recovery(
        state=second,
        stage_result=NO_MARKER_RESULT,
        allow_incomplete_result=True,
        task_directory=task_directory,
    )
    assert enforce_exhausted_stage_attempt_boundary(
        second,
        repository,
        task_directory,
    )
    assert _stage_attempts(repository) == (3, 3, "in_progress")


# ──────────────────────────────────────────────────────────────────
# 11. PLAN revision stays the only fresh-Development mechanism
# ──────────────────────────────────────────────────────────────────


def test_plan_revision_replaces_exhausted_stage_with_fresh_budget(
    tmp_path: Path,
) -> None:
    repository, task_directory, state = _setup(
        tmp_path,
        current_attempts=3,
        prior_finalizers=2,
    )

    current = load_autonomous_plan(
        repository,
        expected_task_id=TASK_ID,
    )
    proposed = current.model_copy(deep=True)
    proposed.revision = 2
    replacement = next(
        stage
        for stage in proposed.stages
        if stage.stage_id == STAGE_ID
    )
    replacement.acceptance_criteria = [
        "Revised acceptance criteria pass.",
    ]
    replacement.status = "pending"
    replacement.attempts = 3

    merged = merge_approved_plan(current, proposed)
    replaced = next(
        stage
        for stage in merged.stages
        if stage.stage_id == STAGE_ID
    )
    assert replaced.status == "pending"
    assert replaced.attempts == 0

    # The human-approved revision is the only seam that reopens
    # Development: the replacement incarnation begins at 1/3.
    save_autonomous_plan(repository, merged)
    state.current_plan_stage_id = None
    state.status = "paused"
    state.handoff_ready = True
    state.last_stage_result = "stage_complete"

    resumed = prepare_next_plan_stage(
        state=state,
        repository_path=repository,
        task_directory=task_directory,
    )
    assert resumed is not None
    assert resumed.stage_id == STAGE_ID
    assert resumed.attempts == 1
    assert _stage_attempts(repository) == (1, 3, "in_progress")


# ──────────────────────────────────────────────────────────────────
# 12. Crash after the third durable commit, before its finalizer
# ──────────────────────────────────────────────────────────────────


@pytest.mark.parametrize("chain_opened", [0, 1, 2])
def test_crash_after_third_commit_finalizes_bounded(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    chain_opened: int,
) -> None:
    repository, task_directory, state = _setup(
        tmp_path,
        current_attempts=3,
        prior_finalizers=2,
        active_int=True,
        chain_opened=chain_opened,
    )

    finalizer = _CompletingFinalizer()
    service = _recovery_service(
        repository=repository,
        task_directory=task_directory,
        structured=finalizer,
    )

    if chain_opened < 2:
        # Crash replay finalizes the already-run attempt: exactly the
        # remaining window, then completion — never Development #4.
        _patch_finalizer(monkeypatch, service)
        _forbid_development(monkeypatch)

        final = cli_module._continue_autonomous_lifecycle(
            state=state,
            task_directory=task_directory,
            repository_path=repository,
            claude_executable="fake-claude",
            max_turns=10,
            max_stages=20,
            lock_fd=-1,
            stages_started=0,
            human_wait_minutes=15,
            wait_for_human_input=True,
        )

        assert finalizer.calls == 1
        assert final.status != "human_required"
        assert _stage_attempts(repository) == (3, 3, "completed")
        return

    # Both windows already spent by the crashed attempt itself: no
    # finalizer may start, and the boundary owns the stop.
    assert not can_attempt_recovery(
        state=state,
        stage_result=NO_MARKER_RESULT,
        allow_incomplete_result=True,
        task_directory=task_directory,
    )

    def unexpected_recovery(**_kwargs: object) -> Any:
        raise AssertionError(
            "a spent finalizer window must not reopen"
        )

    monkeypatch.setattr(
        cli_module,
        "_recover_stage_once",
        unexpected_recovery,
    )
    _forbid_development(monkeypatch)

    final = cli_module._continue_autonomous_lifecycle(
        state=state,
        task_directory=task_directory,
        repository_path=repository,
        claude_executable="fake-claude",
        max_turns=10,
        max_stages=20,
        lock_fd=-1,
        stages_started=0,
        human_wait_minutes=15,
        wait_for_human_input=True,
    )

    assert final.status == "human_required"
    assert final.human_required_reason == "development_blocked"
    assert _stage_attempts(repository) == (3, 3, "in_progress")


# ──────────────────────────────────────────────────────────────────
# 13. Crash after the finalizer's durable result, before its
#     completion persistence: no uncounted Development
# ──────────────────────────────────────────────────────────────────


def test_crash_after_finalizer_result_blocks_uncounted_development(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    repository, task_directory, state = _setup(
        tmp_path,
        current_attempts=3,
        prior_finalizers=3,
        active_int=True,
        chain_opened=1,
    )

    # The durable shape between the finalizer's stage_complete result
    # write and its PLAN-progress application.
    state.handoff_ready = True
    state.last_stage_result = "stage_complete"

    stage_result_bytes = (
        repository
        / "docs"
        / "agent"
        / "STAGE_RESULT.json"
    ).read_bytes()

    def unexpected_recovery(**_kwargs: object) -> Any:
        raise AssertionError(
            "routing must not reach recovery for a recorded "
            "stage_complete result"
        )

    monkeypatch.setattr(
        cli_module,
        "_recover_stage_once",
        unexpected_recovery,
    )

    # The REAL development handler must run: the commencement seam has
    # to refuse BEFORE any model call, so an unusable executable is a
    # tripwire — executing it would fail the invocation loudly.
    final = cli_module._continue_autonomous_lifecycle(
        state=state,
        task_directory=task_directory,
        repository_path=repository,
        claude_executable="/nonexistent-claude",
        max_turns=10,
        max_stages=20,
        lock_fd=-1,
        stages_started=0,
        human_wait_minutes=15,
        wait_for_human_input=True,
    )

    # Fail closed: no uncounted attempt over the committed 3/3.
    assert final.status == "human_required"
    assert final.human_required_reason == "development_blocked"

    # Replay stays idempotent: the exhausted budget and the durable
    # finalizer artifacts are untouched.
    assert _stage_attempts(repository) == (3, 3, "in_progress")
    assert (
        repository
        / "docs"
        / "agent"
        / "STAGE_RESULT.json"
    ).read_bytes() == stage_result_bytes


# ──────────────────────────────────────────────────────────────────
# Canonical eligibility matrix: local window vs epoch window
# ──────────────────────────────────────────────────────────────────


@pytest.mark.parametrize(
    (
        "chain_opened",
        "prior_finalizers",
        "current_slot_baseline",
        "expected",
    ),
    [
        # Ordinary per-attempt window: prior attempts' finalizers in
        # the monotonic history never consume it (the live incident).
        (0, 2, None, True),
        # The current attempt's own chain is spent...
        (2, 2, None, False),
        # ...unless a fresh epoch renews it (baseline over the slot).
        (2, 4, 4, True),
        # Both windows spent: unavailable.
        (2, 4, 2, False),
    ],
)
def test_finalizer_eligibility_matrix(
    tmp_path: Path,
    chain_opened: int,
    prior_finalizers: int,
    current_slot_baseline: int | None,
    expected: bool,
) -> None:
    _repository, _task_directory, state = _setup(
        tmp_path,
        current_attempts=3,
        prior_finalizers=prior_finalizers,
        active_int=current_slot_baseline is not None
        or chain_opened == 0,
        chain_opened=chain_opened,
        current_slot_baseline=current_slot_baseline,
    )

    assert (
        can_attempt_recovery(
            state=state,
            stage_result=NO_MARKER_RESULT,
            allow_incomplete_result=True,
            task_directory=_task_directory,
        )
        is expected
    )
