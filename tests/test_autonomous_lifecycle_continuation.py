"""Round 2 lifecycle-continuation contract tests.

Central invariant under test:

    ONE autonomous-resume (and one autonomous-start) continues across
    every mechanically-known phase boundary — Stage -> Stage,
    plan_exhausted -> Completion Audit, Audit -> Repair stages,
    Repair -> Audit, bounded Recovery — until a TRUE operator boundary:
    human decision, hard budget, nonrecoverable state, or completion.

Two test layers:

A. Controller-level (scripted action handlers around the REAL CLI entry
   and the REAL routing policy): fast, deterministic, no bash fakes.
B. Durable-end-to-end (real PLAN.json + fake Claude script): pins the
   externally observable contract, old-checkpoint compatibility, and
   crash/resume durability.
"""

from __future__ import annotations

import json
import subprocess
from pathlib import Path
from types import SimpleNamespace
from typing import Any, cast

import pytest

import long_agent_orchestrator.cli as cli
from long_agent_orchestrator.autonomous_graph import (
    AutonomousGraphActionHandlers,
    default_autonomous_graph_action_handlers,
)
from long_agent_orchestrator.autonomous_lifecycle import (
    DEFAULT_MAX_NO_PROGRESS_STEPS,
    durable_progress_fingerprint,
    run_autonomous_lifecycle,
)
from long_agent_orchestrator.autonomous_plan import (
    AutonomousPlanStage,
)
from long_agent_orchestrator.autonomous_stage_outcome import (
    StageOutcome,
)
from long_agent_orchestrator.autonomous_state import (
    AutonomousState,
    load_autonomous_state,
    save_autonomous_state,
)
from long_agent_orchestrator.cli import (
    _task_directory,
    main,
)
from long_agent_orchestrator.graph_transition_history import (
    load_graph_transitions,
)
from long_agent_orchestrator.stage_runner import (
    STAGE_COMPLETE_RESULT,
)
from long_agent_orchestrator.vnext_control_flow import (
    completion_audit_permits_continuation,
)

# ══════════════════════════════════════════════════════════════════
# Shared helpers
# ══════════════════════════════════════════════════════════════════


def _paused_stage_complete_state(
    *,
    task_id: str = "lifecycle-1",
    repository_path: str = "/tmp/repo",
    plan_required: bool = True,
) -> AutonomousState:
    """The durable shape produced by a completed stage."""

    return AutonomousState(
        task_id=task_id,
        repository_path=repository_path,
        task_description="lifecycle continuation",
        base_commit="abc123",
        status="paused",
        plan_required=plan_required,
        handoff_ready=True,
        last_stage_result="stage_complete",
        stage_count=1,
    )


def _exhausted_state(
    *,
    task_id: str = "lifecycle-1",
    repository_path: str = "/tmp/repo",
) -> AutonomousState:
    """The durable shape produced by completing the final planned stage."""

    return AutonomousState(
        task_id=task_id,
        repository_path=repository_path,
        task_description="lifecycle continuation",
        base_commit="abc123",
        status="paused",
        plan_required=True,
        handoff_ready=False,
        last_stage_result="plan_exhausted",
        stage_count=2,
        plan_stage_count=2,
        completed_plan_stages=2,
    )


def _repair_routed_from(state: AutonomousState) -> AutonomousState:
    """The durable shape left by a committed repair PLAN."""

    routed = state.model_copy(deep=True)
    routed.status = "paused"
    routed.handoff_ready = True
    routed.last_stage_result = "stage_complete"
    routed.current_plan_stage_id = None
    routed.current_plan_stage_title = None
    routed.failure_kind = None
    routed.last_error = None
    routed.last_plan_error = None
    return routed


def _completed_from(state: AutonomousState) -> AutonomousState:
    completed = state.model_copy(deep=True)
    completed.status = "completed"
    completed.handoff_ready = True
    completed.last_stage_result = "task_complete"
    return completed


def _human_required_from(
    state: AutonomousState,
    *,
    reason: str = "human_decision_required",
) -> AutonomousState:
    escalated = state.model_copy(deep=True)
    escalated.status = "human_required"
    escalated.human_required_reason = cast(
        Any,
        reason,
    )
    return escalated


def _waiting_hvrq_from(
    state: AutonomousState,
) -> AutonomousState:
    waiting = state.model_copy(deep=True)
    waiting.status = "waiting_input"
    waiting.handoff_ready = False
    waiting.last_stage_result = "human_verification_pending_input"
    waiting.pending_input_type = "requirement_verification"
    waiting.pending_human_verification_cycle = 4
    return waiting


def _setup_task(
    tmp_path: Path,
    *,
    task_id: str,
    state: AutonomousState,
) -> tuple[Path, Path]:
    state_root = tmp_path / "state"
    task_directory = _task_directory(state_root, task_id)
    task_directory.mkdir(parents=True, exist_ok=True)
    save_autonomous_state(state, task_directory)
    return state_root, task_directory


def _resume_argv(
    state_root: Path,
    task_id: str,
) -> list[str]:
    return [
        "autonomous-resume",
        "--task-id",
        task_id,
        "--state-root",
        str(state_root),
    ]


