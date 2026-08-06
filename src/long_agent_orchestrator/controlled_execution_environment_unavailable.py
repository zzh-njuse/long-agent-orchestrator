"""Controller-owned records for environment-blocked controlled executions.

One immutable ``EXEC-NNNNNN.environment-unavailable.json`` documents that one
durably reserved controlled execution could not run because the verification
environment capability it required was mechanically unavailable.

These records exist so a Check that never ran is never misrepresented:

- no EXEC provenance is fabricated;
- no executed Check Result may reference the reservation;
- the reserved EXEC identity is consumed so it can never be reused;
- a durable Phase B transaction can still converge when the blocked Check
  belongs to a Requirement that does not block completion.

When the blocked Check belongs to a completion-required Requirement, no
record is created: the Controller escalates through
``verification_environment_unavailable`` instead.

This module never classifies failures from stderr text. Classification is
produced structurally by the verification-environment capability layer.
"""

from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path

from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    ValidationError,
    model_validator,
)

from long_agent_orchestrator.controlled_execution_provenance import (
    ControlledExecutionMethod,
    execution_provenance_directory,
    next_execution_id,
)
from long_agent_orchestrator.runtime_json import (
    RuntimeJsonError,
    atomic_write_json,
    load_json_object,
)
from long_agent_orchestrator.verification_environment_capabilities import (
    VerificationEnvironmentUnavailableClassification,
)

SCHEMA_VERSION = 1

_ENVIRONMENT_UNAVAILABLE_SUFFIX = (
    ".environment-unavailable.json"
)


class EnvironmentUnavailableRecordError(
    ValueError
):
    """Base error for environment-unavailable execution records."""


class EnvironmentUnavailableRecordSchemaError(
    EnvironmentUnavailableRecordError
):
    """Persisted record JSON violates its strict schema."""


class EnvironmentUnavailableRecordConflictError(
    EnvironmentUnavailableRecordError
):
    """Immutable record persistence would overwrite existing state."""


def _validate_timestamp(
    value: str,
    *,
    field_name: str,
) -> None:
    try:
        parsed = datetime.fromisoformat(value)
    except ValueError as exc:
        raise ValueError(
            f"{field_name} must be a valid ISO-8601 datetime"
        ) from exc

    if parsed.tzinfo is None:
        raise ValueError(
            f"{field_name} must include timezone information"
        )


class EnvironmentUnavailableExecutionDocument(
    BaseModel
):
    """Immutable fact that one reserved execution never ran.

    The identity fields mirror the EXEC provenance contract exactly, so a
    durable Phase B transaction can revalidate the reservation against the
    same frozen candidate payload.
    """

    model_config = ConfigDict(
        extra="forbid",
        frozen=True,
    )

    schema_version: int = SCHEMA_VERSION

    execution_id: str = Field(
        pattern=r"^EXEC-[0-9]{6}$",
    )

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

    requirement_id: str = Field(
        pattern=r"^[A-Za-z0-9][A-Za-z0-9._-]*$",
    )

    check_id: str = Field(
        pattern=r"^CHK-[0-9]{6}$",
    )

    candidate_digest: str = Field(
        pattern=r"^[0-9a-f]{64}$",
    )

    execution_request_index: int = Field(
        ge=1,
    )

    candidate_request: str = Field(
        min_length=1,
    )

    requested_method: ControlledExecutionMethod

    requested_argv: tuple[str, ...]

    classification: (
        VerificationEnvironmentUnavailableClassification
    )

    required_capability: str = Field(
        min_length=1,
    )

    missing_capability: str = Field(
        min_length=1,
    )

    environment_reason: str = Field(
        min_length=1,
    )

    environment_snapshot_digest: str | None = Field(
        default=None,
        pattern=r"^[0-9a-f]{64}$",
    )

    created_at: str = Field(
        min_length=1,
    )

    @model_validator(
        mode="after",
    )
    def _record_contract(
        self,
    ) -> EnvironmentUnavailableExecutionDocument:
        if self.schema_version != SCHEMA_VERSION:
            raise ValueError(
                f"schema_version must be {SCHEMA_VERSION}"
            )

        _validate_timestamp(
            self.created_at,
            field_name="created_at",
        )

        if not self.requested_argv:
            raise ValueError(
                "requested_argv must not be empty"
            )

        for index, argument in enumerate(
            self.requested_argv
        ):
            if not argument:
                raise ValueError(
                    f"requested_argv[{index}] must not "
                    "be empty"
                )

            if "\x00" in argument:
                raise ValueError(
                    f"requested_argv[{index}] contains "
                    "NUL"
                )

        return self


