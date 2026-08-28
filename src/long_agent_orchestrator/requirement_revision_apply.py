"""Explicit human apply seam for Requirement Revisions (D3, gap three).

While a task is durably stopped at
``HUMAN_REQUIRED(requirement_revision_required)``, the human may supply an
explicit, complete Requirement source set through a dedicated command. This
module is the Controller seam that executes that authorization:

1. Freeze the supplied source set as the next immutable Requirement
   Revision (reusing ``create_requirement_revision``). The proposal
   artifact is a display projection of drift only; the explicit source set
   is the sole authoritative input.
2. Integrity-check the frozen revision, then atomically flip the mutable
   ``active.json`` pointer (reusing ``activate_requirement_revision``).
3. Persist one immutable apply record. The pending proposal, when present,
   stays ``PENDING`` as historical evidence; history is never rewritten.
4. Restore the pre-escalation routing state captured by
   ``enter_human_required`` (reusing
   ``restore_human_required_source_state``) and persist the state.

The seam performs no model call, changes no PLAN, and grants no automatic
continuation: the human explicitly resumes afterwards. Rebinding is lazy —
the next completion seam observes the changed active revision and
bootstraps a fresh audit cycle (``resolve_vnext_audit_cycle``), rebuilding
Requirement State from the new frozen set while old evidence stays
historical via the three-way binding (§30.1/§30.2).
"""

from __future__ import annotations

import json
import os
import re
import tempfile
from datetime import UTC, datetime
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, ValidationError, model_validator

from long_agent_orchestrator.audit_runtime import (
    ActiveRequirementRevisionPointer,
    activate_requirement_revision,
    load_active_requirement_revision,
)
from long_agent_orchestrator.autonomous_state import (
    AutonomousState,
    save_autonomous_state,
)
from long_agent_orchestrator.human_authorization import (
    load_human_authorization_request,
)
from long_agent_orchestrator.operator_intervention_recovery import (
    restore_human_required_source_state,
)
from long_agent_orchestrator.requirement_revision import (
    RequirementRevisionManifest,
    create_requirement_revision,
)

_HISTORY_DIRECTORY_NAME = "requirement-revision-apply-history"
_REVISION_ID_PATTERN = re.compile(r"^REQREV-[0-9]{6}$")


class RequirementRevisionApplyError(RuntimeError):
    """The explicit apply preconditions are not satisfied."""


class RequirementRevisionApplyConflictError(RequirementRevisionApplyError):
    """A different apply record already exists for the same revision."""


