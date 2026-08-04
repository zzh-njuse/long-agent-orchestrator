"""Controller-owned registration of implementation-discovered Phase B Checks.

Phase A's ``audit-plan.json`` is immutable. When the independent Auditor
discovers a stronger verification path, integration risk, or edge case after
implementation becomes visible, the Controller registers that Check separately.

Each registration is an immutable JSON artifact under:

    audit/cycle-NNN/phase-b-added-checks/CHK-xxxxxx.json

The Controller:
- validates the Requirement identity;
- validates all clause references using the same rules as Phase A;
- assigns the next Check ID after all Phase A and earlier Phase B Checks;
- binds the registration to the active audit context.

This module does not execute Checks, create Evidence, persist Check Results,
produce Requirement verdicts, or modify ``audit-plan.json``.
"""

from __future__ import annotations

import re
from pathlib import Path
from typing import Literal

from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    ValidationError,
    field_validator,
)

from long_agent_orchestrator.audit_plan import (
    AuditPlanDocument,
    AuditPlanValidationIssue,
    CandidateCheckSpec,
    load_audit_plan,
    validate_check_spec_against_requirement,
)
from long_agent_orchestrator.audit_runtime import (
    audit_cycle_directory,
    load_audit_context,
)
from long_agent_orchestrator.requirement_revision import (
    parse_frozen_requirement_revision,
)
from long_agent_orchestrator.runtime_json import (
    RuntimeJsonError,
    atomic_write_json,
    load_json_object,
)

SCHEMA_VERSION = 1

PhaseBCheckOrigin = Literal[
    "phase_b_added",
]

_CHECK_ID_RE = re.compile(
    r"^CHK-(?P<number>[0-9]{6})$"
)


class PhaseBCheckRegistryError(
    ValueError
):
    """Base error for Phase B-added Check registration."""


class PhaseBCheckSchemaError(
    PhaseBCheckRegistryError
):
    """A persisted registration violates its strict JSON schema."""


class PhaseBCheckValidationError(
    PhaseBCheckRegistryError
):
    """A candidate or persisted registration violates Controller rules."""

    def __init__(
        self,
        message: str,
        *,
        issues: tuple[
            AuditPlanValidationIssue,
            ...
        ] = (),
    ) -> None:
        self.issues = issues

        if issues:
            summary = "; ".join(
                issue.type
                + (
                    f"[{issue.requirement_id}]"
                    if issue.requirement_id
                    else ""
                )
                for issue in issues
            )

            message = (
                f"{message}: {summary}"
            )

        super().__init__(
            message
        )


class PhaseBCheckConflictError(
    PhaseBCheckRegistryError
):
    """Immutable registration would overwrite an existing Check."""


class PhaseBCheckIntegrityError(
    PhaseBCheckRegistryError
):
    """Persisted added-Check sequence is incomplete or internally inconsistent."""


class PhaseBAddedCheckDocument(
    BaseModel
):
    """One immutable Controller-numbered Phase B-added Check registration."""

    model_config = ConfigDict(
        extra="forbid",
        frozen=True,
    )

    schema_version: int = SCHEMA_VERSION

    task_id: str = Field(
        min_length=1,
    )

    audit_cycle: int = Field(
        ge=1,
    )

    requirement_revision_id: str = Field(
        pattern=r"^REQREV-[0-9]{6}$",
    )

    project_snapshot_id: str = Field(
        pattern=r"^SNAP-[0-9]{6}$",
    )

    check_id: str = Field(
        pattern=r"^CHK-[0-9]{6}$",
    )

    requirement_id: str = Field(
        pattern=r"^[A-Za-z0-9][A-Za-z0-9._-]*$",
    )

    origin: PhaseBCheckOrigin = (
        "phase_b_added"
    )

    check_spec: CandidateCheckSpec

    @field_validator(
        "schema_version",
    )
    @classmethod
    def _schema_version_exact(
        cls,
        value: int,
    ) -> int:
        if value != SCHEMA_VERSION:
            raise ValueError(
                f"schema_version must be {SCHEMA_VERSION}"
            )

        return value

    @field_validator(
        "task_id",
    )
    @classmethod
    def _task_id_nonblank(
        cls,
        value: str,
    ) -> str:
        normalized = value.strip()

        if not normalized:
            raise ValueError(
                "task_id must not be blank"
            )

        return normalized


