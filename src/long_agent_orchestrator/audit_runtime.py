"""Controller-owned Task Audit runtime bootstrap.

This module connects the already-independent Requirement Revision,
Project Snapshot, and Requirement State foundations.

It owns only mechanical audit identity:

- explicit active Requirement Revision selection;
- monotonic audit-cycle allocation;
- immutable audit-context persistence;
- fresh audit runtime bootstrap.

It does not:

- interpret Requirement semantics;
- invoke the Task Auditor;
- consume Auditor verdicts;
- generate repair requests;
- implement the Verified Gate;
- change autonomous task completion semantics.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path

from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    ValidationError,
    model_validator,
)

from long_agent_orchestrator.autonomous_plan import (
    AutonomousPlanDocument,
)
from long_agent_orchestrator.project_snapshot import (
    ProjectSnapshotManifest,
    create_project_snapshot,
)
from long_agent_orchestrator.requirement_revision import (
    RequirementRevisionError,
    RequirementRevisionManifest,
    load_requirement_revision,
    parse_frozen_requirement_revision,
    requirement_revisions_root,
)
from long_agent_orchestrator.requirement_state import (
    RequirementStateDocument,
    build_requirement_state,
    save_requirement_state,
)
from long_agent_orchestrator.runtime_json import (
    RuntimeJsonError,
    atomic_write_json,
    load_json_object,
)

SCHEMA_VERSION = 1

_ACTIVE_FILENAME = "active.json"
_AUDIT_CONTEXT_FILENAME = "audit-context.json"

_CYCLE_RE = re.compile(
    r"^cycle-(?P<number>[0-9]{3,})$"
)


class AuditRuntimeError(ValueError):
    """Base error for Controller-owned Task Audit runtime state."""


class ActiveRequirementRevisionError(
    AuditRuntimeError
):
    """The active Requirement Revision pointer is malformed."""


class AuditContextError(
    AuditRuntimeError
):
    """An audit-context artifact is malformed or conflicting."""


class ActiveRequirementRevisionPointer(
    BaseModel
):
    """Mutable pointer to the explicitly activated frozen revision."""

    model_config = ConfigDict(
        extra="forbid",
        frozen=True,
    )

    schema_version: int = SCHEMA_VERSION

    requirement_revision_id: str = Field(
        pattern=r"^REQREV-[0-9]{6}$",
    )

    activated_at: str = Field(
        min_length=1,
    )

    @model_validator(mode="after")
    def _validate_pointer(
        self,
    ) -> ActiveRequirementRevisionPointer:
        if self.schema_version != SCHEMA_VERSION:
            raise ValueError(
                f"schema_version must be {SCHEMA_VERSION}"
            )

        _validate_timestamp(
            self.activated_at,
            field_name="activated_at",
        )

        return self


class AuditContextDocument(
    BaseModel
):
    """Immutable identity manifest for one whole-task audit cycle."""

    model_config = ConfigDict(
        extra="forbid",
        frozen=True,
    )

    schema_version: int = SCHEMA_VERSION

    audit_cycle: int = Field(
        ge=1,
    )

    requirement_revision_id: str = Field(
        pattern=r"^REQREV-[0-9]{6}$",
    )

    project_snapshot_id: str = Field(
        pattern=r"^SNAP-[0-9]{6}$",
    )

    created_at: str = Field(
        min_length=1,
    )

    @model_validator(mode="after")
    def _validate_context(
        self,
    ) -> AuditContextDocument:
        if self.schema_version != SCHEMA_VERSION:
            raise ValueError(
                f"schema_version must be {SCHEMA_VERSION}"
            )

        _validate_timestamp(
            self.created_at,
            field_name="created_at",
        )

        return self


@dataclass(
    frozen=True,
    slots=True,
)
class AuditRuntimeBootstrapResult:
    """Artifacts produced by one fresh vNext audit bootstrap."""

    active_revision: (
        RequirementRevisionManifest
    )
    project_snapshot: (
        ProjectSnapshotManifest
    )
    audit_context: AuditContextDocument
    requirement_state: (
        RequirementStateDocument
    )


def _validate_timestamp(
    value: str,
    *,
    field_name: str,
) -> None:
    try:
        parsed = datetime.fromisoformat(
            value
        )
    except ValueError as exc:
        raise ValueError(
            f"{field_name} must be a valid "
            "ISO-8601 datetime"
        ) from exc

    if parsed.tzinfo is None:
        raise ValueError(
            f"{field_name} must include "
            "timezone information"
        )


def active_requirement_revision_path(
    task_directory: Path,
) -> Path:
    """Return the mutable active Requirement Revision pointer path."""

    return (
        requirement_revisions_root(
            task_directory
        )
        / _ACTIVE_FILENAME
    )


def activate_requirement_revision(
    *,
    task_directory: Path,
    requirement_revision_id: str,
) -> ActiveRequirementRevisionPointer:
    """Explicitly activate one already-frozen Requirement Revision.

    The revision is loaded and integrity-checked before the mutable active
    pointer is changed.
    """

    load_requirement_revision(
        task_directory=task_directory,
        requirement_revision_id=(
            requirement_revision_id
        ),
    )

    pointer = (
        ActiveRequirementRevisionPointer(
            schema_version=SCHEMA_VERSION,
            requirement_revision_id=(
                requirement_revision_id
            ),
            activated_at=(
                datetime.now(
                    UTC
                ).isoformat()
            ),
        )
    )

    atomic_write_json(
        active_requirement_revision_path(
            task_directory
        ),
        pointer.model_dump(
            mode="json"
        ),
    )

    return pointer


class VNextCompletionBarrierError(
    AuditRuntimeError
):
    """The vNext completion barrier cannot be evaluated safely.

    An active.json pointer exists but is malformed, or the revision it
    references is missing/broken. Neither legacy completion semantics nor
    further Development may proceed; the task must stop explicitly.
    """


def vnext_completion_barrier_active(
    *,
    task_directory: Path,
) -> bool:
    """Decide whether legacy task_complete authority is disabled.

    Semantics:

    - no active.json
        -> False (legacy task);
    - active.json loads and its frozen revision passes integrity checks
        -> True (vNext task; task_complete is a completion candidate only);
    - active.json malformed / referenced revision missing / integrity failure
        -> raise VNextCompletionBarrierError. The caller must stop the task
           explicitly; it must not fall back to legacy semantics and must not
           continue Development.
    """

    path = active_requirement_revision_path(
        task_directory
    )

    if not path.exists():
        return False

    try:
        active = load_active_requirement_revision(
            task_directory=task_directory
        )
    except (
        AuditRuntimeError,
        RequirementRevisionError,
    ) as exc:
        raise VNextCompletionBarrierError(
            "active Requirement Revision pointer is "
            "present but invalid; refusing legacy "
            f"completion semantics: {exc}"
        ) from exc

    if active is None:
        # Unreachable given the exists() check above; preserved so the
        # legacy/vNext decision always comes from one loader.
        return False

    return True


def load_active_requirement_revision(
    *,
    task_directory: Path,
) -> (
    tuple[
        ActiveRequirementRevisionPointer,
        RequirementRevisionManifest,
    ]
    | None
):
    """Load the active pointer and integrity-check its frozen revision.

    Absence of active.json means the task is a legacy/non-vNext task and is
    deliberately represented by None.

    A malformed pointer or broken referenced revision is not treated as legacy.
    """

    path = active_requirement_revision_path(
        task_directory
    )

    if not path.exists():
        return None

    try:
        payload = load_json_object(
            path
        )
    except RuntimeJsonError as exc:
        raise ActiveRequirementRevisionError(
            str(exc)
        ) from exc

    try:
        pointer = (
            ActiveRequirementRevisionPointer
            .model_validate(payload)
        )
    except ValidationError as exc:
        raise ActiveRequirementRevisionError(
            str(exc)
        ) from exc

    manifest = load_requirement_revision(
        task_directory=task_directory,
        requirement_revision_id=(
            pointer.requirement_revision_id
        ),
    )

    return pointer, manifest


def stamp_plan_requirement_provenance(
    plan: AutonomousPlanDocument,
    *,
    task_directory: Path,
) -> AutonomousPlanDocument:
    """Stamp the active Requirement Revision onto one PLAN revision.

    Pure provenance (D3 sub-ruling 4): recorded for audit/display and
    never functioning as a blocking gate. Legacy tasks without an
    active pointer, and tasks whose pointer cannot be read cleanly, are
    returned unchanged so provenance can never obstruct a PLAN revision.
    """

    try:
        payload = load_json_object(
            active_requirement_revision_path(
                task_directory
            )
        )
        pointer = (
            ActiveRequirementRevisionPointer
            .model_validate(payload)
        )
    except (
        FileNotFoundError,
        OSError,
        RuntimeJsonError,
        ValidationError,
    ):
        return plan

    if (
        plan.requirement_revision_id
        == pointer.requirement_revision_id
    ):
        return plan

    return plan.model_copy(
        update={
            "requirement_revision_id": (
                pointer.requirement_revision_id
            )
        }
    )


def audit_root(
    task_directory: Path,
) -> Path:
    """Return the Controller-owned Task Audit runtime root."""

    return (
        task_directory
        / "audit"
    )


def audit_cycle_directory(
    task_directory: Path,
    audit_cycle: int,
) -> Path:
    """Return one Controller-owned audit-cycle directory."""

    if (
        isinstance(audit_cycle, bool)
        or not isinstance(
            audit_cycle,
            int,
        )
        or audit_cycle <= 0
    ):
        raise ValueError(
            "audit_cycle must be a positive integer"
        )

    return (
        audit_root(
            task_directory
        )
        / f"cycle-{audit_cycle:03d}"
    )


def audit_context_path(
    task_directory: Path,
    audit_cycle: int,
) -> Path:
    """Return the immutable context path for one audit cycle."""

    return (
        audit_cycle_directory(
            task_directory,
            audit_cycle,
        )
        / _AUDIT_CONTEXT_FILENAME
    )


def _next_audit_cycle(
    task_directory: Path,
) -> int:
    """Allocate after every existing Controller audit-cycle directory."""

    root = audit_root(
        task_directory
    )

    if not root.exists():
        return 1

    highest = 0

    for child in root.iterdir():
        if not child.is_dir():
            continue

        match = _CYCLE_RE.fullmatch(
            child.name
        )

        if match is None:
            continue

        highest = max(
            highest,
            int(
                match.group(
                    "number"
                )
            ),
        )

    next_cycle = highest + 1

    if next_cycle > 999999:
        raise AuditRuntimeError(
            "audit cycle ID space exhausted"
        )

    return next_cycle


def create_audit_context(
    *,
    task_directory: Path,
    audit_cycle: int,
    requirement_revision_id: str,
    project_snapshot_id: str,
) -> AuditContextDocument:
    """Create one immutable audit-context identity manifest."""

    try:
        context = AuditContextDocument(
            schema_version=SCHEMA_VERSION,
            audit_cycle=audit_cycle,
            requirement_revision_id=(
                requirement_revision_id
            ),
            project_snapshot_id=(
                project_snapshot_id
            ),
            created_at=(
                datetime.now(
                    UTC
                ).isoformat()
            ),
        )
    except ValidationError as exc:
        raise AuditContextError(
            str(exc)
        ) from exc

    target = audit_context_path(
        task_directory,
        audit_cycle,
    )

    if target.exists():
        raise AuditContextError(
            "audit context is immutable and "
            f"already exists: {target}"
        )

    atomic_write_json(
        target,
        context.model_dump(
            mode="json"
        ),
    )

    return context


def load_audit_context(
    *,
    task_directory: Path,
    audit_cycle: int,
) -> AuditContextDocument:
    """Load and strictly validate one immutable audit context."""

    try:
        payload = load_json_object(
            audit_context_path(
                task_directory,
                audit_cycle,
            )
        )
    except RuntimeJsonError as exc:
        raise AuditContextError(
            str(exc)
        ) from exc

    try:
        context = (
            AuditContextDocument
            .model_validate(payload)
        )
    except ValidationError as exc:
        raise AuditContextError(
            str(exc)
        ) from exc

    if context.audit_cycle != audit_cycle:
        raise AuditContextError(
            "audit context audit_cycle does not "
            "match its storage cycle"
        )

    return context


def bootstrap_audit_runtime(
    *,
    repository_path: Path,
    task_directory: Path,
) -> AuditRuntimeBootstrapResult | None:
    """Bootstrap one fresh whole-task audit identity.

    If no active Requirement Revision exists, return None without creating any
    vNext audit artifacts. This is the legacy compatibility path.

    Otherwise:

    1. load and integrity-check the explicitly active frozen revision;
    2. parse the exact frozen authoritative Requirements;
    3. capture a fresh Project Snapshot;
    4. allocate a fresh audit cycle;
    5. persist immutable audit-context.json;
    6. initialize fresh mutable requirement-state.json.

    This function does not run the Task Auditor or decide task completion.
    """

    active = load_active_requirement_revision(
        task_directory=task_directory
    )

    if active is None:
        return None

    pointer, manifest = active

    requirements = (
        parse_frozen_requirement_revision(
            task_directory=task_directory,
            requirement_revision_id=(
                pointer.requirement_revision_id
            ),
        )
    )

    snapshot = create_project_snapshot(
        repository_path=repository_path,
        task_directory=task_directory,
    )

    audit_cycle = _next_audit_cycle(
        task_directory
    )

    # Build the state before publishing the immutable context so schema or
    # Requirement-shape failures do not consume an audit cycle.
    state = build_requirement_state(
        requirement_revision_id=(
            pointer.requirement_revision_id
        ),
        project_snapshot_id=(
            snapshot.project_snapshot_id
        ),
        audit_cycle=audit_cycle,
        requirements=requirements,
    )

    context = create_audit_context(
        task_directory=task_directory,
        audit_cycle=audit_cycle,
        requirement_revision_id=(
            pointer.requirement_revision_id
        ),
        project_snapshot_id=(
            snapshot.project_snapshot_id
        ),
    )

    save_requirement_state(
        task_directory=task_directory,
        state=state,
    )

    return AuditRuntimeBootstrapResult(
        active_revision=manifest,
        project_snapshot=snapshot,
        audit_context=context,
        requirement_state=state,
    )
