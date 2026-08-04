"""Controller-owned immutable Task Audit Check Result persistence.

Phase 3C-1 supports authoritative results for checks frozen in audit-plan.json.

The schema already reserves ``phase_b_added`` as an origin, but Controller
allocation/registration of Phase B-added checks belongs to Phase 3C-2. This
module therefore fails closed rather than accepting an unregistered added check.

Check Results record verification facts and Evidence bindings. They do not grant
Requirement verdicts.
"""

from __future__ import annotations

import re
from datetime import datetime
from pathlib import Path
from typing import Literal, NamedTuple

from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    ValidationError,
    field_validator,
    model_validator,
)

from long_agent_orchestrator.audit_plan import (
    AuditPlanCheck,
    AuditPlanDocument,
    CandidateCheckSpec,
    load_audit_plan,
)
from long_agent_orchestrator.audit_runtime import (
    audit_cycle_directory,
    load_audit_context,
)
from long_agent_orchestrator.controlled_execution_provenance import (
    ControlledExecutionProvenanceError,
    load_execution_provenance,
)
from long_agent_orchestrator.evidence_store import (
    EvidenceResult,
    EvidenceStoreError,
    load_evidence,
)
from long_agent_orchestrator.phase_b_check_registry import (
    PhaseBAddedCheckDocument,
    list_phase_b_added_checks,
)
from long_agent_orchestrator.runtime_json import (
    RuntimeJsonError,
    atomic_write_json,
    load_json_object,
)

SCHEMA_VERSION = 1

CheckOrigin = Literal[
    "phase_a_planned",
    "phase_b_added",
]

CheckDisposition = Literal[
    "executed",
    "not_applicable",
    "redundant",
    "superseded",
]

ActualMethod = Literal[
    "static_inspection",
    "test_execution",
    "runtime_interaction",
    "measurement",
]

_CHECK_ID_RE = re.compile(
    r"^CHK-[0-9]{6}$"
)

_EVIDENCE_ID_RE = re.compile(
    r"^EVID-[0-9]{6}$"
)


class CheckResultError(ValueError):
    """Base error for Check Result runtime operations."""


class CheckResultSchemaError(
    CheckResultError
):
    """Check Result JSON violates its strict schema."""


class CheckResultValidationError(
    CheckResultError
):
    """Check Result violates current Audit Cycle bindings."""


class CheckResultConflictError(
    CheckResultError
):
    """Immutable Check Result persistence would overwrite an existing result."""


def _validate_timestamp(
    value: str,
    *,
    field_name: str,
) -> datetime:
    try:
        parsed = datetime.fromisoformat(
            value
        )
    except ValueError as exc:
        raise ValueError(
            f"{field_name} must be a valid ISO-8601 datetime"
        ) from exc

    if parsed.tzinfo is None:
        raise ValueError(
            f"{field_name} must include timezone information"
        )

    return parsed


def _nonblank_optional(
    value: str | None,
    *,
    field_name: str,
) -> str | None:
    if value is None:
        return None

    normalized = value.strip()

    if not normalized:
        raise ValueError(
            f"{field_name} must not be blank when present"
        )

    return normalized


class CheckExecution(BaseModel):
    """Factual metadata for one actually attempted Check."""

    model_config = ConfigDict(
        extra="forbid",
        frozen=True,
    )

    execution_id: str | None = Field(
        default=None,
        pattern=r"^EXEC-[0-9]{6}$",
    )

    actual_method: ActualMethod

    tools: tuple[str, ...] = ()

    started_at: str = Field(
        min_length=1,
    )

    completed_at: str = Field(
        min_length=1,
    )

    @field_validator(
        "tools",
    )
    @classmethod
    def _tools_valid(
        cls,
        value: tuple[str, ...],
    ) -> tuple[str, ...]:
        normalized: list[str] = []

        for tool in value:
            item = tool.strip()

            if not item:
                raise ValueError(
                    "tools must not contain blank values"
                )

            normalized.append(
                item
            )

        if (
            len(normalized)
            != len(set(normalized))
        ):
            raise ValueError(
                "tools must not contain duplicates"
            )

        return tuple(normalized)

    @model_validator(
        mode="after",
    )
    def _timestamps_valid(
        self,
    ) -> CheckExecution:
        started = _validate_timestamp(
            self.started_at,
            field_name="started_at",
        )
        completed = _validate_timestamp(
            self.completed_at,
            field_name="completed_at",
        )

        if completed < started:
            raise ValueError(
                "completed_at must not be earlier than started_at"
            )

        return self


