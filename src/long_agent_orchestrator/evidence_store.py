"""Controller-owned immutable Evidence JSON persistence.

Evidence records are task-runtime artifacts produced during development,
verification, auditing, or human verification.

This module owns:

- strict Evidence schema validation;
- task-global EVID-* allocation;
- audit-cycle storage paths;
- immutable persistence;
- strict load/list operations.

It does not decide whether Evidence is sufficient to verify a Requirement.
That semantic and gate logic belongs to later Task Auditor / Controller layers.
"""

from __future__ import annotations

import re
from datetime import datetime
from pathlib import Path
from typing import Literal

from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    JsonValue,
    ValidationError,
    model_validator,
)

from long_agent_orchestrator.runtime_json import (
    RuntimeJsonError,
    atomic_write_json,
    load_json_object,
)

SCHEMA_VERSION = 1

EvidenceProducer = Literal[
    "development_agent",
    "external_verifier",
    "task_auditor",
    "human",
]

EvidenceType = Literal[
    "static_inspection",
    "test_execution",
    "runtime_interaction",
    "measurement",
    "human_observation",
]

EvidenceResult = Literal[
    "supports",
    "contradicts",
    "inconclusive",
    "execution_error",
]

_EVIDENCE_ID_RE = re.compile(
    r"^EVID-(?P<number>[0-9]{6})$"
)

_CYCLE_DIR_RE = re.compile(
    r"^cycle-(?P<number>[0-9]{3,})$"
)

_REQUIREMENT_ID_PATTERN = (
    r"^[A-Za-z0-9][A-Za-z0-9._-]*$"
)


class EvidenceStoreError(ValueError):
    """Base error for Evidence persistence."""


class EvidenceSchemaError(EvidenceStoreError):
    """Evidence JSON does not satisfy the strict schema."""


class EvidenceConflictError(EvidenceStoreError):
    """Immutable Evidence persistence would overwrite existing state."""


class EvidenceStoreIntegrityError(EvidenceStoreError):
    """Persisted Evidence layout contains conflicting identities."""


class EvidenceDocument(BaseModel):
    """Strict immutable Evidence document."""

    model_config = ConfigDict(extra="forbid")

    schema_version: int = SCHEMA_VERSION

    evidence_id: str = Field(
        pattern=r"^EVID-[0-9]{6}$",
    )

    audit_cycle: int = Field(
        ge=1,
    )

    requirement_id: str = Field(
        pattern=_REQUIREMENT_ID_PATTERN,
    )

    requirement_revision_id: str = Field(
        pattern=r"^REQREV-[0-9]{6}$",
    )

    project_snapshot_id: str = Field(
        pattern=r"^SNAP-[0-9]{6}$",
    )

    source_execution_id: str | None = Field(
        default=None,
        pattern=r"^EXEC-[0-9]{6}$",
    )

    producer: EvidenceProducer
    type: EvidenceType
    result: EvidenceResult

    created_at: str = Field(
        min_length=1,
    )

    summary: str = Field(
        min_length=1,
    )

    details: dict[str, JsonValue] = Field(
        default_factory=dict,
    )

    artifacts: list[str] = Field(
        default_factory=list,
    )

    @model_validator(mode="after")
    def _validate_document(
        self,
    ) -> EvidenceDocument:
        if self.schema_version != SCHEMA_VERSION:
            raise ValueError(
                f"schema_version must be {SCHEMA_VERSION}"
            )

        try:
            created = datetime.fromisoformat(
                self.created_at
            )
        except ValueError as exc:
            raise ValueError(
                "created_at must be a valid ISO-8601 datetime"
            ) from exc

        if created.tzinfo is None:
            raise ValueError(
                "created_at must include timezone information"
            )

        if not self.summary.strip():
            raise ValueError(
                "summary must not be blank"
            )

        normalized_artifacts: list[str] = []

        for artifact in self.artifacts:
            if not artifact.strip():
                raise ValueError(
                    "artifacts must not contain blank values"
                )

            normalized_artifacts.append(
                artifact
            )

        if (
            len(normalized_artifacts)
            != len(set(normalized_artifacts))
        ):
            raise ValueError(
                "artifacts must not contain duplicates"
            )

        return self


def audit_root(
    task_directory: Path,
) -> Path:
    """Return the task-local audit runtime root."""

    return (
        task_directory
        / "audit"
    )


def audit_cycle_directory(
    task_directory: Path,
    audit_cycle: int,
) -> Path:
    """Return one audit-cycle directory."""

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


