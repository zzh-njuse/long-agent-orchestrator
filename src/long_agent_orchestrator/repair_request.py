"""Controller-owned immutable Task Audit repair requests.

A repair request bridges a completed failed Task Audit to later Development.

It identifies blockers and their authoritative audit references.  It does not
decide how Development should repair them and it does not modify PLAN.json.

Protocol v0.1 currently materializes automated blockers:

    confirmed_gap
    insufficient_evidence

Human rejection is part of the architecture, but must first be represented by
the dedicated Human Requirement verification / Evidence layer.  Until that
layer exists, a pure human-rejection blocker fails closed here rather than
manufacturing unsupported Human Evidence.

Caller lock semantics:
the surrounding autonomous Controller lock must already be held while creating
a repair request.
"""

from __future__ import annotations

import json
import os
import re
import tempfile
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

from long_agent_orchestrator.audit_result_persistence import (
    audit_result_path,
    load_audit_result,
)
from long_agent_orchestrator.evidence_store import (
    EvidenceSchemaError,
    load_evidence,
)
from long_agent_orchestrator.human_verification_application import (
    HumanVerificationApplicationError,
    load_human_verification_application,
)
from long_agent_orchestrator.requirement_state import (
    load_requirement_state,
    required_blocking_requirement_ids,
)
from long_agent_orchestrator.task_audit_runtime_decision import (
    TaskAuditRuntimeDecision,
)

SCHEMA_VERSION = 1

RepairBlockerType = Literal[
    "confirmed_gap",
    "insufficient_evidence",
    "human_rejected",
]

RepairBlockerSource = Literal[
    "task_auditor",
    "human",
]

_REPAIR_REQUEST_ID_RE = re.compile(
    r"^RRQ-(?P<number>[0-9]{6})$"
)

_CHECK_ID_RE = re.compile(
    r"^CHK-[0-9]{6}$"
)

_EVIDENCE_ID_RE = re.compile(
    r"^EVID-[0-9]{6}$"
)

_REQUIREMENT_ID_RE = re.compile(
    r"^[A-Za-z0-9][A-Za-z0-9._-]*$"
)

_REPAIR_REQUESTS_DIRECTORY = (
    "repair-requests"
)

_REPAIR_REQUEST_FILENAME = (
    "repair-request.json"
)


class RepairRequestError(
    ValueError
):
    """Base error for repair-request operations."""


class RepairRequestSchemaError(
    RepairRequestError
):
    """Persisted repair-request JSON violates the strict schema."""


class RepairRequestContextError(
    RepairRequestError
):
    """Repair request does not match authoritative Task Audit context."""


class RepairRequestConflictError(
    RepairRequestError
):
    """An immutable repair request conflicts with existing durable state."""


class RepairRequestUnsupportedBlockerError(
    RepairRequestError
):
    """The blocker requires a runtime foundation not implemented yet."""


def _unique_ids(
    values: tuple[str, ...],
    *,
    field_name: str,
    pattern: re.Pattern[str],
) -> tuple[str, ...]:
    if len(values) != len(set(values)):
        raise ValueError(
            f"{field_name} must not contain duplicates"
        )

    for value in values:
        if pattern.fullmatch(value) is None:
            raise ValueError(
                f"invalid {field_name} value: {value!r}"
            )

    return values


class RepairRequestPolicy(
    BaseModel
):
    """Controller-owned re-audit policy."""

    model_config = ConfigDict(
        extra="forbid",
        frozen=True,
    )

    full_reaudit_after_repair: bool = True

    @model_validator(
        mode="after",
    )
    def _full_reaudit_required(
        self,
    ) -> RepairRequestPolicy:
        if not self.full_reaudit_after_repair:
            raise ValueError(
                "protocol v0.1 requires "
                "full_reaudit_after_repair=true"
            )

        return self


