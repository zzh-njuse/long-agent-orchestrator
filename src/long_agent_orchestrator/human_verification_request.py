"""Controller-owned immutable Human Requirement verification request.

This artifact bridges:

    TaskAuditRuntimeDecision(action="human_required")
        ->
    explicit final Human Requirement verification

It is deliberately separate from the existing Development-stage human-input
protocol.

A Human Verification Request is bound to one:

    Requirement Revision
    Project Snapshot
    Audit Cycle

Only Required manual/hybrid Requirements whose human side is still pending may
appear in the request.

This module does not:

- wait for human input;
- consume a human response;
- create Human Evidence;
- mutate Requirement State;
- enter the repair loop;
- grant TASK_COMPLETE.
"""

from __future__ import annotations

from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import Path
from typing import Literal

from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    ValidationError,
    model_validator,
)

from long_agent_orchestrator.audit_runtime import (
    audit_cycle_directory,
)
from long_agent_orchestrator.requirement_state import (
    RequirementStateDocument,
    RequirementStateSchemaError,
    load_requirement_state,
    required_pending_requirement_ids,
    requirement_state_matches_context,
)
from long_agent_orchestrator.runtime_json import (
    RuntimeJsonError,
    atomic_write_json,
    load_json_object,
)
from long_agent_orchestrator.task_audit_runtime_decision import (
    TaskAuditRuntimeDecision,
)

SCHEMA_VERSION = 1

HumanVerificationMode = Literal[
    "manual",
    "hybrid",
]

_HUMAN_VERIFICATION_DIRECTORY = (
    "human-verification"
)

_HUMAN_VERIFICATION_REQUEST_FILENAME = (
    "request.json"
)


class HumanVerificationRequestError(
    RuntimeError
):
    """Base Human Verification Request error."""


class HumanVerificationRequestContextError(
    HumanVerificationRequestError
):
    """Current Controller state cannot justify the request."""


class HumanVerificationRequestSchemaError(
    HumanVerificationRequestError
):
    """Persisted request does not satisfy the strict schema."""


class HumanVerificationRequestConflictError(
    HumanVerificationRequestError
):
    """An immutable request exists with incompatible content."""


class HumanVerificationRequirement(
    BaseModel
):
    """One Requirement awaiting explicit human acceptance or rejection."""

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

    verification: HumanVerificationMode