def phase_b_added_checks_directory(
    task_directory: Path,
    audit_cycle: int,
) -> Path:
    """Return the immutable Phase B-added Check registration directory."""
    return (
        audit_cycle_directory(
            task_directory,
            audit_cycle,
        )
        / "phase-b-added-checks"
    )


def phase_b_added_check_path(
    task_directory: Path,
    *,
    audit_cycle: int,
    check_id: str,
) -> Path:
    """Return the registration path for one Controller-assigned added Check."""
    if _CHECK_ID_RE.fullmatch(
        check_id
    ) is None:
        raise ValueError(
            "check_id must use CHK-000001 format"
        )

    return (
        phase_b_added_checks_directory(
            task_directory,
            audit_cycle,
        )
        / f"{check_id}.json"
    )


def _phase_a_check_ids(
    plan: AuditPlanDocument,
) -> tuple[
    str,
    ...
]:
    return tuple(
        check.check_id
        for requirement_id in sorted(
            plan.requirements
        )
        for check in (
            plan.requirements[
                requirement_id
            ].checks
        )
    )


def _validate_document_context(
    *,
    task_directory: Path,
    expected_task_id: str,
    document: PhaseBAddedCheckDocument,
) -> None:
    context = load_audit_context(
        task_directory=task_directory,
        audit_cycle=(
            document.audit_cycle
        ),
    )

    plan = load_audit_plan(
        task_directory=task_directory,
        audit_cycle=(
            document.audit_cycle
        ),
        expected_task_id=(
            expected_task_id
        ),
    )

    if document.task_id != plan.task_id:
        raise PhaseBCheckValidationError(
            "Phase B-added Check task_id does not match audit plan"
        )

    if (
        document.requirement_revision_id
        != context.requirement_revision_id
    ):
        raise PhaseBCheckValidationError(
            "Phase B-added Check requirement revision "
            "does not match audit context"
        )

    if (
        document.project_snapshot_id
        != context.project_snapshot_id
    ):
        raise PhaseBCheckValidationError(
            "Phase B-added Check project snapshot "
            "does not match audit context"
        )

    requirements = (
        parse_frozen_requirement_revision(
            task_directory=task_directory,
            requirement_revision_id=(
                context
                .requirement_revision_id
            ),
        )
    )

    requirement = requirements.get(
        document.requirement_id
    )

    if requirement is None:
        raise PhaseBCheckValidationError(
            "unknown Requirement ID for Phase B-added Check: "
            f"{document.requirement_id}"
        )

    issues = (
        validate_check_spec_against_requirement(
            requirement_id=(
                document.requirement_id
            ),
            check_number=1,
            check=document.check_spec,
            requirement=requirement,
        )
    )

    if issues:
        raise PhaseBCheckValidationError(
            "Phase B-added Check clause validation failed",
            issues=issues,
        )

    phase_a_ids = set(
        _phase_a_check_ids(
            plan
        )
    )

    if document.check_id in phase_a_ids:
        raise PhaseBCheckIntegrityError(
            "Phase B-added Check ID collides with frozen Phase A plan: "
            f"{document.check_id}"
        )


def load_phase_b_added_check(
    *,
    task_directory: Path,
    audit_cycle: int,
    expected_task_id: str,
    check_id: str,
) -> PhaseBAddedCheckDocument:
    """Load and strictly revalidate one immutable Phase B-added Check."""
    target = phase_b_added_check_path(
        task_directory,
        audit_cycle=audit_cycle,
        check_id=check_id,
    )

    try:
        payload = load_json_object(
            target
        )
    except RuntimeJsonError as exc:
        raise PhaseBCheckSchemaError(
            str(exc)
        ) from exc

    try:
        document = (
            PhaseBAddedCheckDocument
            .model_validate(payload)
        )
    except ValidationError as exc:
        raise PhaseBCheckSchemaError(
            str(exc)
        ) from exc

    if document.check_id != check_id:
        raise PhaseBCheckIntegrityError(
            "Phase B-added Check check_id does not match filename identity"
        )

    if (
        document.audit_cycle
        != audit_cycle
    ):
        raise PhaseBCheckIntegrityError(
            "Phase B-added Check audit_cycle does not match storage cycle"
        )

    _validate_document_context(
        task_directory=task_directory,
        expected_task_id=(
            expected_task_id
        ),
        document=document,
    )

    return document