class RepairRequestBlocker(
    BaseModel
):
    """One required Requirement blocking task completion."""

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

    blocker_type: RepairBlockerType

    source: RepairBlockerSource

    check_ids: tuple[str, ...] = ()

    evidence_ids: tuple[str, ...] = ()

    @field_validator(
        "check_ids",
    )
    @classmethod
    def _check_ids_valid(
        cls,
        value: tuple[str, ...],
    ) -> tuple[str, ...]:
        return _unique_ids(
            value,
            field_name="check_ids",
            pattern=_CHECK_ID_RE,
        )

    @field_validator(
        "evidence_ids",
    )
    @classmethod
    def _evidence_ids_valid(
        cls,
        value: tuple[str, ...],
    ) -> tuple[str, ...]:
        return _unique_ids(
            value,
            field_name="evidence_ids",
            pattern=_EVIDENCE_ID_RE,
        )

    @model_validator(
        mode="after",
    )
    def _source_contract(
        self,
    ) -> RepairRequestBlocker:
        if self.blocker_type in {
            "confirmed_gap",
            "insufficient_evidence",
        }:
            if self.source != "task_auditor":
                raise ValueError(
                    "automated repair blocker "
                    "must use source=task_auditor"
                )

            return self

        if self.source != "human":
            raise ValueError(
                "human_rejected repair blocker "
                "must use source=human"
            )

        return self


class RepairRequestDocument(
    BaseModel
):
    """One immutable Controller-owned repair request."""

    model_config = ConfigDict(
        extra="forbid",
        frozen=True,
    )

    schema_version: int = (
        SCHEMA_VERSION
    )

    repair_request_id: str = Field(
        pattern=r"^RRQ-[0-9]{6}$"
    )

    task_id: str = Field(
        min_length=1
    )

    repair_round: int = Field(
        ge=1
    )

    requirement_revision_id: str = Field(
        pattern=r"^REQREV-[0-9]{6}$"
    )

    source_project_snapshot_id: str = Field(
        pattern=r"^SNAP-[0-9]{6}$"
    )

    source_audit_cycle: int = Field(
        ge=1
    )

    source_audit_result: str = Field(
        min_length=1
    )

    blocking_requirements: tuple[
        RepairRequestBlocker,
        ...
    ] = Field(
        min_length=1
    )

    policy: RepairRequestPolicy = Field(
        default_factory=RepairRequestPolicy
    )

    @model_validator(
        mode="after",
    )
    def _document_contract(
        self,
    ) -> RepairRequestDocument:
        if (
            self.schema_version
            != SCHEMA_VERSION
        ):
            raise ValueError(
                "schema_version must be "
                f"{SCHEMA_VERSION}"
            )

        requirement_ids = tuple(
            blocker.requirement_id
            for blocker in (
                self.blocking_requirements
            )
        )

        if requirement_ids != tuple(
            sorted(
                requirement_ids
            )
        ):
            raise ValueError(
                "blocking_requirements must "
                "be sorted by Requirement ID"
            )

        if len(
            requirement_ids
        ) != len(
            set(
                requirement_ids
            )
        ):
            raise ValueError(
                "blocking_requirements must "
                "contain each Requirement once"
            )

        return self


def repair_requests_directory(
    task_directory: Path,
) -> Path:
    return (
        task_directory
        / "audit"
        / _REPAIR_REQUESTS_DIRECTORY
    )


def repair_request_directory(
    task_directory: Path,
    *,
    repair_request_id: str,
) -> Path:
    if (
        _REPAIR_REQUEST_ID_RE
        .fullmatch(
            repair_request_id
        )
        is None
    ):
        raise ValueError(
            "repair_request_id must use "
            "RRQ-000001 format"
        )

    return (
        repair_requests_directory(
            task_directory
        )
        / repair_request_id
    )


def repair_request_path(
    task_directory: Path,
    *,
    repair_request_id: str,
) -> Path:
    return (
        repair_request_directory(
            task_directory,
            repair_request_id=(
                repair_request_id
            ),
        )
        / _REPAIR_REQUEST_FILENAME
    )


def _load_document(
    path: Path,
) -> RepairRequestDocument:
    try:
        payload = json.loads(
            path.read_text(
                encoding="utf-8"
            )
        )
    except (
        OSError,
        json.JSONDecodeError,
    ) as exc:
        raise RepairRequestSchemaError(
            "cannot load repair request: "
            f"{exc}"
        ) from exc

    try:
        return (
            RepairRequestDocument
            .model_validate(
                payload
            )
        )
    except ValidationError as exc:
        raise RepairRequestSchemaError(
            str(
                exc
            )
        ) from exc


