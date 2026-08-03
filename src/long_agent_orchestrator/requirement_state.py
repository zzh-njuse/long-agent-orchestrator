"""Controller-owned current Requirement verification state.

This module stores only mechanical runtime state for authoritative
Requirements.

It does not:

- interpret Requirement prose;
- decide whether Evidence semantically proves a Requirement;
- store Evidence payloads;
- replace Task Auditor verdicts;
- alter the autonomous task completion path.

The Controller derives final_status deterministically from:

- Requirement verification mode;
- automated verification status;
- human verification status.
"""

from __future__ import annotations

from collections.abc import Mapping
from pathlib import Path
from typing import Literal

from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    ValidationError,
    model_validator,
)

from long_agent_orchestrator.requirement_contract_runtime import (
    ParsedRequirement,
)
from long_agent_orchestrator.runtime_json import (
    RuntimeJsonError,
    atomic_write_json,
    load_json_object,
)

SCHEMA_VERSION = 1

AutomatedRequirementStatus = Literal[
    "pending",
    "verified",
    "confirmed_gap",
    "insufficient_evidence",
    "not_required",
]

HumanRequirementStatus = Literal[
    "pending",
    "verified",
    "rejected",
    "not_required",
]

FinalRequirementStatus = Literal[
    "pending",
    "verified",
    "blocked",
]

VerificationMode = Literal[
    "auto",
    "manual",
    "hybrid",
]

_REQUIREMENT_ID_PATTERN = (
    r"^[A-Za-z0-9][A-Za-z0-9._-]*$"
)


class RequirementStateError(ValueError):
    """Base error for Requirement State operations."""


class RequirementStateSchemaError(
    RequirementStateError
):
    """Requirement State JSON does not satisfy the strict schema."""


def calculate_final_status(
    *,
    verification: VerificationMode,
    automated_status: AutomatedRequirementStatus,
    human_status: HumanRequirementStatus,
) -> FinalRequirementStatus:
    """Mechanically derive final Requirement state."""

    if verification == "auto":
        if human_status != "not_required":
            raise RequirementStateSchemaError(
                "auto Requirement human_status "
                "must be not_required"
            )

        if automated_status == "not_required":
            raise RequirementStateSchemaError(
                "auto Requirement automated_status "
                "must not be not_required"
            )

        if automated_status in {
            "confirmed_gap",
            "insufficient_evidence",
        }:
            return "blocked"

        if automated_status == "verified":
            return "verified"

        return "pending"

    if verification == "manual":
        if automated_status != "not_required":
            raise RequirementStateSchemaError(
                "manual Requirement automated_status "
                "must be not_required"
            )

        if human_status == "not_required":
            raise RequirementStateSchemaError(
                "manual Requirement human_status "
                "must not be not_required"
            )

        if human_status == "rejected":
            return "blocked"

        if human_status == "verified":
            return "verified"

        return "pending"

    if verification == "hybrid":
        if automated_status == "not_required":
            raise RequirementStateSchemaError(
                "hybrid Requirement automated_status "
                "must not be not_required"
            )

        if human_status == "not_required":
            raise RequirementStateSchemaError(
                "hybrid Requirement human_status "
                "must not be not_required"
            )

        if automated_status in {
            "confirmed_gap",
            "insufficient_evidence",
        }:
            return "blocked"

        if human_status == "rejected":
            return "blocked"

        if (
            automated_status == "verified"
            and human_status == "verified"
        ):
            return "verified"

        return "pending"

    raise RequirementStateSchemaError(
        f"unsupported verification mode: {verification}"
    )


class RequirementStateEntry(BaseModel):
    """Current mechanical state for one authoritative Requirement."""

    model_config = ConfigDict(
        extra="forbid",
        frozen=True,
    )

    requirement_id: str = Field(
        pattern=_REQUIREMENT_ID_PATTERN,
    )
    required: bool
    verification: VerificationMode

    automated_status: AutomatedRequirementStatus
    human_status: HumanRequirementStatus
    final_status: FinalRequirementStatus

    @model_validator(mode="after")
    def _validate_entry(
        self,
    ) -> RequirementStateEntry:
        expected = calculate_final_status(
            verification=self.verification,
            automated_status=(
                self.automated_status
            ),
            human_status=self.human_status,
        )

        if self.final_status != expected:
            raise ValueError(
                "final_status must be mechanically "
                f"derived as {expected!r}, got "
                f"{self.final_status!r}"
            )

        return self


