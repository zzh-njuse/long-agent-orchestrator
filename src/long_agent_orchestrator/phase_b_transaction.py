"""Durable transaction journal for Task Audit Phase B persistence.

Phase B candidate output is preflighted before this module is entered.

This journal then freezes the exact authoritative write set and controlled
execution reservations before any CHK, EVID, Check Result, or EXEC artifact is
created.

The transaction model is intentionally recovery-oriented rather than rollback-
oriented:

    immutable intent
        ->
    authoritative writes
        ->
    immutable commit marker

An intent without a commit marker is an incomplete transaction. Ordinary Phase
B processing must fail closed until that transaction is reconciled.

Reconciliation creates or reuses exactly the artifacts and controlled
executions frozen by the durable transaction intent.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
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

from long_agent_orchestrator.audit_execution_workspace import (
    audit_execution_workspace_path,
)
from long_agent_orchestrator.audit_plan import (
    AuditPlanDocument,
    load_audit_plan,
)
from long_agent_orchestrator.audit_runtime import (
    audit_cycle_directory,
    load_audit_context,
)
from long_agent_orchestrator.audit_snapshot_guard import (
    assert_audit_cycle_snapshot_current,
)
from long_agent_orchestrator.check_result import (
    CheckExecution,
    check_result_path,
    load_check_result,
    persist_check_result,
)
from long_agent_orchestrator.controlled_execution_environment_unavailable import (
    EnvironmentUnavailableExecutionDocument,
    load_environment_unavailable_execution,
)
from long_agent_orchestrator.controlled_execution_provenance import (
    ControlledExecutionProvenanceDocument,
    execution_provenance_path,
    load_execution_provenance,
    next_execution_id,
)
from long_agent_orchestrator.controlled_execution_service import (
    execute_candidate_controlled_request,
)
from long_agent_orchestrator.evidence_store import (
    evidence_path,
    load_evidence,
    next_evidence_id,
    persist_reserved_evidence,
)
from long_agent_orchestrator.phase_b_candidate_digest import (
    candidate_phase_b_turn_digest,
)
from long_agent_orchestrator.phase_b_candidate_digest import (
    canonical_phase_b_payload_digest as _canonical_digest,
)
from long_agent_orchestrator.phase_b_check_registry import (
    list_phase_b_added_checks,
    load_phase_b_added_check,
    persist_reserved_phase_b_added_check,
    phase_b_added_check_path,
)
from long_agent_orchestrator.phase_b_execution_evidence import (
    PhaseBExecutionEvidenceResolutionError,
    authoritative_result_evidence_ids,
    canonical_result_candidate_payload,
)
from long_agent_orchestrator.phase_b_ingestion import (
    PhaseBPreflightResult,
)
from long_agent_orchestrator.phase_b_protocol import (
    CandidatePhaseBTurn,
)
from long_agent_orchestrator.runtime_json import (
    RuntimeJsonError,
    atomic_write_json,
    load_json_object,
)

SCHEMA_VERSION = 1

_ExecutedReservationDocument = (
    ControlledExecutionProvenanceDocument
    | EnvironmentUnavailableExecutionDocument
)

_TRANSACTION_ID_RE = re.compile(
    r"^PBTXN-(?P<number>[0-9]{6})$"
)

_AUDIT_CYCLE_DIR_RE = re.compile(
    r"^cycle-[0-9]{3,6}$"
)

_DIGEST_RE = re.compile(
    r"^[0-9a-f]{64}$"
)

_CHECK_ID_RE = re.compile(
    r"^CHK-[0-9]{6}$"
)

_EVIDENCE_ID_RE = re.compile(
    r"^EVID-[0-9]{6}$"
)

_EXECUTION_ID_RE = re.compile(
    r"^EXEC-(?P<number>[0-9]{6})$"
)


def _execution_id_number(
    execution_id: str,
) -> int:
    """Return the numeric component of one strict EXEC identity."""

    match = _EXECUTION_ID_RE.fullmatch(
        execution_id
    )

    if match is None:
        raise ValueError(
            "execution_id must use "
            "EXEC-000001 format"
        )

    return int(
        match.group(
            "number"
        )
    )


PhaseBPlannedWriteKind = Literal[
    "phase_b_added_check",
    "task_auditor_evidence",
    "check_result",
]

PhaseBSourceActionKind = Literal[
    "add_check_proposal",
    "observation",
    "check_result_proposal",
]


class PhaseBTransactionError(
    ValueError
):
    """Base error for Phase B transaction journal operations."""


class PhaseBControlledExecutionPendingError(
    PhaseBTransactionError
):
    """Transaction contains EXEC work not yet supported by reconciliation."""


class PhaseBTransactionSchemaError(
    PhaseBTransactionError
):
    """Persisted transaction JSON violates its strict schema."""


class PhaseBTransactionIntegrityError(
    PhaseBTransactionError
):
    """Transaction state conflicts with authoritative audit runtime."""


class PhaseBTransactionConflictError(
    PhaseBTransactionError
):
    """An immutable transaction artifact already exists."""


class PhaseBIncompleteTransactionError(
    PhaseBTransactionError
):
    """A previous Phase B transaction has not reached its commit marker."""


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
            f"{field_name} must be a valid ISO-8601 datetime"
        ) from exc

    if parsed.tzinfo is None:
        raise ValueError(
            f"{field_name} must include timezone information"
        )


class PhaseBPlannedWrite(
    BaseModel
):
    """One exact authoritative artifact reserved by a Phase B transaction."""

    model_config = ConfigDict(
        extra="forbid",
        frozen=True,
    )

    operation_index: int = Field(
        ge=1,
    )

    kind: PhaseBPlannedWriteKind

    artifact_id: str

    requirement_id: str = Field(
        pattern=(
            r"^[A-Za-z0-9]"
            r"[A-Za-z0-9._-]*$"
        ),
    )

    check_id: str = Field(
        pattern=r"^CHK-[0-9]{6}$",
    )

    source_action_kind: (
        PhaseBSourceActionKind
    )

    source_action_index: int = Field(
        ge=1,
    )

    candidate_payload_digest: str = Field(
        pattern=r"^[0-9a-f]{64}$",
    )

    @model_validator(
        mode="after",
    )
    def _binding_contract(
        self,
    ) -> PhaseBPlannedWrite:
        expected_source = {
            "phase_b_added_check": (
                "add_check_proposal"
            ),
            "task_auditor_evidence": (
                "observation"
            ),
            "check_result": (
                "check_result_proposal"
            ),
        }[
            self.kind
        ]

        if (
            self.source_action_kind
            != expected_source
        ):
            raise ValueError(
                "source_action_kind does not "
                f"match planned write kind {self.kind}"
            )

        if self.kind == "task_auditor_evidence":
            if (
                _EVIDENCE_ID_RE.fullmatch(
                    self.artifact_id
                )
                is None
            ):
                raise ValueError(
                    "Task-Auditor Evidence write "
                    "requires EVID-000001 artifact_id"
                )
        else:
            if (
                _CHECK_ID_RE.fullmatch(
                    self.artifact_id
                )
                is None
            ):
                raise ValueError(
                    "Check write requires "
                    "CHK-000001 artifact_id"
                )

            if (
                self.artifact_id
                != self.check_id
            ):
                raise ValueError(
                    "Check artifact_id must "
                    "match check_id"
                )

        return self


class PhaseBPlannedExecution(
    BaseModel
):
    """One exact controlled execution reserved by a Phase B transaction."""

    model_config = ConfigDict(
        extra="forbid",
        frozen=True,
    )

    execution_id: str = Field(
        pattern=r"^EXEC-[0-9]{6}$",
    )

    requirement_id: str = Field(
        pattern=(
            r"^[A-Za-z0-9]"
            r"[A-Za-z0-9._-]*$"
        ),
    )

    check_id: str = Field(
        pattern=r"^CHK-[0-9]{6}$",
    )

    source_action_index: int = Field(
        ge=1,
    )

    candidate_payload_digest: str = Field(
        pattern=r"^[0-9a-f]{64}$",
    )


class PhaseBTransactionIntent(
    BaseModel
):
    """Immutable durable intent created before authoritative Phase B writes."""

    model_config = ConfigDict(
        extra="forbid",
        frozen=True,
    )

    schema_version: int = (
        SCHEMA_VERSION
    )

    transaction_id: str = Field(
        pattern=r"^PBTXN-[0-9]{6}$",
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

    candidate_digest: str = Field(
        pattern=r"^[0-9a-f]{64}$",
    )

    candidate_turn: CandidatePhaseBTurn

    created_at: str = Field(
        min_length=1,
    )

    planned_writes: tuple[
        PhaseBPlannedWrite,
        ...
    ] = ()

    planned_executions: tuple[
        PhaseBPlannedExecution,
        ...
    ] = ()

    @model_validator(
        mode="after",
    )
    def _intent_contract(
        self,
    ) -> PhaseBTransactionIntent:
        if (
            self.schema_version
            != SCHEMA_VERSION
        ):
            raise ValueError(
                "schema_version must be "
                f"{SCHEMA_VERSION}"
            )

        _validate_timestamp(
            self.created_at,
            field_name="created_at",
        )

        actual_candidate_digest = (
            candidate_phase_b_turn_digest(
                self.candidate_turn
            )
        )

        if (
            actual_candidate_digest
            != self.candidate_digest
        ):
            raise ValueError(
                "candidate_turn does not match "
                "candidate_digest"
            )

        expected_indexes = tuple(
            range(
                1,
                len(
                    self.planned_writes
                )
                + 1,
            )
        )

        actual_indexes = tuple(
            write.operation_index
            for write in (
                self.planned_writes
            )
        )

        if (
            actual_indexes
            != expected_indexes
        ):
            raise ValueError(
                "planned_writes operation_index "
                "must be contiguous from 1"
            )

        if (
            len(
                self.planned_executions
            )
            != len(
                self.candidate_turn
                .execution_requests
            )
        ):
            raise ValueError(
                "planned execution count must match "
                "candidate execution request count"
            )

        expected_execution_indexes = tuple(
            range(
                1,
                len(
                    self.planned_executions
                )
                + 1,
            )
        )

        actual_execution_indexes = tuple(
            execution.source_action_index
            for execution in (
                self.planned_executions
            )
        )

        if (
            actual_execution_indexes
            != expected_execution_indexes
        ):
            raise ValueError(
                "planned execution source_action_index "
                "must be contiguous from 1"
            )

        execution_ids = tuple(
            execution.execution_id
            for execution in (
                self.planned_executions
            )
        )

        if (
            len(
                execution_ids
            )
            != len(
                set(
                    execution_ids
                )
            )
        ):
            raise ValueError(
                "planned executions must not "
                "reuse execution_id"
            )

        execution_numbers = tuple(
            _execution_id_number(
                execution_id
            )
            for execution_id in (
                execution_ids
            )
        )

        if execution_numbers:
            expected_execution_numbers = tuple(
                range(
                    execution_numbers[
                        0
                    ],
                    execution_numbers[
                        0
                    ]
                    + len(
                        execution_numbers
                    ),
                )
            )

            if (
                execution_numbers
                != expected_execution_numbers
            ):
                raise ValueError(
                    "planned execution IDs must "
                    "form one contiguous sequence"
                )

        for planned_execution in (
            self.planned_executions
        ):
            index = (
                planned_execution
                .source_action_index
                - 1
            )

            request = (
                self.candidate_turn
                .execution_requests[
                    index
                ]
            )

            if (
                request.check_id
                != planned_execution
                .check_id
            ):
                raise ValueError(
                    "planned execution Check does "
                    "not match candidate action"
                )

            actual_request_digest = (
                _canonical_digest(
                    request.model_dump(
                        mode="json"
                    )
                )
            )

            if (
                actual_request_digest
                != planned_execution
                .candidate_payload_digest
            ):
                raise ValueError(
                    "planned execution payload does "
                    "not match candidate action"
                )

        artifact_ids = tuple(
            write.artifact_id
            for write in (
                self.planned_writes
            )
        )

        if (
            len(
                artifact_ids
            )
            != len(
                set(
                    artifact_ids
                )
            )
        ):
            raise ValueError(
                "planned_writes must not "
                "reuse artifact_id"
            )

        action_bindings = tuple(
            (
                write.source_action_kind,
                write.source_action_index,
            )
            for write in (
                self.planned_writes
            )
        )

        if (
            len(
                action_bindings
            )
            != len(
                set(
                    action_bindings
                )
            )
        ):
            raise ValueError(
                "one candidate action may reserve "
                "at most one authoritative artifact"
            )

        return self


class PhaseBTransactionCommit(
    BaseModel
):
    """Immutable marker proving all writes in one intent were reconciled."""

    model_config = ConfigDict(
        extra="forbid",
        frozen=True,
    )

    schema_version: int = (
        SCHEMA_VERSION
    )

    transaction_id: str = Field(
        pattern=r"^PBTXN-[0-9]{6}$",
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

    candidate_digest: str = Field(
        pattern=r"^[0-9a-f]{64}$",
    )

    committed_at: str = Field(
        min_length=1,
    )

    @model_validator(
        mode="after",
    )
    def _commit_contract(
        self,
    ) -> PhaseBTransactionCommit:
        if (
            self.schema_version
            != SCHEMA_VERSION
        ):
            raise ValueError(
                "schema_version must be "
                f"{SCHEMA_VERSION}"
            )

        _validate_timestamp(
            self.committed_at,
            field_name="committed_at",
        )

        return self


@dataclass(
    frozen=True,
    slots=True,
)
class PhaseBTransactionState:
    """Loaded state for one durable Phase B transaction."""

    intent: PhaseBTransactionIntent

    commit: (
        PhaseBTransactionCommit
        | None
    )

    @property
    def committed(
        self,
    ) -> bool:
        return (
            self.commit
            is not None
        )


def phase_b_transactions_directory(
    task_directory: Path,
    audit_cycle: int,
) -> Path:
    """Return the transaction journal directory for one Audit Cycle."""
    return (
        audit_cycle_directory(
            task_directory,
            audit_cycle,
        )
        / "phase-b-transactions"
    )


def phase_b_transaction_directory(
    task_directory: Path,
    *,
    audit_cycle: int,
    transaction_id: str,
) -> Path:
    """Return one PBTXN directory."""
    if (
        _TRANSACTION_ID_RE.fullmatch(
            transaction_id
        )
        is None
    ):
        raise ValueError(
            "transaction_id must use "
            "PBTXN-000001 format"
        )

    return (
        phase_b_transactions_directory(
            task_directory,
            audit_cycle,
        )
        / transaction_id
    )


def phase_b_transaction_intent_path(
    task_directory: Path,
    *,
    audit_cycle: int,
    transaction_id: str,
) -> Path:
    return (
        phase_b_transaction_directory(
            task_directory,
            audit_cycle=audit_cycle,
            transaction_id=(
                transaction_id
            ),
        )
        / "intent.json"
    )


def phase_b_transaction_commit_path(
    task_directory: Path,
    *,
    audit_cycle: int,
    transaction_id: str,
) -> Path:
    return (
        phase_b_transaction_directory(
            task_directory,
            audit_cycle=audit_cycle,
            transaction_id=(
                transaction_id
            ),
        )
        / "commit.json"
    )


def _load_intent(
    path: Path,
) -> PhaseBTransactionIntent:
    try:
        payload = load_json_object(
            path
        )
    except (
        RuntimeJsonError,
        FileNotFoundError,
    ) as exc:
        raise (
            PhaseBTransactionSchemaError(
                "cannot load Phase B "
                f"transaction intent: {exc}"
            )
        ) from exc

    try:
        return (
            PhaseBTransactionIntent
            .model_validate(
                payload
            )
        )
    except ValidationError as exc:
        raise (
            PhaseBTransactionSchemaError(
                str(
                    exc
                )
            )
        ) from exc


def _reserved_execution_numbers(
    task_directory: Path,
) -> tuple[
    int,
    ...
]:
    """Return task-global durable PBTXN EXEC reservations.

    Persisted EXEC documents are tracked by controlled-execution provenance.
    This scan covers the other half of the identity space: EXEC identities
    durably reserved by PBTXN intents but not necessarily executed yet.

    Duplicate reservations across transactions fail closed.
    """

    root = (
        task_directory
        / "audit"
    )

    if not root.exists():
        return ()

    identities: dict[
        str,
        Path,
    ] = {}

    numbers: list[
        int
    ] = []

    for cycle_directory in sorted(
        root.iterdir()
    ):
        if not cycle_directory.is_dir():
            continue

        if (
            _AUDIT_CYCLE_DIR_RE
            .fullmatch(
                cycle_directory.name
            )
            is None
        ):
            continue

        transaction_root = (
            cycle_directory
            / "phase-b-transactions"
        )

        if not transaction_root.exists():
            continue

        for transaction_directory in sorted(
            transaction_root.iterdir()
        ):
            if not transaction_directory.is_dir():
                continue

            if (
                _TRANSACTION_ID_RE
                .fullmatch(
                    transaction_directory.name
                )
                is None
            ):
                continue

            intent_path = (
                transaction_directory
                / "intent.json"
            )

            intent = _load_intent(
                intent_path
            )

            for planned_execution in (
                intent.planned_executions
            ):
                execution_id = (
                    planned_execution
                    .execution_id
                )

                previous = identities.get(
                    execution_id
                )

                if previous is not None:
                    raise PhaseBTransactionIntegrityError(
                        "duplicate durable EXEC reservation "
                        f"{execution_id}: "
                        f"{previous} and {intent_path}"
                    )

                identities[
                    execution_id
                ] = intent_path

                numbers.append(
                    _execution_id_number(
                        execution_id
                    )
                )

    return tuple(
        numbers
    )


def _next_unreserved_execution_id(
    task_directory: Path,
) -> str:
    """Allocate after both persisted EXECs and durable PBTXN reservations."""

    persisted_next_number = (
        _execution_id_number(
            next_execution_id(
                task_directory
            )
        )
    )

    reserved_numbers = (
        _reserved_execution_numbers(
            task_directory
        )
    )

    reserved_next_number = (
        max(
            reserved_numbers,
            default=0,
        )
        + 1
    )

    next_number = max(
        persisted_next_number,
        reserved_next_number,
    )

    if next_number > 999999:
        raise PhaseBTransactionError(
            "EXEC ID space exhausted"
        )

    return (
        f"EXEC-{next_number:06d}"
    )


def _load_commit(
    path: Path,
) -> (
    PhaseBTransactionCommit
    | None
):
    if not path.exists():
        return None

    try:
        payload = load_json_object(
            path
        )
    except RuntimeJsonError as exc:
        raise (
            PhaseBTransactionSchemaError(
                "cannot load Phase B "
                f"transaction commit: {exc}"
            )
        ) from exc

    try:
        return (
            PhaseBTransactionCommit
            .model_validate(
                payload
            )
        )
    except ValidationError as exc:
        raise (
            PhaseBTransactionSchemaError(
                str(
                    exc
                )
            )
        ) from exc


def _current_check_requirement_bindings(
    *,
    task_directory: Path,
    audit_cycle: int,
    expected_task_id: str,
    plan: AuditPlanDocument,
) -> dict[
    str,
    str,
]:
    """Return authoritative current-cycle Check → Requirement bindings."""

    bindings: dict[
        str,
        str,
    ] = {}

    for (
        requirement_id,
        requirement_plan,
    ) in plan.requirements.items():
        for check in (
            requirement_plan.checks
        ):
            if check.check_id in bindings:
                raise PhaseBTransactionIntegrityError(
                    "duplicate Check identity "
                    "in audit-plan.json: "
                    f"{check.check_id}"
                )

            bindings[
                check.check_id
            ] = requirement_id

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

    for added in added_checks:
        if added.check_id in bindings:
            raise PhaseBTransactionIntegrityError(
                "duplicate current-cycle "
                "Check identity: "
                f"{added.check_id}"
            )

        bindings[
            added.check_id
        ] = (
            added.requirement_id
        )

    return bindings


def _validate_intent_runtime_context(
    *,
    task_directory: Path,
    audit_cycle: int,
    expected_task_id: str,
    intent: PhaseBTransactionIntent,
) -> AuditPlanDocument:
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

    if (
        intent.task_id
        != plan.task_id
    ):
        raise PhaseBTransactionIntegrityError(
            "transaction task_id does not "
            "match audit plan"
        )

    if (
        intent.audit_cycle
        != audit_cycle
    ):
        raise PhaseBTransactionIntegrityError(
            "transaction audit_cycle does "
            "not match storage cycle"
        )

    if (
        intent.requirement_revision_id
        != context.requirement_revision_id
    ):
        raise PhaseBTransactionIntegrityError(
            "transaction Requirement Revision "
            "does not match audit context"
        )

    if (
        intent.project_snapshot_id
        != context.project_snapshot_id
    ):
        raise PhaseBTransactionIntegrityError(
            "transaction Project Snapshot "
            "does not match audit context"
        )

    check_requirements = (
        _current_check_requirement_bindings(
            task_directory=(
                task_directory
            ),
            audit_cycle=audit_cycle,
            expected_task_id=(
                expected_task_id
            ),
            plan=plan,
        )
    )

    for planned_execution in (
        intent.planned_executions
    ):
        authoritative_requirement_id = (
            check_requirements.get(
                planned_execution
                .check_id
            )
        )

        if (
            authoritative_requirement_id
            is None
        ):
            raise PhaseBTransactionIntegrityError(
                "planned execution references "
                "unknown current-cycle Check: "
                f"{planned_execution.check_id}"
            )

        if (
            planned_execution
            .requirement_id
            != authoritative_requirement_id
        ):
            raise PhaseBTransactionIntegrityError(
                "planned execution Requirement "
                "does not match authoritative Check: "
                f"{planned_execution.check_id}"
            )

    return plan


def load_phase_b_transaction(
    *,
    task_directory: Path,
    audit_cycle: int,
    expected_task_id: str,
    transaction_id: str,
) -> PhaseBTransactionState:
    """Load and strictly revalidate one transaction journal entry."""
    intent_path = (
        phase_b_transaction_intent_path(
            task_directory,
            audit_cycle=(
                audit_cycle
            ),
            transaction_id=(
                transaction_id
            ),
        )
    )

    intent = _load_intent(
        intent_path
    )

    if (
        intent.transaction_id
        != transaction_id
    ):
        raise PhaseBTransactionIntegrityError(
            "intent transaction_id does not "
            "match directory identity"
        )

    _validate_intent_runtime_context(
        task_directory=task_directory,
        audit_cycle=audit_cycle,
        expected_task_id=(
            expected_task_id
        ),
        intent=intent,
    )

    commit = _load_commit(
        phase_b_transaction_commit_path(
            task_directory,
            audit_cycle=audit_cycle,
            transaction_id=(
                transaction_id
            ),
        )
    )

    if commit is not None:
        expected = (
            intent.transaction_id,
            intent.task_id,
            intent.audit_cycle,
            intent.requirement_revision_id,
            intent.project_snapshot_id,
            intent.candidate_digest,
        )

        actual = (
            commit.transaction_id,
            commit.task_id,
            commit.audit_cycle,
            commit.requirement_revision_id,
            commit.project_snapshot_id,
            commit.candidate_digest,
        )

        if actual != expected:
            raise PhaseBTransactionIntegrityError(
                "commit marker does not "
                "match transaction intent"
            )

    return PhaseBTransactionState(
        intent=intent,
        commit=commit,
    )


def list_phase_b_transactions(
    *,
    task_directory: Path,
    audit_cycle: int,
    expected_task_id: str,
) -> tuple[
    PhaseBTransactionState,
    ...
]:
    """Load the contiguous PBTXN sequence for one Audit Cycle."""
    root = (
        phase_b_transactions_directory(
            task_directory,
            audit_cycle,
        )
    )

    if not root.exists():
        return ()

    candidates: list[
        tuple[
            int,
            str,
        ]
    ] = []

    for path in root.iterdir():
        if not path.is_dir():
            continue

        match = (
            _TRANSACTION_ID_RE
            .fullmatch(
                path.name
            )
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
                path.name,
            )
        )

    candidates.sort()

    states: list[
        PhaseBTransactionState
    ] = []

    for offset, (
        number,
        transaction_id,
    ) in enumerate(
        candidates,
        start=1,
    ):
        if number != offset:
            raise PhaseBTransactionIntegrityError(
                "Phase B transaction IDs must "
                "form one contiguous sequence: "
                f"expected PBTXN-{offset:06d}, "
                f"found {transaction_id}"
            )

        states.append(
            load_phase_b_transaction(
                task_directory=(
                    task_directory
                ),
                audit_cycle=audit_cycle,
                expected_task_id=(
                    expected_task_id
                ),
                transaction_id=(
                    transaction_id
                ),
            )
        )

    return tuple(
        states
    )


def find_incomplete_phase_b_transaction(
    *,
    task_directory: Path,
    audit_cycle: int,
    expected_task_id: str,
) -> (
    PhaseBTransactionState
    | None
):
    """Return the sole incomplete transaction, failing on corrupted multiplicity."""
    states = (
        list_phase_b_transactions(
            task_directory=(
                task_directory
            ),
            audit_cycle=audit_cycle,
            expected_task_id=(
                expected_task_id
            ),
        )
    )

    incomplete = tuple(
        state
        for state in states
        if not state.committed
    )

    if len(
        incomplete
    ) > 1:
        raise PhaseBTransactionIntegrityError(
            "multiple incomplete Phase B "
            "transactions exist"
        )

    if not incomplete:
        return None

    return incomplete[0]


def _assert_preflight_matches_turn(
    *,
    turn: CandidatePhaseBTurn,
    preflight: PhaseBPreflightResult,
) -> None:
    if (
        preflight.add_check_proposals
        != turn.add_check_proposals
    ):
        raise PhaseBTransactionIntegrityError(
            "preflight added Checks do not "
            "match candidate turn"
        )

    if (
        tuple(
            item.candidate
            for item in (
                preflight.observations
            )
        )
        != turn.observations
    ):
        raise PhaseBTransactionIntegrityError(
            "preflight observations do not "
            "match candidate turn"
        )

    if (
        tuple(
            item.candidate
            for item in (
                preflight
                .check_result_proposals
            )
        )
        != turn.check_result_proposals
    ):
        raise PhaseBTransactionIntegrityError(
            "preflight Check Results do not "
            "match candidate turn"
        )

    if (
        tuple(
            item.candidate
            for item in (
                preflight
                .execution_requests
            )
        )
        != turn.execution_requests
    ):
        raise PhaseBTransactionIntegrityError(
            "preflight execution requests do not "
            "match candidate turn"
        )

    if (
        preflight.phase_complete_requested
        != turn.phase_complete
    ):
        raise PhaseBTransactionIntegrityError(
            "preflight terminal claim does "
            "not match candidate turn"
        )


def _phase_a_check_count(
    plan: AuditPlanDocument,
) -> int:
    return sum(
        len(
            requirement_plan.checks
        )
        for requirement_plan in (
            plan.requirements.values()
        )
    )


def _build_planned_writes(
    *,
    task_directory: Path,
    plan: AuditPlanDocument,
    audit_cycle: int,
    expected_task_id: str,
    requirement_revision_id: str,
    project_snapshot_id: str,
    turn: CandidatePhaseBTurn,
    preflight: PhaseBPreflightResult,
) -> tuple[
    PhaseBPlannedWrite,
    ...
]:
    existing_added = (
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

    next_check_number = (
        _phase_a_check_count(
            plan
        )
        + len(
            existing_added
        )
        + 1
    )

    added_count = len(
        turn.add_check_proposals
    )

    if (
        next_check_number
        + added_count
        - 1
        > 999999
    ):
        raise PhaseBTransactionError(
            "Check ID space exhausted"
        )

    next_evidence = (
        next_evidence_id(
            task_directory
        )
    )

    evidence_number = int(
        next_evidence.split(
            "-",
            maxsplit=1,
        )[1]
    )

    observation_count = len(
        turn.observations
    )

    if (
        evidence_number
        + observation_count
        - 1
        > 999999
    ):
        raise PhaseBTransactionError(
            "Evidence ID space exhausted"
        )

    writes: list[
        PhaseBPlannedWrite
    ] = []

    operation_index = 1

    for source_index, proposal in enumerate(
        turn.add_check_proposals,
        start=1,
    ):
        check_id = (
            f"CHK-{next_check_number:06d}"
        )

        writes.append(
            PhaseBPlannedWrite(
                operation_index=(
                    operation_index
                ),
                kind=(
                    "phase_b_added_check"
                ),
                artifact_id=check_id,
                requirement_id=(
                    proposal.requirement_id
                ),
                check_id=check_id,
                source_action_kind=(
                    "add_check_proposal"
                ),
                source_action_index=(
                    source_index
                ),
                candidate_payload_digest=(
                    _canonical_digest(
                        proposal.model_dump(
                            mode="json"
                        )
                    )
                ),
            )
        )

        next_check_number += 1
        operation_index += 1

    for source_index, resolved_observation in enumerate(
        preflight.observations,
        start=1,
    ):
        observation = (
            resolved_observation.candidate
        )

        evidence_id = (
            f"EVID-{evidence_number:06d}"
        )

        writes.append(
            PhaseBPlannedWrite(
                operation_index=(
                    operation_index
                ),
                kind=(
                    "task_auditor_evidence"
                ),
                artifact_id=(
                    evidence_id
                ),
                requirement_id=(
                    resolved_observation.requirement_id
                ),
                check_id=(
                    observation.check_id
                ),
                source_action_kind=(
                    "observation"
                ),
                source_action_index=(
                    source_index
                ),
                candidate_payload_digest=(
                    _canonical_digest(
                        observation.model_dump(
                            mode="json"
                        )
                    )
                ),
            )
        )

        evidence_number += 1
        operation_index += 1

    for source_index, resolved_result in enumerate(
        preflight.check_result_proposals,
        start=1,
    ):
        result_proposal = (
            resolved_result.candidate
        )

        # The digest binds the semantic payload the Controller will
        # persist, not the raw model echo: an execution-bound Result's
        # evidence_ids are Controller-accounted here, so a stale or
        # fabricated model echo can never be frozen into durable intent.
        try:
            result_payload = (
                canonical_result_candidate_payload(
                    task_directory=(
                        task_directory
                    ),
                    audit_cycle=(
                        audit_cycle
                    ),
                    proposal=(
                        result_proposal
                    ),
                    requirement_id=(
                        resolved_result
                        .requirement_id
                    ),
                    requirement_revision_id=(
                        requirement_revision_id
                    ),
                    project_snapshot_id=(
                        project_snapshot_id
                    ),
                )
            )
        except (
            PhaseBExecutionEvidenceResolutionError
        ) as exc:
            raise (
                PhaseBTransactionIntegrityError(
                    "cannot reserve an "
                    "execution-bound Check Result "
                    "write with no eligible "
                    "current-cycle Evidence: "
                    f"{exc}"
                )
            ) from exc

        writes.append(
            PhaseBPlannedWrite(
                operation_index=(
                    operation_index
                ),
                kind=(
                    "check_result"
                ),
                artifact_id=(
                    result_proposal.check_id
                ),
                requirement_id=(
                    resolved_result.requirement_id
                ),
                check_id=(
                    result_proposal.check_id
                ),
                source_action_kind=(
                    "check_result_proposal"
                ),
                source_action_index=(
                    source_index
                ),
                candidate_payload_digest=(
                    _canonical_digest(
                        result_payload
                    )
                ),
            )
        )

        operation_index += 1

    return tuple(
        writes
    )


def _build_planned_executions(
    *,
    task_directory: Path,
    preflight: PhaseBPreflightResult,
) -> tuple[
    PhaseBPlannedExecution,
    ...
]:
    if not preflight.execution_requests:
        return ()

    first_execution_id = (
        _next_unreserved_execution_id(
            task_directory
        )
    )

    first_number = (
        _execution_id_number(
            first_execution_id
        )
    )

    count = len(
        preflight.execution_requests
    )

    if (
        first_number
        + count
        - 1
        > 999999
    ):
        raise PhaseBTransactionError(
            "EXEC ID space exhausted"
        )

    planned: list[
        PhaseBPlannedExecution
    ] = []

    for source_index, resolved in enumerate(
        preflight.execution_requests,
        start=1,
    ):
        request = resolved.candidate

        planned.append(
            PhaseBPlannedExecution(
                execution_id=(
                    f"EXEC-{first_number:06d}"
                ),
                requirement_id=(
                    resolved.requirement_id
                ),
                check_id=(
                    request.check_id
                ),
                source_action_index=(
                    source_index
                ),
                candidate_payload_digest=(
                    _canonical_digest(
                        request.model_dump(
                            mode="json"
                        )
                    )
                ),
            )
        )

        first_number += 1

    return tuple(
        planned
    )


def create_phase_b_transaction_intent(
    *,
    repository_path: Path,
    task_directory: Path,
    audit_cycle: int,
    expected_task_id: str,
    turn: CandidatePhaseBTurn,
    preflight: PhaseBPreflightResult,
    created_at: str | None = None,
) -> PhaseBTransactionIntent:
    """Durably reserve one exact Phase B write set.

    The surrounding task-level Controller lock is expected to remain held from
    preflight through intent creation and later reconciliation.
    """
    existing_incomplete = (
        find_incomplete_phase_b_transaction(
            task_directory=(
                task_directory
            ),
            audit_cycle=audit_cycle,
            expected_task_id=(
                expected_task_id
            ),
        )
    )

    if (
        existing_incomplete
        is not None
    ):
        raise PhaseBIncompleteTransactionError(
            "cannot create a new Phase B "
            "transaction while "
            f"{existing_incomplete.intent.transaction_id} "
            "is incomplete"
        )

    _assert_preflight_matches_turn(
        turn=turn,
        preflight=preflight,
    )

    snapshot = (
        assert_audit_cycle_snapshot_current(
            repository_path=(
                repository_path
            ),
            task_directory=(
                task_directory
            ),
            audit_cycle=audit_cycle,
        )
    )

    context = load_audit_context(
        task_directory=(
            task_directory
        ),
        audit_cycle=audit_cycle,
    )

    plan = load_audit_plan(
        task_directory=(
            task_directory
        ),
        audit_cycle=audit_cycle,
        expected_task_id=(
            expected_task_id
        ),
    )

    if (
        snapshot.project_snapshot_id
        != context.project_snapshot_id
        or preflight.project_snapshot_id
        != context.project_snapshot_id
    ):
        raise PhaseBTransactionIntegrityError(
            "preflight, current Project Snapshot, "
            "and audit context must match"
        )

    existing = (
        list_phase_b_transactions(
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
            existing
        )
        + 1
    )

    if next_number > 999999:
        raise PhaseBTransactionError(
            "Phase B transaction ID "
            "space exhausted"
        )

    transaction_id = (
        f"PBTXN-{next_number:06d}"
    )

    intent = (
        PhaseBTransactionIntent(
            schema_version=(
                SCHEMA_VERSION
            ),
            transaction_id=(
                transaction_id
            ),
            task_id=(
                plan.task_id
            ),
            audit_cycle=(
                audit_cycle
            ),
            requirement_revision_id=(
                context
                .requirement_revision_id
            ),
            project_snapshot_id=(
                context
                .project_snapshot_id
            ),
            candidate_digest=(
                candidate_phase_b_turn_digest(
                    turn
                )
            ),
            candidate_turn=turn,
            created_at=(
                created_at
                if created_at is not None
                else datetime.now(
                    UTC
                ).isoformat()
            ),
            planned_writes=(
                _build_planned_writes(
                    task_directory=(
                        task_directory
                    ),
                    plan=plan,
                    audit_cycle=(
                        audit_cycle
                    ),
                    expected_task_id=(
                        expected_task_id
                    ),
                    requirement_revision_id=(
                        context
                        .requirement_revision_id
                    ),
                    project_snapshot_id=(
                        context
                        .project_snapshot_id
                    ),
                    turn=turn,
                    preflight=preflight,
                )
            ),
            planned_executions=(
                _build_planned_executions(
                    task_directory=(
                        task_directory
                    ),
                    preflight=preflight,
                )
            ),
        )
    )

    target = (
        phase_b_transaction_intent_path(
            task_directory,
            audit_cycle=(
                audit_cycle
            ),
            transaction_id=(
                transaction_id
            ),
        )
    )

    if target.exists():
        raise PhaseBTransactionConflictError(
            "Phase B transaction intent "
            "is immutable and already exists: "
            f"{target}"
        )

    atomic_write_json(
        target,
        intent.model_dump(
            mode="json"
        ),
    )

    return intent


def _validate_planned_artifact(
    *,
    task_directory: Path,
    audit_cycle: int,
    expected_task_id: str,
    intent: PhaseBTransactionIntent,
    write: PhaseBPlannedWrite,
) -> None:
    payload: dict[str, object]

    if (
        write.kind
        == "phase_b_added_check"
    ):
        document = (
            load_phase_b_added_check(
                task_directory=(
                    task_directory
                ),
                audit_cycle=audit_cycle,
                expected_task_id=(
                    expected_task_id
                ),
                check_id=(
                    write.artifact_id
                ),
            )
        )

        if (
            document.requirement_id
            != write.requirement_id
        ):
            raise PhaseBTransactionIntegrityError(
                "persisted added Check "
                "Requirement does not match intent"
            )

        payload = {
            "requirement_id": (
                document.requirement_id
            ),
            "check_spec": (
                document.check_spec
                .model_dump(
                    mode="json"
                )
            ),
        }

    elif (
        write.kind
        == "task_auditor_evidence"
    ):
        evidence = load_evidence(
            task_directory=(
                task_directory
            ),
            audit_cycle=audit_cycle,
            evidence_id=(
                write.artifact_id
            ),
        )

        if (
            evidence.requirement_id
            != write.requirement_id
            or evidence.requirement_revision_id
            != intent.requirement_revision_id
            or evidence.project_snapshot_id
            != intent.project_snapshot_id
            or evidence.producer
            != "task_auditor"
        ):
            raise PhaseBTransactionIntegrityError(
                "persisted Task-Auditor Evidence "
                "does not match transaction context"
            )

        payload = {
            "check_id": (
                write.check_id
            ),
            "evidence_type": (
                evidence.type
            ),
            "result": (
                evidence.result
            ),
            "summary": (
                evidence.summary
            ),
            "details": (
                evidence.details
            ),
            "artifacts": list(
                evidence.artifacts
            ),
        }
        if (
            evidence.source_execution_id
            is not None
        ):
            payload[
                "source_execution_id"
            ] = (
                evidence.source_execution_id
            )


    else:
        result = load_check_result(
            task_directory=(
                task_directory
            ),
            audit_cycle=audit_cycle,
            expected_task_id=(
                expected_task_id
            ),
            check_id=(
                write.check_id
            ),
        )

        if (
            result.requirement_id
            != write.requirement_id
        ):
            raise PhaseBTransactionIntegrityError(
                "persisted Check Result "
                "Requirement does not match intent"
            )

        payload = {
            "check_id": (
                result.check_id
            ),
            "disposition": (
                result.disposition
            ),
            "disposition_reason": (
                result.disposition_reason
            ),
            "related_check_ids": list(
                result.related_check_ids
            ),
            "outcome": (
                result.outcome
            ),
            "evidence_ids": list(
                result.evidence_ids
            ),
        }

        result_proposal = (
            intent
            .candidate_turn
            .check_result_proposals[
                write.source_action_index
                - 1
            ]
        )

        if (
            result_proposal.execution_id
            is not None
        ):
            if (
                result.execution
                is None
                or result.execution.execution_id
                != result_proposal.execution_id
            ):
                raise PhaseBTransactionIntegrityError(
                    "persisted Check Result "
                    "controlled execution does "
                    "not match transaction intent"
                )

            payload[
                "execution_id"
            ] = (
                result.execution
                .execution_id
            )

    actual_digest = (
        _canonical_digest(
            payload
        )
    )

    if (
        actual_digest
        != write.candidate_payload_digest
    ):
        raise PhaseBTransactionIntegrityError(
            "persisted artifact semantic "
            "payload does not match "
            f"transaction intent operation "
            f"{write.operation_index}"
        )


def commit_phase_b_transaction(
    *,
    task_directory: Path,
    audit_cycle: int,
    expected_task_id: str,
    transaction_id: str,
    committed_at: str | None = None,
) -> PhaseBTransactionCommit:
    """Create the final marker only after every planned artifact revalidates."""
    state = load_phase_b_transaction(
        task_directory=(
            task_directory
        ),
        audit_cycle=audit_cycle,
        expected_task_id=(
            expected_task_id
        ),
        transaction_id=(
            transaction_id
        ),
    )

    for planned_execution in (
        state.intent.planned_executions
    ):
        document = (
            _load_satisfied_planned_execution(
                task_directory=(
                    task_directory
                ),
                audit_cycle=audit_cycle,
                intent=state.intent,
                planned_execution=(
                    planned_execution
                ),
            )
        )

        if document is None:
            raise PhaseBControlledExecutionPendingError(
                "missing reserved controlled "
                "execution provenance or "
                "environment-unavailable record: "
                f"{planned_execution.execution_id}"
            )

    for write in (
        state.intent.planned_writes
    ):
        _validate_planned_artifact(
            task_directory=(
                task_directory
            ),
            audit_cycle=audit_cycle,
            expected_task_id=(
                expected_task_id
            ),
            intent=state.intent,
            write=write,
        )

    if state.commit is not None:
        return state.commit

    commit = (
        PhaseBTransactionCommit(
            schema_version=(
                SCHEMA_VERSION
            ),
            transaction_id=(
                state.intent.transaction_id
            ),
            task_id=(
                state.intent.task_id
            ),
            audit_cycle=(
                state.intent.audit_cycle
            ),
            requirement_revision_id=(
                state.intent
                .requirement_revision_id
            ),
            project_snapshot_id=(
                state.intent
                .project_snapshot_id
            ),
            candidate_digest=(
                state.intent
                .candidate_digest
            ),
            committed_at=(
                committed_at
                if committed_at is not None
                else datetime.now(
                    UTC
                ).isoformat()
            ),
        )
    )

    target = (
        phase_b_transaction_commit_path(
            task_directory,
            audit_cycle=(
                audit_cycle
            ),
            transaction_id=(
                transaction_id
            ),
        )
    )

    if target.exists():
        raise PhaseBTransactionConflictError(
            "Phase B transaction commit "
            "is immutable and already exists: "
            f"{target}"
        )

    atomic_write_json(
        target,
        commit.model_dump(
            mode="json"
        ),
    )

    return commit


@dataclass(
    frozen=True,
    slots=True,
)
class PhaseBTransactionReconcileResult:
    """Outcome of idempotently reconciling one durable PBTXN."""

    transaction: PhaseBTransactionState

    created_execution_ids: tuple[
        str,
        ...
    ]

    reused_execution_ids: tuple[
        str,
        ...
    ]

    created_artifact_ids: tuple[
        str,
        ...
    ]

    reused_artifact_ids: tuple[
        str,
        ...
    ]

    commit_created: bool


def _validate_planned_execution_candidate_binding(
    *,
    intent: PhaseBTransactionIntent,
    planned_execution: PhaseBPlannedExecution,
) -> None:
    """Revalidate one durable EXEC reservation against the stored candidate."""

    index = (
        planned_execution
        .source_action_index
        - 1
    )

    if (
        index < 0
        or index
        >= len(
            intent
            .candidate_turn
            .execution_requests
        )
    ):
        raise PhaseBTransactionIntegrityError(
            "planned execution references "
            "missing candidate action"
        )

    request = (
        intent
        .candidate_turn
        .execution_requests[
            index
        ]
    )

    if (
        request.check_id
        != planned_execution.check_id
    ):
        raise PhaseBTransactionIntegrityError(
            "planned execution Check does "
            "not match candidate action"
        )

    actual_digest = (
        _canonical_digest(
            request.model_dump(
                mode="json"
            )
        )
    )

    if (
        actual_digest
        != planned_execution
        .candidate_payload_digest
    ):
        raise PhaseBTransactionIntegrityError(
            "planned execution candidate "
            "payload digest does not match "
            "stored candidate action"
        )


def _validate_execution_document(
    *,
    intent: PhaseBTransactionIntent,
    planned_execution: PhaseBPlannedExecution,
    document: _ExecutedReservationDocument,
) -> None:
    """Require one immutable EXEC fact to match its durable PBTXN reservation.

    An EXEC provenance document and an environment-unavailable record carry
    the same reservation identity fields; either satisfies the reservation
    identity contract. An environment-unavailable record additionally proves
    that the Controller never claimed the Check actually ran.
    """

    _validate_planned_execution_candidate_binding(
        intent=intent,
        planned_execution=(
            planned_execution
        ),
    )

    request = (
        intent
        .candidate_turn
        .execution_requests[
            planned_execution
            .source_action_index
            - 1
        ]
    )

    expected = (
        planned_execution.execution_id,
        intent.task_id,
        intent.audit_cycle,
        intent.requirement_revision_id,
        intent.project_snapshot_id,
        planned_execution.requirement_id,
        planned_execution.check_id,
        intent.candidate_digest,
        planned_execution
        .source_action_index,
        request.request,
        request.requested_method,
        request.argv,
    )

    actual = (
        document.execution_id,
        document.task_id,
        document.audit_cycle,
        document.requirement_revision_id,
        document.project_snapshot_id,
        document.requirement_id,
        document.check_id,
        document.candidate_digest,
        document.execution_request_index,
        document.candidate_request,
        document.requested_method,
        document.requested_argv,
    )

    if actual != expected:
        raise PhaseBTransactionIntegrityError(
            "controlled execution provenance "
            "does not match transaction intent: "
            f"{planned_execution.execution_id}"
        )


def _load_matching_planned_execution(
    *,
    task_directory: Path,
    audit_cycle: int,
    intent: PhaseBTransactionIntent,
    planned_execution: PhaseBPlannedExecution,
) -> (
    ControlledExecutionProvenanceDocument
    | None
):
    path = execution_provenance_path(
        task_directory,
        audit_cycle=audit_cycle,
        execution_id=(
            planned_execution
            .execution_id
        ),
    )

    if not path.exists():
        return None

    document = (
        load_execution_provenance(
            task_directory=(
                task_directory
            ),
            audit_cycle=audit_cycle,
            execution_id=(
                planned_execution
                .execution_id
            ),
        )
    )

    _validate_execution_document(
        intent=intent,
        planned_execution=(
            planned_execution
        ),
        document=document,
    )

    return document


def _load_matching_environment_unavailable_execution(
    *,
    task_directory: Path,
    audit_cycle: int,
    intent: PhaseBTransactionIntent,
    planned_execution: PhaseBPlannedExecution,
) -> (
    EnvironmentUnavailableExecutionDocument
    | None
):
    document = (
        load_environment_unavailable_execution(
            task_directory=(
                task_directory
            ),
            audit_cycle=audit_cycle,
            execution_id=(
                planned_execution
                .execution_id
            ),
        )
    )

    if document is None:
        return None

    _validate_execution_document(
        intent=intent,
        planned_execution=(
            planned_execution
        ),
        document=document,
    )

    return document


def _load_satisfied_planned_execution(
    *,
    task_directory: Path,
    audit_cycle: int,
    intent: PhaseBTransactionIntent,
    planned_execution: PhaseBPlannedExecution,
) -> _ExecutedReservationDocument | None:
    """Return the durable fact satisfying one EXEC reservation.

    Exactly one of the two possible records may exist for one reservation;
    both are immutable and identity-validated against the transaction intent.
    """

    provenance = (
        _load_matching_planned_execution(
            task_directory=(
                task_directory
            ),
            audit_cycle=audit_cycle,
            intent=intent,
            planned_execution=(
                planned_execution
            ),
        )
    )

    environment_record = (
        _load_matching_environment_unavailable_execution(
            task_directory=(
                task_directory
            ),
            audit_cycle=audit_cycle,
            intent=intent,
            planned_execution=(
                planned_execution
            ),
        )
    )

    if (
        provenance is not None
        and environment_record is not None
    ):
        raise PhaseBTransactionIntegrityError(
            "reserved execution has both provenance "
            "and environment-unavailable records: "
            f"{planned_execution.execution_id}"
        )

    if provenance is not None:
        return provenance

    return environment_record


def _assert_execution_workspace_recoverable(
    *,
    task_directory: Path,
    audit_cycle: int,
) -> None:
    """Reject ambiguous recovery after execution may already have occurred."""

    workspace = (
        audit_execution_workspace_path(
            task_directory,
            audit_cycle,
        )
    )

    if workspace.is_symlink():
        raise PhaseBTransactionIntegrityError(
            "controlled execution workspace "
            "became a symlink"
        )

    if not workspace.exists():
        return

    if not workspace.is_dir():
        raise PhaseBTransactionIntegrityError(
            "controlled execution workspace "
            "is not a directory"
        )

    try:
        has_contents = any(
            workspace.iterdir()
        )
    except OSError as exc:
        raise PhaseBTransactionIntegrityError(
            "cannot inspect controlled "
            "execution workspace"
        ) from exc

    if has_contents:
        raise PhaseBTransactionIntegrityError(
            "unresolved controlled execution "
            "workspace contains residual state"
        )


def _validate_planned_write_candidate_binding(
    *,
    task_directory: Path,
    intent: PhaseBTransactionIntent,
    write: PhaseBPlannedWrite,
) -> None:
    """Revalidate one planned write against the stored candidate turn.

    The complete write set is validated before any missing authoritative
    artifact is created.
    """
    index = (
        write.source_action_index
        - 1
    )

    if (
        write.kind
        == "phase_b_added_check"
    ):
        if (
            index < 0
            or index
            >= len(
                intent
                .candidate_turn
                .add_check_proposals
            )
        ):
            raise PhaseBTransactionIntegrityError(
                "planned added Check references "
                "missing candidate action"
            )

        added_proposal = (
            intent
            .candidate_turn
            .add_check_proposals[
                index
            ]
        )

        if (
            added_proposal.requirement_id
            != write.requirement_id
        ):
            raise PhaseBTransactionIntegrityError(
                "planned added Check Requirement "
                "does not match candidate action"
            )

        payload: dict[
            str,
            object,
        ] = (
            added_proposal.model_dump(
                mode="json"
            )
        )

    elif (
        write.kind
        == "task_auditor_evidence"
    ):
        if (
            index < 0
            or index
            >= len(
                intent
                .candidate_turn
                .observations
            )
        ):
            raise PhaseBTransactionIntegrityError(
                "planned Evidence references "
                "missing candidate action"
            )

        observation = (
            intent
            .candidate_turn
            .observations[
                index
            ]
        )

        if (
            observation.check_id
            != write.check_id
        ):
            raise PhaseBTransactionIntegrityError(
                "planned Evidence Check "
                "does not match candidate action"
            )

        payload = (
            observation.model_dump(
                mode="json"
            )
        )

    else:
        if (
            index < 0
            or index
            >= len(
                intent
                .candidate_turn
                .check_result_proposals
            )
        ):
            raise PhaseBTransactionIntegrityError(
                "planned Check Result references "
                "missing candidate action"
            )

        result_proposal = (
            intent
            .candidate_turn
            .check_result_proposals[
                index
            ]
        )

        if (
            result_proposal.check_id
            != write.check_id
        ):
            raise PhaseBTransactionIntegrityError(
                "planned Check Result Check "
                "does not match candidate action"
            )

        # Same Controller accounting the intent was built with: an
        # execution-bound Result's evidence_ids resolve from current
        # Controller-owned state, never from the stored model echo.
        try:
            payload = (
                canonical_result_candidate_payload(
                    task_directory=(
                        task_directory
                    ),
                    audit_cycle=(
                        intent.audit_cycle
                    ),
                    proposal=(
                        result_proposal
                    ),
                    requirement_id=(
                        write.requirement_id
                    ),
                    requirement_revision_id=(
                        intent
                        .requirement_revision_id
                    ),
                    project_snapshot_id=(
                        intent
                        .project_snapshot_id
                    ),
                )
            )
        except (
            PhaseBExecutionEvidenceResolutionError
        ) as exc:
            raise (
                PhaseBTransactionIntegrityError(
                    "cannot reconcile an "
                    "execution-bound Check Result "
                    "with no eligible current-cycle "
                    f"Evidence: {exc}"
                )
            ) from exc

    actual_digest = (
        _canonical_digest(
            payload
        )
    )

    if (
        actual_digest
        != write.candidate_payload_digest
    ):
        raise PhaseBTransactionIntegrityError(
            "planned write candidate payload "
            "digest does not match stored "
            f"candidate action for operation "
            f"{write.operation_index}"
        )


def _planned_artifact_path(
    *,
    task_directory: Path,
    audit_cycle: int,
    write: PhaseBPlannedWrite,
) -> Path:
    if (
        write.kind
        == "phase_b_added_check"
    ):
        return phase_b_added_check_path(
            task_directory,
            audit_cycle=audit_cycle,
            check_id=(
                write.artifact_id
            ),
        )

    if (
        write.kind
        == "task_auditor_evidence"
    ):
        return evidence_path(
            task_directory,
            audit_cycle=audit_cycle,
            evidence_id=(
                write.artifact_id
            ),
        )

    return check_result_path(
        task_directory,
        audit_cycle=audit_cycle,
        check_id=(
            write.artifact_id
        ),
    )


def _assert_reconcile_snapshot_current(
    *,
    repository_path: Path,
    task_directory: Path,
    audit_cycle: int,
    intent: PhaseBTransactionIntent,
) -> None:
    snapshot = (
        assert_audit_cycle_snapshot_current(
            repository_path=(
                repository_path
            ),
            task_directory=(
                task_directory
            ),
            audit_cycle=audit_cycle,
        )
    )

    if (
        snapshot.project_snapshot_id
        != intent.project_snapshot_id
    ):
        raise PhaseBTransactionIntegrityError(
            "current Project Snapshot does "
            "not match transaction intent"
        )


def _persist_missing_planned_write(
    *,
    task_directory: Path,
    audit_cycle: int,
    expected_task_id: str,
    intent: PhaseBTransactionIntent,
    write: PhaseBPlannedWrite,
) -> None:
    """Create exactly one absent authoritative artifact from durable intent."""
    index = (
        write.source_action_index
        - 1
    )

    if (
        write.kind
        == "phase_b_added_check"
    ):
        added_proposal = (
            intent
            .candidate_turn
            .add_check_proposals[
                index
            ]
        )

        persist_reserved_phase_b_added_check(
            task_directory=(
                task_directory
            ),
            audit_cycle=audit_cycle,
            expected_task_id=(
                expected_task_id
            ),
            check_id=(
                write.artifact_id
            ),
            requirement_id=(
                write.requirement_id
            ),
            check_spec=(
                added_proposal.check_spec
            ),
        )

        return

    if (
        write.kind
        == "task_auditor_evidence"
    ):
        observation = (
            intent
            .candidate_turn
            .observations[
                index
            ]
        )

        persist_reserved_evidence(
            task_directory=(
                task_directory
            ),
            audit_cycle=audit_cycle,
            evidence_id=(
                write.artifact_id
            ),
            requirement_id=(
                write.requirement_id
            ),
            requirement_revision_id=(
                intent
                .requirement_revision_id
            ),
            project_snapshot_id=(
                intent
                .project_snapshot_id
            ),
            producer="task_auditor",
            evidence_type=(
                observation
                .evidence_type
            ),
            result=(
                observation.result
            ),
            created_at=(
                intent.created_at
            ),
            summary=(
                observation.summary
            ),
            source_execution_id=(
                observation
                .source_execution_id
            ),
            details=(
                observation.details
            ),
            artifacts=(
                observation.artifacts
            ),
        )

        return

    result_proposal = (
        intent
        .candidate_turn
        .check_result_proposals[
            index
        ]
    )

    # Controller-owned Evidence accounting: an execution-bound Result
    # persists the identities resolved from current Controller state, so
    # the stored model echo (legacy or stale) never becomes authoritative.
    # Static-only Results keep the Auditor's semantic selection verbatim.
    try:
        authoritative_evidence_ids = (
            authoritative_result_evidence_ids(
                task_directory=(
                    task_directory
                ),
                audit_cycle=(
                    audit_cycle
                ),
                proposal=(
                    result_proposal
                ),
                requirement_id=(
                    write.requirement_id
                ),
                requirement_revision_id=(
                    intent
                    .requirement_revision_id
                ),
                project_snapshot_id=(
                    intent
                    .project_snapshot_id
                ),
            )
        )
    except (
        PhaseBExecutionEvidenceResolutionError
    ) as exc:
        raise (
            PhaseBTransactionIntegrityError(
                "cannot persist an "
                "execution-bound Check Result "
                "with no eligible current-cycle "
                f"Evidence: {exc}"
            )
        ) from exc

    check_execution: (
        CheckExecution | None
    ) = None

    if (
        result_proposal.disposition
        == "executed"
        and result_proposal.execution_id
        is None
    ):
        for evidence_id in (
            result_proposal.evidence_ids
        ):
            evidence = load_evidence(
                task_directory=(
                    task_directory
                ),
                audit_cycle=audit_cycle,
                evidence_id=evidence_id,
            )

            if (
                evidence.type
                != "static_inspection"
                or evidence.source_execution_id
                is not None
            ):
                raise (
                    PhaseBTransactionIntegrityError(
                        "static Check Result "
                        "references non-static or "
                        "execution-backed Evidence: "
                        f"{evidence_id}"
                    )
                )

        check_execution = CheckExecution(
            execution_id=None,
            actual_method=(
                "static_inspection"
            ),
            tools=(),
            started_at=intent.created_at,
            completed_at=intent.created_at,
        )

    elif (
        result_proposal.execution_id
        is not None
    ):
        provenance = (
            load_execution_provenance(
                task_directory=(
                    task_directory
                ),
                audit_cycle=audit_cycle,
                execution_id=(
                    result_proposal
                    .execution_id
                ),
            )
        )

        check_execution = (
            CheckExecution(
                execution_id=(
                    provenance.execution_id
                ),
                actual_method=(
                    provenance.requested_method
                ),
                tools=(
                    provenance.executable_path,
                ),
                started_at=(
                    provenance.started_at
                ),
                completed_at=(
                    provenance.completed_at
                ),
            )
        )

    persist_check_result(
        task_directory=(
            task_directory
        ),
        audit_cycle=audit_cycle,
        expected_task_id=(
            expected_task_id
        ),
        check_id=(
            write.check_id
        ),
        disposition=(
            result_proposal.disposition
        ),
        disposition_reason=(
            result_proposal
            .disposition_reason
        ),
        related_check_ids=(
            result_proposal
            .related_check_ids
        ),
        execution=check_execution,
        outcome=(
            result_proposal.outcome
        ),
        evidence_ids=(
            authoritative_evidence_ids
        ),
    )


def reconcile_phase_b_transaction(
    *,
    repository_path: Path,
    task_directory: Path,
    audit_cycle: int,
    expected_task_id: str,
    transaction_id: str,
    committed_at: str | None = None,
) -> PhaseBTransactionReconcileResult:
    """Idempotently converge authoritative Phase B artifacts to one PBTXN.

    Recovery contract:

        artifact absent
            -> create the exact reserved artifact

        artifact exists and exactly matches intent
            -> reuse it

        artifact exists but conflicts with intent
            -> fail closed

    The surrounding task-level Controller lock must remain held for the whole
    reconciliation call.

    Snapshot validity is checked before reconciliation, immediately before each
    authoritative write, and immediately before the commit marker.
    """
    state = load_phase_b_transaction(
        task_directory=(
            task_directory
        ),
        audit_cycle=audit_cycle,
        expected_task_id=(
            expected_task_id
        ),
        transaction_id=(
            transaction_id
        ),
    )

    intent = state.intent


    # Validate the complete durable action plan before execution or writes.
    for planned_execution in (
        intent.planned_executions
    ):
        _validate_planned_execution_candidate_binding(
            intent=intent,
            planned_execution=(
                planned_execution
            ),
        )

    for write in (
        intent.planned_writes
    ):
        _validate_planned_write_candidate_binding(
            task_directory=(
                task_directory
            ),
            intent=intent,
            write=write,
        )

    _assert_reconcile_snapshot_current(
        repository_path=(
            repository_path
        ),
        task_directory=(
            task_directory
        ),
        audit_cycle=audit_cycle,
        intent=intent,
    )

    created_executions: list[
        str
    ] = []

    reused_executions: list[
        str
    ] = []

    for planned_execution in (
        intent.planned_executions
    ):
        existing_execution = (
            _load_satisfied_planned_execution(
                task_directory=(
                    task_directory
                ),
                audit_cycle=audit_cycle,
                intent=intent,
                planned_execution=(
                    planned_execution
                ),
            )
        )

        if existing_execution is not None:
            reused_executions.append(
                planned_execution
                .execution_id
            )
            continue

        # A residual workspace is ambiguous only when reconciliation
        # would otherwise start an execution whose provenance is absent.
        # Matching immutable EXEC provenance is safe to reuse without rerun.
        _assert_execution_workspace_recoverable(
            task_directory=(
                task_directory
            ),
            audit_cycle=audit_cycle,
        )

        # An EXEC is a factual side effect. Re-check the frozen product
        # immediately before starting each absent reserved execution.
        _assert_reconcile_snapshot_current(
            repository_path=(
                repository_path
            ),
            task_directory=(
                task_directory
            ),
            audit_cycle=audit_cycle,
            intent=intent,
        )

        execute_candidate_controlled_request(
            repository_path=(
                repository_path
            ),
            task_directory=(
                task_directory
            ),
            audit_cycle=audit_cycle,
            expected_task_id=(
                expected_task_id
            ),
            turn=(
                intent.candidate_turn
            ),
            execution_request_index=(
                planned_execution
                .source_action_index
            ),
            expected_execution_id=(
                planned_execution
                .execution_id
            ),
        )

        persisted_execution = (
            _load_satisfied_planned_execution(
                task_directory=(
                    task_directory
                ),
                audit_cycle=audit_cycle,
                intent=intent,
                planned_execution=(
                    planned_execution
                ),
            )
        )

        if persisted_execution is None:
            raise PhaseBTransactionIntegrityError(
                "controlled execution service "
                "returned without durable provenance "
                "or environment-unavailable record: "
                f"{planned_execution.execution_id}"
            )

        created_executions.append(
            planned_execution
            .execution_id
        )

    created: list[
        str
    ] = []

    reused: list[
        str
    ] = []

    for write in (
        intent.planned_writes
    ):
        artifact_path = (
            _planned_artifact_path(
                task_directory=(
                    task_directory
                ),
                audit_cycle=audit_cycle,
                write=write,
            )
        )

        if artifact_path.exists():
            _validate_planned_artifact(
                task_directory=(
                    task_directory
                ),
                audit_cycle=audit_cycle,
                expected_task_id=(
                    expected_task_id
                ),
                intent=intent,
                write=write,
            )

            reused.append(
                write.artifact_id
            )

            continue

        _assert_reconcile_snapshot_current(
            repository_path=(
                repository_path
            ),
            task_directory=(
                task_directory
            ),
            audit_cycle=audit_cycle,
            intent=intent,
        )

        _persist_missing_planned_write(
            task_directory=(
                task_directory
            ),
            audit_cycle=audit_cycle,
            expected_task_id=(
                expected_task_id
            ),
            intent=intent,
            write=write,
        )

        _validate_planned_artifact(
            task_directory=(
                task_directory
            ),
            audit_cycle=audit_cycle,
            expected_task_id=(
                expected_task_id
            ),
            intent=intent,
            write=write,
        )

        created.append(
            write.artifact_id
        )

    _assert_reconcile_snapshot_current(
        repository_path=(
            repository_path
        ),
        task_directory=(
            task_directory
        ),
        audit_cycle=audit_cycle,
        intent=intent,
    )

    commit_already_existed = (
        state.commit
        is not None
    )

    commit_phase_b_transaction(
        task_directory=(
            task_directory
        ),
        audit_cycle=audit_cycle,
        expected_task_id=(
            expected_task_id
        ),
        transaction_id=(
            transaction_id
        ),
        committed_at=(
            committed_at
        ),
    )

    final_state = (
        load_phase_b_transaction(
            task_directory=(
                task_directory
            ),
            audit_cycle=audit_cycle,
            expected_task_id=(
                expected_task_id
            ),
            transaction_id=(
                transaction_id
            ),
        )
    )

    if not final_state.committed:
        raise PhaseBTransactionIntegrityError(
            "Phase B transaction reconciliation "
            "returned without a commit marker"
        )

    return (
        PhaseBTransactionReconcileResult(
            transaction=(
                final_state
            ),
            created_execution_ids=(
                tuple(
                    created_executions
                )
            ),
            reused_execution_ids=(
                tuple(
                    reused_executions
                )
            ),
            created_artifact_ids=(
                tuple(
                    created
                )
            ),
            reused_artifact_ids=(
                tuple(
                    reused
                )
            ),
            commit_created=(
                not commit_already_existed
            ),
        )
    )
