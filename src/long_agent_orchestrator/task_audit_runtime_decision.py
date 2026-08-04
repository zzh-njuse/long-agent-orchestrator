"""Translate Verified Gate output into a pure autonomous runtime decision.

This module is a Controller decision layer only.

It does not:
- mutate AutonomousState;
- persist human input;
- create repair requests;
- revise PLAN.json;
- emit TASK_COMPLETE.

Decision precedence is:

    repair_required
        >
    human_required
        >
    complete

A blocked Verified Gate may also contain pending human Requirements. Repair
still comes first because final human verification must wait until automated
blockers have been cleared.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Literal

from long_agent_orchestrator.verified_gate import (
    VerifiedGateDecision,
)

TaskAuditRuntimeAction = Literal[
    "complete",
    "repair_required",
    "human_required",
]


class TaskAuditRuntimeDecisionError(
    RuntimeError
):
    """Base error for Task Audit runtime decision translation."""


class TaskAuditRuntimeDecisionConsistencyError(
    TaskAuditRuntimeDecisionError
):
    """Verified Gate output violates the runtime decision contract."""


@dataclass(
    frozen=True,
    slots=True,
)
class TaskAuditRuntimeDecision:
    """Pure runtime action derived from one authoritative Verified Gate."""

    action: TaskAuditRuntimeAction

    task_id: str

    audit_cycle: int

    requirement_revision_id: str

    project_snapshot_id: str

    blocking_requirement_ids: tuple[
        str,
        ...
    ]

    pending_requirement_ids: tuple[
        str,
        ...
    ]

    @property
    def completion_allowed(
        self,
    ) -> bool:
        return (
            self.action
            == "complete"
        )


def decide_task_audit_runtime(
    gate: VerifiedGateDecision,
) -> TaskAuditRuntimeDecision:
    """Translate one Verified Gate result without causing side effects."""

    blockers = (
        gate.blocking_requirement_ids
    )

    pending = (
        gate.pending_requirement_ids
    )

    if gate.status == "allowed":
        if blockers or pending:
            raise (
                TaskAuditRuntimeDecisionConsistencyError(
                    "allowed Verified Gate must "
                    "not contain blocking or "
                    "pending Requirements"
                )
            )

        action: TaskAuditRuntimeAction = (
            "complete"
        )

    elif gate.status == "blocked":
        if not blockers:
            raise (
                TaskAuditRuntimeDecisionConsistencyError(
                    "blocked Verified Gate must "
                    "contain at least one blocking "
                    "Requirement"
                )
            )

        action = "repair_required"

    elif gate.status == "pending":
        if blockers:
            raise (
                TaskAuditRuntimeDecisionConsistencyError(
                    "pending Verified Gate must "
                    "not contain blocking Requirements"
                )
            )

        if not pending:
            raise (
                TaskAuditRuntimeDecisionConsistencyError(
                    "pending Verified Gate must "
                    "contain at least one pending "
                    "Requirement"
                )
            )

        action = "human_required"

    else:
        raise (
            TaskAuditRuntimeDecisionConsistencyError(
                "unsupported Verified Gate status: "
                f"{gate.status!r}"
            )
        )

    return TaskAuditRuntimeDecision(
        action=action,
        task_id=gate.task_id,
        audit_cycle=(
            gate.audit_cycle
        ),
        requirement_revision_id=(
            gate.requirement_revision_id
        ),
        project_snapshot_id=(
            gate.project_snapshot_id
        ),
        blocking_requirement_ids=(
            blockers
        ),
        pending_requirement_ids=(
            pending
        ),
    )
