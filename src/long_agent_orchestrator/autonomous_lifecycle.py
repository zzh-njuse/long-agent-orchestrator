"""Deterministic autonomous lifecycle continuation loop (Round 2).

Ownership
---------

``autonomous_routing.decide_autonomous_next_action`` answers ONE question:

    Given the persisted task state, what is the next lifecycle action?

This module owns the complementary question:

    How long does one autonomous invocation keep executing those actions?

Contract
--------

One ``autonomous-resume`` (and one ``autonomous-start``) continues across
every mechanically-known phase boundary —

    Stage -> Stage
    plan_exhausted -> Completion Audit
    Completion Audit -> Repair stages
    Repair stages -> Completion Audit
    bounded Recovery

— until a TRUE operator boundary:

1. HUMAN DECISION REQUIRED — ``human_required`` macro state, an unresolved
   human input (when the invocation is not in inline-wait mode), or a
   protocol shape the routing table classifies as ``stop_unhandled``;
2. HARD BUDGET — ``pause_max_stages`` (distinct logical stages per
   invocation), exhausted stage-local attempt budgets, exhausted
   audit-repair rounds, exhausted audit protocol budgets (each
   escalates through its own durable seam). An exhausted recovery
   budget is NOT by itself one of these boundaries: it means the
   recovery strategy for the failed Development attempt is spent, so
   while the current logical Stage still has stage-local Development
   budget the loop retires the exhausted recovery epoch and continues
   into the next authorized Development attempt; only the exhausted
   Development budget escalates HUMAN_REQUIRED(development_blocked);
3. NONRECOVERABLE STATE — ``blocked`` (corrupted waiting input, invalid
   plan, ...);
4. TERMINAL — ``completed``.

Every step is a persisted graph control step
(``run_autonomous_graph_control_step``): the lifecycle is continuous for
the operator but transactional between durable actions. A crash between
steps loses no accepted work; the next resume re-derives the next action
from durable state.

No-progress guard
-----------------

Continuation must never become an infinite control loop. Long legitimate
tasks are bounded by the existing hard budgets above, which this module
does not extend. As a final backstop, a bounded number of consecutive
control steps that change NO durable semantic state (see
``durable_progress_fingerprint``) stops the invocation with a persisted,
structured pause reason. Every legitimate step changes durable state — a
new stage commenced, plan progress advanced, recovery state advanced, an
audit waiting/cycle transition, a human-input resolution — so the guard
cannot truncate valid work; it only catches continuation-policy defects.
"""

from __future__ import annotations

import time
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path

from long_agent_orchestrator.autonomous_graph import (
    AutonomousGraphActionHandlers,
)
from long_agent_orchestrator.autonomous_graph_store import (
    AutonomousGraphStepResult,
    run_autonomous_graph_control_step,
)
from long_agent_orchestrator.autonomous_state import (
    AutonomousState,
    save_autonomous_state,
)
from long_agent_orchestrator.graph_transition_history import (
    record_graph_transition,
)

UtcNowIso = Callable[[], str]
SaveStateHandler = Callable[
    [AutonomousState, Path],
    Path,
]
Clock = Callable[[], float]
# A1 observability: one transition entry per completed control step.
# Injectable for deterministic tests; the default never raises.
TransitionRecorder = Callable[..., None]

# Consecutive no-progress control steps tolerated before the lifecycle
# invocation stops itself. This is NOT a cap on total transitions: any step
# that changes durable semantic state resets the streak, so a legitimate
# many-stage plan never reaches it.
DEFAULT_MAX_NO_PROGRESS_STEPS = 3

NO_PROGRESS_DETAIL_TEMPLATE = (
    "autonomous lifecycle stopped by the no-progress guard: "
    "{steps} consecutive control steps changed no durable task state "
    "(status={status}, last_stage_result={last_stage_result}); "
    "continuing would loop without progress"
)


def durable_progress_fingerprint(
    state: AutonomousState,
) -> tuple[object, ...]:
    """Semantic durable-progress fingerprint of one autonomous state.

    Deliberately EXCLUDES volatile observability fields (progress
    telemetry, call/budget counters, environment capabilities, timestamps):
    a step that only churns telemetry or re-issues identical model calls
    without changing any durable workflow fact is NOT progress. Includes
    every field a legitimate lifecycle transition mutates: stage/plan
    progress, recovery bookkeeping, human-input lifecycle, and the macro
    routing facts.
    """

    return (
        state.status,
        state.last_stage_result,
        state.handoff_ready,
        state.pending_input_type,
        state.pending_human_verification_cycle,
        state.stage_count,
        state.plan_required,
        state.plan_revision,
        state.plan_stage_count,
        state.completed_plan_stages,
        state.current_plan_stage_id,
        state.failure_kind,
        state.last_plan_error,
        state.recovery_required,
        state.recovery_attempt_count,
        state.recovery_attempted_stage,
        state.recovery_attempt_totals_by_stage,
        state.verification_recovery_required,
        state.verification_recovery_episode_id,
        state.stage_attempt_retry_pending,
        state.active_operator_intervention_id,
    )