def list_phase_b_added_checks(
    *,
    task_directory: Path,
    audit_cycle: int,
    expected_task_id: str,
) -> tuple[
    PhaseBAddedCheckDocument,
    ...
]:
    """Load added Checks and enforce one contiguous Controller-assigned sequence."""
    plan = load_audit_plan(
        task_directory=task_directory,
        audit_cycle=audit_cycle,
        expected_task_id=(
            expected_task_id
        ),
    )

    phase_a_ids = (
        _phase_a_check_ids(
            plan
        )
    )

    directory = (
        phase_b_added_checks_directory(
            task_directory,
            audit_cycle,
        )
    )

    if not directory.exists():
        return ()

    candidates: list[
        tuple[
            int,
            str,
        ]
    ] = []

    for path in directory.iterdir():
        if not path.is_file():
            continue

        match = re.fullmatch(
            r"CHK-(?P<number>[0-9]{6})\.json",
            path.name,
        )

        if match is None:
            continue

        candidates.append(
            (
                int(
                    match.group(
                        "number"
                    )
                ),
                path.stem,
            )
        )

    candidates.sort()

    first_added_number = (
        len(phase_a_ids)
        + 1
    )

    documents: list[
        PhaseBAddedCheckDocument
    ] = []

    for offset, (
        number,
        check_id,
    ) in enumerate(
        candidates
    ):
        expected_number = (
            first_added_number
            + offset
        )

        if number != expected_number:
            raise PhaseBCheckIntegrityError(
                "Phase B-added Check IDs must form "
                "one contiguous sequence after "
                "the frozen Phase A Check IDs: "
                f"expected CHK-{expected_number:06d}, "
                f"found {check_id}"
            )

        documents.append(
            load_phase_b_added_check(
                task_directory=(
                    task_directory
                ),
                audit_cycle=(
                    audit_cycle
                ),
                expected_task_id=(
                    expected_task_id
                ),
                check_id=check_id,
            )
        )

    return tuple(documents)


def register_phase_b_added_check(
    *,
    task_directory: Path,
    audit_cycle: int,
    expected_task_id: str,
    requirement_id: str,
    check_spec: CandidateCheckSpec,
) -> PhaseBAddedCheckDocument:
    """Validate, number, and immutably register one implementation-added Check.

    The surrounding task-level Controller lock is expected to serialize
    concurrent registrations.
    """
    context = load_audit_context(
        task_directory=task_directory,
        audit_cycle=audit_cycle,
    )

    plan = load_audit_plan(
        task_directory=task_directory,
        audit_cycle=audit_cycle,
        expected_task_id=(
            expected_task_id
        ),
    )

    requirements = (
        parse_frozen_requirement_revision(
            task_directory=task_directory,
            requirement_revision_id=(
                context
                .requirement_revision_id
            ),
        )
    )

    requirement = requirements.get(
        requirement_id
    )

    if requirement is None:
        raise PhaseBCheckValidationError(
            "unknown Requirement ID for Phase B-added Check: "
            f"{requirement_id}"
        )

    issues = (
        validate_check_spec_against_requirement(
            requirement_id=(
                requirement_id
            ),
            check_number=1,
            check=check_spec,
            requirement=requirement,
        )
    )

    if issues:
        raise PhaseBCheckValidationError(
            "Phase B-added Check clause validation failed",
            issues=issues,
        )

    existing = (
        list_phase_b_added_checks(
            task_directory=(
                task_directory
            ),
            audit_cycle=audit_cycle,
            expected_task_id=(
                expected_task_id
            ),
        )
    )

    next_number = (
        len(
            _phase_a_check_ids(
                plan
            )
        )
        + len(existing)
        + 1
    )

    if next_number > 999999:
        raise PhaseBCheckRegistryError(
            "Check ID space exhausted"
        )

    check_id = (
        f"CHK-{next_number:06d}"
    )

    try:
        document = (
            PhaseBAddedCheckDocument(
                schema_version=(
                    SCHEMA_VERSION
                ),
                task_id=plan.task_id,
                audit_cycle=audit_cycle,
                requirement_revision_id=(
                    context
                    .requirement_revision_id
                ),
                project_snapshot_id=(
                    context
                    .project_snapshot_id
                ),
                check_id=check_id,
                requirement_id=(
                    requirement_id
                ),
                origin="phase_b_added",
                check_spec=check_spec,
            )
        )
    except ValidationError as exc:
        raise PhaseBCheckSchemaError(
            str(exc)
        ) from exc

    _validate_document_context(
        task_directory=task_directory,
        expected_task_id=(
            expected_task_id
        ),
        document=document,
    )

    target = (
        phase_b_added_check_path(
            task_directory,
            audit_cycle=(
                audit_cycle
            ),
            check_id=check_id,
        )
    )

    if target.exists():
        raise PhaseBCheckConflictError(
            "Phase B-added Check registration is "
            f"immutable and already exists: {target}"
        )

    atomic_write_json(
        target,
        document.model_dump(
            mode="json"
        ),
    )

    return document