def load_repair_request(
    *,
    task_directory: Path,
    repair_request_id: str,
    expected_task_id: str,
) -> RepairRequestDocument:
    document = _load_document(
        repair_request_path(
            task_directory,
            repair_request_id=(
                repair_request_id
            ),
        )
    )

    if (
        document.repair_request_id
        != repair_request_id
    ):
        raise RepairRequestContextError(
            "repair-request.json identity "
            "does not match directory"
        )

    if (
        document.task_id
        != expected_task_id
    ):
        raise RepairRequestContextError(
            "repair-request.json task_id "
            "does not match expected task"
        )

    return document


def list_repair_requests(
    *,
    task_directory: Path,
    expected_task_id: str,
) -> tuple[
    RepairRequestDocument,
    ...
]:
    root = repair_requests_directory(
        task_directory
    )

    if not root.exists():
        return ()

    candidates: list[
        tuple[int, str]
    ] = []

    for child in root.iterdir():
        if not child.is_dir():
            continue

        match = (
            _REPAIR_REQUEST_ID_RE
            .fullmatch(
                child.name
            )
        )

        if match is None:
            raise RepairRequestContextError(
                "unexpected repair-request "
                f"directory: {child.name!r}"
            )

        candidates.append(
            (
                int(
                    match.group(
                        "number"
                    )
                ),
                child.name,
            )
        )

    candidates.sort()

    documents: list[
        RepairRequestDocument
    ] = []

    for expected_number, (
        actual_number,
        request_id,
    ) in enumerate(
        candidates,
        start=1,
    ):
        if (
            actual_number
            != expected_number
        ):
            raise RepairRequestContextError(
                "repair request IDs must form "
                "one contiguous sequence"
            )

        documents.append(
            load_repair_request(
                task_directory=(
                    task_directory
                ),
                repair_request_id=(
                    request_id
                ),
                expected_task_id=(
                    expected_task_id
                ),
            )
        )

    return tuple(
        documents
    )


def _atomic_persist(
    *,
    task_directory: Path,
    document: RepairRequestDocument,
) -> None:
    target = repair_request_path(
        task_directory,
        repair_request_id=(
            document
            .repair_request_id
        ),
    )

    if target.exists():
        raise RepairRequestConflictError(
            "repair request already exists: "
            f"{document.repair_request_id}"
        )

    target.parent.mkdir(
        parents=True,
        exist_ok=False,
    )

    encoded = json.dumps(
        document.model_dump(
            mode="json"
        ),
        ensure_ascii=False,
        indent=2,
    )

    fd, temporary_path = (
        tempfile.mkstemp(
            dir=target.parent,
            prefix=(
                ".repair-request-"
            ),
            suffix=".tmp",
        )
    )

    try:
        with os.fdopen(
            fd,
            "w",
            encoding="utf-8",
        ) as handle:
            handle.write(
                encoded
            )
            handle.write(
                "\n"
            )
            handle.flush()
            os.fsync(
                handle.fileno()
            )

        persisted = (
            RepairRequestDocument
            .model_validate_json(
                Path(
                    temporary_path
                ).read_text(
                    encoding="utf-8"
                )
            )
        )

        if persisted != document:
            raise RepairRequestConflictError(
                "temporary repair request "
                "does not match source document"
            )

        os.replace(
            temporary_path,
            target,
        )

    except BaseException:
        try:
            os.unlink(
                temporary_path
            )
        except OSError:
            pass

        try:
            target.parent.rmdir()
        except OSError:
            pass

        raise


def _source_audit_result_reference(
    *,
    task_directory: Path,
    audit_cycle: int,
) -> str:
    target = audit_result_path(
        task_directory,
        audit_cycle=(
            audit_cycle
        ),
    )

    try:
        relative = target.relative_to(
            task_directory
        )
    except ValueError as exc:
        raise RepairRequestContextError(
            "audit-result.json must live "
            "inside task_directory"
        ) from exc

    return relative.as_posix()