class RequirementRevisionApplyRecord(BaseModel):
    """Immutable provenance for one explicit human apply."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    schema_version: Literal[1] = 1
    task_id: str = Field(min_length=1)
    authorization_request_id: str | None = Field(
        default=None,
        pattern=r"^HAUTH-[0-9a-f]{64}$",
    )
    base_requirement_revision_id: str = Field(
        pattern=r"^REQREV-[0-9]{6}$",
    )
    requirement_revision_id: str = Field(
        pattern=r"^REQREV-[0-9]{6}$",
    )
    requirement_set_fingerprint: str = Field(
        pattern=r"^sha256:[0-9a-f]{64}$",
    )
    requirement_paths: tuple[str, ...] = Field(min_length=1)
    reference_paths: tuple[str, ...] = Field(default_factory=tuple)
    applied_at: str = Field(min_length=1)

    @model_validator(mode="after")
    def _validate_record(self) -> RequirementRevisionApplyRecord:
        parsed = datetime.fromisoformat(self.applied_at)
        if parsed.tzinfo is None:
            raise ValueError(
                "applied_at must include timezone information"
            )
        if self.requirement_revision_id == self.base_requirement_revision_id:
            raise ValueError(
                "an apply must produce a new Requirement Revision"
            )
        if len(set(self.requirement_paths)) != len(self.requirement_paths):
            raise ValueError("requirement_paths must not contain duplicates")
        if len(set(self.reference_paths)) != len(self.reference_paths):
            raise ValueError("reference_paths must not contain duplicates")
        if set(self.requirement_paths) & set(self.reference_paths):
            raise ValueError(
                "requirement and reference paths must be disjoint"
            )
        return self


def requirement_revision_apply_history_directory(
    task_directory: Path,
) -> Path:
    return task_directory / _HISTORY_DIRECTORY_NAME


def requirement_revision_apply_record_path(
    task_directory: Path,
    requirement_revision_id: str,
) -> Path:
    if _REVISION_ID_PATTERN.fullmatch(requirement_revision_id) is None:
        raise RequirementRevisionApplyError(
            "invalid Requirement Revision ID: "
            f"{requirement_revision_id!r}"
        )
    return (
        requirement_revision_apply_history_directory(task_directory)
        / f"{requirement_revision_id}.json"
    )


def load_requirement_revision_apply_record(
    task_directory: Path,
    requirement_revision_id: str,
) -> RequirementRevisionApplyRecord | None:
    path = requirement_revision_apply_record_path(
        task_directory,
        requirement_revision_id,
    )
    if not path.exists():
        return None
    try:
        return RequirementRevisionApplyRecord.model_validate_json(
            path.read_text(encoding="utf-8")
        )
    except (OSError, ValidationError) as exc:
        raise RequirementRevisionApplyError(
            f"invalid Requirement Revision apply record: {exc}"
        ) from exc


def save_requirement_revision_apply_record(
    record: RequirementRevisionApplyRecord,
    task_directory: Path,
) -> Path:
    """Atomically persist one apply record without overwrite authority."""

    target = requirement_revision_apply_record_path(
        task_directory,
        record.requirement_revision_id,
    )
    existing = load_requirement_revision_apply_record(
        task_directory,
        record.requirement_revision_id,
    )
    if existing is not None:
        if existing == record:
            return target
        raise RequirementRevisionApplyConflictError(
            "a different apply record already exists for "
            f"{record.requirement_revision_id}"
        )

    target.parent.mkdir(parents=True, exist_ok=True)
    encoded = json.dumps(record.model_dump(mode="json"), indent=2) + "\n"
    temporary_path: Path | None = None
    try:
        with tempfile.NamedTemporaryFile(
            mode="w",
            encoding="utf-8",
            dir=target.parent,
            prefix=f".{target.name}.",
            suffix=".tmp",
            delete=False,
        ) as handle:
            temporary_path = Path(handle.name)
            handle.write(encoded)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temporary_path, target)
    finally:
        if temporary_path is not None:
            temporary_path.unlink(missing_ok=True)
    return target


def load_requirement_revision_apply_history(
    task_directory: Path,
) -> tuple[RequirementRevisionApplyRecord, ...]:
    """List all apply records for the task, oldest apply first."""

    directory = requirement_revision_apply_history_directory(task_directory)
    if not directory.is_dir():
        return ()
    records: list[RequirementRevisionApplyRecord] = []
    for path in sorted(directory.glob("REQREV-*.json")):
        revision_id = path.stem
        record = load_requirement_revision_apply_record(
            task_directory,
            revision_id,
        )
        if record is None:
            raise RequirementRevisionApplyError(
                "apply record disappeared during history listing: "
                f"{revision_id}"
            )
        records.append(record)
    return tuple(sorted(records, key=lambda item: item.applied_at))


class RequirementRevisionApplyResult(BaseModel):
    """Durable outcome of one explicit human apply."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    record: RequirementRevisionApplyRecord
    pointer: ActiveRequirementRevisionPointer
    manifest: RequirementRevisionManifest
    state: AutonomousState


