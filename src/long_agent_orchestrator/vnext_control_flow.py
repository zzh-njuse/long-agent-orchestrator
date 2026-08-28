"""Unified Controller control-flow transitions shared by every entry point.

The autonomous task can be entered through two production paths:

A. the continuous LangGraph control loop
   (``autonomous_graph_handlers.create_autonomous_runtime_action_handlers``);

B. an explicit ``autonomous-resume`` CLI invocation
   (``cli._run_autonomous_resume``).

Core invariant enforced here:

    SAME DURABLE STATE + SAME AUTHORITATIVE ARTIFACTS
        = SAME SEMANTIC NEXT ACTION

The entry point must not change:

- Requirement Verification semantics
  (``waiting_input`` + ``pending_input_type = "requirement_verification"``);
- HUMAN_REQUIRED semantics;
- Completion Authority semantics;
- Repair routing semantics;
- the final durable state.

Historically each entry point hand-wrote its own waiting-input resolution and
completion-audit persistence, which let one path drift from the other (a legal
HVRQ waiting state was judged corrupted by the explicit resume; complete /
requirement-verification outcomes were persisted only by the continuous graph
node). This module is the single Controller semantic helper both paths call.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Literal

from long_agent_orchestrator.autonomous_state import (
    AutonomousState,
    save_autonomous_state,
)
from long_agent_orchestrator.human_verification_runtime import (
    HumanVerificationWaitingInputError,
    HumanVerificationWaitingResult,
    handle_human_verification_waiting_input,
)
from long_agent_orchestrator.terminal_producer import (
    declare_terminal_producer,
)

RequirementVerificationAction = Literal[
    "waiting",
    "resolved",
    "blocked",
]

HumanVerificationWaitingHandler = Callable[
    ...,
    HumanVerificationWaitingResult,
]

SaveStateHandler = Callable[
    [AutonomousState, Path],
    Path,
]


@dataclass(
    frozen=True,
    slots=True,
)
class RequirementVerificationResolution:
    """One idempotent Requirement Verification waiting-input resolution.

    ``action`` semantics:

    ``waiting``
        A legal Requirement Verification wait that cannot conclude yet:
        either no Human Verification decision exists, or incremental
        partial submissions (verified/deferred) leave Requirements
        unresolved without any rejection. Partial progress is durably
        applied by the waiting handler, and the state stays
        ``waiting_input`` on the same exact Audit Cycle; it is never
        corrupted, blocked, auto-answered, or skipped.

    ``resolved``
        The Human Verification Response concluded the HVRQ — either one
        real rejection (the human is never forced to answer sibling
        Requirements) or every requested Requirement verified across one
        or more incremental submissions. The response was applied (Human
        Evidence persisted, Requirement State updated). The state is
        transitioned back to the re-audit seam (``paused`` +
        ``plan_exhausted``), exactly like the continuous graph.

    ``blocked``
        The waiting state is structurally unusable (missing audit cycle) or
        the response application failed closed. The state becomes ``blocked``
        with a structured ``last_error``.
    """

    action: RequirementVerificationAction

    state: AutonomousState

    detail: str | None = None


def resolve_requirement_verification_waiting(
    state: AutonomousState,
    *,
    task_directory: Path,
    waiting_handler: HumanVerificationWaitingHandler = (
        handle_human_verification_waiting_input
    ),
    save_state: SaveStateHandler = save_autonomous_state,
) -> RequirementVerificationResolution:
    """Resolve one ``waiting_input`` + ``requirement_verification`` state.

    This is the ONLY legal handler for Requirement Verification waiting. It
    must never be replaced by the generic Development ``handle_waiting_input``
    (which only understands ``pending-human-input.json`` and would misread a
    legal HVRQ wait as corrupted).

    The function never mutates ``state``; it returns the resulting state.
    ``blocked`` and ``resolved`` outcomes are persisted through ``save_state``
    so the durable state is identical on every entry path. A ``waiting``
    outcome changes nothing and is not re-persisted.
    """

    working = state.model_copy(deep=True)

    audit_cycle = working.pending_human_verification_cycle

    if audit_cycle is None:
        declare_terminal_producer(
            "vnext_control_flow"
            ".resolve_requirement_verification_waiting"
            "#missing_audit_cycle"
        )
        working.status = "blocked"
        working.last_error = (
            "requirement_verification waiting state has no exact audit cycle"
        )
        save_state(working, task_directory)

        return RequirementVerificationResolution(
            action="blocked",
            state=working,
            detail=working.last_error,
        )

    try:
        human_result = waiting_handler(
            task_directory=task_directory,
            task_id=working.task_id,
            audit_cycle=audit_cycle,
        )
    except HumanVerificationWaitingInputError as exc:
        declare_terminal_producer(
            "vnext_control_flow"
            ".resolve_requirement_verification_waiting"
            "#handler_failed_closed"
        )
        working.status = "blocked"
        working.last_error = (
            f"requirement_verification failed: {exc}"
        )
        save_state(working, task_directory)

        return RequirementVerificationResolution(
            action="blocked",
            state=working,
            detail=working.last_error,
        )

    if not human_result.should_continue:
        # The HVRQ is not concluded yet (no decision, or only partial
        # verified/deferred progress with unresolved Requirements and no
        # rejection). Keep the legal waiting state exactly as it is: no
        # corrupted verdict, no blocked verdict, no fabricated human
        # answer, no automatic Development continuation.
        return RequirementVerificationResolution(
            action="waiting",
            state=working,
        )

    # The immutable response was applied by the waiting handler (Human
    # Evidence persisted + Requirement State updated). Return to the re-audit
    # seam with the same transition the continuous graph uses.
    working.last_decision_source = "human"
    working.status = "paused"
    working.handoff_ready = False
    working.last_stage_result = "plan_exhausted"
    working.pending_input_type = "stage_decision"
    working.pending_human_verification_cycle = None
    working.failure_kind = None
    working.last_error = None

    save_state(working, task_directory)

    return RequirementVerificationResolution(
        action="resolved",
        state=working,
    )


def authoritative_completion_state_requires_persistence(
    state: AutonomousState,
) -> bool:
    """Whether one completion-audit result state is an authoritative shape.

    The Task Audit completion runtime returns authoritative states for:

    - ``complete`` -> ``completed`` / ``task_complete``
      (``apply_task_completion_authority`` deliberately does not persist;
      persistence is owned by the composition boundary);
    - Requirement Verification waiting ->
      ``waiting_input`` / ``requirement_verification``;
    - ``human_required`` (already persisted inside the escalation; persisting
      again is idempotent and keeps both entry paths observable-identical).

    ``repair`` results persist themselves inside
    ``route_committed_repair_plan`` and legacy results persist inside the
    legacy completion service, so neither appears here.
    """

    if (
        state.status == "completed"
        and state.last_stage_result == "task_complete"
    ):
        return True

    if (
        state.status == "waiting_input"
        and state.pending_input_type == "requirement_verification"
    ):
        return True

    return state.status == "human_required"


def persist_authoritative_completion_state(
    state: AutonomousState,
    task_directory: Path,
    *,
    save_state: SaveStateHandler = save_autonomous_state,
) -> bool:
    """Idempotently persist one authoritative completion-audit result state.

    Both the continuous graph completion-audit node and the explicit
    ``autonomous-resume`` completion seam must persist exactly the same
    shapes; this helper is their single source of truth. Returns True when a
    durable write happened.
    """

    if not (
        authoritative_completion_state_requires_persistence(state)
    ):
        return False

    save_state(state, task_directory)
    return True


def completion_audit_permits_continuation(
    state: AutonomousState,
) -> bool:
    """Whether one completion-audit result may continue the lifecycle loop.

    This is the SINGLE Controller predicate shared by the continuous graph
    completion-audit node and the explicit ``autonomous-resume`` completion
    seam (Round 2 lifecycle contract).

    Continuation is deterministic and safe only for:

    - ``waiting_input`` — Requirement Verification (or a stage decision)
      whose resolution the loop itself owns;
    - a Development-ready repair handoff (``paused`` + ``handoff_ready`` +
      ``stage_complete``) — the committed repair PLAN already proves the
      Controller knows the next action.

    Everything else stops the loop and returns to the operator:
    ``completed`` / ``human_required`` are terminal macro states, and
    legacy/inconclusive completion audits intentionally return
    ``plan_exhausted`` without installing any next deterministic action.
    """

    if state.status == "waiting_input":
        return True

    return (
        state.status == "paused"
        and state.handoff_ready
        and state.last_stage_result == "stage_complete"
    )


__all__ = [
    "RequirementVerificationAction",
    "RequirementVerificationResolution",
    "authoritative_completion_state_requires_persistence",
    "completion_audit_permits_continuation",
    "persist_authoritative_completion_state",
    "resolve_requirement_verification_waiting",
]