class CheckResultDocument(BaseModel):
    """Strict immutable authoritative Check Result."""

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

    origin: CheckOrigin

    check_spec: CandidateCheckSpec

    disposition: CheckDisposition

    disposition_reason: str | None = None

    related_check_ids: tuple[
        str,
        ...
    ] = ()

    execution: CheckExecution | None = None

    outcome: EvidenceResult | None = None

    evidence_ids: tuple[
        str,
        ...
    ] = ()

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

    @field_validator(
        "disposition_reason",
    )
    @classmethod
    def _reason_nonblank_when_present(
        cls,
        value: str | None,
    ) -> str | None:
        return _nonblank_optional(
            value,
            field_name="disposition_reason",
        )

    @field_validator(
        "related_check_ids",
    )
    @classmethod
    def _related_ids_valid(
        cls,
        value: tuple[str, ...],
    ) -> tuple[str, ...]:
        if len(value) != len(set(value)):
            raise ValueError(
                "related_check_ids must not contain duplicates"
            )

        for check_id in value:
            if _CHECK_ID_RE.fullmatch(
                check_id
            ) is None:
                raise ValueError(
                    "related_check_ids must use CHK-000001 format"
                )

        return value

    @field_validator(
        "evidence_ids",
    )
    @classmethod
    def _evidence_ids_valid(
        cls,
        value: tuple[str, ...],
    ) -> tuple[str, ...]:
        if len(value) != len(set(value)):
            raise ValueError(
                "evidence_ids must not contain duplicates"
            )

        for evidence_id in value:
            if _EVIDENCE_ID_RE.fullmatch(
                evidence_id
            ) is None:
                raise ValueError(
                    "evidence_ids must use EVID-000001 format"
                )

        return value

    @model_validator(
        mode="after",
    )
    def _disposition_contract(
        self,
    ) -> CheckResultDocument:
        if self.check_id in (
            self.related_check_ids
        ):
            raise ValueError(
                "related_check_ids must not reference the Check itself"
            )

        if self.disposition == "executed":
            if self.execution is None:
                raise ValueError(
                    "executed Check requires execution metadata"
                )

            if self.outcome is None:
                raise ValueError(
                    "executed Check requires outcome"
                )

            if not self.evidence_ids:
                raise ValueError(
                    "executed Check requires at least one Evidence record"
                )

            return self

        if self.disposition_reason is None:
            raise ValueError(
                "non-executed Check requires disposition_reason"
            )

        if self.execution is not None:
            raise ValueError(
                "non-executed Check must use execution=null"
            )

        if self.outcome is not None:
            raise ValueError(
                "non-executed Check must use outcome=null"
            )

        return self


def checks_directory(
    task_directory: Path,
    audit_cycle: int,
) -> Path:
    """Return the Check Result directory for one Audit Cycle."""
    return (
        audit_cycle_directory(
            task_directory,
            audit_cycle,
        )
        / "checks"
    )


def check_result_path(
    task_directory: Path,
    *,
    audit_cycle: int,
    check_id: str,
) -> Path:
    """Return the authoritative path for one Check Result."""
    if _CHECK_ID_RE.fullmatch(
        check_id
    ) is None:
        raise ValueError(
            "check_id must use CHK-000001 format"
        )

    return (
        checks_directory(
            task_directory,
            audit_cycle,
        )
        / f"{check_id}.json"
    )


def _candidate_spec_from_plan_check(
    check: AuditPlanCheck,
) -> CandidateCheckSpec:
    return CandidateCheckSpec(
        covers=check.covers,
        applies_preconditions=(
            check.applies_preconditions
        ),
        verification_constraints=(
            check.verification_constraints
        ),
        role=check.role,
        preferred_method=(
            check.preferred_method
        ),
        intent=check.intent,
    )


def _phase_a_check_index(
    plan: AuditPlanDocument,
) -> dict[
    str,
    tuple[
        str,
        AuditPlanCheck,
    ],
]:
    result: dict[
        str,
        tuple[
            str,
            AuditPlanCheck,
        ],
    ] = {}

    for (
        requirement_id,
        requirement_plan,
    ) in plan.requirements.items():
        for check in (
            requirement_plan.checks
        ):
            if check.check_id in result:
                raise CheckResultValidationError(
                    "duplicate Check identity in "
                    "audit-plan.json: "
                    f"{check.check_id}"
                )

            result[
                check.check_id
            ] = (
                requirement_id,
                check,
            )

    return result