def evidence_directory(
    task_directory: Path,
    audit_cycle: int,
) -> Path:
    """Return one audit-cycle Evidence directory."""

    return (
        audit_cycle_directory(
            task_directory,
            audit_cycle,
        )
        / "evidence"
    )


def evidence_path(
    task_directory: Path,
    *,
    audit_cycle: int,
    evidence_id: str,
) -> Path:
    """Return the exact path for one Evidence document."""

    if _EVIDENCE_ID_RE.fullmatch(
        evidence_id
    ) is None:
        raise ValueError(
            "evidence_id must use EVID-000001 format"
        )

    return (
        evidence_directory(
            task_directory,
            audit_cycle,
        )
        / f"{evidence_id}.json"
    )


def _persisted_evidence_numbers(
    task_directory: Path,
) -> list[int]:
    """Return existing task-global Evidence numbers.

    Duplicate EVID identities across audit cycles are treated as corrupted
    runtime state rather than silently tolerated.
    """

    root = audit_root(
        task_directory
    )

    if not root.exists():
        return []

    identities: dict[
        str,
        Path,
    ] = {}

    numbers: list[int] = []

    for cycle_directory in root.iterdir():
        if not cycle_directory.is_dir():
            continue

        if _CYCLE_DIR_RE.fullmatch(
            cycle_directory.name
        ) is None:
            continue

        directory = (
            cycle_directory
            / "evidence"
        )

        if not directory.is_dir():
            continue

        for candidate in directory.iterdir():
            if not candidate.is_file():
                continue

            match = re.fullmatch(
                r"(?P<id>EVID-(?P<number>[0-9]{6}))\.json",
                candidate.name,
            )

            if match is None:
                continue

            evidence_id = match.group("id")

            existing = identities.get(
                evidence_id
            )

            if existing is not None:
                raise EvidenceStoreIntegrityError(
                    "duplicate persisted evidence_id "
                    f"{evidence_id}: "
                    f"{existing} and {candidate}"
                )

            identities[evidence_id] = (
                candidate
            )

            numbers.append(
                int(
                    match.group(
                        "number"
                    )
                )
            )

    return numbers


def _next_evidence_id(
    task_directory: Path,
) -> str:
    numbers = _persisted_evidence_numbers(
        task_directory
    )

    next_number = (
        max(numbers, default=0)
        + 1
    )

    if next_number > 999999:
        raise EvidenceStoreError(
            "Evidence ID space exhausted"
        )

    return (
        f"EVID-{next_number:06d}"
    )


def next_evidence_id(
    task_directory: Path,
) -> str:
    """Preview the next task-global Evidence identity without persisting it.

    The value is not reserved merely by calling this function.

    A caller that needs durable reservation must hold the task-level
    Controller lock and persist its transaction intent before allowing any
    other Evidence creation.
    """
    return _next_evidence_id(
        task_directory
    )


def persist_evidence(
    *,
    task_directory: Path,
    audit_cycle: int,
    requirement_id: str,
    requirement_revision_id: str,
    project_snapshot_id: str,
    producer: EvidenceProducer,
    evidence_type: EvidenceType,
    result: EvidenceResult,
    created_at: str,
    summary: str,
    source_execution_id: str | None = None,
    details: dict[str, JsonValue] | None = None,
    artifacts: list[str] | tuple[str, ...] | None = None,
) -> EvidenceDocument:
    """Create and immutably persist one Controller-assigned Evidence record.

    Evidence IDs are monotonic across the entire task, not scoped to one audit
    cycle.

    The surrounding task-level Controller lock is expected to serialize
    concurrent Evidence creation.
    """

    evidence_id = _next_evidence_id(
        task_directory
    )

    try:
        document = EvidenceDocument(
            schema_version=SCHEMA_VERSION,
            evidence_id=evidence_id,
            audit_cycle=audit_cycle,
            requirement_id=requirement_id,
            requirement_revision_id=(
                requirement_revision_id
            ),
            project_snapshot_id=(
                project_snapshot_id
            ),
            source_execution_id=(
                source_execution_id
            ),
            producer=producer,
            type=evidence_type,
            result=result,
            created_at=created_at,
            summary=summary,
            details=(
                {}
                if details is None
                else details
            ),
            artifacts=(
                []
                if artifacts is None
                else list(artifacts)
            ),
        )
    except ValidationError as exc:
        raise EvidenceSchemaError(
            str(exc)
        ) from exc

    target = evidence_path(
        task_directory,
        audit_cycle=audit_cycle,
        evidence_id=evidence_id,
    )

    if target.exists():
        raise EvidenceConflictError(
            "Evidence is immutable and target "
            f"already exists: {target}"
        )

    atomic_write_json(
        target,
        document.model_dump(
            mode="json"
        ),
    )

    return document


