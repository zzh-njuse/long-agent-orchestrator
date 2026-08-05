"""Immutable explicit response to one Human Verification Request.

The response is the durable human-authored intent for final Requirement
verification.

It is bound to the exact HVRQ identity and must contain exactly one explicit
verified/rejected decision for every Requirement in the request.

This layer does not create Evidence or mutate Requirement State.
"""

from __future__ import annotations

from datetime import datetime
from pathlib import Path
from typing import Literal

from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    ValidationError,
    field_validator,
    model_validator,
)

from long_agent_orchestrator.human_verification_request import (
    load_human_verification_request,
)
from long_agent_orchestrator.runtime_json import (
    RuntimeJsonError,
    atomic_write_json,
    load_json_object,
)

SCHEMA_VERSION = 1

HumanVerificationResponseStatus = Literal[
    "verified",
    "rejected",
]


class HumanVerificationResponseError(
    RuntimeError
):
    """Base Human Verification Response error."""


class HumanVerificationResponseSchemaError(
    HumanVerificationResponseError
):
    """Response JSON violates the strict schema."""


class HumanVerificationResponseContextError(
    HumanVerificationResponseError
):
    """Response does not match its immutable request."""


class HumanVerificationResponseConflictError(
    HumanVerificationResponseError
):
    """An immutable response already exists with different content."""


class HumanVerificationResponseEntry(
    BaseModel
):
    """One explicit human verdict for one Requirement."""

    model_config = ConfigDict(
        extra="forbid",
        frozen=True,
    )

    requirement_id: str = Field(
        pattern=(
            r"^[A-Za-z0-9]"
            r"[A-Za-z0-9._-]*$"
        ),
    )

    status: HumanVerificationResponseStatus

    summary: str = Field(
        min_length=1,
    )

    artifacts: tuple[
        str,
        ...
    ] = ()

    @field_validator(
        "summary",
    )
    @classmethod
    def _summary_nonblank(
        cls,
        value: str,
    ) -> str:
        normalized = value.strip()

        if not normalized:
            raise ValueError(
                "summary must not be blank"
            )

        return normalized

    @field_validator(
        "artifacts",
    )
    @classmethod
    def _artifacts_valid(
        cls,
        value: tuple[str, ...],
    ) -> tuple[str, ...]:
        normalized = tuple(
            item.strip()
            for item in value
        )

        if any(
            not item
            for item in normalized
        ):
            raise ValueError(
                "artifacts must not contain blank values"
            )

        if (
            len(normalized)
            != len(set(normalized))
        ):
            raise ValueError(
                "artifacts must not contain duplicates"
            )

        return normalized