class _AuthoritativeCheck(
    NamedTuple
):
    """Controller-resolved current-cycle Check identity."""

    requirement_id: str
    origin: CheckOrigin
    check_spec: CandidateCheckSpec


def _current_check_index(
    *,
    plan: AuditPlanDocument,
    added_checks: tuple[
        PhaseBAddedCheckDocument,
        ...
    ],
) -> dict[
    str,
    _AuthoritativeCheck,
]:
    """Return the complete current Audit Cycle Check universe."""
    result: dict[
        str,
        _AuthoritativeCheck,
    ] = {}

    for (
        check_id,
        (
            requirement_id,
            plan_check,
        ),
    ) in _phase_a_check_index(
        plan
    ).items():
        result[
            check_id
        ] = _AuthoritativeCheck(
            requirement_id=(
                requirement_id
            ),
            origin="phase_a_planned",
            check_spec=(
                _candidate_spec_from_plan_check(
                    plan_check
                )
            ),
        )

    for added in added_checks:
        if added.check_id in result:
            raise CheckResultValidationError(
                "duplicate current-cycle Check identity: "
                f"{added.check_id}"
            )

        result[
            added.check_id
        ] = _AuthoritativeCheck(
            requirement_id=(
                added.requirement_id
            ),
            origin="phase_b_added",
            check_spec=(
                added.check_spec
            ),
        )

    return result


def _validate_execution_binding(
    *,
    task_directory: Path,
    document: CheckResultDocument,
) -> None:
    """Revalidate strong controlled-execution provenance when present."""

    execution = document.execution

    if (
        execution is None
        or execution.execution_id
        is None
    ):
        return

    execution_id = (
        execution.execution_id
    )

    try:
        provenance = (
            load_execution_provenance(
                task_directory=(
                    task_directory
                ),
                audit_cycle=(
                    document.audit_cycle
                ),
                execution_id=(
                    execution_id
                ),
            )
        )
    except (
        ControlledExecutionProvenanceError,
        FileNotFoundError,
    ) as exc:
        raise CheckResultValidationError(
            "Check Result references invalid "
            "controlled execution "
            f"{execution_id}"
        ) from exc

    comparisons = (
        (
            "execution_id",
            provenance.execution_id,
            execution_id,
        ),
        (
            "task_id",
            provenance.task_id,
            document.task_id,
        ),
        (
            "audit_cycle",
            provenance.audit_cycle,
            document.audit_cycle,
        ),
        (
            "requirement_revision_id",
            provenance.requirement_revision_id,
            document.requirement_revision_id,
        ),
        (
            "project_snapshot_id",
            provenance.project_snapshot_id,
            document.project_snapshot_id,
        ),
        (
            "requirement_id",
            provenance.requirement_id,
            document.requirement_id,
        ),
        (
            "check_id",
            provenance.check_id,
            document.check_id,
        ),
        (
            "actual_method",
            provenance.requested_method,
            execution.actual_method,
        ),
        (
            "started_at",
            provenance.started_at,
            execution.started_at,
        ),
        (
            "completed_at",
            provenance.completed_at,
            execution.completed_at,
        ),
    )

    for (
        field_name,
        actual,
        expected,
    ) in comparisons:
        if actual == expected:
            continue

        raise CheckResultValidationError(
            "controlled execution "
            f"{field_name} does not match "
            f"Check Result: {execution_id}"
        )

    expected_tools = (
        provenance.executable_path,
    )

    if (
        execution.tools
        != expected_tools
    ):
        raise CheckResultValidationError(
            "controlled execution tools do "
            "not match Check Result: "
            f"{execution_id}"
        )


