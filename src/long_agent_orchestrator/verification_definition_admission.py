"""Canonical no-execution admission for PLAN verification definitions.

The single command-policy authority stays in ``verification.py``
(``preflight_verification_commands``); this module reuses it at every
path that makes ``verification_commands`` authoritative — initial PLAN
acceptance, PLAN-revision screening, approved-revision application,
repair-stage application, and stage commencement — without executing
any command and without recording any execution result.

When admission fails, a typed ``verification_definition_invalid`` cause
is persisted as ``verification-definition-failure.json`` (preflight
category, command index, reason, stage, PLAN revision, evidence
reference) and the task escalates through the existing
``verification_infrastructure_unresolved`` Failure Escalation, so the
classification stays ``VERIFICATION_INFRASTRUCTURE`` and the registered
``revise-verification-definition`` action owns the repair.
"""

from __future__ import annotations

import json
import os
import tempfile
from datetime import UTC, datetime
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, ValidationError

from long_agent_orchestrator.autonomous_plan import (
    AutonomousPlanDocument,
    AutonomousPlanStage,
)
from long_agent_orchestrator.autonomous_state import (
    AutonomousState,
    save_autonomous_state,
)
from long_agent_orchestrator.human_required_escalation import (
    enter_human_required,
)
from long_agent_orchestrator.verification import (
    VerificationPreflightFailure,
    preflight_verification_commands,
)

SCHEMA_VERSION = 1

_DEFINITION_FAILURE_FILENAME = (
    "verification-definition-failure.json"
)

DefinitionFailureSource = Literal[
    # prepare_next_plan_stage commencement / bootstrap acceptance.
    "plan_admission",
]

DefinitionAdmissionScope = Literal[
    "bootstrap_acceptance",
    "stage_commencement",
    "revision_screening",
    "revision_application",
    "repair_plan_application",
]


class VerificationDefinitionAdmissionError(ValueError):
    """A verification-definition admission request is invalid."""


class VerificationDefinitionFailureJsonError(ValueError):
    """verification-definition-failure.json is not valid JSON."""


class VerificationDefinitionFailureSchemaError(ValueError):
    """verification-definition-failure.json fails its strict schema."""


