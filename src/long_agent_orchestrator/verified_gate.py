"""Controller-owned task-level Verified Gate evaluation.

This module answers one question for a vNext audit cycle:

    May the task-level completion authority proceed?

It is intentionally read-only.

The Gate does not trust ``requirement-state.json`` in isolation. Before using
its final Requirement statuses it proves that:

- the Requirement Revision is still explicitly active;
- the live repository still matches the audited Project Snapshot;
- the complete authoritative Phase B context remains valid;
- immutable ``audit-result.json`` still passes the Requirement-level
  mechanical validation against that context;
- the persisted Audit Result exactly matches that revalidated result;
- mutable Requirement State belongs to the same audit identity;
- Requirement State metadata still matches the frozen Requirements;
- every automated status exactly matches the immutable Audit Result verdict.

Only after these checks does the Controller evaluate Required Requirement final
statuses.

This module does not mutate runtime state and does not emit TASK_COMPLETE.
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Literal

from long_agent_orchestrator.audit_result import (
    CandidateAuditResult,
    validate_candidate_audit_result,
)
from long_agent_orchestrator.audit_result_persistence import (
    load_audit_result,
)
from long_agent_orchestrator.audit_runtime import (
    load_active_requirement_revision,
)
from long_agent_orchestrator.phase_b_audit_context import (
    build_phase_b_audit_context,
)
from long_agent_orchestrator.requirement_revision import (
    parse_frozen_requirement_revision,
)
from long_agent_orchestrator.requirement_state import (
    load_requirement_state,
    required_blocking_requirement_ids,
    required_pending_requirement_ids,
    requirement_state_matches_context,
    task_requirements_complete,
)

VerifiedGateStatus = Literal[
    "allowed",
    "blocked",
    "pending",
]


class VerifiedGateError(
    RuntimeError
):
    """Base error for Controller Verified Gate evaluation."""


class VerifiedGateNotApplicableError(
    VerifiedGateError
):
    """The task has no active vNext Requirement Revision."""


class VerifiedGateContextError(
    VerifiedGateError
):
    """Current audit identity does not match active authoritative identity."""


class VerifiedGateConsistencyError(
    VerifiedGateError
):
    """Audit Result and mutable Requirement State are not mechanically aligned."""


@dataclass(
    frozen=True,
    slots=True,
)
class VerifiedGateDecision:
    """Read-only Controller task-level Gate decision."""

    status: VerifiedGateStatus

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
        """Return whether the task-level completion authority may proceed."""
        return (
            self.status
            == "allowed"
        )


def evaluate_verified_gate(
    *,
    repository_path: Path,
    task_directory: Path,
    audit_cycle: int,
    expected_task_id: str,
) -> VerifiedGateDecision:
    """Evaluate the current vNext task-level Verified Gate.

    This function performs no writes.

    Decision precedence is:

        blocked
            >
        pending
            >
        allowed
    """

    normalized_task_id = (
        expected_task_id.strip()
    )

    if not normalized_task_id:
        raise ValueError(
            "expected_task_id must not be blank"
        )

    if (
        isinstance(
            audit_cycle,
            bool,
        )
        or not isinstance(
            audit_cycle,
            int,
        )
        or audit_cycle <= 0
    ):
        raise ValueError(
            "audit_cycle must be a positive integer"
        )

    active = (
        load_active_requirement_revision(
            task_directory=(
                task_directory
            )
        )
    )

    if active is None:
        raise VerifiedGateNotApplicableError(
            "Verified Gate requires an active "
            "vNext Requirement Revision"
        )

    (
        active_pointer,
        _active_manifest,
    ) = active

    context = (
        build_phase_b_audit_context(
            repository_path=(
                repository_path
            ),
            task_directory=(
                task_directory
            ),
            audit_cycle=audit_cycle,
            expected_task_id=(
                normalized_task_id
            ),
        )
    )

    audit_context = (
        context.audit_context
    )

    if (
        active_pointer
        .requirement_revision_id
        != audit_context
        .requirement_revision_id
    ):
        raise VerifiedGateContextError(
            "active Requirement Revision does "
            "not match audited Requirement Revision"
        )

    requirements = (
        parse_frozen_requirement_revision(
            task_directory=(
                task_directory
            ),
            requirement_revision_id=(
                audit_context
                .requirement_revision_id
            ),
        )
    )

    persisted_result = (
        load_audit_result(
            task_directory=(
                task_directory
            ),
            audit_cycle=audit_cycle,
            expected_task_id=(
                normalized_task_id
            ),
        )
    )

    candidate = (
        CandidateAuditResult(
            schema_version=(
                persisted_result
                .schema_version
            ),
            requirements=(
                persisted_result
                .requirements
            ),
        )
    )

    revalidated_result = (
        validate_candidate_audit_result(
            context=context,
            requirements=requirements,
            candidate=candidate,
        )
    )

    if (
        revalidated_result
        != persisted_result
    ):
        raise VerifiedGateConsistencyError(
            "persisted audit-result.json does "
            "not exactly match the result "
            "revalidated from current "
            "authoritative audit artifacts"
        )

    state = (
        load_requirement_state(
            task_directory=(
                task_directory
            )
        )
    )

    if not requirement_state_matches_context(
        state=state,
        requirement_revision_id=(
            audit_context
            .requirement_revision_id
        ),
        project_snapshot_id=(
            audit_context
            .project_snapshot_id
        ),
        audit_cycle=audit_cycle,
    ):
        raise VerifiedGateContextError(
            "Requirement State does not match "
            "the current Audit Cycle identity"
        )

    requirement_ids = set(
        requirements
    )

    result_ids = set(
        persisted_result
        .requirements
    )

    state_ids = set(
        state.requirements
    )

    if not (
        requirement_ids
        == result_ids
        == state_ids
    ):
        raise VerifiedGateConsistencyError(
            "frozen Requirements, Audit Result, "
            "and Requirement State do not contain "
            "the same Requirement set"
        )

    for (
        requirement_id,
        requirement,
    ) in requirements.items():
        state_entry = (
            state.requirements[
                requirement_id
            ]
        )

        result_entry = (
            persisted_result
            .requirements[
                requirement_id
            ]
        )

        if (
            state_entry.required
            != requirement.required
        ):
            raise VerifiedGateConsistencyError(
                "Requirement State required flag "
                "does not match frozen Requirement: "
                f"{requirement_id}"
            )

        if (
            state_entry.verification
            != requirement.verification
        ):
            raise VerifiedGateConsistencyError(
                "Requirement State verification mode "
                "does not match frozen Requirement: "
                f"{requirement_id}"
            )

        if (
            state_entry
            .automated_status
            != result_entry
            .automated_verdict
        ):
            raise VerifiedGateConsistencyError(
                "Requirement State automated status "
                "does not match immutable Audit Result "
                f"verdict: {requirement_id}"
            )

    blocking = (
        required_blocking_requirement_ids(
            state
        )
    )

    pending = (
        required_pending_requirement_ids(
            state
        )
    )

    if blocking:
        status: VerifiedGateStatus = (
            "blocked"
        )

    elif pending:
        status = "pending"

    else:
        if not task_requirements_complete(
            state
        ):
            raise VerifiedGateConsistencyError(
                "Requirement State has no Required "
                "blocked or pending entries but does "
                "not satisfy task completion predicate"
            )

        status = "allowed"

    return VerifiedGateDecision(
        status=status,
        task_id=(
            normalized_task_id
        ),
        audit_cycle=(
            audit_cycle
        ),
        requirement_revision_id=(
            audit_context
            .requirement_revision_id
        ),
        project_snapshot_id=(
            audit_context
            .project_snapshot_id
        ),
        blocking_requirement_ids=(
            blocking
        ),
        pending_requirement_ids=(
            pending
        ),
    )