def environment_unavailable_execution_path(
    task_directory: Path,
    *,
    audit_cycle: int,
    execution_id: str,
) -> Path:
    """Return the exact path for one environment-unavailable record."""

    return (
        execution_provenance_directory(
            task_directory,
            audit_cycle,
        )
        / (
            execution_id
            + _ENVIRONMENT_UNAVAILABLE_SUFFIX
        )
    )


def persist_environment_unavailable_execution(
    *,
    task_directory: Path,
    document: EnvironmentUnavailableExecutionDocument,
) -> EnvironmentUnavailableExecutionDocument:
    """Persist one immutable environment-unavailable record.

    The supplied EXEC identity must be exactly the next task-global identity
    (the identity space is shared with EXEC provenance), so a blocked
    reservation can never be reused or skipped.
    """

    expected_execution_id = next_execution_id(
        task_directory
    )

    if document.execution_id != expected_execution_id:
        raise (
            EnvironmentUnavailableRecordConflictError(
                "execution_id must be "
                "the next task-global identity: "
                f"expected {expected_execution_id}, "
                f"got {document.execution_id}"
            )
        )

    path = environment_unavailable_execution_path(
        task_directory,
        audit_cycle=(document.audit_cycle),
        execution_id=(document.execution_id),
    )

    if path.exists():
        raise (
            EnvironmentUnavailableRecordConflictError(
                "immutable environment-unavailable "
                f"record already exists: {path}"
            )
        )

    path.parent.mkdir(
        parents=True,
        exist_ok=True,
    )

    atomic_write_json(
        path,
        document.model_dump(mode="json"),
    )

    return document


def load_environment_unavailable_execution(
    *,
    task_directory: Path,
    audit_cycle: int,
    execution_id: str,
) -> EnvironmentUnavailableExecutionDocument | None:
    """Strictly load one record, or None when it does not exist."""

    path = environment_unavailable_execution_path(
        task_directory,
        audit_cycle=audit_cycle,
        execution_id=execution_id,
    )

    if not path.exists():
        return None

    try:
        payload = load_json_object(path)
    except RuntimeJsonError as exc:
        raise (
            EnvironmentUnavailableRecordSchemaError(
                "unable to load environment-unavailable "
                f"record: {path}"
            )
        ) from exc

    try:
        document = (
            EnvironmentUnavailableExecutionDocument
            .model_validate(payload)
        )
    except ValidationError as exc:
        raise (
            EnvironmentUnavailableRecordSchemaError(
                "invalid environment-unavailable "
                f"record schema: {path}"
            )
        ) from exc

    if document.execution_id != execution_id:
        raise (
            EnvironmentUnavailableRecordSchemaError(
                "environment-unavailable record "
                "execution_id does not match filename"
            )
        )

    if document.audit_cycle != audit_cycle:
        raise (
            EnvironmentUnavailableRecordSchemaError(
                "environment-unavailable record "
                "audit_cycle does not match storage "
                "path"
            )
        )

    return document


def create_reserved_environment_unavailable_execution(
    *,
    task_directory: Path,
    execution_id: str,
    task_id: str,
    audit_cycle: int,
    requirement_revision_id: str,
    project_snapshot_id: str,
    requirement_id: str,
    check_id: str,
    candidate_digest: str,
    execution_request_index: int,
    candidate_request: str,
    requested_method: ControlledExecutionMethod,
    requested_argv: tuple[str, ...],
    classification: (
        VerificationEnvironmentUnavailableClassification
    ),
    required_capability: str,
    missing_capability: str,
    environment_reason: str,
    environment_snapshot_digest: str | None,
    created_at: str | None = None,
) -> EnvironmentUnavailableExecutionDocument:
    """Build and persist one record for one blocked EXEC reservation."""

    document = (
        EnvironmentUnavailableExecutionDocument(
            execution_id=execution_id,
            task_id=task_id,
            audit_cycle=audit_cycle,
            requirement_revision_id=(
                requirement_revision_id
            ),
            project_snapshot_id=(
                project_snapshot_id
            ),
            requirement_id=requirement_id,
            check_id=check_id,
            candidate_digest=candidate_digest,
            execution_request_index=(
                execution_request_index
            ),
            candidate_request=candidate_request,
            requested_method=requested_method,
            requested_argv=requested_argv,
            classification=classification,
            required_capability=required_capability,
            missing_capability=missing_capability,
            environment_reason=environment_reason,
            environment_snapshot_digest=(
                environment_snapshot_digest
            ),
            created_at=(
                created_at
                if created_at is not None
                else datetime.now(UTC).isoformat()
            ),
        )
    )

    return persist_environment_unavailable_execution(
        task_directory=task_directory,
        document=document,
    )