class VerificationDefinitionFailureRecord(BaseModel):
    """Durable typed cause for one admitted-invalid definition."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    schema_version: int = SCHEMA_VERSION
    task_id: str = Field(min_length=1)
    plan_revision: int = Field(ge=1)
    stage_id: str = Field(
        min_length=1,
        pattern=r"^stage-[0-9]{3}$",
    )
    source: DefinitionFailureSource
    admission_scope: DefinitionAdmissionScope
    category: str = Field(min_length=1)
    reason: str = Field(min_length=1)
    command_index: int | None = Field(
        default=None,
        ge=1,
    )
    command: str | None = None
    detected_at: str = Field(min_length=1)
    evidence_reference: str = Field(min_length=1)


def verification_definition_failure_path(
    task_directory: Path,
) -> Path:
    """Return the task-scoped definition-failure record path."""

    return task_directory / _DEFINITION_FAILURE_FILENAME


def save_verification_definition_failure(
    task_directory: Path,
    record: VerificationDefinitionFailureRecord,
) -> Path:
    """Atomically persist one definition-failure cause record."""

    target = verification_definition_failure_path(task_directory)
    target.parent.mkdir(parents=True, exist_ok=True)

    encoded = (
        json.dumps(
            record.model_dump(mode="json"),
            ensure_ascii=False,
            indent=2,
        )
        + "\n"
    )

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
            handle.write(encoded)
            temporary_path = Path(handle.name)
        os.replace(temporary_path, target)
    finally:
        if (
            temporary_path is not None
            and temporary_path.exists()
        ):
            temporary_path.unlink()

    return target


def load_verification_definition_failure(
    task_directory: Path,
) -> VerificationDefinitionFailureRecord | None:
    """Load the persisted definition-failure record, if any."""

    path = verification_definition_failure_path(task_directory)

    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return None
    except json.JSONDecodeError as exc:
        raise VerificationDefinitionFailureJsonError(
            f"Invalid verification definition failure JSON: {exc}"
        ) from exc

    if not isinstance(raw, dict):
        raise VerificationDefinitionFailureSchemaError(
            "verification definition failure must be a JSON object"
        )

    try:
        return VerificationDefinitionFailureRecord.model_validate(
            raw
        )
    except ValidationError as exc:
        raise VerificationDefinitionFailureSchemaError(
            f"invalid verification definition failure: {exc}"
        ) from exc


def clear_verification_definition_failure(
    task_directory: Path,
) -> None:
    """Remove the definition-failure record when present."""

    verification_definition_failure_path(
        task_directory
    ).unlink(missing_ok=True)


def preflight_plan_verification_definitions(
    plan: AutonomousPlanDocument,
    *,
    repository_path: str | Path,
    stage_id: str | None = None,
) -> VerificationPreflightFailure | None:
    """Run the canonical no-execution preflight over PLAN definitions.

    Checks every stage, or exactly ``stage_id`` when given, using the
    single command-policy authority. Returns the first failure or
    ``None``. Executes nothing, writes nothing.
    """

    for stage in plan.stages:
        if stage_id is not None and stage.stage_id != stage_id:
            continue
        failure = preflight_verification_commands(
            stage_id=stage.stage_id,
            commands=stage.verification_commands,
            repository_path=repository_path,
        )
        if failure is not None:
            return failure
    return None


def definition_failure_detail(
    *,
    failure: VerificationPreflightFailure,
    plan_revision: int,
) -> str:
    """Human-readable bound detail for escalation and records."""

    scope = f"stage {failure.stage_id}"
    if failure.command_index is not None:
        scope += f" command {failure.command_index}"
    return (
        f"{scope} verification definition failed admission "
        f"at PLAN revision {plan_revision} "
        f"({failure.category}): {failure.reason}"
    )


def escalate_verification_definition_invalid(
    state: AutonomousState,
    task_directory: Path,
    *,
    failure: VerificationPreflightFailure,
    plan_revision: int,
    admission_scope: DefinitionAdmissionScope,
) -> AutonomousState:
    """Persist the typed cause and escalate fail closed.

    Mirrors the verification-recovery escalation shape: record the
    verification-local facts, enter the durable HUMAN_REQUIRED macro
    state with the existing ``verification_infrastructure_unresolved``
    reason, copy every field back onto the live state object, and
    persist atomically. The stage's committed Development attempt is
    preserved; no attempt is granted or reset.
    """

    detected_at = datetime.now(UTC).isoformat()
    record = VerificationDefinitionFailureRecord(
        task_id=state.task_id,
        plan_revision=plan_revision,
        stage_id=failure.stage_id,
        source="plan_admission",
        admission_scope=admission_scope,
        category=failure.category,
        reason=failure.reason,
        command_index=failure.command_index,
        command=failure.command,
        detected_at=detected_at,
        evidence_reference=_DEFINITION_FAILURE_FILENAME,
    )
    save_verification_definition_failure(
        task_directory,
        record,
    )

    detail = definition_failure_detail(
        failure=failure,
        plan_revision=plan_revision,
    )

    state.status = "paused"
    state.handoff_ready = False
    state.failure_kind = None
    state.failure_signal_provenance = None
    state.last_stage_result = "verification_definition_invalid"
    state.last_plan_error = detail
    state.last_error = detail

    escalated = enter_human_required(
        state,
        reason="verification_infrastructure_unresolved",
        detail=detail,
    )
    for field_name in AutonomousState.model_fields:
        setattr(
            state,
            field_name,
            getattr(escalated, field_name),
        )
    save_autonomous_state(state, task_directory)
    return state


def admit_stage_verification_definition(
    *,
    stage: AutonomousPlanStage,
    plan_revision: int,
    repository_path: str | Path,
) -> VerificationPreflightFailure | None:
    """Admit one stage's definition (pure check, no writes)."""

    return preflight_verification_commands(
        stage_id=stage.stage_id,
        commands=stage.verification_commands,
        repository_path=repository_path,
    )


__all__ = [
    "DefinitionAdmissionScope",
    "DefinitionFailureSource",
    "VerificationDefinitionAdmissionError",
    "VerificationDefinitionFailureJsonError",
    "VerificationDefinitionFailureRecord",
    "VerificationDefinitionFailureSchemaError",
    "admit_stage_verification_definition",
    "clear_verification_definition_failure",
    "definition_failure_detail",
    "escalate_verification_definition_invalid",
    "load_verification_definition_failure",
    "preflight_plan_verification_definitions",
    "save_verification_definition_failure",
    "verification_definition_failure_path",
]