def _validate_evidence_bindings(
    *,
    task_directory: Path,
    document: CheckResultDocument,
) -> None:
    for evidence_id in (
        document.evidence_ids
    ):
        try:
            evidence = load_evidence(
                task_directory=task_directory,
                audit_cycle=(
                    document.audit_cycle
                ),
                evidence_id=evidence_id,
            )
        except (
            EvidenceStoreError,
            FileNotFoundError,
        ) as exc:
            raise CheckResultValidationError(
                "Check Result references invalid "
                f"Evidence {evidence_id}"
            ) from exc

        if (
            evidence.requirement_id
            != document.requirement_id
        ):
            raise CheckResultValidationError(
                "Evidence requirement_id does not "
                "match Check Result: "
                f"{evidence_id}"
            )

        if (
            evidence.requirement_revision_id
            != document.requirement_revision_id
        ):
            raise CheckResultValidationError(
                "Evidence requirement_revision_id "
                "does not match Check Result: "
                f"{evidence_id}"
            )

        if (
            evidence.project_snapshot_id
            != document.project_snapshot_id
        ):
            raise CheckResultValidationError(
                "Evidence project_snapshot_id does "
                "not match Check Result: "
                f"{evidence_id}"
            )

        if (
            document.execution
            is not None
            and document.execution.execution_id
            is not None
            and evidence.source_execution_id
            != document.execution.execution_id
        ):
            raise CheckResultValidationError(
                "Evidence source_execution_id "
                "does not match Check Result "
                "controlled execution: "
                f"{evidence_id}"
            )


def _validate_document(
    *,
    task_directory: Path,
    expected_task_id: str,
    document: CheckResultDocument,
) -> None:
    """Revalidate one Check Result against the complete Check universe."""
    context = load_audit_context(
        task_directory=task_directory,
        audit_cycle=document.audit_cycle,
    )

    if (
        document.requirement_revision_id
        != context.requirement_revision_id
    ):
        raise CheckResultValidationError(
            "Check Result requirement revision "
            "does not match audit context"
        )

    if (
        document.project_snapshot_id
        != context.project_snapshot_id
    ):
        raise CheckResultValidationError(
            "Check Result project snapshot "
            "does not match audit context"
        )

    plan = load_audit_plan(
        task_directory=task_directory,
        audit_cycle=document.audit_cycle,
        expected_task_id=(
            expected_task_id
        ),
    )

    if document.task_id != plan.task_id:
        raise CheckResultValidationError(
            "Check Result task_id does not "
            "match audit plan"
        )

    added_checks = (
        list_phase_b_added_checks(
            task_directory=(
                task_directory
            ),
            audit_cycle=(
                document.audit_cycle
            ),
            expected_task_id=(
                expected_task_id
            ),
        )
    )

    index = _current_check_index(
        plan=plan,
        added_checks=(
            added_checks
        ),
    )

    authoritative = index.get(
        document.check_id
    )

    if authoritative is None:
        raise CheckResultValidationError(
            "unknown current-cycle Check ID: "
            f"{document.check_id}"
        )

    if (
        document.requirement_id
        != authoritative.requirement_id
    ):
        raise CheckResultValidationError(
            "Check Result requirement_id does "
            "not match authoritative Check"
        )

    if (
        document.origin
        != authoritative.origin
    ):
        raise CheckResultValidationError(
            "Check Result origin does not "
            "match authoritative Check"
        )

    if (
        document.check_spec
        != authoritative.check_spec
    ):
        raise CheckResultValidationError(
            "Check Result check_spec must "
            "exactly match authoritative Check"
        )

    known_check_ids = set(
        index
    )

    for related_id in (
        document.related_check_ids
    ):
        if related_id not in known_check_ids:
            raise CheckResultValidationError(
                "related_check_ids references "
                "unknown current-cycle Check: "
                f"{related_id}"
            )

    _validate_execution_binding(
        task_directory=task_directory,
        document=document,
    )

    _validate_evidence_bindings(
        task_directory=task_directory,
        document=document,
    )