def _human_rejection_evidence_ids(
    *,
    task_directory: Path,
    decision: TaskAuditRuntimeDecision,
    requirement_id: str,
) -> tuple[str, ...]:
    """Resolve and validate Human Evidence for one rejected Requirement."""

    try:
        application = (
            load_human_verification_application(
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
    except HumanVerificationApplicationError as exc:
        raise RepairRequestContextError(
            "human_rejected blocker requires "
            "a valid Human Verification "
            f"application commit: {exc}"
        ) from exc

    if (
        application.requirement_revision_id
        != decision.requirement_revision_id
        or application.project_snapshot_id
        != decision.project_snapshot_id
        or application.audit_cycle
        != decision.audit_cycle
        or application.task_id
        != decision.task_id
    ):
        raise RepairRequestContextError(
            "Human Verification application "
            "does not match runtime decision "
            "context"
        )

    matching = tuple(
        item
        for item in application.requirements
        if (
            item.requirement_id
            == requirement_id
        )
    )

    if len(matching) != 1:
        raise RepairRequestContextError(
            "human_rejected blocker requires "
            "exactly one Human Verification "
            "application entry for "
            f"{requirement_id}"
        )

    applied = matching[0]

    if applied.status != "rejected":
        raise RepairRequestContextError(
            "Human Verification application "
            "does not record rejection for "
            f"{requirement_id}"
        )

    try:
        evidence = load_evidence(
            task_directory=(
                task_directory
            ),
            audit_cycle=(
                decision.audit_cycle
            ),
            evidence_id=(
                applied.evidence_id
            ),
        )
    except EvidenceSchemaError as exc:
        raise RepairRequestContextError(
            "human_rejected blocker requires "
            "valid Human Evidence: "
            f"{exc}"
        ) from exc

    if (
        evidence.requirement_id
        != requirement_id
        or evidence.requirement_revision_id
        != decision.requirement_revision_id
        or evidence.project_snapshot_id
        != decision.project_snapshot_id
        or evidence.audit_cycle
        != decision.audit_cycle
        or evidence.producer
        != "human"
        or evidence.type
        != "human_observation"
        or evidence.result
        != "contradicts"
        or evidence.details.get(
            "human_verification_request_id"
        )
        != application.request_id
        or evidence.details.get(
            "human_verification_status"
        )
        != "rejected"
    ):
        raise RepairRequestContextError(
            "Human Evidence does not "
            "authoritatively prove rejection "
            f"for {requirement_id}"
        )

    return (
        evidence.evidence_id,
    )


def create_repair_request(
    *,
    task_directory: Path,
    decision: TaskAuditRuntimeDecision,
) -> RepairRequestDocument:
    """Create or idempotently reuse one repair request for an Audit Cycle."""

    if (
        decision.action
        != "repair_required"
    ):
        raise RepairRequestContextError(
            "repair request requires "
            "action=repair_required"
        )

    if (
        not decision
        .blocking_requirement_ids
    ):
        raise RepairRequestContextError(
            "repair request requires "
            "blocking Requirements"
        )

    audit_result = (
        load_audit_result(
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

    state = load_requirement_state(
        task_directory=(
            task_directory
        )
    )

    if (
        state.requirement_revision_id
        != decision
        .requirement_revision_id
        or state.project_snapshot_id
        != decision
        .project_snapshot_id
        or state.audit_cycle
        != decision.audit_cycle
    ):
        raise RepairRequestContextError(
            "Requirement State does not "
            "match runtime decision context"
        )

    if (
        audit_result
        .requirement_revision_id
        != decision
        .requirement_revision_id
        or audit_result
        .project_snapshot_id
        != decision
        .project_snapshot_id
    ):
        raise RepairRequestContextError(
            "Audit Result does not match "
            "runtime decision context"
        )

    authoritative_blockers = (
        required_blocking_requirement_ids(
            state
        )
    )

    if (
        authoritative_blockers
        != decision
        .blocking_requirement_ids
    ):
        raise RepairRequestContextError(
            "runtime decision blockers "
            "do not match Requirement State"
        )

    blockers: list[
        RepairRequestBlocker
    ] = []

    for requirement_id in (
        authoritative_blockers
    ):
        entry = state.requirements[
            requirement_id
        ]

        result = (
            audit_result
            .requirements[
                requirement_id
            ]
        )

        if (
            entry.automated_status
            in {
                "confirmed_gap",
                "insufficient_evidence",
            }
        ):
            if (
                result
                .automated_verdict
                != entry
                .automated_status
            ):
                raise RepairRequestContextError(
                    "Audit Result automated "
                    "verdict does not match "
                    "Requirement State for "
                    f"{requirement_id}"
                )

            blockers.append(
                RepairRequestBlocker(
                    requirement_id=(
                        requirement_id
                    ),
                    blocker_type=(
                        entry
                        .automated_status
                    ),
                    source=(
                        "task_auditor"
                    ),
                    check_ids=(
                        result.check_ids
                    ),
                    evidence_ids=(
                        result
                        .evidence_ids
                    ),
                )
            )

            continue

        if (
            entry.human_status
            == "rejected"
        ):
            blockers.append(
                RepairRequestBlocker(
                    requirement_id=(
                        requirement_id
                    ),
                    blocker_type=(
                        "human_rejected"
                    ),
                    source="human",
                    check_ids=(),
                    evidence_ids=(
                        _human_rejection_evidence_ids(
                            task_directory=(
                                task_directory
                            ),
                            decision=decision,
                            requirement_id=(
                                requirement_id
                            ),
                        )
                    ),
                )
            )

            continue

        raise RepairRequestContextError(
            "blocked Requirement has "
            "no supported blocker source: "
            f"{requirement_id}"
        )

    canonical_blockers = tuple(
        sorted(
            blockers,
            key=lambda item: (
                item.requirement_id
            ),
        )
    )

    existing = list_repair_requests(
        task_directory=(
            task_directory
        ),
        expected_task_id=(
            decision.task_id
        ),
    )

    source_reference = (
        _source_audit_result_reference(
            task_directory=(
                task_directory
            ),
            audit_cycle=(
                decision.audit_cycle
            ),
        )
    )

    same_cycle = tuple(
        request
        for request in existing
        if (
            request
            .source_audit_cycle
            == decision.audit_cycle
        )
    )

    if len(
        same_cycle
    ) > 1:
        raise RepairRequestConflictError(
            "multiple repair requests "
            "reference one Audit Cycle"
        )

    if same_cycle:
        current = same_cycle[
            0
        ]

        expected_identity = (
            decision.task_id,
            decision
            .requirement_revision_id,
            decision
            .project_snapshot_id,
            decision.audit_cycle,
            source_reference,
            canonical_blockers,
        )

        actual_identity = (
            current.task_id,
            current
            .requirement_revision_id,
            current
            .source_project_snapshot_id,
            current
            .source_audit_cycle,
            current
            .source_audit_result,
            current
            .blocking_requirements,
        )

        if (
            actual_identity
            != expected_identity
        ):
            raise RepairRequestConflictError(
                "existing repair request "
                "for Audit Cycle conflicts "
                "with current blockers"
            )

        return current

    next_request_number = (
        len(
            existing
        )
        + 1
    )

    next_repair_round = (
        max(
            (
                request
                .repair_round
                for request
                in existing
            ),
            default=0,
        )
        + 1
    )

    if (
        next_request_number
        > 999999
    ):
        raise RepairRequestConflictError(
            "repair request ID "
            "space exhausted"
        )

    document = RepairRequestDocument(
        repair_request_id=(
            f"RRQ-"
            f"{next_request_number:06d}"
        ),
        task_id=(
            decision.task_id
        ),
        repair_round=(
            next_repair_round
        ),
        requirement_revision_id=(
            decision
            .requirement_revision_id
        ),
        source_project_snapshot_id=(
            decision
            .project_snapshot_id
        ),
        source_audit_cycle=(
            decision.audit_cycle
        ),
        source_audit_result=(
            source_reference
        ),
        blocking_requirements=(
            canonical_blockers
        ),
        policy=(
            RepairRequestPolicy()
        ),
    )

    _atomic_persist(
        task_directory=(
            task_directory
        ),
        document=document,
    )

    loaded = load_repair_request(
        task_directory=(
            task_directory
        ),
        repair_request_id=(
            document
            .repair_request_id
        ),
        expected_task_id=(
            decision.task_id
        ),
    )

    if loaded != document:
        raise RepairRequestConflictError(
            "persisted repair request "
            "does not match source document"
        )

    return loaded