def verify_requirement_revision_apply_preconditions(
    state: AutonomousState,
    *,
    task_directory: Path,
) -> list[str]:
    """Read-only precondition check for the explicit apply seam.

    Returns the rejection reasons; an empty list means the seam is
    admissible. Shared by the command entry point and the deep
    eligibility projection so both consult the exact same gate.
    """

    reasons: list[str] = []
    if state.status != "human_required":
        reasons.append(
            "applying a Requirement Revision requires "
            "status='human_required'"
        )
    if state.human_required_reason != "requirement_revision_required":
        reasons.append(
            "applying a Requirement Revision only supports "
            "HUMAN_REQUIRED(requirement_revision_required)"
        )

    # Mirror restore_human_required_source_state's contract before any
    # durable change: the restored routing state must be constructible.
    source_status = state.human_required_source_status
    if source_status is None:
        reasons.append(
            "HUMAN_REQUIRED state has no preserved source workflow "
            "state"
        )
    elif source_status in {"completed", "human_required"}:
        reasons.append(
            "preserved HUMAN_REQUIRED source status is not resumable"
        )

    try:
        active = load_active_requirement_revision(
            task_directory=task_directory
        )
    except Exception as exc:
        reasons.append(
            "the active Requirement Revision pointer or its frozen "
            f"revision is invalid: {exc}"
        )
        return reasons
    if active is None:
        reasons.append(
            "no active Requirement Revision to replace; only vNext "
            "tasks with an authoritative Requirement source set "
            "support explicit apply"
        )
    return reasons


def apply_requirement_revision(
    *,
    state: AutonomousState,
    repository_path: Path,
    task_directory: Path,
    requirement_paths: tuple[str, ...] | list[str],
    reference_paths: tuple[str, ...] | list[str] = (),
    applied_at: str | None = None,
) -> RequirementRevisionApplyResult:
    """Apply one explicit, complete Requirement source set as the new revision.

    Only ``HUMAN_REQUIRED(requirement_revision_required)`` may enter this
    seam. Preconditions are validated before any durable artifact changes,
    so a rejected apply leaves the task exactly as it was.
    """

    reasons = verify_requirement_revision_apply_preconditions(
        state,
        task_directory=task_directory,
    )
    if reasons:
        raise RequirementRevisionApplyError("; ".join(reasons))

    active = load_active_requirement_revision(task_directory=task_directory)
    if active is None:
        raise RequirementRevisionApplyError(
            "no active Requirement Revision to replace; only vNext "
            "tasks with an authoritative Requirement source set "
            "support explicit apply"
        )
    base_pointer, _base_manifest = active

    manifest = create_requirement_revision(
        repository_path=repository_path,
        task_directory=task_directory,
        requirement_paths=tuple(Path(item) for item in requirement_paths),
        reference_paths=tuple(Path(item) for item in reference_paths),
    )

    pointer = activate_requirement_revision(
        task_directory=task_directory,
        requirement_revision_id=(
            manifest.requirement_revision_id
        ),
    )

    proposal = load_human_authorization_request(task_directory)

    contract_paths = tuple(
        sorted(
            item.source_path
            for item in manifest.files
            if item.source_role == "requirement_contract"
        )
    )
    reference_path_tuple = tuple(
        sorted(
            item.source_path
            for item in manifest.files
            if item.source_role == "authoritative_reference"
        )
    )

    record = RequirementRevisionApplyRecord(
        task_id=state.task_id,
        authorization_request_id=(
            proposal.request_id if proposal is not None else None
        ),
        base_requirement_revision_id=(
            base_pointer.requirement_revision_id
        ),
        requirement_revision_id=manifest.requirement_revision_id,
        requirement_set_fingerprint=manifest.fingerprint,
        requirement_paths=contract_paths,
        reference_paths=reference_path_tuple,
        applied_at=applied_at or datetime.now(UTC).isoformat(),
    )
    save_requirement_revision_apply_record(record, task_directory)

    restored = restore_human_required_source_state(state)
    save_autonomous_state(restored, task_directory)

    return RequirementRevisionApplyResult(
        record=record,
        pointer=pointer,
        manifest=manifest,
        state=restored,
    )


__all__ = [
    "RequirementRevisionApplyConflictError",
    "RequirementRevisionApplyError",
    "RequirementRevisionApplyRecord",
    "RequirementRevisionApplyResult",
    "apply_requirement_revision",
    "load_requirement_revision_apply_history",
    "load_requirement_revision_apply_record",
    "requirement_revision_apply_history_directory",
    "requirement_revision_apply_record_path",
    "save_requirement_revision_apply_record",
]