def persist_check_result(
    *,
    task_directory: Path,
    audit_cycle: int,
    expected_task_id: str,
    check_id: str,
    disposition: CheckDisposition,
    disposition_reason: str | None = None,
    related_check_ids: tuple[str, ...] = (),
    execution: CheckExecution | None = None,
    outcome: EvidenceResult | None = None,
    evidence_ids: tuple[str, ...] = (),
) -> CheckResultDocument:
    """Persist one authoritative Result for any registered current-cycle Check.

    The caller supplies only the Check identity and observed result fields.
    Requirement identity, origin, and check_spec are resolved mechanically by
    the Controller from immutable Phase A planning or Phase B registration.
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

    added_checks = (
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

    index = _current_check_index(
        plan=plan,
        added_checks=(
            added_checks
        ),
    )

    authoritative = index.get(
        check_id
    )

    if authoritative is None:
        raise CheckResultValidationError(
            "unknown current-cycle Check ID: "
            f"{check_id}"
        )

    try:
        document = CheckResultDocument(
            schema_version=SCHEMA_VERSION,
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
                authoritative
                .requirement_id
            ),
            origin=(
                authoritative.origin
            ),
            check_spec=(
                authoritative.check_spec
            ),
            disposition=disposition,
            disposition_reason=(
                disposition_reason
            ),
            related_check_ids=(
                related_check_ids
            ),
            execution=execution,
            outcome=outcome,
            evidence_ids=evidence_ids,
        )
    except ValidationError as exc:
        raise CheckResultSchemaError(
            str(exc)
        ) from exc

    _validate_document(
        task_directory=task_directory,
        expected_task_id=(
            expected_task_id
        ),
        document=document,
    )

    target = check_result_path(
        task_directory,
        audit_cycle=audit_cycle,
        check_id=check_id,
    )

    if target.exists():
        raise CheckResultConflictError(
            "Check Result is immutable and "
            f"already exists: {target}"
        )

    atomic_write_json(
        target,
        document.model_dump(
            mode="json"
        ),
    )

    return document


def persist_phase_a_check_result(
    *,
    task_directory: Path,
    audit_cycle: int,
    expected_task_id: str,
    check_id: str,
    disposition: CheckDisposition,
    disposition_reason: str | None = None,
    related_check_ids: tuple[str, ...] = (),
    execution: CheckExecution | None = None,
    outcome: EvidenceResult | None = None,
    evidence_ids: tuple[str, ...] = (),
) -> CheckResultDocument:
    """Backward-compatible wrapper restricted to frozen Phase A Checks."""
    plan = load_audit_plan(
        task_directory=task_directory,
        audit_cycle=audit_cycle,
        expected_task_id=(
            expected_task_id
        ),
    )

    if check_id not in _phase_a_check_index(
        plan
    ):
        raise CheckResultValidationError(
            "unknown Phase A Check ID: "
            f"{check_id}"
        )

    return persist_check_result(
        task_directory=task_directory,
        audit_cycle=audit_cycle,
        expected_task_id=(
            expected_task_id
        ),
        check_id=check_id,
        disposition=disposition,
        disposition_reason=(
            disposition_reason
        ),
        related_check_ids=(
            related_check_ids
        ),
        execution=execution,
        outcome=outcome,
        evidence_ids=evidence_ids,
    )


def load_check_result(
    *,
    task_directory: Path,
    audit_cycle: int,
    expected_task_id: str,
    check_id: str,
) -> CheckResultDocument:
    """Load and revalidate one authoritative Check Result."""
    target = check_result_path(
        task_directory,
        audit_cycle=audit_cycle,
        check_id=check_id,
    )

    try:
        payload = load_json_object(
            target
        )
    except RuntimeJsonError as exc:
        raise CheckResultSchemaError(
            str(exc)
        ) from exc

    try:
        document = (
            CheckResultDocument
            .model_validate(payload)
        )
    except ValidationError as exc:
        raise CheckResultSchemaError(
            str(exc)
        ) from exc

    if document.check_id != check_id:
        raise CheckResultValidationError(
            "Check Result check_id does not "
            "match requested identity"
        )

    if (
        document.audit_cycle
        != audit_cycle
    ):
        raise CheckResultValidationError(
            "Check Result audit_cycle does not "
            "match storage cycle"
        )

    _validate_document(
        task_directory=task_directory,
        expected_task_id=(
            expected_task_id
        ),
        document=document,
    )

    return document


def list_check_results(
    *,
    task_directory: Path,
    audit_cycle: int,
    expected_task_id: str,
) -> tuple[
    CheckResultDocument,
    ...
]:
    """Load all persisted Check Results in deterministic Check-ID order."""
    directory = checks_directory(
        task_directory,
        audit_cycle,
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

    return tuple(
        load_check_result(
            task_directory=task_directory,
            audit_cycle=audit_cycle,
            expected_task_id=(
                expected_task_id
            ),
            check_id=check_id,
        )
        for _, check_id in sorted(
            candidates
        )
    )
