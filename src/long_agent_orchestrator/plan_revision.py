"""Strict persistence contract for autonomous PLAN revision requests."""

from __future__ import annotations

import json
import os
import tempfile
from datetime import datetime
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, ValidationError, model_validator

from long_agent_orchestrator.autonomous_plan import AutonomousPlanDocument

SCHEMA_VERSION = 1

_AGENT_DIR = Path("docs") / "agent"
_PLAN_REVISION_REQUEST_FILENAME = "PLAN_REVISION_REQUEST.json"

PlanRevisionChangeType = Literal[
    "objective",
    "acceptance_criteria",
    "verification_commands",
    "stage_structure",
    "dependencies",
    "task_conflict",
]


class PlanRevisionRequestError(ValueError):
    """Base error for PLAN revision request loading and validation."""


class PlanRevisionRequestJsonError(PlanRevisionRequestError):
    """PLAN_REVISION_REQUEST.json is not valid JSON."""


class PlanRevisionRequestSchemaError(PlanRevisionRequestError):
    """PLAN_REVISION_REQUEST.json does not satisfy the strict schema."""


class PlanRevisionRequest(BaseModel):
    """A model-proposed, unapplied revision to the persistent PLAN."""

    model_config = ConfigDict(extra="forbid")

    schema_version: int = SCHEMA_VERSION
    request_id: str = Field(min_length=1)
    task_id: str = Field(min_length=1)
    base_revision: int = Field(ge=1)
    requested_by_stage_id: str = Field(pattern=r"^stage-[0-9]{3}$")
    created_at: datetime
    summary: str = Field(min_length=1)
    rationale: str = Field(min_length=1)
    change_types: list[PlanRevisionChangeType] = Field(min_length=1)
    proposed_plan: AutonomousPlanDocument

    @model_validator(mode="after")
    def _validate_request(self) -> PlanRevisionRequest:
        if self.schema_version != SCHEMA_VERSION:
            raise ValueError(
                f"schema_version must be {SCHEMA_VERSION}, "
                f"got {self.schema_version}"
            )

        if self.created_at.utcoffset() is None:
            raise ValueError("created_at must include timezone information")

        if len(self.change_types) != len(set(self.change_types)):
            raise ValueError("change_types must not contain duplicates")

        if self.proposed_plan.task_id != self.task_id:
            raise ValueError(
                "proposed_plan.task_id must match request task_id"
            )

        expected_revision = self.base_revision + 1
        if self.proposed_plan.revision != expected_revision:
            raise ValueError(
                "proposed_plan.revision must equal base_revision + 1: "
                f"expected {expected_revision}, "
                f"got {self.proposed_plan.revision}"
            )

        return self


def plan_revision_request_path(repository_path: Path) -> Path:
    """Return the repository path for PLAN_REVISION_REQUEST.json."""

    return repository_path / _AGENT_DIR / _PLAN_REVISION_REQUEST_FILENAME


def save_plan_revision_request(
    repository_path: Path,
    request: PlanRevisionRequest,
) -> Path:
    """Atomically persist a validated PLAN revision request."""

    validated = PlanRevisionRequest.model_validate(
        request.model_dump(mode="json")
    )
    target = plan_revision_request_path(repository_path)
    target.parent.mkdir(parents=True, exist_ok=True)

    encoded = json.dumps(
        validated.model_dump(mode="json"),
        ensure_ascii=False,
        indent=2,
    )

    fd, temporary_path = tempfile.mkstemp(
        dir=target.parent,
        prefix=".plan-revision-request-",
        suffix=".tmp",
    )
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            handle.write(encoded)
            handle.write("\n")
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temporary_path, target)
    except BaseException:
        try:
            os.unlink(temporary_path)
        except OSError:
            pass
        raise

    return target


def load_plan_revision_request(
    repository_path: Path,
) -> PlanRevisionRequest | None:
    """Load and strictly validate a PLAN revision request."""

    path = plan_revision_request_path(repository_path)
    if not path.is_file():
        return None

    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except json.JSONDecodeError as exc:
        raise PlanRevisionRequestJsonError(
            f"invalid PLAN_REVISION_REQUEST.json: {exc}"
        ) from exc

    try:
        return PlanRevisionRequest.model_validate(payload)
    except ValidationError as exc:
        raise PlanRevisionRequestSchemaError(
            f"invalid PLAN_REVISION_REQUEST.json schema: {exc}"
        ) from exc


def clear_plan_revision_request(repository_path: Path) -> None:
    """Remove PLAN_REVISION_REQUEST.json when present."""

    try:
        plan_revision_request_path(repository_path).unlink()
    except FileNotFoundError:
        pass