def persist_reserved_evidence(
    *,
    task_directory: Path,
    audit_cycle: int,
    evidence_id: str,
    requirement_id: str,
    requirement_revision_id: str,
    project_snapshot_id: str,
    producer: EvidenceProducer,
    evidence_type: EvidenceType,
    result: EvidenceResult,
    created_at: str,
    summary: str,
    source_execution_id: str | None = None,
    details: dict[str, JsonValue] | None = None,
    artifacts: list[str] | tuple[str, ...] | None = None,
) -> EvidenceDocument:
    """Persist one Controller-reserved Evidence identity.

    This API is for durable transaction reconciliation.

    Unlike ``persist_evidence()``, it never chooses a new identity.

    The supplied identity must be exactly the next task-global Evidence ID.
    The surrounding task-level Controller lock must remain held from durable
    reservation through this persistence call.
    """
    expected_evidence_id = (
        _next_evidence_id(
            task_directory
        )
    )

    if (
        evidence_id
        != expected_evidence_id
    ):
        raise EvidenceConflictError(
            "reserved evidence_id must be "
            "the exact next task-global "
            "Evidence identity: "
            f"expected {expected_evidence_id}, "
            f"got {evidence_id}"
        )

    try:
        document = EvidenceDocument(
            schema_version=SCHEMA_VERSION,
            evidence_id=evidence_id,
            audit_cycle=audit_cycle,
            requirement_id=requirement_id,
            requirement_revision_id=(
                requirement_revision_id
            ),
            project_snapshot_id=(
                project_snapshot_id
            ),
            source_execution_id=(
                source_execution_id
            ),
            producer=producer,
            type=evidence_type,
            result=result,
            created_at=created_at,
            summary=summary,
            details=(
                {}
                if details is None
                else details
            ),
            artifacts=(
                []
                if artifacts is None
                else list(
                    artifacts
                )
            ),
        )
    except ValidationError as exc:
        raise EvidenceSchemaError(
            str(
                exc
            )
        ) from exc

    target = evidence_path(
        task_directory,
        audit_cycle=audit_cycle,
        evidence_id=evidence_id,
    )

    if target.exists():
        raise EvidenceConflictError(
            "Evidence is immutable and target "
            f"already exists: {target}"
        )

    atomic_write_json(
        target,
        document.model_dump(
            mode="json"
        ),
    )

    return document


def load_evidence(
    *,
    task_directory: Path,
    audit_cycle: int,
    evidence_id: str,
) -> EvidenceDocument:
    """Load and strictly validate one persisted Evidence document."""

    path = evidence_path(
        task_directory,
        audit_cycle=audit_cycle,
        evidence_id=evidence_id,
    )

    try:
        payload = load_json_object(
            path
        )
    except RuntimeJsonError as exc:
        raise EvidenceSchemaError(
            str(exc)
        ) from exc

    try:
        document = EvidenceDocument.model_validate(
            payload
        )
    except ValidationError as exc:
        raise EvidenceSchemaError(
            str(exc)
        ) from exc

    if document.evidence_id != evidence_id:
        raise EvidenceSchemaError(
            "Evidence document evidence_id does not "
            "match its requested identity"
        )

    if document.audit_cycle != audit_cycle:
        raise EvidenceSchemaError(
            "Evidence document audit_cycle does not "
            "match its storage cycle"
        )

    return document


def list_evidence(
    *,
    task_directory: Path,
    audit_cycle: int,
) -> tuple[EvidenceDocument, ...]:
    """Load all strict Evidence records in one audit cycle by Evidence ID."""

    directory = evidence_directory(
        task_directory,
        audit_cycle,
    )

    if not directory.exists():
        return ()

    candidates: list[
        tuple[int, str]
    ] = []

    for path in directory.iterdir():
        if not path.is_file():
            continue

        match = re.fullmatch(
            r"(?P<id>EVID-(?P<number>[0-9]{6}))\.json",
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
                match.group("id"),
            )
        )

    result: list[
        EvidenceDocument
    ] = []

    for _, evidence_id in sorted(
        candidates
    ):
        result.append(
            load_evidence(
                task_directory=task_directory,
                audit_cycle=audit_cycle,
                evidence_id=evidence_id,
            )
        )

    return tuple(result)
