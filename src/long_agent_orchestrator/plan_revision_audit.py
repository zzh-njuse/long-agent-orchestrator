"""Private, immutable audit history for PLAN revision decisions."""

from __future__ import annotations

import hashlib
import json
import os
import tempfile
from datetime import datetime
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, ValidationError, model_validator

from long_agent_orchestrator.autonomous_plan import AutonomousPlanDocument
from long_agent_orchestrator.plan_revision import PlanRevisionRequest

SCHEMA_VERSION = 1
_HISTORY_DIRECTORY = "plan-revision-history"

PlanRevisionAuditDecision = Literal["approve", "reject", "revise"]


class PlanRevisionAuditError(ValueError):
    """Base error for PLAN revision audit persistence."""


class PlanRevisionAuditSchemaError(PlanRevisionAuditError):
    """A PLAN revision audit record violates its strict schema."""


class PlanRevisionAuditJsonError(PlanRevisionAuditError):
    """A persisted PLAN revision audit record is not valid JSON."""


class PlanRevisionAuditConflictError(PlanRevisionAuditError):
    """The same request_id already has a different audit record."""


class PlanRevisionAuditRecord(BaseModel):
    """One immutable PLAN revision decision and its before/after state."""

    model_config = ConfigDict(extra="forbid")

    schema_version: int = SCHEMA_VERSION
    request_id: str = Field(min_length=1)
    task_id: str = Field(min_length=1)
    decision: PlanRevisionAuditDecision
    resolved_at: datetime
    human_message: str = Field(min_length=1)
    current_plan: AutonomousPlanDocument
    request: PlanRevisionRequest
    resulting_plan: AutonomousPlanDocument

    @model_validator(mode="after")
    def _validate_record(self) -> PlanRevisionAuditRecord:
        if self.schema_version != SCHEMA_VERSION:
            raise ValueError(
                f"schema_version must be {SCHEMA_VERSION}, "
                f"got {self.schema_version}"
            )

        if self.resolved_at.utcoffset() is None:
            raise ValueError("resolved_at must include timezone information")

        if self.request_id != self.request.request_id:
            raise ValueError(
                "request_id must match request.request_id"
            )

        task_ids = {
            self.task_id,
            self.request.task_id,
            self.current_plan.task_id,
            self.resulting_plan.task_id,
        }
        if len(task_ids) != 1:
            raise ValueError(
                "task_id must match the request and both PLAN documents"
            )

        if self.current_plan.revision != self.request.base_revision:
            raise ValueError(
                "current_plan.revision must match request.base_revision"
            )

        if self.decision == "approve":
            expected_revision = self.request.base_revision + 1
            if self.resulting_plan.revision != expected_revision:
                raise ValueError(
                    "approved resulting_plan.revision must equal "
                    f"{expected_revision}"
                )
        elif self.resulting_plan != self.current_plan:
            raise ValueError(
                "reject/revise decisions must preserve the current PLAN"
            )

        return self


def plan_revision_audit_directory(task_directory: Path) -> Path:
    """Return the private audit-history directory."""

    return task_directory / _HISTORY_DIRECTORY


def plan_revision_audit_path(
    task_directory: Path,
    request_id: str,
) -> Path:
    """Return a traversal-safe path derived from request_id."""

    if not request_id:
        raise ValueError("request_id must not be empty")

    digest = hashlib.sha256(request_id.encode("utf-8")).hexdigest()
    return plan_revision_audit_directory(task_directory) / f"{digest}.json"


def _normalize_record(
    record: PlanRevisionAuditRecord,
) -> PlanRevisionAuditRecord:
    try:
        return PlanRevisionAuditRecord.model_validate(
            record.model_dump(mode="json")
        )
    except ValidationError as exc:
        raise PlanRevisionAuditSchemaError(str(exc)) from exc


def load_plan_revision_audit(
    task_directory: Path,
    request_id: str,
) -> PlanRevisionAuditRecord | None:
    """Load and strictly validate one audit record."""

    target = plan_revision_audit_path(task_directory, request_id)
    if not target.is_file():
        return None

    try:
        payload = json.loads(target.read_text(encoding="utf-8"))
    except json.JSONDecodeError as exc:
        raise PlanRevisionAuditJsonError(
            f"invalid PLAN revision audit JSON: {exc}"
        ) from exc

    try:
        record = PlanRevisionAuditRecord.model_validate(payload)
    except ValidationError as exc:
        raise PlanRevisionAuditSchemaError(
            f"invalid PLAN revision audit schema: {exc}"
        ) from exc

    if record.request_id != request_id:
        raise PlanRevisionAuditSchemaError(
            "audit filename request_id does not match record.request_id"
        )

    return record


def save_plan_revision_audit(
    task_directory: Path,
    record: PlanRevisionAuditRecord,
) -> Path:
    """Atomically create one immutable, idempotent audit record.

    The target is never overwritten. Repeating the same record succeeds;
    repeating the request_id with different content raises a conflict.
    """

    normalized = _normalize_record(record)
    target = plan_revision_audit_path(
        task_directory,
        normalized.request_id,
    )
    target.parent.mkdir(parents=True, exist_ok=True)

    encoded = json.dumps(
        normalized.model_dump(mode="json"),
        ensure_ascii=False,
        indent=2,
    )

    file_descriptor, temporary_path = tempfile.mkstemp(
        dir=target.parent,
        prefix=".plan-revision-audit-",
        suffix=".tmp",
    )

    try:
        with os.fdopen(
            file_descriptor,
            "w",
            encoding="utf-8",
        ) as handle:
            handle.write(encoded)
            handle.write("\n")
            handle.flush()
            os.fsync(handle.fileno())

        try:
            # Hard-link creation is atomic and refuses to overwrite an
            # existing immutable record.
            os.link(temporary_path, target)
        except FileExistsError:
            existing = load_plan_revision_audit(
                task_directory,
                normalized.request_id,
            )
            if existing != normalized:
                raise PlanRevisionAuditConflictError(
                    "PLAN revision audit already exists with different "
                    f"content for request_id {normalized.request_id!r}"
                ) from None
    finally:
        try:
            os.unlink(temporary_path)
        except FileNotFoundError:
            pass

    return target