class HumanVerificationResponseDocument(
    BaseModel
):
    """Strict immutable response bound to one HVRQ."""

    model_config = ConfigDict(
        extra="forbid",
        frozen=True,
    )

    schema_version: int = SCHEMA_VERSION

    request_id: str = Field(
        pattern=r"^HVRQ-[0-9]{6}$",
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

    responses: tuple[
        HumanVerificationResponseEntry,
        ...
    ] = Field(
        min_length=1,
    )

    created_at: str = Field(
        min_length=1,
    )

    @model_validator(
        mode="after",
    )
    def _validate_document(
        self,
    ) -> HumanVerificationResponseDocument:
        if (
            self.schema_version
            != SCHEMA_VERSION
        ):
            raise ValueError(
                "schema_version must be "
                f"{SCHEMA_VERSION}"
            )

        try:
            created = datetime.fromisoformat(
                self.created_at
            )
        except ValueError as exc:
            raise ValueError(
                "created_at must be a valid "
                "ISO-8601 datetime"
            ) from exc

        if created.tzinfo is None:
            raise ValueError(
                "created_at must include "
                "timezone information"
            )

        requirement_ids = tuple(
            item.requirement_id
            for item in self.responses
        )

        if (
            requirement_ids
            != tuple(
                sorted(
                    requirement_ids
                )
            )
        ):
            raise ValueError(
                "responses must be sorted "
                "by Requirement ID"
            )

        if (
            len(requirement_ids)
            != len(
                set(requirement_ids)
            )
        ):
            raise ValueError(
                "responses must not contain "
                "duplicate Requirements"
            )

        return self


def human_verification_response_path(
    task_directory: Path,
    *,
    audit_cycle: int,
) -> Path:
    """Return response.json for one Human Verification Request."""

    return (
        task_directory
        / "audit"
        / f"cycle-{audit_cycle:03d}"
        / "human-verification"
        / "response.json"
    )


def _load_document(
    path: Path,
) -> HumanVerificationResponseDocument:
    try:
        payload = load_json_object(
            path
        )
    except RuntimeJsonError as exc:
        raise (
            HumanVerificationResponseSchemaError(
                str(exc)
            )
        ) from exc

    try:
        return (
            HumanVerificationResponseDocument
            .model_validate(
                payload
            )
        )
    except ValidationError as exc:
        raise (
            HumanVerificationResponseSchemaError(
                str(exc)
            )
        ) from exc


def _validate_against_request(
    *,
    task_directory: Path,
    document: HumanVerificationResponseDocument,
) -> None:
    request = (
        load_human_verification_request(
            task_directory=(
                task_directory
            ),
            audit_cycle=(
                document.audit_cycle
            ),
            expected_task_id=(
                document.task_id
            ),
        )
    )

    expected_identity = (
        request.request_id,
        request.task_id,
        request.audit_cycle,
        request.requirement_revision_id,
        request.project_snapshot_id,
    )

    actual_identity = (
        document.request_id,
        document.task_id,
        document.audit_cycle,
        document.requirement_revision_id,
        document.project_snapshot_id,
    )

    if (
        actual_identity
        != expected_identity
    ):
        raise (
            HumanVerificationResponseContextError(
                "Human Verification Response "
                "identity does not exactly "
                "match immutable request"
            )
        )

    expected_ids = tuple(
        item.requirement_id
        for item in (
            request.requirements
        )
    )

    actual_ids = tuple(
        item.requirement_id
        for item in (
            document.responses
        )
    )

    if (
        actual_ids
        != expected_ids
    ):
        raise (
            HumanVerificationResponseContextError(
                "Human Verification Response "
                "must contain exactly the "
                "Requirements requested by HVRQ"
            )
        )


def load_human_verification_response(
    *,
    task_directory: Path,
    audit_cycle: int,
    expected_task_id: str,
) -> HumanVerificationResponseDocument:
    """Load and revalidate one immutable human response."""

    document = _load_document(
        human_verification_response_path(
            task_directory,
            audit_cycle=(
                audit_cycle
            ),
        )
    )

    if (
        document.audit_cycle
        != audit_cycle
    ):
        raise (
            HumanVerificationResponseContextError(
                "response audit_cycle does "
                "not match storage cycle"
            )
        )

    if (
        document.task_id
        != expected_task_id
    ):
        raise (
            HumanVerificationResponseContextError(
                "response task_id does not "
                "match expected task"
            )
        )

    _validate_against_request(
        task_directory=task_directory,
        document=document,
    )

    return document


def persist_human_verification_response(
    *,
    task_directory: Path,
    document: HumanVerificationResponseDocument,
) -> HumanVerificationResponseDocument:
    """Persist or idempotently reuse one exact immutable response."""

    _validate_against_request(
        task_directory=task_directory,
        document=document,
    )

    target = (
        human_verification_response_path(
            task_directory,
            audit_cycle=(
                document.audit_cycle
            ),
        )
    )

    if target.exists():
        existing = (
            load_human_verification_response(
                task_directory=(
                    task_directory
                ),
                audit_cycle=(
                    document.audit_cycle
                ),
                expected_task_id=(
                    document.task_id
                ),
            )
        )

        if existing != document:
            raise (
                HumanVerificationResponseConflictError(
                    "immutable Human Verification "
                    "Response conflicts with "
                    "existing response.json"
                )
            )

        return existing

    if not target.parent.is_dir():
        raise (
            HumanVerificationResponseContextError(
                "Human Verification Request "
                "directory does not exist"
            )
        )

    atomic_write_json(
        target,
        document.model_dump(
            mode="json"
        ),
    )

    persisted = (
        load_human_verification_response(
            task_directory=(
                task_directory
            ),
            audit_cycle=(
                document.audit_cycle
            ),
            expected_task_id=(
                document.task_id
            ),
        )
    )

    if persisted != document:
        raise (
            HumanVerificationResponseConflictError(
                "persisted response does not "
                "exactly match source document"
            )
        )

    return persisted