class RequirementStateDocument(BaseModel):
    """Strict current Requirement State document."""

    model_config = ConfigDict(
        extra="forbid",
        frozen=True,
    )

    schema_version: int = SCHEMA_VERSION

    requirement_revision_id: str = Field(
        pattern=r"^REQREV-[0-9]{6}$",
    )

    project_snapshot_id: str = Field(
        pattern=r"^SNAP-[0-9]{6}$",
    )

    audit_cycle: int = Field(
        ge=1,
    )

    requirements: dict[
        str,
        RequirementStateEntry,
    ]

    @model_validator(mode="after")
    def _validate_document(
        self,
    ) -> RequirementStateDocument:
        if self.schema_version != SCHEMA_VERSION:
            raise ValueError(
                f"schema_version must be {SCHEMA_VERSION}"
            )

        if not self.requirements:
            raise ValueError(
                "requirements must not be empty"
            )

        keys = list(
            self.requirements.keys()
        )

        if keys != sorted(keys):
            raise ValueError(
                "requirements must be sorted by "
                "Requirement ID"
            )

        for requirement_id, entry in (
            self.requirements.items()
        ):
            if requirement_id != (
                entry.requirement_id
            ):
                raise ValueError(
                    "Requirement State key does not "
                    "match entry requirement_id: "
                    f"{requirement_id!r} != "
                    f"{entry.requirement_id!r}"
                )

        return self


def requirement_state_path(
    task_directory: Path,
) -> Path:
    """Return the mutable current Requirement State path."""

    return (
        task_directory
        / "audit"
        / "requirement-state.json"
    )


def _initial_statuses(
    verification: VerificationMode,
) -> tuple[
    AutomatedRequirementStatus,
    HumanRequirementStatus,
]:
    if verification == "auto":
        return (
            "pending",
            "not_required",
        )

    if verification == "manual":
        return (
            "not_required",
            "pending",
        )

    if verification == "hybrid":
        return (
            "pending",
            "pending",
        )

    raise RequirementStateSchemaError(
        f"unsupported verification mode: {verification}"
    )


def build_requirement_state(
    *,
    requirement_revision_id: str,
    project_snapshot_id: str,
    audit_cycle: int,
    requirements: Mapping[
        str,
        ParsedRequirement,
    ],
) -> RequirementStateDocument:
    """Build fresh current state for one revision/snapshot/audit cycle.

    This is also the reset mechanism after a new Project Snapshot: all
    applicable automated and human verification returns to pending according
    to the Requirement verification mode.
    """

    entries: dict[
        str,
        RequirementStateEntry,
    ] = {}

    for requirement_id in sorted(
        requirements
    ):
        requirement = requirements[
            requirement_id
        ]

        if (
            requirement.requirement_id
            != requirement_id
        ):
            raise RequirementStateSchemaError(
                "Requirement index key does not "
                "match parsed requirement_id"
            )

        automated_status, human_status = (
            _initial_statuses(
                requirement.verification
            )
        )

        final_status = calculate_final_status(
            verification=(
                requirement.verification
            ),
            automated_status=(
                automated_status
            ),
            human_status=human_status,
        )

        entries[requirement_id] = (
            RequirementStateEntry(
                requirement_id=(
                    requirement_id
                ),
                required=requirement.required,
                verification=(
                    requirement.verification
                ),
                automated_status=(
                    automated_status
                ),
                human_status=human_status,
                final_status=final_status,
            )
        )

    try:
        return RequirementStateDocument(
            schema_version=SCHEMA_VERSION,
            requirement_revision_id=(
                requirement_revision_id
            ),
            project_snapshot_id=(
                project_snapshot_id
            ),
            audit_cycle=audit_cycle,
            requirements=entries,
        )
    except ValidationError as exc:
        raise RequirementStateSchemaError(
            str(exc)
        ) from exc


def save_requirement_state(
    *,
    task_directory: Path,
    state: RequirementStateDocument,
) -> Path:
    """Atomically save the current mutable Requirement State."""

    try:
        normalized = (
            RequirementStateDocument
            .model_validate(
                state.model_dump(
                    mode="json"
                )
            )
        )
    except ValidationError as exc:
        raise RequirementStateSchemaError(
            str(exc)
        ) from exc

    target = requirement_state_path(
        task_directory
    )

    atomic_write_json(
        target,
        normalized.model_dump(
            mode="json"
        ),
    )

    return target


