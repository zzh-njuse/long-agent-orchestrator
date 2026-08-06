"""Controller-owned hard limit for the autonomous Audit -> Repair loop.

Design basis: docs/audit-repair-loop.md Part VII.

    max_audit_repair_rounds = N

allows at most N real Development repair rounds:

    Audit 1 -> Repair 1 -> Audit 2 -> ... -> Repair N -> Audit N+1

If Audit N+1 still contains a Required blocking Requirement, the Controller
must not begin Repair N+1. It enters:

    HUMAN_REQUIRED
    human_required_reason = repair_limit_reached

Budget properties (all mechanical):

- Controller-owned: only the Controller reads/enforces it; models never
  observe a writable surface for it.
- deterministic: derived from durable Repair Requests plus the durable
  per-task limit.
- durable: the limit is persisted in autonomous-state.json at task start;
  the consumed rounds live in immutable repair-request.json artifacts.
- finite: the limit is a positive integer fixed at task creation.
- resume-safe: autonomous-resume carries no flag that could raise an
  existing task's persisted limit, and the consumed-round count is
  recomputed from durable repair requests, never reset.

Audit Cycle numbers remain independent identity/sequence values
(docs/audit-repair-loop.md §36): the audit cycle ID is never used as a
repair budget, and creating a new audit cycle cannot bypass this limit
because enforcement happens at the post-audit repair decision.
"""

from __future__ import annotations

from pathlib import Path

from long_agent_orchestrator.autonomous_state import (
    DEFAULT_MAX_AUDIT_REPAIR_ROUNDS,
)
from long_agent_orchestrator.repair_request import (
    list_repair_requests,
)


class RepairBudgetError(
    RuntimeError
):
    """The autonomous repair budget configuration is invalid."""


def validate_max_audit_repair_rounds(
    value: object,
) -> int:
    """Validate a Controller-supplied repair-round limit.

    The limit must be a positive integer. Zero or negative values would
    either forbid all autonomous repair or invert the hard-limit
    semantics, and are rejected.
    """

    if isinstance(value, bool) or not isinstance(
        value,
        int,
    ):
        raise RepairBudgetError(
            "max_audit_repair_rounds must be an integer"
        )

    if value < 1:
        raise RepairBudgetError(
            "max_audit_repair_rounds must be >= 1"
        )

    if value > 999999:
        raise RepairBudgetError(
            "max_audit_repair_rounds exceeds the "
            "repair request ID space"
        )

    return value


def current_repair_round(
    *,
    task_directory: Path,
    expected_task_id: str,
) -> int:
    """Return the number of durable repair rounds already consumed.

    The consumed count is derived from the immutable Repair Request
    artifacts (the Controller-created record of each real Development
    repair round). It is never stored separately, so resume, recovery,
    stage-local retry, API retry, Auditor protocol retry, and environment
    recovery cannot perturb it.
    """

    requests = list_repair_requests(
        task_directory=task_directory,
        expected_task_id=(
            expected_task_id
        ),
    )

    return max(
        (
            request.repair_round
            for request in requests
        ),
        default=0,
    )


def repair_budget_exhausted(
    *,
    task_directory: Path,
    expected_task_id: str,
    max_audit_repair_rounds: int,
) -> bool:
    """True when no further autonomous repair round may begin."""

    validate_max_audit_repair_rounds(
        max_audit_repair_rounds
    )

    return (
        current_repair_round(
            task_directory=(
                task_directory
            ),
            expected_task_id=(
                expected_task_id
            ),
        )
        >= max_audit_repair_rounds
    )


__all__ = [
    "DEFAULT_MAX_AUDIT_REPAIR_ROUNDS",
    "RepairBudgetError",
    "current_repair_round",
    "repair_budget_exhausted",
    "validate_max_audit_repair_rounds",
]
