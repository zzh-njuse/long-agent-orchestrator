"""Durable Audit Result persistence and Requirement State application.

This layer accepts only an already Controller-validated ``AuditResultDocument``.

The durable ordering is intentional:

    immutable audit-result.json
        ->
    mutable requirement-state.json

If the process crashes after the immutable Audit Result is written but before
Requirement State is saved, rerunning this operation reuses the exact matching
Audit Result and idempotently reapplies its automated Requirement statuses.

The surrounding caller owns the task-level Controller lock.

This module does not:

- ask the Task Auditor for a verdict;
- validate the semantic verdict;
- perform the Verified Gate itself;
- perform human verification;
- decide TASK_COMPLETE.
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

from pydantic import ValidationError

from long_agent_orchestrator.audit_result import (
    AuditResultDocument,
)
from long_agent_orchestrator.audit_runtime import (
    audit_cycle_directory,
    load_audit_context,
)
from long_agent_orchestrator.requirement_state import (
    RequirementStateDocument,
    load_requirement_state,
    requirement_state_matches_context,
    save_requirement_state,
    set_automated_status,
)
from long_agent_orchestrator.runtime_json import (
    RuntimeJsonError,
    atomic_write_json,
    load_json_object,
)


class AuditResultPersistenceError(
    RuntimeError
):
    """Base error for durable Audit Result application."""


class AuditResultPersistenceSchemaError(
    AuditResultPersistenceError
):
    """Persisted Audit Result JSON violates its strict schema."""


class AuditResultPersistenceConflictError(
    AuditResultPersistenceError
):
    """A different immutable Audit Result already exists."""


class AuditResultPersistenceContextError(
    AuditResultPersistenceError
):
    """Audit Result or Requirement State does not match current audit identity."""


@dataclass(
    frozen=True,
    slots=True,
)
class AuditResultApplyResult:
    """Outcome of one idempotent Audit Result application."""

    audit_result: AuditResultDocument

    requirement_state: RequirementStateDocument

    audit_result_path: Path

    audit_result_created: bool

    requirement_state_changed: bool


def audit_result_path(
    task_directory: Path,
    *,
    audit_cycle: int,
) -> Path:
    """Return the immutable final Audit Result path for one Audit Cycle."""
    return (
        audit_cycle_directory(
            task_directory,
            audit_cycle,
        )
        / "audit-result.json"
    )


def load_audit_result(
    *,
    task_directory: Path,
    audit_cycle: int,
    expected_task_id: str,
) -> AuditResultDocument:
    """Load and strictly validate one immutable Audit Result."""
    target = audit_result_path(
        task_directory,
        audit_cycle=audit_cycle,
    )

    try:
        payload = load_json_object(
            target
        )
    except (
        RuntimeJsonError,
        FileNotFoundError,
    ) as exc:
        raise (
            AuditResultPersistenceSchemaError(
                "cannot load audit-result.json: "
                f"{exc}"
            )
        ) from exc

    try:
        document = (
            AuditResultDocument
            .model_validate(
                payload
            )
        )
    except ValidationError as exc:
        raise (
            AuditResultPersistenceSchemaError(
                str(
                    exc
                )
            )
        ) from exc

    if (
        document.audit_cycle
        != audit_cycle
    ):
        raise AuditResultPersistenceContextError(
            "audit-result.json audit_cycle "
            "does not match storage cycle"
        )

    if (
        document.task_id
        != expected_task_id
    ):
        raise AuditResultPersistenceContextError(
            "audit-result.json task_id "
            "does not match expected task"
        )

    return document


def _validate_runtime_context(
    *,
    task_directory: Path,
    audit_cycle: int,
    expected_task_id: str,
    result: AuditResultDocument,
    state: RequirementStateDocument,
) -> None:
    context = load_audit_context(
        task_directory=(
            task_directory
        ),
        audit_cycle=audit_cycle,
    )

    if (
        result.task_id
        != expected_task_id
    ):
        raise AuditResultPersistenceContextError(
            "Audit Result task_id does not "
            "match expected task"
        )

    if (
        result.audit_cycle
        != audit_cycle
    ):
        raise AuditResultPersistenceContextError(
            "Audit Result audit_cycle does "
            "not match target cycle"
        )

    if (
        result.requirement_revision_id
        != context.requirement_revision_id
    ):
        raise AuditResultPersistenceContextError(
            "Audit Result Requirement Revision "
            "does not match audit context"
        )

    if (
        result.project_snapshot_id
        != context.project_snapshot_id
    ):
        raise AuditResultPersistenceContextError(
            "Audit Result Project Snapshot "
            "does not match audit context"
        )

    if not requirement_state_matches_context(
        state=state,
        requirement_revision_id=(
            context.requirement_revision_id
        ),
        project_snapshot_id=(
            context.project_snapshot_id
        ),
        audit_cycle=audit_cycle,
    ):
        raise AuditResultPersistenceContextError(
            "Requirement State does not match "
            "current audit context"
        )

    result_requirement_ids = set(
        result.requirements
    )

    state_requirement_ids = set(
        state.requirements
    )

    if (
        result_requirement_ids
        != state_requirement_ids
    ):
        missing = sorted(
            state_requirement_ids
            - result_requirement_ids
        )

        extra = sorted(
            result_requirement_ids
            - state_requirement_ids
        )

        details: list[str] = []

        if missing:
            details.append(
                "missing="
                + ",".join(
                    missing
                )
            )

        if extra:
            details.append(
                "extra="
                + ",".join(
                    extra
                )
            )

        raise AuditResultPersistenceContextError(
            "Audit Result Requirement set "
            "does not match Requirement State"
            + (
                ": "
                + "; ".join(
                    details
                )
                if details
                else ""
            )
        )


def _persist_or_reuse_audit_result(
    *,
    task_directory: Path,
    audit_cycle: int,
    expected_task_id: str,
    result: AuditResultDocument,
) -> tuple[
    AuditResultDocument,
    bool,
]:
    target = audit_result_path(
        task_directory,
        audit_cycle=audit_cycle,
    )

    if target.exists():
        existing = load_audit_result(
            task_directory=(
                task_directory
            ),
            audit_cycle=audit_cycle,
            expected_task_id=(
                expected_task_id
            ),
        )

        if existing != result:
            raise AuditResultPersistenceConflictError(
                "audit-result.json is immutable "
                "and already exists with different content: "
                f"{target}"
            )

        return (
            existing,
            False,
        )

    atomic_write_json(
        target,
        result.model_dump(
            mode="json"
        ),
    )

    persisted = load_audit_result(
        task_directory=(
            task_directory
        ),
        audit_cycle=audit_cycle,
        expected_task_id=(
            expected_task_id
        ),
    )

    if persisted != result:
        raise AuditResultPersistenceConflictError(
            "persisted audit-result.json does "
            "not exactly match validated result"
        )

    return (
        persisted,
        True,
    )


def _apply_automated_statuses(
    *,
    state: RequirementStateDocument,
    result: AuditResultDocument,
) -> RequirementStateDocument:
    updated = state

    for requirement_id in sorted(
        result.requirements
    ):
        verdict = (
            result.requirements[
                requirement_id
            ].automated_verdict
        )

        updated = set_automated_status(
            state=updated,
            requirement_id=(
                requirement_id
            ),
            status=verdict,
        )

    return updated


def persist_audit_result_and_apply_requirement_state(
    *,
    task_directory: Path,
    audit_cycle: int,
    expected_task_id: str,
    result: AuditResultDocument,
) -> AuditResultApplyResult:
    """Durably commit one validated Audit Result and apply automated statuses.

    The caller must already hold the task-level Controller lock.

    Ordering:

        validate current context
            ->
        create/reuse exact immutable audit-result.json
            ->
        derive updated Requirement State
            ->
        atomically save mutable requirement-state.json

    The operation is safe to retry after a crash between the two writes.
    """
    state = load_requirement_state(
        task_directory=(
            task_directory
        )
    )

    _validate_runtime_context(
        task_directory=(
            task_directory
        ),
        audit_cycle=audit_cycle,
        expected_task_id=(
            expected_task_id
        ),
        result=result,
        state=state,
    )

    (
        persisted,
        audit_result_created,
    ) = _persist_or_reuse_audit_result(
        task_directory=(
            task_directory
        ),
        audit_cycle=audit_cycle,
        expected_task_id=(
            expected_task_id
        ),
        result=result,
    )

    updated_state = (
        _apply_automated_statuses(
            state=state,
            result=persisted,
        )
    )

    requirement_state_changed = (
        updated_state
        != state
    )

    if requirement_state_changed:
        save_requirement_state(
            task_directory=(
                task_directory
            ),
            state=updated_state,
        )

    return AuditResultApplyResult(
        audit_result=persisted,
        requirement_state=(
            updated_state
        ),
        audit_result_path=(
            audit_result_path(
                task_directory,
                audit_cycle=(
                    audit_cycle
                ),
            )
        ),
        audit_result_created=(
            audit_result_created
        ),
        requirement_state_changed=(
            requirement_state_changed
        ),
    )