def load_requirement_state(
    *,
    task_directory: Path,
) -> RequirementStateDocument:
    """Load and strictly validate current Requirement State."""

    try:
        payload = load_json_object(
            requirement_state_path(
                task_directory
            )
        )
    except RuntimeJsonError as exc:
        raise RequirementStateSchemaError(
            str(exc)
        ) from exc

    try:
        return (
            RequirementStateDocument
            .model_validate(payload)
        )
    except ValidationError as exc:
        raise RequirementStateSchemaError(
            str(exc)
        ) from exc


def _replace_entry(
    *,
    state: RequirementStateDocument,
    requirement_id: str,
    automated_status: (
        AutomatedRequirementStatus
        | None
    ) = None,
    human_status: (
        HumanRequirementStatus
        | None
    ) = None,
) -> RequirementStateDocument:
    existing = state.requirements.get(
        requirement_id
    )

    if existing is None:
        raise RequirementStateSchemaError(
            "unknown Requirement ID: "
            f"{requirement_id}"
        )

    new_automated = (
        existing.automated_status
        if automated_status is None
        else automated_status
    )
    new_human = (
        existing.human_status
        if human_status is None
        else human_status
    )

    final_status = calculate_final_status(
        verification=(
            existing.verification
        ),
        automated_status=new_automated,
        human_status=new_human,
    )

    replacement = RequirementStateEntry(
        requirement_id=(
            existing.requirement_id
        ),
        required=existing.required,
        verification=(
            existing.verification
        ),
        automated_status=new_automated,
        human_status=new_human,
        final_status=final_status,
    )

    updated_requirements = dict(
        state.requirements
    )
    updated_requirements[
        requirement_id
    ] = replacement

    try:
        return RequirementStateDocument(
            schema_version=(
                state.schema_version
            ),
            requirement_revision_id=(
                state.requirement_revision_id
            ),
            project_snapshot_id=(
                state.project_snapshot_id
            ),
            audit_cycle=(
                state.audit_cycle
            ),
            requirements=dict(
                sorted(
                    updated_requirements.items()
                )
            ),
        )
    except ValidationError as exc:
        raise RequirementStateSchemaError(
            str(exc)
        ) from exc


def set_automated_status(
    *,
    state: RequirementStateDocument,
    requirement_id: str,
    status: AutomatedRequirementStatus,
) -> RequirementStateDocument:
    """Return a new state with one automated status mechanically applied."""

    try:
        return _replace_entry(
            state=state,
            requirement_id=requirement_id,
            automated_status=status,
        )
    except ValidationError as exc:
        raise RequirementStateSchemaError(
            str(exc)
        ) from exc


def set_human_status(
    *,
    state: RequirementStateDocument,
    requirement_id: str,
    status: HumanRequirementStatus,
) -> RequirementStateDocument:
    """Return a new state with one human status mechanically applied."""

    try:
        return _replace_entry(
            state=state,
            requirement_id=requirement_id,
            human_status=status,
        )
    except ValidationError as exc:
        raise RequirementStateSchemaError(
            str(exc)
        ) from exc


def requirement_state_matches_context(
    *,
    state: RequirementStateDocument,
    requirement_revision_id: str,
    project_snapshot_id: str,
    audit_cycle: int,
) -> bool:
    """Return whether state belongs to the active audit context."""

    return (
        state.requirement_revision_id
        == requirement_revision_id
        and state.project_snapshot_id
        == project_snapshot_id
        and state.audit_cycle
        == audit_cycle
    )

def task_requirements_complete(
    state: RequirementStateDocument,
) -> bool:
    """Return true only when every Required Requirement is verified."""

    return all(
        (
            not entry.required
            or entry.final_status
            == "verified"
        )
        for entry in (
            state.requirements.values()
        )
    )


def required_blocking_requirement_ids(
    state: RequirementStateDocument,
) -> tuple[str, ...]:
    """Return Required Requirements with an explicit blocked final state."""

    return tuple(
        requirement_id
        for requirement_id, entry in (
            state.requirements.items()
        )
        if (
            entry.required
            and entry.final_status
            == "blocked"
        )
    )


def required_pending_requirement_ids(
    state: RequirementStateDocument,
) -> tuple[str, ...]:
    """Return Required Requirements still awaiting verification."""

    return tuple(
        requirement_id
        for requirement_id, entry in (
            state.requirements.items()
        )
        if (
            entry.required
            and entry.final_status
            == "pending"
        )
    )
