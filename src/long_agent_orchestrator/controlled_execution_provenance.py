"""Controller-owned immutable controlled-execution provenance.

One EXEC-* document records the factual identity and result of one sandboxed
Task-Audit command attempt.

This module owns only:

- strict execution-provenance schema validation;
- task-global EXEC-* allocation;
- audit-cycle execution-provenance paths;
- immutable persistence;
- strict load/list operations.

It does not:

- interpret Requirement semantics;
- approve Auditor argv;
- materialize an execution workspace;
- launch a sandboxed process;
- create Evidence;
- persist an executed Check Result;
- enable Phase B controlled execution.

Execution orchestration belongs to the next bounded integration layer.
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

from long_agent_orchestrator.audit_runtime import (
    audit_cycle_directory,
)
from long_agent_orchestrator.runtime_json import (
    RuntimeJsonError,
    atomic_write_json,
    load_json_object,
)

SCHEMA_VERSION = 1

ControlledExecutionMethod = Literal[
    "test_execution",
    "runtime_interaction",
    "measurement",
]

ExecutionStatus = Literal[
    "passed",
    "failed",
    "timeout",
    "setup_error",
]

SandboxProvider = Literal["linux_namespace_v1",]

CommandPolicyVersion = Literal[
    "system_runtime_v1",
    "environment_binding_v1",
]

DependencyPolicy = Literal[
    "system_runtime_only",
    "verified_dependency_binding_v1",
]

FilesystemPolicy = Literal[
    "snapshot_workspace_chroot_v1",
    "snapshot_workspace_chroot_ephemeral_dependencies_v2",
]

NetworkPolicy = Literal["isolated_network_namespace_v1",]

PrivilegePolicy = Literal["drop_all_caps_no_new_privs_v1",]

_EXECUTION_ID_RE = re.compile(r"^EXEC-(?P<number>[0-9]{6})$")

_ENVIRONMENT_UNAVAILABLE_ID_RE = re.compile(
    r"^EXEC-(?P<number>[0-9]{6})\.environment-unavailable$"
)

_CYCLE_DIR_RE = re.compile(r"^cycle-(?P<number>[0-9]{3,})$")


class ControlledExecutionProvenanceError(ValueError):
    """Base error for execution-provenance persistence."""


class ControlledExecutionProvenanceSchemaError(ControlledExecutionProvenanceError):
    """Persisted provenance JSON violates its strict schema."""


class ControlledExecutionProvenanceConflictError(ControlledExecutionProvenanceError):
    """Immutable provenance persistence would overwrite existing state."""


class ControlledExecutionProvenanceIntegrityError(ControlledExecutionProvenanceError):
    """Persisted provenance layout contains conflicting identities."""


def _validate_timestamp(
    value: str,
    *,
    field_name: str,
) -> datetime:
    try:
        parsed = datetime.fromisoformat(value)
    except ValueError as exc:
        raise ValueError(f"{field_name} must be a valid ISO-8601 datetime") from exc

    if parsed.tzinfo is None:
        raise ValueError(f"{field_name} must include timezone information")

    return parsed


def _validate_argv(
    value: tuple[str, ...],
    *,
    field_name: str,
) -> tuple[str, ...]:
    if not value:
        raise ValueError(f"{field_name} must not be empty")

    for index, argument in enumerate(value):
        if not argument:
            raise ValueError(f"{field_name}[{index}] must not be empty")

        if "\x00" in argument:
            raise ValueError(f"{field_name}[{index}] contains NUL")

    return value


ExecutionEnvironmentBindingKind = Literal[
    "node_dependency_surface",
    "python_project_environment",
    "python_interpreter_tree",
    "playwright_browser_cache",
]


class ExecutionEnvironmentBinding(BaseModel):
    """One verified read-only environment binding used by an execution.

    Only mechanical identity facts are recorded. Environment variable
    values are never part of execution provenance.
    """

    model_config = ConfigDict(
        extra="forbid",
        frozen=True,
    )

    kind: ExecutionEnvironmentBindingKind

    source_path: str = Field(
        min_length=1,
    )

    target_path: str = Field(
        min_length=1,
    )

    structural_digest: str | None = Field(
        default=None,
        pattern=r"^sha256:[0-9a-f]{64}$",
    )


class ExecutionEnvironmentIdentity(BaseModel):
    """Verification-environment identity of one controlled execution."""

    model_config = ConfigDict(
        extra="forbid",
        frozen=True,
    )

    environment_snapshot_digest: str = Field(
        pattern=r"^[0-9a-f]{64}$",
    )

    bindings: tuple[ExecutionEnvironmentBinding, ...] = ()


class ControlledExecutionProvenanceDocument(BaseModel):
    """Strict immutable factual record of one controlled execution."""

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

    command_policy_version: CommandPolicyVersion

    dependency_policy: DependencyPolicy

    requested_argv: tuple[str, ...]

    approved_argv: tuple[str, ...]

    executable_path: str = Field(
        min_length=1,
    )

    project_fingerprint: str = Field(
        pattern=r"^sha256:[0-9a-f]{64}$",
    )

    workspace_file_count: int = Field(
        ge=0,
    )

    sandbox_provider: SandboxProvider

    filesystem_policy: FilesystemPolicy

    network_policy: NetworkPolicy

    privilege_policy: PrivilegePolicy

    actual_argv: tuple[str, ...]

    timeout_seconds: float = Field(
        gt=0,
    )

    max_output_characters: int = Field(
        ge=1,
    )

    started_at: str = Field(
        min_length=1,
    )

    completed_at: str = Field(
        min_length=1,
    )

    status: ExecutionStatus

    exit_code: int

    stdout: str

    stderr: str

    duration_seconds: float = Field(
        ge=0,
    )

    # Verification-environment identity. Absent for executions that used
    # only the system runtime; present when verified environment bindings
    # were exposed to the sandbox. Optional so pre-existing EXEC documents
    # remain loadable unchanged.
    environment: ExecutionEnvironmentIdentity | None = (
        None
    )

    @field_validator(
        "schema_version",
    )
    @classmethod
    def _schema_version_exact(
        cls,
        value: int,
    ) -> int:
        if value != SCHEMA_VERSION:
            raise ValueError(f"schema_version must be {SCHEMA_VERSION}")

        return value

    @field_validator(
        "task_id",
        "candidate_request",
        "executable_path",
    )
    @classmethod
    def _nonblank_strings(
        cls,
        value: str,
    ) -> str:
        normalized = value.strip()

        if not normalized:
            raise ValueError("value must not be blank")

        return normalized

    @field_validator(
        "requested_argv",
    )
    @classmethod
    def _requested_argv_valid(
        cls,
        value: tuple[str, ...],
    ) -> tuple[str, ...]:
        return _validate_argv(
            value,
            field_name="requested_argv",
        )

    @field_validator(
        "approved_argv",
    )
    @classmethod
    def _approved_argv_valid(
        cls,
        value: tuple[str, ...],
    ) -> tuple[str, ...]:
        return _validate_argv(
            value,
            field_name="approved_argv",
        )

    @field_validator(
        "actual_argv",
    )
    @classmethod
    def _actual_argv_valid(
        cls,
        value: tuple[str, ...],
    ) -> tuple[str, ...]:
        return _validate_argv(
            value,
            field_name="actual_argv",
        )

    @model_validator(
        mode="after",
    )
    def _execution_contract(
        self,
    ) -> ControlledExecutionProvenanceDocument:
        started = _validate_timestamp(
            self.started_at,
            field_name="started_at",
        )

        completed = _validate_timestamp(
            self.completed_at,
            field_name="completed_at",
        )

        if completed < started:
            raise ValueError("completed_at must not be earlier than started_at")

        if self.approved_argv[0] != self.executable_path:
            raise ValueError("approved_argv[0] must match executable_path")

        if self.actual_argv != self.approved_argv:
            raise ValueError("actual_argv must exactly match approved_argv")

        return self


def execution_provenance_directory(
    task_directory: Path,
    audit_cycle: int,
) -> Path:
    """Return the immutable execution-provenance directory for one cycle."""

    return (
        audit_cycle_directory(
            task_directory,
            audit_cycle,
        )
        / "executions"
    )


def execution_provenance_path(
    task_directory: Path,
    *,
    audit_cycle: int,
    execution_id: str,
) -> Path:
    """Return the exact path for one EXEC document."""

    if _EXECUTION_ID_RE.fullmatch(execution_id) is None:
        raise ValueError("execution_id must use EXEC-000001 format")

    return (
        execution_provenance_directory(
            task_directory,
            audit_cycle,
        )
        / f"{execution_id}.json"
    )


def _persisted_execution_numbers(
    task_directory: Path,
) -> list[int]:
    """Return task-global EXEC numbers and reject duplicate identities."""

    root = task_directory / "audit"

    if not root.exists():
        return []

    numbers: list[int] = []
    identities: dict[
        str,
        Path,
    ] = {}

    for cycle_directory in sorted(root.iterdir()):
        if not cycle_directory.is_dir():
            continue

        if _CYCLE_DIR_RE.fullmatch(cycle_directory.name) is None:
            continue

        directory = cycle_directory / "executions"

        if not directory.exists():
            continue

        for path in sorted(directory.glob("EXEC-*.json")):
            match = _EXECUTION_ID_RE.fullmatch(path.stem)

            environment_match = None

            if match is None:
                environment_match = (
                    _ENVIRONMENT_UNAVAILABLE_ID_RE
                    .fullmatch(path.stem)
                )

            if match is None and environment_match is None:
                continue

            effective_match = (
                match
                if match is not None
                else environment_match
            )

            assert effective_match is not None

            execution_id = (
                f"EXEC-{int(effective_match.group('number')):06d}"
            )

            previous = identities.get(execution_id)

            if previous is not None:
                raise (
                    ControlledExecutionProvenanceIntegrityError(
                        f"duplicate persisted execution_id {execution_id}: {previous} and {path}"
                    )
                )

            identities[execution_id] = path

            numbers.append(
                int(effective_match.group("number"))
            )

    return numbers


def next_execution_id(
    task_directory: Path,
) -> str:
    """Return the next task-global EXEC identity without persisting it."""

    numbers = _persisted_execution_numbers(task_directory)

    next_number = (
        max(
            numbers,
            default=0,
        )
        + 1
    )

    return f"EXEC-{next_number:06d}"


def persist_execution_provenance(
    *,
    task_directory: Path,
    document: ControlledExecutionProvenanceDocument,
) -> ControlledExecutionProvenanceDocument:
    """Persist one immutable provenance document.

    The supplied EXEC identity must be exactly the next task-global identity.
    This supports later Controller reservation/integration without silently
    accepting gaps or reuse.
    """

    expected_execution_id = next_execution_id(task_directory)

    if document.execution_id != expected_execution_id:
        raise (
            ControlledExecutionProvenanceConflictError(
                "execution_id must be "
                "the next task-global identity: "
                f"expected {expected_execution_id}, "
                f"got {document.execution_id}"
            )
        )

    path = execution_provenance_path(
        task_directory,
        audit_cycle=(document.audit_cycle),
        execution_id=(document.execution_id),
    )

    if path.exists():
        raise (
            ControlledExecutionProvenanceConflictError(
                f"immutable execution provenance already exists: {path}"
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


def load_execution_provenance(
    *,
    task_directory: Path,
    audit_cycle: int,
    execution_id: str,
) -> ControlledExecutionProvenanceDocument:
    """Strictly load one immutable execution-provenance document."""

    path = execution_provenance_path(
        task_directory,
        audit_cycle=audit_cycle,
        execution_id=execution_id,
    )

    try:
        payload = load_json_object(path)
    except RuntimeJsonError as exc:
        raise (
            ControlledExecutionProvenanceSchemaError(f"unable to load execution provenance: {path}")
        ) from exc

    try:
        document = ControlledExecutionProvenanceDocument.model_validate(payload)
    except ValidationError as exc:
        raise (
            ControlledExecutionProvenanceSchemaError(f"invalid execution provenance schema: {path}")
        ) from exc

    if document.execution_id != execution_id:
        raise (
            ControlledExecutionProvenanceSchemaError(
                "execution provenance execution_id does not match filename"
            )
        )

    if document.audit_cycle != audit_cycle:
        raise (
            ControlledExecutionProvenanceSchemaError(
                "execution provenance audit_cycle does not match storage path"
            )
        )

    return document


def list_execution_provenance(
    *,
    task_directory: Path,
    audit_cycle: int,
) -> tuple[ControlledExecutionProvenanceDocument, ...]:
    """Return one audit cycle's provenance records in EXEC order."""

    directory = execution_provenance_directory(
        task_directory,
        audit_cycle,
    )

    if not directory.exists():
        return ()

    documents: list[ControlledExecutionProvenanceDocument] = []

    for path in sorted(directory.glob("EXEC-*.json")):
        if _EXECUTION_ID_RE.fullmatch(path.stem) is None:
            continue

        documents.append(
            load_execution_provenance(
                task_directory=task_directory,
                audit_cycle=audit_cycle,
                execution_id=path.stem,
            )
        )

    return tuple(documents)