@dataclass(
    frozen=True,
    slots=True,
)
class AutonomousLifecycleRunResult:
    """Result of one autonomous lifecycle continuation run."""

    state: AutonomousState

    stopped_no_progress: bool = False

    no_progress_steps: int = 0


def enter_lifecycle_no_progress_stop(
    state: AutonomousState,
    task_directory: Path,
    *,
    steps: int,
    save_state: SaveStateHandler = save_autonomous_state,
    utc_now_iso: UtcNowIso = (
        lambda: datetime.now(UTC).isoformat()
    ),
) -> AutonomousState:
    """Persist one explicit no-progress guard stop.

    The task pauses (it is not ``blocked`` and not ``human_required``:
    the guard indicates the continuation policy stopped making progress,
    which the operator must inspect — not a classified task failure).
    """

    state.status = "paused"
    state.lifecycle_no_progress_triggered_at = (
        utc_now_iso()
    )
    state.lifecycle_no_progress_detail = (
        NO_PROGRESS_DETAIL_TEMPLATE.format(
            steps=steps,
            status=state.status,
            last_stage_result=(
                state.last_stage_result or "None"
            ),
        )
    )

    save_state(state, task_directory)

    return state


def run_autonomous_lifecycle(
    *,
    state: AutonomousState,
    task_directory: Path,
    stages_started: int,
    max_stages: int,
    action_handlers: AutonomousGraphActionHandlers,
    max_no_progress_steps: int = (
        DEFAULT_MAX_NO_PROGRESS_STEPS
    ),
    save_state: SaveStateHandler = save_autonomous_state,
    utc_now_iso: UtcNowIso = (
        lambda: datetime.now(UTC).isoformat()
    ),
    clock: Clock = time.monotonic,
    transition_recorder: TransitionRecorder = (
        record_graph_transition
    ),
) -> AutonomousLifecycleRunResult:
    """Drive the persisted control graph until a true operator boundary.

    Each iteration is one persisted graph control step: the side-effect-free
    routing policy selects the action, the bound handler executes it and
    answers ``continue``/``break``. The caller owns the task-level
    Controller lock for the whole run.
    """

    if max_no_progress_steps < 1:
        raise ValueError(
            "max_no_progress_steps must be >= 1"
        )

    previous_fingerprint = (
        durable_progress_fingerprint(
            state
        )
    )

    no_progress_steps = 0

    while True:
        step_started_mono = clock()

        graph_step: AutonomousGraphStepResult = (
            run_autonomous_graph_control_step(
                autonomous_state=state,
                stages_started=stages_started,
                max_stages=max_stages,
                task_directory=task_directory,
                action_handlers=action_handlers,
            )
        )

        state = (
            graph_step.autonomous_state
        )

        stages_started = (
            graph_step.stages_started
        )

        # A1 observability: one transition entry per completed
        # control step. The recorder is fail-open by contract and is
        # never consulted by routing or any semantic decision.
        transition_recorder(
            task_directory,
            next_action=graph_step.next_action,
            loop_directive=graph_step.loop_directive,
            stages_started=stages_started,
            status_after=state.status,
            duration_seconds=clock() - step_started_mono,
            node_duration_seconds=(
                graph_step.node_duration_seconds
            ),
        )

        if (
            graph_step.loop_directive
            == "continue"
        ):
            current_fingerprint = (
                durable_progress_fingerprint(
                    state
                )
            )

            if (
                current_fingerprint
                == previous_fingerprint
            ):
                no_progress_steps += 1

                if (
                    no_progress_steps
                    >= max_no_progress_steps
                ):
                    state = (
                        enter_lifecycle_no_progress_stop(
                            state,
                            task_directory,
                            steps=(
                                no_progress_steps
                            ),
                            save_state=save_state,
                            utc_now_iso=(
                                utc_now_iso
                            ),
                        )
                    )

                    return (
                        AutonomousLifecycleRunResult(
                            state=state,
                            stopped_no_progress=(
                                True
                            ),
                            no_progress_steps=(
                                no_progress_steps
                            ),
                        )
                    )
            else:
                previous_fingerprint = (
                    current_fingerprint
                )

                no_progress_steps = 0

            continue

        if (
            graph_step.loop_directive
            == "break"
        ):
            return (
                AutonomousLifecycleRunResult(
                    state=state,
                    stopped_no_progress=False,
                    no_progress_steps=(
                        no_progress_steps
                    ),
                )
            )

        raise RuntimeError(
            "Autonomous Graph returned unsupported "
            "loop directive "
            f"{graph_step.loop_directive!r} "
            f"for action {graph_step.next_action!r}"
        )


__all__ = [
    "DEFAULT_MAX_NO_PROGRESS_STEPS",
    "AutonomousLifecycleRunResult",
    "durable_progress_fingerprint",
    "enter_lifecycle_no_progress_stop",
    "run_autonomous_lifecycle",
]