def persist_reserved_phase_b_added_check(
    *,
    task_directory: Path,
    audit_cycle: int,
    expected_task_id: str,
    check_id: str,
    requirement_id: str,
    check_spec: CandidateCheckSpec,
) -> PhaseBAddedCheckDocument:
    """Persist one Controller-reserved Phase B-added Check identity.

    This API is for durable transaction reconciliation.

    The Check ID is not allocated here. It must already have been frozen in a
    durable transaction intent, and it must equal the exact next contiguous
    Check identity after the Phase A plan and existing Phase B-added Checks.

    The surrounding task-level Controller lock must remain held from durable
    reservation through this persistence call.
    """
    context = load_audit_context(
        task_directory=task_directory,
        audit_cycle=audit_cycle,
    )

    plan = load_audit_plan(
        task_directory=task_directory,
        audit_cycle=audit_cycle,
        expected_task_id=(
            expected_task_id
        ),
    )

    requirements = (
        parse_frozen_requirement_revision(
            task_directory=task_directory,
            requirement_revision_id=(
                context
                .requirement_revision_id
            ),
        )
    )

    requirement = requirements.get(
        requirement_id
    )

    if requirement is None:
        raise PhaseBCheckValidationError(
            "unknown Requirement ID for "
            "Phase B-added Check: "
            f"{requirement_id}"
        )

    issues = (
        validate_check_spec_against_requirement(
            requirement_id=(
                requirement_id
            ),
            check_number=1,
            check=check_spec,
            requirement=requirement,
        )
    )

    if issues:
        raise PhaseBCheckValidationError(
            "Phase B-added Check clause "
            "validation failed",
            issues=issues,
        )

    existing = (
        list_phase_b_added_checks(
            task_directory=(
                task_directory
            ),
            audit_cycle=audit_cycle,
            expected_task_id=(
                expected_task_id
            ),
        )
    )

    next_number = (
        len(
            _phase_a_check_ids(
                plan
            )
        )
        + len(
            existing
        )
        + 1
    )

    if next_number > 999999:
        raise PhaseBCheckRegistryError(
            "Check ID space exhausted"
        )

    expected_check_id = (
        f"CHK-{next_number:06d}"
    )

    if (
        check_id
        != expected_check_id
    ):
        raise PhaseBCheckConflictError(
            "reserved check_id must be "
            "the exact next contiguous "
            "Phase B Check identity: "
            f"expected {expected_check_id}, "
            f"got {check_id}"
        )

    try:
        document = (
            PhaseBAddedCheckDocument(
                schema_version=(
                    SCHEMA_VERSION
                ),
                task_id=plan.task_id,
                audit_cycle=audit_cycle,
                requirement_revision_id=(
                    context
                    .requirement_revision_id
                ),
                project_snapshot_id=(
                    context
                    .project_snapshot_id
                ),
                check_id=check_id,
                requirement_id=(
                    requirement_id
                ),
                origin="phase_b_added",
                check_spec=check_spec,
            )
        )
    except ValidationError as exc:
        raise PhaseBCheckSchemaError(
            str(
                exc
            )
        ) from exc

    _validate_document_context(
        task_directory=task_directory,
        expected_task_id=(
            expected_task_id
        ),
        document=document,
    )

    target = (
        phase_b_added_check_path(
            task_directory,
            audit_cycle=(
                audit_cycle
            ),
            check_id=check_id,
        )
    )

    if target.exists():
        raise PhaseBCheckConflictError(
            "Phase B-added Check registration "
            "is immutable and already exists: "
            f"{target}"
        )

    atomic_write_json(
        target,
        document.model_dump(
            mode="json"
        ),
    )

    return document
