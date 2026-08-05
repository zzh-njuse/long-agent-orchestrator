"""Crash-recoverable application of explicit Human Requirement verification.

Durable ordering:

    immutable HVRQ
        ->
    immutable response.json
        ->
    Human Evidence
        ->
    mutable Requirement State
        ->
    immutable commit.json

The immutable response is the transaction intent.

If the process crashes after some Evidence is persisted, replay discovers and
strictly reuses the Evidence already bound to that HVRQ. Requirement State is
written only after all required Human Evidence exists.

The surrounding task-level Controller lock must already be held.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path

from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    JsonValue,
    ValidationError,
    model_validator,
)

from long_agent_orchestrator.evidence_store import (
    EvidenceDocument,
    EvidenceResult,
    list_evidence,
    persist_evidence,
)
from long_agent_orchestrator.human_verification_request import (
    load_human_verification_request,
)
from long_agent_orchestrator.human_verification_response import (
    HumanVerificationResponseDocument,
    HumanVerificationResponseEntry,
    HumanVerificationResponseStatus,
    load_human_verification_response,
)
from long_agent_orchestrator.requirement_state import (
    RequirementStateDocument,
    load_requirement_state,
    requirement_state_matches_context,
    save_requirement_state,
    set_human_status,
)
from long_agent_orchestrator.runtime_json import (
    RuntimeJsonError,
    atomic_write_json,
    load_json_object,
)

SCHEMA_VERSION = 1


class HumanVerificationApplicationError(
    RuntimeError
):
    """Base Human Verification application error."""


class HumanVerificationApplicationContextError(
    HumanVerificationApplicationError
):
    """Current durable state is incompatible with the human response."""


class HumanVerificationApplicationConflictError(
    HumanVerificationApplicationError
):
    """Durable response/Evidence/application state conflicts."""


class HumanVerificationApplicationSchemaError(
    HumanVerificationApplicationError
):
    """Persisted application commit violates its strict schema."""


class HumanVerificationAppliedRequirement(
    BaseModel
):
    """One Human Requirement and its authoritative Human Evidence."""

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

    evidence_id: str = Field(
        pattern=r"^EVID-[0-9]{6}$",
    )


class HumanVerificationApplicationDocument(
    BaseModel
):
    """Immutable commit proving Human Evidence and state were applied."""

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

    requirements: tuple[
        HumanVerificationAppliedRequirement,
        ...
    ] = Field(
        min_length=1,
    )

    applied_at: str = Field(
        min_length=1,
    )

    @model_validator(
        mode="after",
    )
    def _validate_document(
        self,
    ) -> HumanVerificationApplicationDocument:
        if (
            self.schema_version
            != SCHEMA_VERSION
        ):
            raise ValueError(
                "schema_version must be "
                f"{SCHEMA_VERSION}"
            )

        try:
            applied = datetime.fromisoformat(
                self.applied_at
            )
        except ValueError as exc:
            raise ValueError(
                "applied_at must be valid "
                "ISO-8601"
            ) from exc

        if applied.tzinfo is None:
            raise ValueError(
                "applied_at must include "
                "timezone information"
            )

        ids = tuple(
            item.requirement_id
            for item in (
                self.requirements
            )
        )

        if (
            ids
            != tuple(
                sorted(ids)
            )
        ):
            raise ValueError(
                "requirements must be sorted "
                "by Requirement ID"
            )

        if (
            len(ids)
            != len(set(ids))
        ):
            raise ValueError(
                "requirements must not contain "
                "duplicates"
            )

        evidence_ids = tuple(
            item.evidence_id
            for item in (
                self.requirements
            )
        )

        if (
            len(evidence_ids)
            != len(set(evidence_ids))
        ):
            raise ValueError(
                "Human Verification Evidence IDs "
                "must not contain duplicates"
            )

        return self


@dataclass(
    frozen=True,
    slots=True,
)
class HumanVerificationApplicationResult:
    """Outcome of applying or recovering one human response."""

    response: HumanVerificationResponseDocument

    evidence: tuple[
        EvidenceDocument,
        ...
    ]

    requirement_state: RequirementStateDocument

    commit: HumanVerificationApplicationDocument

    requirement_state_changed: bool

    commit_created: bool


def human_verification_application_path(
    task_directory: Path,
    *,
    audit_cycle: int,
) -> Path:
    """Return immutable Human Verification commit path."""

    return (
        task_directory
        / "audit"
        / f"cycle-{audit_cycle:03d}"
        / "human-verification"
        / "commit.json"
    )


def _load_commit(
    path: Path,
) -> HumanVerificationApplicationDocument:
    try:
        payload = load_json_object(
            path
        )
    except RuntimeJsonError as exc:
        raise (
            HumanVerificationApplicationSchemaError(
                str(exc)
            )
        ) from exc

    try:
        return (
            HumanVerificationApplicationDocument
            .model_validate(
                payload
            )
        )
    except ValidationError as exc:
        raise (
            HumanVerificationApplicationSchemaError(
                str(exc)
            )
        ) from exc


def load_human_verification_application(
    *,
    task_directory: Path,
    audit_cycle: int,
    expected_task_id: str,
) -> HumanVerificationApplicationDocument:
    """Load one strict immutable Human Verification application commit."""

    commit = _load_commit(
        human_verification_application_path(
            task_directory,
            audit_cycle=(
                audit_cycle
            ),
        )
    )

    if (
        commit.audit_cycle
        != audit_cycle
    ):
        raise (
            HumanVerificationApplicationContextError(
                "Human Verification commit "
                "audit_cycle does not match "
                "storage cycle"
            )
        )

    if (
        commit.task_id
        != expected_task_id
    ):
        raise (
            HumanVerificationApplicationContextError(
                "Human Verification commit "
                "task_id does not match "
                "expected task"
            )
        )

    return commit


def _expected_result(
    status: HumanVerificationResponseStatus,
) -> EvidenceResult:
    if status == "verified":
        return "supports"

    return "contradicts"


def _evidence_details(
    *,
    request_id: str,
    status: HumanVerificationResponseStatus,
) -> dict[str, JsonValue]:
    return {
        "human_verification_request_id": (
            request_id
        ),
        "human_verification_status": (
            status
        ),
    }


def _matching_human_evidence(
    *,
    task_directory: Path,
    response: HumanVerificationResponseDocument,
    item: HumanVerificationResponseEntry,
) -> EvidenceDocument | None:
    candidates: list[
        EvidenceDocument
    ] = []

    for evidence in list_evidence(
        task_directory=task_directory,
        audit_cycle=(
            response.audit_cycle
        ),
    ):
        if (
            evidence.producer
            != "human"
            or evidence.type
            != "human_observation"
            or evidence.requirement_id
            != item.requirement_id
            or evidence.requirement_revision_id
            != response
            .requirement_revision_id
            or evidence.project_snapshot_id
            != response
            .project_snapshot_id
        ):
            continue

        if (
            evidence.details.get(
                "human_verification_request_id"
            )
            != response.request_id
        ):
            continue

        candidates.append(
            evidence
        )

    if len(candidates) > 1:
        raise (
            HumanVerificationApplicationConflictError(
                "multiple Human Evidence records "
                "claim the same HVRQ Requirement: "
                f"{item.requirement_id}"
            )
        )

    if not candidates:
        return None

    evidence = candidates[0]

    expected_details = (
        _evidence_details(
            request_id=(
                response.request_id
            ),
            status=item.status,
        )
    )

    if (
        evidence.result
        != _expected_result(
            item.status
        )
        or evidence.summary
        != item.summary
        or evidence.details
        != expected_details
        or tuple(
            evidence.artifacts
        )
        != item.artifacts
    ):
        raise (
            HumanVerificationApplicationConflictError(
                "existing Human Evidence "
                "does not exactly match "
                "immutable response for "
                f"{item.requirement_id}"
            )
        )

    return evidence


def _ensure_human_evidence(
    *,
    task_directory: Path,
    response: HumanVerificationResponseDocument,
) -> tuple[
    EvidenceDocument,
    ...
]:
    records: list[
        EvidenceDocument
    ] = []

    for item in (
        response.responses
    ):
        existing = (
            _matching_human_evidence(
                task_directory=(
                    task_directory
                ),
                response=response,
                item=item,
            )
        )

        if existing is not None:
            records.append(
                existing
            )
            continue

        created = persist_evidence(
            task_directory=(
                task_directory
            ),
            audit_cycle=(
                response.audit_cycle
            ),
            requirement_id=(
                item.requirement_id
            ),
            requirement_revision_id=(
                response
                .requirement_revision_id
            ),
            project_snapshot_id=(
                response
                .project_snapshot_id
            ),
            producer="human",
            evidence_type=(
                "human_observation"
            ),
            result=_expected_result(
                item.status
            ),
            created_at=(
                response.created_at
            ),
            summary=item.summary,
            details=(
                _evidence_details(
                    request_id=(
                        response.request_id
                    ),
                    status=item.status,
                )
            ),
            artifacts=item.artifacts,
        )

        records.append(
            created
        )

    return tuple(
        records
    )


def _apply_requirement_state(
    *,
    task_directory: Path,
    response: HumanVerificationResponseDocument,
) -> tuple[
    RequirementStateDocument,
    bool,
]:
    state = load_requirement_state(
        task_directory=(
            task_directory
        )
    )

    if not requirement_state_matches_context(
        state=state,
        requirement_revision_id=(
            response
            .requirement_revision_id
        ),
        project_snapshot_id=(
            response
            .project_snapshot_id
        ),
        audit_cycle=(
            response.audit_cycle
        ),
    ):
        raise (
            HumanVerificationApplicationContextError(
                "Requirement State does not "
                "match Human Verification "
                "response identity"
            )
        )

    current = state
    changed = False

    for item in (
        response.responses
    ):
        entry = (
            current.requirements.get(
                item.requirement_id
            )
        )

        if entry is None:
            raise (
                HumanVerificationApplicationContextError(
                    "Human Verification response "
                    "references unknown Requirement: "
                    f"{item.requirement_id}"
                )
            )

        if (
            not entry.required
            or entry.verification
            not in {
                "manual",
                "hybrid",
            }
        ):
            raise (
                HumanVerificationApplicationContextError(
                    "Human Verification may update "
                    "only Required manual/hybrid "
                    "Requirements: "
                    f"{item.requirement_id}"
                )
            )

        if (
            entry.verification
            == "hybrid"
            and entry.automated_status
            != "verified"
        ):
            raise (
                HumanVerificationApplicationContextError(
                    "hybrid Requirement lost "
                    "automated verified status "
                    "before Human Verification "
                    "application: "
                    f"{item.requirement_id}"
                )
            )

        if (
            entry.verification
            == "manual"
            and entry.automated_status
            != "not_required"
        ):
            raise (
                HumanVerificationApplicationContextError(
                    "manual Requirement has "
                    "invalid automated status: "
                    f"{item.requirement_id}"
                )
            )

        if (
            entry.human_status
            == item.status
        ):
            continue

        if (
            entry.human_status
            != "pending"
        ):
            raise (
                HumanVerificationApplicationConflictError(
                    "Requirement already has a "
                    "different human_status: "
                    f"{item.requirement_id}"
                )
            )

        current = set_human_status(
            state=current,
            requirement_id=(
                item.requirement_id
            ),
            status=item.status,
        )

        changed = True

    if changed:
        save_requirement_state(
            task_directory=(
                task_directory
            ),
            state=current,
        )

    return (
        current,
        changed,
    )


def _build_commit(
    *,
    response: HumanVerificationResponseDocument,
    evidence: tuple[
        EvidenceDocument,
        ...
    ],
    applied_at: str,
) -> HumanVerificationApplicationDocument:
    evidence_by_requirement = {
        item.requirement_id: item
        for item in evidence
    }

    requirements: list[
        HumanVerificationAppliedRequirement
    ] = []

    for response_item in (
        response.responses
    ):
        evidence_item = (
            evidence_by_requirement.get(
                response_item
                .requirement_id
            )
        )

        if evidence_item is None:
            raise (
                HumanVerificationApplicationContextError(
                    "missing Human Evidence for "
                    f"{response_item.requirement_id}"
                )
            )

        requirements.append(
            HumanVerificationAppliedRequirement(
                requirement_id=(
                    response_item
                    .requirement_id
                ),
                status=(
                    response_item.status
                ),
                evidence_id=(
                    evidence_item
                    .evidence_id
                ),
            )
        )

    try:
        return (
            HumanVerificationApplicationDocument(
                schema_version=(
                    SCHEMA_VERSION
                ),
                request_id=(
                    response.request_id
                ),
                task_id=(
                    response.task_id
                ),
                audit_cycle=(
                    response.audit_cycle
                ),
                requirement_revision_id=(
                    response
                    .requirement_revision_id
                ),
                project_snapshot_id=(
                    response
                    .project_snapshot_id
                ),
                requirements=tuple(
                    requirements
                ),
                applied_at=applied_at,
            )
        )
    except ValidationError as exc:
        raise (
            HumanVerificationApplicationSchemaError(
                str(exc)
            )
        ) from exc


def _validate_commit_against_runtime(
    *,
    commit: HumanVerificationApplicationDocument,
    response: HumanVerificationResponseDocument,
    evidence: tuple[
        EvidenceDocument,
        ...
    ],
) -> None:
    expected_identity = (
        response.request_id,
        response.task_id,
        response.audit_cycle,
        response.requirement_revision_id,
        response.project_snapshot_id,
    )

    actual_identity = (
        commit.request_id,
        commit.task_id,
        commit.audit_cycle,
        commit.requirement_revision_id,
        commit.project_snapshot_id,
    )

    if actual_identity != expected_identity:
        raise (
            HumanVerificationApplicationConflictError(
                "Human Verification commit "
                "identity does not match response"
            )
        )

    evidence_by_requirement = {
        item.requirement_id: (
            item.evidence_id
        )
        for item in evidence
    }

    expected_requirements = tuple(
        (
            item.requirement_id,
            item.status,
            evidence_by_requirement[
                item.requirement_id
            ],
        )
        for item in (
            response.responses
        )
    )

    actual_requirements = tuple(
        (
            item.requirement_id,
            item.status,
            item.evidence_id,
        )
        for item in (
            commit.requirements
        )
    )

    if (
        actual_requirements
        != expected_requirements
    ):
        raise (
            HumanVerificationApplicationConflictError(
                "Human Verification commit "
                "does not match response/Evidence"
            )
        )


def apply_human_verification_response(
    *,
    task_directory: Path,
    audit_cycle: int,
    expected_task_id: str,
    now_fn: Callable[
        [],
        str,
    ] | None = None,
) -> HumanVerificationApplicationResult:
    """Apply or recover one explicit Human Verification Response."""

    request = (
        load_human_verification_request(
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

    response = (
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
        response.request_id
        != request.request_id
    ):
        raise (
            HumanVerificationApplicationContextError(
                "response does not belong "
                "to current HVRQ"
            )
        )

    evidence = (
        _ensure_human_evidence(
            task_directory=(
                task_directory
            ),
            response=response,
        )
    )

    (
        requirement_state,
        state_changed,
    ) = _apply_requirement_state(
        task_directory=(
            task_directory
        ),
        response=response,
    )

    target = (
        human_verification_application_path(
            task_directory,
            audit_cycle=(
                audit_cycle
            ),
        )
    )

    if target.exists():
        commit = (
            load_human_verification_application(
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

        _validate_commit_against_runtime(
            commit=commit,
            response=response,
            evidence=evidence,
        )

        return (
            HumanVerificationApplicationResult(
                response=response,
                evidence=evidence,
                requirement_state=(
                    requirement_state
                ),
                commit=commit,
                requirement_state_changed=(
                    state_changed
                ),
                commit_created=False,
            )
        )

    applied_at = (
        now_fn()
        if now_fn is not None
        else datetime.now(
            UTC
        ).isoformat()
    )

    commit = _build_commit(
        response=response,
        evidence=evidence,
        applied_at=(
            applied_at
        ),
    )

    atomic_write_json(
        target,
        commit.model_dump(
            mode="json"
        ),
    )

    persisted = (
        load_human_verification_application(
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

    _validate_commit_against_runtime(
        commit=persisted,
        response=response,
        evidence=evidence,
    )

    return (
        HumanVerificationApplicationResult(
            response=response,
            evidence=evidence,
            requirement_state=(
                requirement_state
            ),
            commit=persisted,
            requirement_state_changed=(
                state_changed
            ),
            commit_created=True,
        )
    )