def _patch_resume_preconditions(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Let resume reach the lifecycle seams without a real repository."""

    monkeypatch.setattr(
        cli,
        "_validate_repository",
        lambda *_args, **_kwargs: "abc123",
    )
    monkeypatch.setattr(
        cli,
        "_validate_plan_state_progress_consistency",
        lambda **_kwargs: None,
    )
    monkeypatch.setattr(
        cli,
        "_resolve_claude_executable",
        lambda *_args: "fake-claude",
    )
    monkeypatch.setattr(
        cli,
        "_prepare_stage",
        lambda **_kwargs: None,
    )
    monkeypatch.setattr(
        cli,
        "_prepare_next_plan_stage",
        lambda **_kwargs: AutonomousPlanStage(
            stage_id="stage-002",
            title="Stage 2",
            objective="Objective 2",
            acceptance_criteria=["Done."],
            verification_commands=["true"],
        ),
    )
    monkeypatch.setattr(
        cli,
        "new_stage_prompt",
        lambda *_args, **_kwargs: "next stage prompt",
    )


class _ScriptedDevelopment:
    """Development-stage handler that advances the plan each call."""

    def __init__(
        self,
        *,
        rounds: int = 10,
        final_result: str = "plan_exhausted",
    ) -> None:
        self.calls = 0
        self.rounds = rounds
        self.final_result = final_result

    def __call__(
        self,
        *,
        state: AutonomousState,
        stages_started: int,
        **_kwargs: object,
    ) -> tuple[AutonomousState, int, str]:
        self.calls += 1

        updated = state.model_copy(deep=True)
        updated.stage_count += 1
        updated.completed_plan_stages += 1
        updated.status = "paused"

        if self.calls >= self.rounds:
            updated.handoff_ready = False
            updated.last_stage_result = self.final_result
            return updated, stages_started + 1, "continue"

        updated.handoff_ready = True
        updated.last_stage_result = "stage_complete"
        return updated, stages_started + 1, "continue"


class _ScriptedAudit:
    """Completion-audit handler returning a scripted durable shape."""

    def __init__(self, outcomes: list[str]) -> None:
        self.outcomes = outcomes
        self.calls = 0

    def __call__(
        self,
        *,
        state: AutonomousState,
        **_kwargs: object,
    ) -> tuple[AutonomousState, None]:
        self.calls += 1

        outcome = self.outcomes[
            min(self.calls - 1, len(self.outcomes) - 1)
        ]

        if outcome == "complete":
            return _completed_from(state), None
        if outcome == "human_required":
            return _human_required_from(state), None
        if outcome == "waiting_input":
            return _waiting_hvrq_from(state), None
        if outcome == "legacy_inconclusive":
            inconclusive = state.model_copy(deep=True)
            inconclusive.status = "paused"
            inconclusive.handoff_ready = False
            inconclusive.last_stage_result = "plan_exhausted"
            return inconclusive, None
        # repair
        return _repair_routed_from(state), None


class _ScriptedRecovery:
    """Recovery handler with a scripted bounded outcome."""

    def __init__(self, *, succeed: bool = True) -> None:
        self.calls = 0
        self.succeed = succeed

    def __call__(
        self,
        *,
        state: AutonomousState,
        **_kwargs: object,
    ) -> tuple[AutonomousState, str]:
        self.calls += 1

        updated = state.model_copy(deep=True)
        updated.recovery_attempt_count += 1

        if self.succeed:
            updated.status = "paused"
            updated.handoff_ready = True
            updated.last_stage_result = "stage_complete"
            updated.recovery_required = False
            return updated, "continue"

        updated.status = "paused"
        updated.handoff_ready = False
        updated.last_stage_result = "max_turns"
        return updated, "break"


def _patch_first_stage_processing(
    monkeypatch: pytest.MonkeyPatch,
    *,
    final_result: str = "stage_complete",
    handoff_ready: bool = True,
) -> list[AutonomousState]:
    """Replace the CLI's first-stage execution + outcome processing.

    Returns the list of states captured at each first-stage invocation.
    """

    captured: list[AutonomousState] = []

    def fake_run_single_stage(**kwargs: object) -> Any:
        current = cast(
            AutonomousState,
            kwargs["state"],
        )
        captured.append(current.model_copy(deep=True))
        current.status = "paused"
        current.handoff_ready = handoff_ready
        current.last_stage_result = final_result
        current.stage_count += 1
        save_autonomous_state(
            current,
            cast(Path, kwargs.get("task_directory"))
            if kwargs.get("task_directory") is not None
            else Path(current.repository_path).parent,
        )
        return (
            current,
            STAGE_COMPLETE_RESULT,
            None,
            SimpleNamespace(),
        )

    def fake_outcome_processor_factory(**_kwargs: object) -> Any:
        class _Processor:
            def process(
                self,
                *,
                state: AutonomousState,
                stage_result: object,
                **_kwargs2: object,
            ) -> StageOutcome:
                return StageOutcome(
                    state=state,
                    effective_result=cast(
                        Any,
                        stage_result,
                    ),
                    action="continue",
                )

        return _Processor()

    monkeypatch.setattr(
        cli,
        "_run_single_stage",
        fake_run_single_stage,
    )
    monkeypatch.setattr(
        cli,
        "_create_stage_outcome_processor",
        fake_outcome_processor_factory,
    )
    return captured


def _patch_lifecycle_handlers(
    monkeypatch: pytest.MonkeyPatch,
    *,
    development: object | None = None,
    audit: object | None = None,
    recovery: object | None = None,
) -> None:
    if development is not None:
        monkeypatch.setattr(
            cli,
            "_run_development_stage_once",
            development,
        )
    if audit is not None:
        monkeypatch.setattr(
            cli,
            "_run_completion_audit_once",
            audit,
        )
    if recovery is not None:
        monkeypatch.setattr(
            cli,
            "_run_recovery_once",
            recovery,
        )


# ══════════════════════════════════════════════════════════════════
# Predicate unit tests
# ══════════════════════════════════════════════════════════════════


def test_completion_audit_permits_continuation_predicate() -> None:
    exhausted = _exhausted_state()

    # Repair-routed: continue.
    assert completion_audit_permits_continuation(
        _repair_routed_from(exhausted)
    )
    # Requirement Verification waiting: continue (loop owns resolution).
    assert completion_audit_permits_continuation(
        _waiting_hvrq_from(exhausted)
    )
    # Legacy/inconclusive audit result: stop.
    assert not completion_audit_permits_continuation(exhausted)
    # Terminal macro states: stop.
    assert not completion_audit_permits_continuation(
        _completed_from(exhausted)
    )
    assert not completion_audit_permits_continuation(
        _human_required_from(exhausted)
    )


def test_durable_progress_fingerprint_ignores_volatile_telemetry() -> (
    None
):
    base = _paused_stage_complete_state()

    churned = base.model_copy(deep=True)
    churned.segment_count += 5
    churned.active_call_sequence += 9
    churned.progress_sequence += 4
    churned.last_progress_at = "2026-08-15T00:00:00+00:00"
    churned.updated_at = "2026-08-15T00:00:00+00:00"

    assert (
        durable_progress_fingerprint(base)
        == durable_progress_fingerprint(churned)
    )

    progressed = base.model_copy(deep=True)
    progressed.stage_count += 1
    assert (
        durable_progress_fingerprint(base)
        != durable_progress_fingerprint(progressed)
    )


# ══════════════════════════════════════════════════════════════════
# TEST 1 / 18 — multi-stage continuation within ONE resume
# ══════════════════════════════════════════════════════════════════


def test_one_resume_runs_multiple_stages_without_operator_handoff(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    """Stage 1 completes with Stage 2+ pending: one resume runs them all.

    Also pins CLI return behavior (matrix 18): a successful internal
    ``stage_complete`` transition never ends the top-level process.
    """

    _patch_resume_preconditions(monkeypatch)

    development = _ScriptedDevelopment(rounds=3)
    audit = _ScriptedAudit(["complete"])

    _patch_first_stage_processing(monkeypatch)
    _patch_lifecycle_handlers(
        monkeypatch,
        development=development,
        audit=audit,
    )

    state_root, task_directory = _setup_task(
        tmp_path,
        task_id="multi-stage",
        state=_paused_stage_complete_state(
            task_id="multi-stage",
            repository_path=str(tmp_path),
        ),
    )

    exit_code = main(_resume_argv(state_root, "multi-stage"))

    # First stage (CLI seam) + three lifecycle development steps + audit.
    assert development.calls == 3
    assert audit.calls == 1
    assert exit_code == 0

    saved = load_autonomous_state(task_directory)
    assert saved is not None
    assert saved.status == "completed"


# ══════════════════════════════════════════════════════════════════
# TEST 4 — plan exhaustion auto-hands off to Completion Audit
# ══════════════════════════════════════════════════════════════════


def test_plan_exhausted_resume_runs_audit_in_same_invocation(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    _patch_resume_preconditions(monkeypatch)

    audit = _ScriptedAudit(["complete"])
    development = _ScriptedDevelopment()

    _patch_lifecycle_handlers(
        monkeypatch,
        development=development,
        audit=audit,
    )

    state_root, task_directory = _setup_task(
        tmp_path,
        task_id="exhausted-audit",
        state=_exhausted_state(
            task_id="exhausted-audit",
            repository_path=str(tmp_path),
        ),
    )

    exit_code = main(
        _resume_argv(state_root, "exhausted-audit")
    )

    assert audit.calls == 1
    assert development.calls == 0
    assert exit_code == 0

    saved = load_autonomous_state(task_directory)
    assert saved is not None
    assert saved.status == "completed"


# ══════════════════════════════════════════════════════════════════
# TEST 7 — verified audit completes the task without another resume
# ══════════════════════════════════════════════════════════════════


def test_verified_audit_completes_without_further_development(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    _patch_resume_preconditions(monkeypatch)

    audit = _ScriptedAudit(["complete"])
    development = _ScriptedDevelopment()

    _patch_lifecycle_handlers(
        monkeypatch,
        development=development,
        audit=audit,
    )

    state_root, task_directory = _setup_task(
        tmp_path,
        task_id="verified-audit",
        state=_exhausted_state(
            task_id="verified-audit",
            repository_path=str(tmp_path),
        ),
    )

    exit_code = main(_resume_argv(state_root, "verified-audit"))

    assert audit.calls == 1
    assert development.calls == 0
    assert exit_code == 0

    saved = load_autonomous_state(task_directory)
    assert saved is not None
    assert saved.status == "completed"
    assert saved.last_stage_result == "task_complete"


# ══════════════════════════════════════════════════════════════════
# TEST 8 — audit appends repair stages: first repair stage starts
# ══════════════════════════════════════════════════════════════════


def test_repair_routed_audit_starts_repair_stage_in_same_run(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    _patch_resume_preconditions(monkeypatch)

    audit = _ScriptedAudit(["repair", "complete"])
    development = _ScriptedDevelopment(rounds=1)

    _patch_lifecycle_handlers(
        monkeypatch,
        development=development,
        audit=audit,
    )

    state_root, task_directory = _setup_task(
        tmp_path,
        task_id="repair-start",
        state=_exhausted_state(
            task_id="repair-start",
            repository_path=str(tmp_path),
        ),
    )

    exit_code = main(_resume_argv(state_root, "repair-start"))

    # Audit routed a repair plan; the first repair stage ran in the SAME
    # invocation; exhausting it re-entered the audit which verified.
    assert audit.calls == 2
    assert development.calls == 1
    assert exit_code == 0

    saved = load_autonomous_state(task_directory)
    assert saved is not None
    assert saved.status == "completed"


# ══════════════════════════════════════════════════════════════════
# TEST 9 / 10 — repair -> audit loop, multiple repair rounds
# ══════════════════════════════════════════════════════════════════


def test_multiple_repair_rounds_within_one_invocation(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    _patch_resume_preconditions(monkeypatch)

    audit = _ScriptedAudit(
        ["repair", "repair", "complete"]
    )
    development = _ScriptedDevelopment(rounds=1)

    _patch_lifecycle_handlers(
        monkeypatch,
        development=development,
        audit=audit,
    )

    state_root, task_directory = _setup_task(
        tmp_path,
        task_id="repair-loop",
        state=_exhausted_state(
            task_id="repair-loop",
            repository_path=str(tmp_path),
        ),
    )

    exit_code = main(_resume_argv(state_root, "repair-loop"))

    # audit -> repair 1 -> audit -> repair 2 -> audit(verified).
    assert audit.calls == 3
    assert development.calls == 2
    assert exit_code == 0

    saved = load_autonomous_state(task_directory)
    assert saved is not None
    assert saved.status == "completed"


# ══════════════════════════════════════════════════════════════════
# TEST 11 — genuine HUMAN_REQUIRED stops immediately
# ══════════════════════════════════════════════════════════════════


def test_human_required_audit_stops_immediately(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    _patch_resume_preconditions(monkeypatch)

    audit = _ScriptedAudit(["human_required"])
    development = _ScriptedDevelopment()

    _patch_lifecycle_handlers(
        monkeypatch,
        development=development,
        audit=audit,
    )

    state_root, task_directory = _setup_task(
        tmp_path,
        task_id="human-stop",
        state=_exhausted_state(
            task_id="human-stop",
            repository_path=str(tmp_path),
        ),
    )

    exit_code = main(_resume_argv(state_root, "human-stop"))

    assert audit.calls == 1
    assert development.calls == 0
    assert exit_code == 3

    saved = load_autonomous_state(task_directory)
    assert saved is not None
    assert saved.status == "human_required"
    assert saved.human_required_reason is not None


# ══════════════════════════════════════════════════════════════════
# TEST 11b — unresolved human input is a true operator boundary
# ══════════════════════════════════════════════════════════════════


def test_unresolved_human_input_returns_to_operator(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    _patch_resume_preconditions(monkeypatch)
    _patch_first_stage_processing(monkeypatch)

    development = _ScriptedDevelopment()

    waiting_state = _paused_stage_complete_state(
        task_id="waiting-boundary",
        repository_path=str(tmp_path),
    )
    waiting_state.status = "waiting_input"
    waiting_state.pending_input_type = "stage_decision"
    waiting_state.handoff_ready = True

    state_root, task_directory = _setup_task(
        tmp_path,
        task_id="waiting-boundary",
        state=waiting_state,
    )

    # Pending exists, no answer, non-inline-wait resume.
    from long_agent_orchestrator.human_input import (
        PendingHumanInput,
        save_pending_human_input,
    )

    save_pending_human_input(
        PendingHumanInput(
            schema_version=1,
            request_id="request-waiting",
            task_id="waiting-boundary",
            question="Continue?",
            recommendation="Continue",
            fallback="Stop",
            created_at="2026-08-15T00:00:00+00:00",
            deadline="2030-08-15T00:30:00+00:00",
            stage_number=1,
            input_type="stage_decision",
        ),
        task_directory,
    )

    _patch_lifecycle_handlers(monkeypatch, development=development)

    exit_code = main(
        _resume_argv(state_root, "waiting-boundary")
    )

    assert development.calls == 0
    assert exit_code == 1

    saved = load_autonomous_state(task_directory)
    assert saved is not None
    assert saved.status == "waiting_input"


# ══════════════════════════════════════════════════════════════════
# TEST 12 — hard stage budget stops continuation
# ══════════════════════════════════════════════════════════════════


def test_max_stages_budget_stops_lifecycle(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    _patch_resume_preconditions(monkeypatch)
    _patch_first_stage_processing(monkeypatch)

    development = _ScriptedDevelopment(rounds=50)
    audit = _ScriptedAudit(["complete"])

    _patch_lifecycle_handlers(
        monkeypatch,
        development=development,
        audit=audit,
    )

    state_root, task_directory = _setup_task(
        tmp_path,
        task_id="budget-stop",
        state=_paused_stage_complete_state(
            task_id="budget-stop",
            repository_path=str(tmp_path),
        ),
    )

    exit_code = main(
        [
            *_resume_argv(state_root, "budget-stop"),
            "--max-stages",
            "2",
        ]
    )

    # First CLI stage + 1 lifecycle stage = 2 distinct stages, then the
    # budget boundary pauses the run before any audit.
    assert development.calls == 1
    assert audit.calls == 0
    assert exit_code == 1

    saved = load_autonomous_state(task_directory)
    assert saved is not None
    assert saved.status == "paused"
    assert saved.lifecycle_no_progress_triggered_at is None


# ══════════════════════════════════════════════════════════════════
# TEST 13 / 14 — recoverable retry continues; exhaustion stops
# ══════════════════════════════════════════════════════════════════


def _paused_max_turns_state(
    *,
    task_id: str,
    repository_path: str,
) -> AutonomousState:
    state = _paused_stage_complete_state(
        task_id=task_id,
        repository_path=repository_path,
    )
    state.handoff_ready = False
    state.last_stage_result = "max_turns"
    state.recovery_required = True
    return state


def test_recoverable_failure_recovers_in_same_invocation(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    """A paused max_turns state routes into bounded recovery immediately."""

    recovery = _ScriptedRecovery(succeed=True)
    development = _ScriptedDevelopment(rounds=1)
    audit = _ScriptedAudit(["complete"])

    _patch_lifecycle_handlers(
        monkeypatch,
        development=development,
        audit=audit,
        recovery=recovery,
    )

    task_directory = tmp_path / "task-state"
    task_directory.mkdir()

    state = _paused_max_turns_state(
        task_id="recover",
        repository_path=str(tmp_path),
    )
    save_autonomous_state(state, task_directory)

    final = cli._continuous_loop(
        state=state,
        task_directory=task_directory,
        repository_path=tmp_path,
        claude_executable="fake-claude",
        max_turns=10,
        max_stages=5,
        lock_fd=-1,
        stages_started=0,
    )

    # Recovery ran and its stage_complete continuation proceeded into
    # the next development stage and the audit — one invocation.
    assert recovery.calls == 1
    assert development.calls == 1
    assert audit.calls == 1
    assert final.status == "completed"

    saved = load_autonomous_state(task_directory)
    assert saved is not None
    assert saved.status == "completed"


def test_recovery_exhaustion_stops_according_to_policy(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    recovery = _ScriptedRecovery(succeed=False)
    development = _ScriptedDevelopment()

    _patch_lifecycle_handlers(
        monkeypatch,
        development=development,
        recovery=recovery,
    )

    task_directory = tmp_path / "task-state"
    task_directory.mkdir()

    state = _paused_max_turns_state(
        task_id="recover-exhaust",
        repository_path=str(tmp_path),
    )
    save_autonomous_state(state, task_directory)

    final = cli._continuous_loop(
        state=state,
        task_directory=task_directory,
        repository_path=tmp_path,
        claude_executable="fake-claude",
        max_turns=10,
        max_stages=5,
        lock_fd=-1,
        stages_started=0,
    )

    assert recovery.calls == 1
    assert development.calls == 0
    assert final.status == "paused"

    saved = load_autonomous_state(task_directory)
    assert saved is not None
    assert saved.status == "paused"


# ══════════════════════════════════════════════════════════════════
# TEST 15 / 20 — no-progress guard and long legitimate plans
# (direct lifecycle-runner level)
# ══════════════════════════════════════════════════════════════════


def _static_handlers(
    *,
    directive: str = "continue",
) -> AutonomousGraphActionHandlers:
    defaults = default_autonomous_graph_action_handlers()

    def static_node(
        state: dict[str, object],
    ) -> dict[str, object]:
        return {
            "reached_node": "run_development_stage",
            "loop_directive": directive,
        }

    return AutonomousGraphActionHandlers(
        stop=defaults.stop,
        handle_waiting_input=defaults.handle_waiting_input,
        run_completion_audit=static_node,
        run_development_stage=static_node,
        run_recovery=static_node,
        stop_unhandled=defaults.stop_unhandled,
    )


def test_no_progress_guard_stops_repeated_zero_progress_steps(
    tmp_path: Path,
) -> None:
    task_directory = tmp_path / "task-state"
    task_directory.mkdir()

    state = _paused_stage_complete_state(
        repository_path="/tmp/repo",
    )

    result = run_autonomous_lifecycle(
        state=state,
        task_directory=task_directory,
        stages_started=0,
        max_stages=10,
        action_handlers=_static_handlers(),
    )

    assert result.stopped_no_progress is True
    assert (
        result.no_progress_steps
        == DEFAULT_MAX_NO_PROGRESS_STEPS
    )

    saved = load_autonomous_state(task_directory)
    assert saved is not None
    assert saved.status == "paused"
    assert saved.lifecycle_no_progress_triggered_at is not None
    assert "no-progress guard" in (
        saved.lifecycle_no_progress_detail or ""
    )


def test_no_progress_guard_does_not_truncate_long_legitimate_plan(
    tmp_path: Path,
) -> None:
    """A many-stage plan that keeps advancing durable state never trips."""

    task_directory = tmp_path / "task-state"
    task_directory.mkdir()

    state = _paused_stage_complete_state(
        repository_path="/tmp/repo",
    )

    calls = 0

    def advancing_node(
        graph_state: dict[str, object],
    ) -> dict[str, object]:
        nonlocal calls
        calls += 1

        current = cast(
            AutonomousState,
            graph_state["autonomous_state"],
        )
        current.stage_count += 1
        current.completed_plan_stages += 1

        return {
            "autonomous_state": current,
            "stages_started": (
                cast(int, graph_state["stages_started"]) + 1
            ),
            "reached_node": "run_development_stage",
            "loop_directive": "continue",
        }

    defaults = default_autonomous_graph_action_handlers()
    handlers = AutonomousGraphActionHandlers(
        stop=defaults.stop,
        handle_waiting_input=defaults.handle_waiting_input,
        run_completion_audit=defaults.run_completion_audit,
        run_development_stage=advancing_node,
        run_recovery=defaults.run_recovery,
        stop_unhandled=defaults.stop_unhandled,
    )

    result = run_autonomous_lifecycle(
        state=state,
        task_directory=task_directory,
        stages_started=0,
        max_stages=12,
        action_handlers=handlers,
    )

    # All 12 distinct stages ran; the budget boundary (not the no-progress
    # guard) ended the run.
    assert calls == 12
    assert result.stopped_no_progress is False
    assert result.state.status == "paused"


# ══════════════════════════════════════════════════════════════════
# TEST 16 — operator intervention anchor honored, then continuation
# ══════════════════════════════════════════════════════════════════


def test_intervention_anchor_resume_continues_past_local_retry(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    """verification_failed anchor: same-stage retry, then normal progress.

    The shape left by ``authorize_operator_recovery_anchor_state`` is
    ``paused`` + ``verification_failed`` (same-stage retryable). The
    resume must honor the anchor (retry the SAME stage), then continue
    autonomously instead of pausing again after one local step.
    """

    _patch_resume_preconditions(monkeypatch)
    _patch_first_stage_processing(monkeypatch)

    development = _ScriptedDevelopment(rounds=1)
    audit = _ScriptedAudit(["complete"])

    _patch_lifecycle_handlers(
        monkeypatch,
        development=development,
        audit=audit,
    )

    # The durable shape left by authorize_operator_recovery_state /
    # activate_operator_intervention (intervention provenance artifacts
    # themselves are covered by tests/test_operator_intervention*.py).
    anchored = _paused_stage_complete_state(
        task_id="intervened",
        repository_path=str(tmp_path),
    )
    anchored.handoff_ready = False
    anchored.last_stage_result = "verification_failed"

    state_root, task_directory = _setup_task(
        tmp_path,
        task_id="intervened",
        state=anchored,
    )

    exit_code = main(_resume_argv(state_root, "intervened"))

    assert development.calls == 1
    assert audit.calls == 1
    assert exit_code == 0

    saved = load_autonomous_state(task_directory)
    assert saved is not None
    assert saved.status == "completed"


# ══════════════════════════════════════════════════════════════════
# TEST 19 — Round 1 integration: the lifecycle enters the real
# Task Audit completion runtime (canonicalizer pipeline owner)
# ══════════════════════════════════════════════════════════════════


def test_lifecycle_audit_seam_uses_task_audit_completion_runtime(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    _patch_resume_preconditions(monkeypatch)

    from long_agent_orchestrator.task_audit_completion_runtime import (
        TaskAuditCompletionRuntimeResult,
        TaskAuditCompletionRuntimeService,
    )

    constructed: list[bool] = []
    run_calls: list[AutonomousState] = []

    real_init = TaskAuditCompletionRuntimeService.__init__

    def spy_init(
        self: TaskAuditCompletionRuntimeService,
        *args: object,
        **kwargs: object,
    ) -> None:
        constructed.append(True)
        real_init(self, *args, **kwargs)  # type: ignore[arg-type]

    def fake_run(
        self: TaskAuditCompletionRuntimeService,
        *,
        state: AutonomousState,
        **_kwargs: object,
    ) -> TaskAuditCompletionRuntimeResult:
        run_calls.append(state.model_copy(deep=True))
        return TaskAuditCompletionRuntimeResult(
            state=_completed_from(state),
            mode="complete",
            coordinator=None,
            decision=None,
            repair_request=None,
            repair_runtime=None,
        )

    monkeypatch.setattr(
        TaskAuditCompletionRuntimeService,
        "__init__",
        spy_init,
    )
    monkeypatch.setattr(
        TaskAuditCompletionRuntimeService,
        "run",
        fake_run,
    )

    state_root, _task_directory = _setup_task(
        tmp_path,
        task_id="round1-seam",
        state=_exhausted_state(
            task_id="round1-seam",
            repository_path=str(tmp_path),
        ),
    )

    exit_code = main(_resume_argv(state_root, "round1-seam"))

    # The plan_exhausted seam of the NEW lifecycle routes through the
    # same Round 1 service that owns SemanticVerdictProposal ->
    # Canonicalizer -> strict Validator (see
    # tests/test_audit_result_canonicalization.py for the pipeline
    # itself).
    assert constructed == [True]
    assert len(run_calls) == 1
    assert exit_code == 0


# ══════════════════════════════════════════════════════════════════
# Durable end-to-end layer (real PLAN.json + fake Claude)
# ══════════════════════════════════════════════════════════════════


def _git(repository: Path, *args: str) -> str:
    completed = subprocess.run(
        ["git", *args],
        cwd=repository,
        capture_output=True,
        text=True,
        check=True,
    )
    return completed.stdout.strip()


def _init_repo(repository: Path) -> None:
    repository.mkdir()
    _git(repository, "init")
    _git(repository, "config", "user.email", "test@example.com")
    _git(repository, "config", "user.name", "Test")
    (repository / "README.md").write_text(
        "# lifecycle e2e\n",
        encoding="utf-8",
    )
    _git(repository, "add", "README.md")
    _git(repository, "commit", "-m", "initial")


def _write_plan(
    repository: Path,
    *,
    task_id: str,
    completed: int,
    total: int,
    revision: int = 1,
) -> None:
    from long_agent_orchestrator.autonomous_plan import (
        AutonomousPlanDocument,
        AutonomousPlanStage,
        save_autonomous_plan,
    )

    stages = []
    for index in range(1, total + 1):
        if index <= completed:
            stages.append(
                AutonomousPlanStage(
                    stage_id=f"stage-{index:03d}",
                    title=f"Stage {index}",
                    objective=f"Objective {index}",
                    acceptance_criteria=["Done."],
                    verification_commands=["true"],
                    status="completed",
                    attempts=1,
                    completed_stage_number=index,
                    last_summary=f"Stage {index} completed.",
                )
            )
        else:
            stages.append(
                AutonomousPlanStage(
                    stage_id=f"stage-{index:03d}",
                    title=f"Stage {index}",
                    objective=f"Objective {index}",
                    dependencies=[f"stage-{index - 1:03d}"],
                    acceptance_criteria=["Done."],
                    verification_commands=["true"],
                )
            )

    save_autonomous_plan(
        repository,
        AutonomousPlanDocument(
            task_id=task_id,
            objective="Complete the planned work.",
            revision=revision,
            stages=stages,
        ),
    )


def _stage_complete_fake(
    tmp_path: Path,
    *,
    plan_total: int,
    final_outcome: str = "stage_complete",
    audit_outcome: str | None = None,
    state_capture_directory: Path | None = None,
    state_capture_source: Path | None = None,
) -> Path:
    """Fake Claude: completes each prompted stage with a valid handoff.

    The first call of a fresh task is the read-only planning
    invocation: it is answered ONLY with the structured PLAN candidate
    envelope and touches NO files (the Controller persists PLAN.json),
    so its branch goes BEFORE any counter increment / file write. Later
    calls are Development / audit sessions.
    """

    counter = tmp_path / "call-counter.txt"
    script = tmp_path / "fake-lifecycle-claude.sh"

    plan_envelope = json.dumps(
        {
            "is_error": False,
            "terminal_reason": "completed",
            "subtype": "success",
            "session_id": "plan-bootstrap-session",
            "num_turns": 1,
            "total_cost_usd": 0,
            "usage": {},
            "result": "planned",
            "errors": [],
            "structured_output": {
                "objective": "Complete the planned work.",
                "execution_policy": {
                    "development_max_turns": 40,
                    "rationale": "test fixture fuse",
                },
                "stages": [
                    {
                        "stage_id": f"stage-{index:03d}",
                        "title": f"Stage {index}",
                        "objective": f"Objective {index}",
                        "dependencies": []
                        if index == 1
                        else [f"stage-{index - 1:03d}"],
                        "acceptance_criteria": ["Done."],
                        "verification_commands": ["true"],
                    }
                    for index in range(1, plan_total + 1)
                ],
            },
        }
    )

    capture_lines = ""
    if (
        state_capture_directory is not None
        and state_capture_source is not None
    ):
        capture_lines = (
            f'mkdir -p "{state_capture_directory}"\n'
            f'cp "{state_capture_source}" '
            f'"{state_capture_directory}/state-before-call-$COUNT.json" '
            "2>/dev/null || true\n"
        )

    script.write_text(
        f"""#!/usr/bin/env bash
set -euo pipefail
if printf '%s' " $* " | grep -q "read-only planning agent"; then
cat <<'PLAN_ENVELOPE'
{plan_envelope}
PLAN_ENVELOPE
exit 0
fi
COUNT=0
if [ -f "{counter}" ]; then COUNT=$(cat "{counter}"); fi
COUNT=$((COUNT + 1))
echo "$COUNT" > "{counter}"
{capture_lines}
STAGE_NUM=$(echo " $* " | grep -oP "Expected stage_number:\\s*\\K[0-9]+" || echo "$COUNT")
OUTCOME="{final_outcome}"
"""
        + (
            'if echo " $* " | grep -q "Completion Audit"; then '
            f'OUTCOME="{audit_outcome}"; fi\n'
            if audit_outcome is not None
            else ""
        )
        + """

mkdir -p docs/agent
cat > docs/agent/HANDOFF.md <<HANDOFF
# Handoff

## Overall progress
Call $COUNT complete.

## Completed this stage
Planned stage $COUNT complete.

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
{
  "schema_version": 1,
  "stage_number": $STAGE_NUM,
  "outcome": "$OUTCOME",
  "summary": "planned stage $COUNT complete",
  "verification": {"passed": true, "commands": ["true"]},
  "human_request": null
}
RESULT

cat <<JSON
{
  "is_error": false,
  "terminal_reason": "completed",
  "subtype": "success",
  "session_id": "lifecycle-session-$COUNT",
  "num_turns": 1,
  "usage": {"input_tokens": 100, "output_tokens": 20},
  "result": "done"
}
JSON
""",
        encoding="utf-8",
    )
    script.chmod(0o755)
    return script


def _answer_plan_gate(
    state_root: Path,
    task_id: str,
    message: str = "approve",
) -> None:
    """Write the human answer for the pending initial PLAN approval."""

    task_directory = _task_directory(state_root, task_id)
    pending = json.loads(
        (task_directory / "pending-human-input.json").read_text(
            encoding="utf-8"
        )
    )
    response = {
        "schema_version": 1,
        "request_id": pending["request_id"],
        "task_id": pending["task_id"],
        "message": message,
        "created_at": "2026-08-30T00:00:00+00:00",
    }
    (task_directory / "human-response.json").write_text(
        json.dumps(response),
        encoding="utf-8",
    )


# ══════════════════════════════════════════════════════════════════
# TEST 2 / 3 / 5 / 17 — durable checkpoints, crash/resume, old
# paused stage_complete checkpoint, duplicate protection
# ══════════════════════════════════════════════════════════════════


def test_old_paused_stage_complete_checkpoint_resumes_and_finishes(
    tmp_path: Path,
) -> None:
    """The exact frozen-R2 checkpoint shape resumes in ONE invocation.

    ``status=paused``, ``last_stage_result=stage_complete``,
    ``handoff_ready=True``, pending plan stages: the resume runs the
    pending stages and continues into the Completion Audit without any
    migration or state editing.
    """

    repository = tmp_path / "repo"
    _init_repo(repository)
    state_root = tmp_path / "state"
    task_id = "old-checkpoint"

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
        "# Handoff\n\n_Updated: 2026-08-14T00:00:00+00:00_\n",
        encoding="utf-8",
    )
    _git(repository, "add", "docs")
    _git(repository, "commit", "-m", "dev docs")

    # 1 completed stage + 2 pending: mirrors 27/30 in the frozen R2 task.
    _write_plan(
        repository,
        task_id=task_id,
        completed=1,
        total=3,
    )

    task_directory = _task_directory(state_root, task_id)
    task_directory.mkdir(parents=True, exist_ok=True)

    save_autonomous_state(
        AutonomousState(
            task_id=task_id,
            repository_path=str(repository),
            task_description="Complete the planned work.",
            base_commit=_git(repository, "rev-parse", "HEAD"),
            status="paused",
            plan_required=True,
            plan_revision=1,
            plan_stage_count=3,
            completed_plan_stages=1,
            handoff_ready=True,
            last_stage_result="stage_complete",
            stage_count=1,
        ),
        task_directory,
    )

    # stage-002, stage-003, then the audit (task_complete) — the audit is
    # the 3rd call of this fake.
    fake = _stage_complete_fake(
        tmp_path,
        plan_total=3,
        final_outcome="stage_complete",
        audit_outcome="task_complete",
    )

    exit_code = main(
        [
            "autonomous-resume",
            "--task-id",
            task_id,
            "--state-root",
            str(state_root),
            "--claude-executable",
            str(fake),
        ]
    )

    saved = load_autonomous_state(task_directory)
    assert saved is not None
    # The third call was the Completion Audit; it produced task_complete.
    assert saved.status == "completed"
    assert saved.completed_plan_stages == 3
    # 2 pre-existing stages + stage-002 + stage-003 + the audit stage.
    assert saved.stage_count == 4
    assert saved.last_completion_audit_session_id == (
        "lifecycle-session-3"
    )
    assert exit_code == 0

    # Duplicate protection: each pending stage ran exactly once.
    from long_agent_orchestrator.autonomous_plan import (
        load_autonomous_plan,
    )

    plan = load_autonomous_plan(
        repository,
        expected_task_id=task_id,
    )
    assert [stage.status for stage in plan.stages] == [
        "completed",
        "completed",
        "completed",
    ]
    assert [stage.attempts for stage in plan.stages] == [1, 1, 1]
    assert (tmp_path / "call-counter.txt").read_text(
        encoding="utf-8"
    ).strip() == "3"


def test_crash_between_stages_resumes_without_repeating_stage(
    tmp_path: Path,
) -> None:
    """Crash after Stage N persisted, before Stage N+1 started.

    Simulated by constructing exactly the durable post-stage-1 state
    (what a crash would leave on disk) and resuming with a fresh
    process: Stage 1 must never re-run.
    """

    repository = tmp_path / "repo"
    _init_repo(repository)
    state_root = tmp_path / "state"
    task_id = "crash-between"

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
        "# Handoff\n\n_Updated: 2026-08-14T00:00:00+00:00_\n",
        encoding="utf-8",
    )
    _git(repository, "add", "docs")
    _git(repository, "commit", "-m", "dev docs")

    _write_plan(
        repository,
        task_id=task_id,
        completed=1,
        total=2,
    )

    task_directory = _task_directory(state_root, task_id)
    task_directory.mkdir(parents=True, exist_ok=True)

    save_autonomous_state(
        AutonomousState(
            task_id=task_id,
            repository_path=str(repository),
            task_description="Complete the planned work.",
            base_commit=_git(repository, "rev-parse", "HEAD"),
            status="paused",
            plan_required=True,
            plan_revision=1,
            plan_stage_count=2,
            completed_plan_stages=1,
            handoff_ready=True,
            last_stage_result="stage_complete",
            stage_count=1,
        ),
        task_directory,
    )

    # The fake refuses to run any stage other than the pending stage-002
    # (the prompted "Stage ID:" must be stage-002), proving stage-001 is
    # not re-executed after the crash.
    guard = tmp_path / "crash-guard.txt"
    fake = tmp_path / "fake-crash-resume.sh"
    fake.write_text(
        f"""#!/usr/bin/env bash
set -euo pipefail
if echo " $* " | grep -q "Stage ID: stage-001"; then
    echo "stage-001 re-executed" >> "{guard}"
    exit 42
fi
""",
        encoding="utf-8",
    )
    inner = _stage_complete_fake(
        tmp_path,
        plan_total=2,
        final_outcome="stage_complete",
        audit_outcome="task_complete",
    )
    # Compose: guard first, then the normal stage-completing behavior.
    combined = tmp_path / "fake-crash-combined.sh"
    combined.write_text(
        fake.read_text(encoding="utf-8")
        + inner.read_text(encoding="utf-8").split("\n", 2)[2],
        encoding="utf-8",
    )
    combined.chmod(0o755)

    exit_code = main(
        [
            "autonomous-resume",
            "--task-id",
            task_id,
            "--state-root",
            str(state_root),
            "--claude-executable",
            str(combined),
        ]
    )

    assert not guard.exists()
    assert exit_code == 0

    saved = load_autonomous_state(task_directory)
    assert saved is not None
    assert saved.status == "completed"
    assert saved.completed_plan_stages == 2

    from long_agent_orchestrator.autonomous_plan import (
        load_autonomous_plan,
    )

    plan = load_autonomous_plan(
        repository,
        expected_task_id=task_id,
    )
    # stage-001 keeps its historical single attempt; stage-002 ran once.
    assert [stage.attempts for stage in plan.stages] == [1, 1]


def test_durable_checkpoint_persisted_between_stages(
    tmp_path: Path,
) -> None:
    """Stage N's completion is durable BEFORE stage N+1 starts."""

    repository = tmp_path / "repo"
    _init_repo(repository)
    state_root = tmp_path / "state"
    task_id = "durable-between"

    # Planning-only bootstrap: the read-only planning invocation answers
    # with ONLY the structured PLAN envelope; the Controller persists
    # PLAN.json itself and stops at the durable initial-plan-approval
    # gate. Development begins only after the approval handshake and a
    # later explicit resume.
    task_directory = _task_directory(state_root, task_id)

    captures = tmp_path / "captures"

    fake = _stage_complete_fake(
        tmp_path,
        plan_total=2,
        final_outcome="stage_complete",
        audit_outcome="task_complete",
        state_capture_directory=captures,
        state_capture_source=(
            task_directory / "autonomous-state.json"
        ),
    )

    common = [
        "--task-id",
        task_id,
        "--state-root",
        str(state_root),
        "--claude-executable",
        str(fake),
    ]

    start_exit = main(
        [
            "autonomous-start",
            *common,
            "--repository",
            str(repository),
            "--description",
            "Complete the planned work.",
            "--persistent-plan",
        ]
    )

    # The bootstrap stops at the durable approval gate, and the planning
    # invocation touched no fake-side files (no counter, no captures).
    assert start_exit == 1
    gated = load_autonomous_state(task_directory)
    assert gated is not None
    assert gated.status == "waiting_input"
    assert gated.pending_input_type == "initial_plan_approval"
    assert gated.initial_plan_approval_required is True
    assert not (tmp_path / "call-counter.txt").exists()
    assert not captures.exists()

    _answer_plan_gate(state_root, task_id)

    # The approval resume records the approval; it NEVER runs
    # Development.
    assert main(["autonomous-resume", *common]) == 1
    approved = load_autonomous_state(task_directory)
    assert approved is not None
    assert approved.status == "paused"
    assert approved.last_stage_result == "initial_plan_approved"
    assert not captures.exists()

    # Development begins only on the later explicit resume:
    # stage-001 -> stage-002 -> audit, all durable-checkpointed.
    exit_code = main(
        [
            "autonomous-resume",
            *common,
            "--continuous",
        ]
    )
    assert exit_code == 0

    before_stage_two = json.loads(
        (captures / "state-before-call-2.json").read_text(
            encoding="utf-8"
        )
    )
    # v2 权威持久格式（D5 步骤 C）：字段按语义块嵌套
    assert before_stage_two["plan"]["completed_plan_stages"] == 1
    assert before_stage_two["plan"]["plan_stage_count"] == 2

    before_audit = json.loads(
        (captures / "state-before-call-3.json").read_text(
            encoding="utf-8"
        )
    )
    assert before_audit["plan"]["completed_plan_stages"] == 2
    assert before_audit["handoff"]["last_stage_result"] == (
        "plan_exhausted"
    )

    saved = load_autonomous_state(task_directory)
    assert saved is not None
    assert saved.status == "completed"
    # The planning invocation consumed no fake call number: Development
    # ran stage-001, stage-002, then the audit = 3 counted calls.
    assert (tmp_path / "call-counter.txt").read_text(
        encoding="utf-8"
    ).strip() == "3"


# ══════════════════════════════════════════════════════════════════
# A1: control-step transition history
# ══════════════════════════════════════════════════════════════════


def test_lifecycle_records_transition_history_per_control_step(
    tmp_path: Path,
) -> None:
    """Each persisted control step appends exactly one transition."""

    task_directory = tmp_path / "task-state"
    task_directory.mkdir()

    result = run_autonomous_lifecycle(
        state=_paused_stage_complete_state(
            repository_path="/tmp/repo",
        ),
        task_directory=task_directory,
        stages_started=0,
        max_stages=10,
        action_handlers=_static_handlers(),
    )

    assert result.stopped_no_progress is True

    records = load_graph_transitions(task_directory)

    # One record per control step (the no-progress guard ran three
    # zero-progress steps before stopping the invocation).
    assert [record.sequence for record in records] == [1, 2, 3]
    assert all(
        record.next_action == "run_development_stage"
        for record in records
    )
    assert all(
        record.loop_directive == "continue"
        for record in records
    )
    assert all(
        record.status_after == "paused" for record in records
    )
    assert all(
        record.duration_seconds >= 0.0 for record in records
    )
    assert all(record.recorded_at.strip() for record in records)
    # A4: every executed graph node carries a wall-clock measurement.
    assert all(
        record.node_duration_seconds is not None
        and record.node_duration_seconds >= 0.0
        for record in records
    )

    # A second invocation on the same task directory (the resume path)
    # continues the sequence monotonically across processes.
    run_autonomous_lifecycle(
        state=_paused_stage_complete_state(
            repository_path="/tmp/repo",
        ),
        task_directory=task_directory,
        stages_started=0,
        max_stages=10,
        action_handlers=_static_handlers(),
    )

    records = load_graph_transitions(task_directory)
    assert [record.sequence for record in records] == [
        1,
        2,
        3,
        4,
        5,
        6,
    ]


def test_lifecycle_records_break_directive_transition(
    tmp_path: Path,
) -> None:
    task_directory = tmp_path / "task-state"
    task_directory.mkdir()

    result = run_autonomous_lifecycle(
        state=_paused_stage_complete_state(),
        task_directory=task_directory,
        stages_started=0,
        max_stages=10,
        action_handlers=_static_handlers(directive="break"),
    )

    assert result.stopped_no_progress is False

    records = load_graph_transitions(task_directory)
    assert [record.sequence for record in records] == [1]
    assert records[0].loop_directive == "break"
    assert records[0].next_action == "run_development_stage"
    assert records[0].node_duration_seconds is not None
    assert records[0].node_duration_seconds >= 0.0


def test_lifecycle_transition_recorder_is_injectable(
    tmp_path: Path,
) -> None:
    task_directory = tmp_path / "task-state"
    task_directory.mkdir()

    ticks = iter([100.0, 102.5])
    captured: list[dict[str, object]] = []

    def recorder(
        recorder_task_directory: Path,
        **kwargs: object,
    ) -> None:
        assert recorder_task_directory == task_directory
        captured.append(kwargs)

    run_autonomous_lifecycle(
        state=_paused_stage_complete_state(),
        task_directory=task_directory,
        stages_started=0,
        max_stages=10,
        action_handlers=_static_handlers(directive="break"),
        clock=lambda: next(ticks),
        transition_recorder=recorder,
    )

    assert len(captured) == 1
    assert captured[0]["next_action"] == "run_development_stage"
    assert captured[0]["loop_directive"] == "break"
    assert captured[0]["status_after"] == "paused"
    assert captured[0]["duration_seconds"] == 2.5
    node_seconds = captured[0]["node_duration_seconds"]
    assert isinstance(node_seconds, float)
    assert node_seconds >= 0.0
