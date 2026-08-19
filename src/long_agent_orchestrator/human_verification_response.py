"""Durable explicit human response to one Human Verification Request.

The response is the durable human-authored intent for final Requirement
verification.

It is bound to the exact HVRQ identity. Human Verification is incremental:
one submission may decide any non-empty subset of the requested Requirements,
and later submissions may decide further Requirements for the same HVRQ.

The response document therefore holds the cumulative decided subset:

    verified
        The human verified the Requirement's human side.
    rejected
        The human found the Requirement's human side unsatisfied.
    deferred
        The human explicitly declined a pass/fail judgment for now.
        It never creates Evidence, never mutates Requirement State, and
        never satisfies the Verified Gate by itself.

History is preserved through an append-only submission ledger:

    audit/cycle-NNN/human-verification/submissions/submission-000001.json
    ...

Each ledger file records exactly one human submission. response.json is the
materialized cumulative view and only ever grows by adding new Requirement
decisions; an already-decided Requirement can never be silently rewritten.

This layer does not create Evidence or mutate Requirement State.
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
    "deferred",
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


class HumanVerificationSubmissionDocument(
    BaseModel
):
    """One immutable incremental human submission for one HVRQ."""

    model_config = ConfigDict(
        extra="forbid",
        frozen=True,
    )

    schema_version: int = SCHEMA_VERSION

    submission_seq: int = Field(
        ge=1,
    )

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

    submitted_at: str = Field(
        min_length=1,
    )

    @model_validator(
        mode="after",
    )
    def _validate_document(
        self,
    ) -> HumanVerificationSubmissionDocument:
        if (
            self.schema_version
            != SCHEMA_VERSION
        ):
            raise ValueError(
                "schema_version must be "
                f"{SCHEMA_VERSION}"
            )

        if (
            self.submission_id
            != (
                "HVSB-"
                f"{self.submission_seq:06d}"
            )
        ):
            raise ValueError(
                "submission identity must "
                "be deterministically "
                "bound to submission_seq: "
                f"{self.submission_id}"
            )

        try:
            submitted = (
                datetime.fromisoformat(
                    self.submitted_at
                )
            )
        except ValueError as exc:
            raise ValueError(
                "submitted_at must be a "
                "valid ISO-8601 datetime"
            ) from exc

        if submitted.tzinfo is None:
            raise ValueError(
                "submitted_at must include "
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

    @property
    def submission_id(
        self,
    ) -> str:
        return (
            "HVSB-"
            f"{self.submission_seq:06d}"
        )


def human_verification_submissions_directory(
    task_directory: Path,
    *,
    audit_cycle: int,
) -> Path:
    """Return the append-only submission ledger directory."""

    return (
        human_verification_response_path(
            task_directory,
            audit_cycle=(
                audit_cycle
            ),
        ).parent
        / "submissions"
    )


def human_verification_submission_path(
    task_directory: Path,
    *,
    audit_cycle: int,
    submission_seq: int,
) -> Path:
    """Return one immutable submission ledger file path."""

    return (
        human_verification_submissions_directory(
            task_directory,
            audit_cycle=(
                audit_cycle
            ),
        )
        / (
            "submission-"
            f"{submission_seq:06d}"
            ".json"
        )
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

    expected_ids = {
        item.requirement_id
        for item in (
            request.requirements
        )
    }

    actual_ids = {
        item.requirement_id
        for item in (
            document.responses
        )
    }

    unknown_ids = (
        actual_ids
        - expected_ids
    )

    if unknown_ids:
        raise (
            HumanVerificationResponseContextError(
                "Human Verification Response "
                "must contain only "
                "Requirements requested by "
                "HVRQ; unknown: "
                + ", ".join(
                    sorted(
                        unknown_ids
                    )
                )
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


def load_human_verification_submissions(
    *,
    task_directory: Path,
    audit_cycle: int,
    expected_task_id: str,
) -> tuple[
    HumanVerificationSubmissionDocument,
    ...,
]:
    """Load the append-only submission ledger for one HVRQ.

    Ledger files must be densely numbered from 1: a gap means history was
    deleted and fails closed. The same Requirement decided twice across
    submissions must carry the identical decision.
    """

    directory = (
        human_verification_submissions_directory(
            task_directory,
            audit_cycle=(
                audit_cycle
            ),
        )
    )

    if not directory.is_dir():
        return ()

    candidates: list[
        tuple[int, Path]
    ] = []

    for path in directory.iterdir():
        if not path.is_file():
            continue

        match = re.fullmatch(
            (
                r"submission-"
                r"(?P<seq>[0-9]{6})"
                r"\.json"
            ),
            path.name,
        )

        if match is None:
            continue

        candidates.append(
            (
                int(
                    match.group(
                        "seq"
                    )
                ),
                path,
            )
        )

    documents: list[
        HumanVerificationSubmissionDocument
    ] = []

    for expected_seq, path in sorted(
        candidates
    ):
        if (
            expected_seq
            != len(documents) + 1
        ):
            raise (
                HumanVerificationResponseSchemaError(
                    "Human Verification "
                    "submission ledger is not "
                    "densely numbered at "
                    f"{path.name}"
                )
            )

        try:
            payload = (
                load_json_object(
                    path
                )
            )
        except RuntimeJsonError as exc:
            raise (
                HumanVerificationResponseSchemaError(
                    str(exc)
                )
            ) from exc

        try:
            document = (
                HumanVerificationSubmissionDocument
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

        if (
            document.submission_seq
            != expected_seq
            or document.audit_cycle
            != audit_cycle
            or document.task_id
            != expected_task_id
        ):
            raise (
                HumanVerificationResponseContextError(
                    "Human Verification "
                    "submission identity does "
                    "not match its storage "
                    f"slot: {path.name}"
                )
            )

        documents.append(
            document
        )

    return tuple(
        documents
    )


def _identity(
    document: (
        HumanVerificationResponseDocument
        | HumanVerificationSubmissionDocument
    ),
) -> tuple[
    str,
    str,
    int,
    str,
    str,
]:
    return (
        document.request_id,
        document.task_id,
        document.audit_cycle,
        document.requirement_revision_id,
        document.project_snapshot_id,
    )


def merged_submission_entries(
    submissions: tuple[
        HumanVerificationSubmissionDocument,
        ...,
    ],
) -> tuple[
    HumanVerificationResponseEntry,
    ...,
]:
    """Merge ledger decisions into the cumulative decided subset."""

    merged: dict[
        str,
        HumanVerificationResponseEntry,
    ] = {}

    for submission in submissions:
        for entry in (
            submission.responses
        ):
            prior = (
                merged.get(
                    entry
                    .requirement_id
                )
            )

            if (
                prior is not None
                and prior != entry
            ):
                raise (
                    HumanVerificationResponseConflictError(
                        "Human Verification "
                        "submission ledger "
                        "records conflicting "
                        "decisions for "
                        f"{entry.requirement_id}"
                    )
                )

            merged[
                entry.requirement_id
            ] = entry

    return tuple(
        merged[requirement_id]
        for requirement_id in sorted(
            merged
        )
    )


def _append_submission(
    *,
    task_directory: Path,
    document: HumanVerificationResponseDocument,
) -> None:
    """Append one immutable ledger file recording this submission."""

    directory = (
        human_verification_submissions_directory(
            task_directory,
            audit_cycle=(
                document.audit_cycle
            ),
        )
    )

    if not directory.is_dir():
        if not (
            directory
            .parent
            .is_dir()
        ):
            raise (
                HumanVerificationResponseContextError(
                    "Human Verification "
                    "Request directory "
                    "does not exist"
                )
            )

        directory.mkdir(
            parents=False,
            exist_ok=False,
        )

    existing = (
        load_human_verification_submissions(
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

    submission = (
        HumanVerificationSubmissionDocument(
            schema_version=(
                SCHEMA_VERSION
            ),
            submission_seq=(
                len(existing) + 1
            ),
            request_id=(
                document.request_id
            ),
            task_id=(
                document.task_id
            ),
            audit_cycle=(
                document.audit_cycle
            ),
            requirement_revision_id=(
                document
                .requirement_revision_id
            ),
            project_snapshot_id=(
                document
                .project_snapshot_id
            ),
            responses=(
                document.responses
            ),
            submitted_at=(
                document.created_at
            ),
        )
    )

    target = (
        human_verification_submission_path(
            task_directory,
            audit_cycle=(
                document.audit_cycle
            ),
            submission_seq=(
                submission
                .submission_seq
            ),
        )
    )

    if target.exists():
        raise (
            HumanVerificationResponseConflictError(
                "Human Verification "
                "submission ledger slot "
                f"already exists: "
                f"{target.name}"
            )
        )

    atomic_write_json(
        target,
        submission.model_dump(
            mode="json"
        ),
    )


def reconcile_human_verification_response(
    *,
    task_directory: Path,
    audit_cycle: int,
    expected_task_id: str,
) -> (
    HumanVerificationResponseDocument
    | None
):
    """Repair response.json from the append-only ledger when needed.

    The ledger is written before response.json, so a crash between the two
    writes can leave response.json behind the authoritative ledger history.
    This helper re-materializes the cumulative response from the ledger.

    When no ledger exists, a legacy one-shot response.json remains the
    authority exactly as before.
    """

    submissions = (
        load_human_verification_submissions(
            task_directory=(
                task_directory
            ),
            audit_cycle=(
                audit_cycle
            ),
            expected_task_id=(
                expected_task_id
            ),
        )
    )

    target = (
        human_verification_response_path(
            task_directory,
            audit_cycle=(
                audit_cycle
            ),
        )
    )

    if not submissions:
        if target.is_file():
            return (
                load_human_verification_response(
                    task_directory=(
                        task_directory
                    ),
                    audit_cycle=(
                        audit_cycle
                    ),
                    expected_task_id=(
                        expected_task_id
                    ),
                )
            )

        return None

    merged = (
        merged_submission_entries(
            submissions
        )
    )

    ledger_identity = (
        _identity(
            submissions[0]
        )
    )

    existing: (
        HumanVerificationResponseDocument
        | None
    ) = None

    if target.is_file():
        existing = (
            load_human_verification_response(
                task_directory=(
                    task_directory
                ),
                audit_cycle=(
                    audit_cycle
                ),
                expected_task_id=(
                    expected_task_id
                ),
            )
        )

        if (
            _identity(
                existing
            )
            != ledger_identity
        ):
            raise (
                HumanVerificationResponseConflictError(
                    "response.json identity "
                    "does not match the "
                    "submission ledger"
                )
            )

        merged_by_id = {
            item.requirement_id: item
            for item in merged
        }

        for entry in (
            existing.responses
        ):
            ledger_entry = (
                merged_by_id.get(
                    entry
                    .requirement_id
                )
            )

            if (
                ledger_entry
                != entry
            ):
                raise (
                    HumanVerificationResponseConflictError(
                        "response.json decision "
                        "is not backed by the "
                        "submission ledger: "
                        f"{entry.requirement_id}"
                    )
                )

        if (
            existing.responses
            == merged
        ):
            return existing

    reconciled = (
        HumanVerificationResponseDocument(
            schema_version=(
                SCHEMA_VERSION
            ),
            request_id=(
                ledger_identity[0]
            ),
            task_id=(
                ledger_identity[1]
            ),
            audit_cycle=(
                ledger_identity[2]
            ),
            requirement_revision_id=(
                ledger_identity[3]
            ),
            project_snapshot_id=(
                ledger_identity[4]
            ),
            responses=merged,
            created_at=(
                existing.created_at
                if existing
                is not None
                else (
                    submissions[0]
                    .submitted_at
                )
            ),
        )
    )

    _validate_against_request(
        task_directory=(
            task_directory
        ),
        document=(
            reconciled
        ),
    )

    atomic_write_json(
        target,
        reconciled.model_dump(
            mode="json"
        ),
    )

    return reconciled


def persist_human_verification_response(
    *,
    task_directory: Path,
    document: HumanVerificationResponseDocument,
) -> HumanVerificationResponseDocument:
    """Merge one human submission into the durable cumulative response.

    The submission is recorded in the append-only ledger first, then the
    cumulative response.json is re-materialized. Already-decided
    Requirements are never silently rewritten: identical repeats are
    idempotent, conflicting re-submissions fail closed.
    """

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

    submissions = (
        load_human_verification_submissions(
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

    cumulative: dict[
        str,
        HumanVerificationResponseEntry,
    ] = {
        entry.requirement_id: entry
        for entry in (
            merged_submission_entries(
                submissions
            )
        )
    }

    existing: (
        HumanVerificationResponseDocument
        | None
    ) = None

    if target.is_file():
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

        if (
            _identity(
                existing
            )
            != _identity(
                document
            )
        ):
            raise (
                HumanVerificationResponseConflictError(
                    "existing response.json "
                    "identity does not "
                    "match this submission"
                )
            )

        for entry in (
            existing.responses
        ):
            prior = (
                cumulative.get(
                    entry
                    .requirement_id
                )
            )

            if (
                prior is not None
                and prior != entry
            ):
                raise (
                    HumanVerificationResponseConflictError(
                        "response.json decision "
                        "is not backed by the "
                        "submission ledger: "
                        f"{entry.requirement_id}"
                    )
                )

            cumulative.setdefault(
                entry.requirement_id,
                entry,
            )

    new_entries = False

    for entry in (
        document.responses
    ):
        prior = (
            cumulative.get(
                entry.requirement_id
            )
        )

        if prior is None:
            cumulative[
                entry.requirement_id
            ] = entry

            new_entries = True

        elif prior != entry:
            raise (
                HumanVerificationResponseConflictError(
                    "Requirement already "
                    "has a recorded human "
                    "decision and cannot be "
                    "silently rewritten: "
                    f"{entry.requirement_id} "
                    f"is {prior.status}, "
                    f"submission says "
                    f"{entry.status}"
                )
            )

    merged_entries = tuple(
        cumulative[requirement_id]
        for requirement_id in sorted(
            cumulative
        )
    )

    created_at = (
        existing.created_at
        if existing
        is not None
        else (
            submissions[0]
            .submitted_at
            if submissions
            else (
                document.created_at
            )
        )
    )

    merged_document = (
        HumanVerificationResponseDocument(
            schema_version=(
                SCHEMA_VERSION
            ),
            request_id=(
                document.request_id
            ),
            task_id=(
                document.task_id
            ),
            audit_cycle=(
                document.audit_cycle
            ),
            requirement_revision_id=(
                document
                .requirement_revision_id
            ),
            project_snapshot_id=(
                document
                .project_snapshot_id
            ),
            responses=(
                merged_entries
            ),
            created_at=(
                created_at
            ),
        )
    )

    _validate_against_request(
        task_directory=(
            task_directory
        ),
        document=(
            merged_document
        ),
    )

    if new_entries:
        _append_submission(
            task_directory=(
                task_directory
            ),
            document=document,
        )

    if (
        existing is None
        or existing.responses
        != merged_entries
    ):
        atomic_write_json(
            target,
            merged_document
            .model_dump(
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

    if (
        persisted
        != merged_document
    ):
        raise (
            HumanVerificationResponseConflictError(
                "persisted response does "
                "not exactly match the "
                "merged submission"
            )
        )

    return persisted