class HumanVerificationRequestDocument(
    BaseModel
):
    """Immutable request for final Human Requirement verification."""

    model_config = ConfigDict(
        extra="forbid",
        frozen=True,
    )

    schema_version: int = (
        SCHEMA_VERSION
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

    requirement_revision_id: str = (
        Field(
            pattern=(
                r"^REQREV-[0-9]{6}$"
            ),
        )
    )

    project_snapshot_id: str = Field(
        pattern=r"^SNAP-[0-9]{6}$",
    )

    requirements: tuple[
        HumanVerificationRequirement,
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
    ) -> HumanVerificationRequestDocument:
        if (
            self.schema_version
            != SCHEMA_VERSION
        ):
            raise ValueError(
                "schema_version must be "
                f"{SCHEMA_VERSION}"
            )

        expected_request_id = (
            f"HVRQ-{self.audit_cycle:06d}"
        )

        if (
            self.request_id
            != expected_request_id
        ):
            raise ValueError(
                "request_id must be "
                "deterministically bound to "
                "audit_cycle: expected "
                f"{expected_request_id}"
            )

        try:
            created = (
                datetime.fromisoformat(
                    self.created_at
                )
            )
        except ValueError as exc:
            raise ValueError(
                "created_at must be a "
                "valid ISO-8601 datetime"
            ) from exc

        if created.tzinfo is None:
            raise ValueError(
                "created_at must include "
                "timezone information"
            )

        requirement_ids = [
            item.requirement_id
            for item in (
                self.requirements
            )
        ]

        if (
            requirement_ids
            != sorted(
                requirement_ids
            )
        ):
            raise ValueError(
                "requirements must be "
                "sorted by Requirement ID"
            )

        if (
            len(requirement_ids)
            != len(
                set(
                    requirement_ids
                )
            )
        ):
            raise ValueError(
                "requirements must not "
                "contain duplicates"
            )

        return self


def human_verification_directory(
    task_directory: Path,
    *,
    audit_cycle: int,
) -> Path:
    """Return the Human Verification directory for one Audit Cycle."""

    return (
        audit_cycle_directory(
            task_directory,
            audit_cycle,
        )
        / _HUMAN_VERIFICATION_DIRECTORY
    )


def human_verification_request_path(
    task_directory: Path,
    *,
    audit_cycle: int,
) -> Path:
    """Return the immutable Human Verification Request path."""

    return (
        human_verification_directory(
            task_directory,
            audit_cycle=(
                audit_cycle
            ),
        )
        / _HUMAN_VERIFICATION_REQUEST_FILENAME
    )


def _load_document(
    path: Path,
) -> HumanVerificationRequestDocument:
    try:
        payload = load_json_object(
            path
        )
    except RuntimeJsonError as exc:
        raise (
            HumanVerificationRequestSchemaError(
                str(exc)
            )
        ) from exc

    try:
        return (
            HumanVerificationRequestDocument
            .model_validate(
                payload
            )
        )
    except ValidationError as exc:
        raise (
            HumanVerificationRequestSchemaError(
                str(exc)
            )
        ) from exc


def load_human_verification_request(
    *,
    task_directory: Path,
    audit_cycle: int,
    expected_task_id: str,
) -> HumanVerificationRequestDocument:
    """Load and identity-check one immutable Human Verification Request."""

    document = _load_document(
        human_verification_request_path(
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
            HumanVerificationRequestContextError(
                "Human Verification Request "
                "audit_cycle does not match "
                "its storage cycle"
            )
        )

    if (
        document.task_id
        != expected_task_id
    ):
        raise (
            HumanVerificationRequestContextError(
                "Human Verification Request "
                "task_id does not match "
                "expected task"
            )
        )

    return document


def _expected_requirements(
    *,
    state: RequirementStateDocument,
    decision: TaskAuditRuntimeDecision,
) -> tuple[
    HumanVerificationRequirement,
    ...
]:
    pending_ids = (
        required_pending_requirement_ids(
            state
        )
    )

    if (
        pending_ids
        != decision
        .pending_requirement_ids
    ):
        raise (
            HumanVerificationRequestContextError(
                "Task Audit runtime decision "
                "pending Requirements do not "
                "exactly match current "
                "Requirement State"
            )
        )

    requirements: list[
        HumanVerificationRequirement
    ] = []

    for requirement_id in (
        pending_ids
    ):
        entry = (
            state.requirements[
                requirement_id
            ]
        )

        if not entry.required:
            raise (
                HumanVerificationRequestContextError(
                    "Human Verification Request "
                    "cannot contain an optional "
                    f"Requirement: {requirement_id}"
                )
            )

        if (
            entry.human_status
            != "pending"
            or entry.final_status
            != "pending"
        ):
            raise (
                HumanVerificationRequestContextError(
                    "Human Verification Request "
                    "requires pending human and "
                    "final status: "
                    f"{requirement_id}"
                )
            )

        if (
            entry.verification
            == "manual"
        ):
            if (
                entry.automated_status
                != "not_required"
            ):
                raise (
                    HumanVerificationRequestContextError(
                        "manual Requirement must "
                        "use automated_status="
                        "not_required before Human "
                        "Verification: "
                        f"{requirement_id}"
                    )
                )

            verification: (
                HumanVerificationMode
            ) = "manual"

        elif (
            entry.verification
            == "hybrid"
        ):
            if (
                entry.automated_status
                != "verified"
            ):
                raise (
                    HumanVerificationRequestContextError(
                        "hybrid Requirement must "
                        "have automated_status="
                        "verified before Human "
                        "Verification: "
                        f"{requirement_id}"
                    )
                )

            verification = "hybrid"

        else:
            raise (
                HumanVerificationRequestContextError(
                    "only manual or hybrid "
                    "Requirements may enter "
                    "Human Verification: "
                    f"{requirement_id}"
                )
            )

        requirements.append(
            HumanVerificationRequirement(
                requirement_id=(
                    requirement_id
                ),
                verification=(
                    verification
                ),
            )
        )

    if not requirements:
        raise (
            HumanVerificationRequestContextError(
                "Human Verification Request "
                "requires at least one pending "
                "Required manual/hybrid Requirement"
            )
        )

    return tuple(
        requirements
    )


def _assert_existing_matches(
    *,
    existing: HumanVerificationRequestDocument,
    decision: TaskAuditRuntimeDecision,
    requirements: tuple[
        HumanVerificationRequirement,
        ...
    ],
) -> None:
    expected_request_id = (
        f"HVRQ-"
        f"{decision.audit_cycle:06d}"
    )

    if (
        existing.request_id
        != expected_request_id
        or existing.task_id
        != decision.task_id
        or existing.audit_cycle
        != decision.audit_cycle
        or existing
        .requirement_revision_id
        != decision
        .requirement_revision_id
        or existing
        .project_snapshot_id
        != decision
        .project_snapshot_id
        or existing.requirements
        != requirements
    ):
        raise (
            HumanVerificationRequestConflictError(
                "existing immutable Human "
                "Verification Request does not "
                "match current Task Audit "
                "runtime decision"
            )
        )


def create_human_verification_request(
    *,
    task_directory: Path,
    decision: TaskAuditRuntimeDecision,
    now_fn: Callable[
        [],
        str,
    ] | None = None,
) -> HumanVerificationRequestDocument:
    """Create or idempotently reuse one Human Verification Request."""

    if (
        decision.action
        != "human_required"
    ):
        raise (
            HumanVerificationRequestContextError(
                "Human Verification Request "
                "requires runtime action "
                "human_required"
            )
        )

    if (
        decision
        .blocking_requirement_ids
    ):
        raise (
            HumanVerificationRequestContextError(
                "Human Verification Request "
                "cannot be created while "
                "blocking Requirements remain"
            )
        )

    if not (
        decision
        .pending_requirement_ids
    ):
        raise (
            HumanVerificationRequestContextError(
                "human_required decision must "
                "contain pending Requirements"
            )
        )

    try:
        state = (
            load_requirement_state(
                task_directory=(
                    task_directory
                )
            )
        )
    except RequirementStateSchemaError as exc:
        raise (
            HumanVerificationRequestContextError(
                "cannot load current "
                f"Requirement State: {exc}"
            )
        ) from exc

    if not requirement_state_matches_context(
        state=state,
        requirement_revision_id=(
            decision
            .requirement_revision_id
        ),
        project_snapshot_id=(
            decision
            .project_snapshot_id
        ),
        audit_cycle=(
            decision.audit_cycle
        ),
    ):
        raise (
            HumanVerificationRequestContextError(
                "Requirement State does not "
                "match Task Audit runtime "
                "decision identity"
            )
        )

    requirements = (
        _expected_requirements(
            state=state,
            decision=decision,
        )
    )

    target = (
        human_verification_request_path(
            task_directory,
            audit_cycle=(
                decision.audit_cycle
            ),
        )
    )

    if target.exists():
        existing = (
            load_human_verification_request(
                task_directory=(
                    task_directory
                ),
                audit_cycle=(
                    decision.audit_cycle
                ),
                expected_task_id=(
                    decision.task_id
                ),
            )
        )

        _assert_existing_matches(
            existing=existing,
            decision=decision,
            requirements=requirements,
        )

        return existing

    cycle_directory = (
        audit_cycle_directory(
            task_directory,
            decision.audit_cycle,
        )
    )

    if not (
        cycle_directory.is_dir()
    ):
        raise (
            HumanVerificationRequestContextError(
                "Audit Cycle directory "
                "does not exist: "
                f"{cycle_directory}"
            )
        )

    timestamp = (
        now_fn()
        if now_fn is not None
        else datetime.now(
            UTC
        ).isoformat()
    )

    try:
        document = (
            HumanVerificationRequestDocument(
                schema_version=(
                    SCHEMA_VERSION
                ),
                request_id=(
                    "HVRQ-"
                    f"{decision.audit_cycle:06d}"
                ),
                task_id=(
                    decision.task_id
                ),
                audit_cycle=(
                    decision.audit_cycle
                ),
                requirement_revision_id=(
                    decision
                    .requirement_revision_id
                ),
                project_snapshot_id=(
                    decision
                    .project_snapshot_id
                ),
                requirements=(
                    requirements
                ),
                created_at=timestamp,
            )
        )
    except ValidationError as exc:
        raise (
            HumanVerificationRequestSchemaError(
                str(exc)
            )
        ) from exc

    target.parent.mkdir(
        parents=False,
        exist_ok=False,
    )

    try:
        atomic_write_json(
            target,
            document.model_dump(
                mode="json"
            ),
        )
    except BaseException:
        try:
            target.unlink()
        except FileNotFoundError:
            pass

        try:
            target.parent.rmdir()
        except OSError:
            pass

        raise

    persisted = (
        load_human_verification_request(
            task_directory=(
                task_directory
            ),
            audit_cycle=(
                decision.audit_cycle
            ),
            expected_task_id=(
                decision.task_id
            ),
        )
    )

    if persisted != document:
        raise (
            HumanVerificationRequestConflictError(
                "persisted Human Verification "
                "Request does not exactly match "
                "source document"
            )
        )

    return persisted
