"""Bounded diagnosis contract for executed verification failures.

Diagnosis is evidence, not lifecycle authority. A diagnostician may classify
an executed failure, but only the Controller mapping in this module selects a
fixed recovery disposition. Raw verifier stdout and stderr are never stored.
"""

from __future__ import annotations

import hashlib
import json
import os
import tempfile
from datetime import UTC, datetime
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, ValidationError, model_validator

from long_agent_orchestrator.verification import VerificationRunResult
from long_agent_orchestrator.verification_recovery import (
    source_failure_occurrence_digest,
    verification_definition_digest,
)

MAX_VERIFICATION_FAILURE_DIAGNOSES = 2
_FILENAME = "verification-failure-diagnoses.json"
_SHA256_PATTERN = r"^[0-9a-f]{64}$"

VerificationFailureAttribution = Literal[
    "PRODUCT_DEFECT",
    "VERIFICATION_INFRASTRUCTURE",
    "UNRESOLVED",
]
VerificationFailureDisposition = Literal[
    "DEVELOPMENT_REPAIR",
    "VERIFICATION_REPAIR",
    "DIAGNOSIS_RETRY",
    "FAILURE_ESCALATION",
]
DiagnosticEvidenceKind = Literal[
    "command_result",
    "acceptance_contract",
    "implementation_inspection",
    "environment_probe",
]


class VerificationFailureDiagnosisError(RuntimeError):
    """The diagnosis artifact is invalid or conflicts with durable history."""


class VerificationFailureDiagnosticEvidence(BaseModel):
    """One bounded evidence reference; raw command output is prohibited."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    kind: DiagnosticEvidenceKind
    reference: str = Field(min_length=1, max_length=500)
    summary: str = Field(min_length=1, max_length=1000)


class VerificationFailureDiagnosisIdentity(BaseModel):
    """Controller facts binding a diagnosis to one executed verifier result."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    task_id: str = Field(min_length=1)
    plan_revision: int = Field(ge=1)
    stage_id: str = Field(pattern=r"^stage-[0-9]{3}$")
    development_attempt: int = Field(ge=1)
    verification_definition_digest: str = Field(pattern=_SHA256_PATTERN)
    source_result_digest: str = Field(pattern=_SHA256_PATTERN)


class VerificationFailureDiagnosis(BaseModel):
    """Validated diagnostic judgment without any requested recovery route."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    schema_version: Literal[1] = 1
    diagnosis_id: str = Field(pattern=r"^VFDIAG-[0-9a-f]{64}$")
    diagnosis_attempt: int = Field(ge=1, le=MAX_VERIFICATION_FAILURE_DIAGNOSES)
    identity: VerificationFailureDiagnosisIdentity
    attribution: VerificationFailureAttribution
    evidence: tuple[VerificationFailureDiagnosticEvidence, ...] = Field(
        min_length=1,
        max_length=20,
    )
    rationale: str = Field(min_length=1, max_length=2000)
    created_at: str = Field(min_length=1)

    @model_validator(mode="after")
    def _validate_record(self) -> VerificationFailureDiagnosis:
        if self.diagnosis_id != verification_failure_diagnosis_id(
            identity=self.identity,
            diagnosis_attempt=self.diagnosis_attempt,
        ):
            raise ValueError("verification failure diagnosis ID is invalid")
        parsed = datetime.fromisoformat(self.created_at)
        if parsed.tzinfo is None:
            raise ValueError("created_at must include timezone information")
        return self


class VerificationFailureDiagnosisDocument(BaseModel):
    """Append-only durable diagnosis history."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    schema_version: Literal[1] = 1
    diagnoses: tuple[VerificationFailureDiagnosis, ...] = ()

    @model_validator(mode="after")
    def _validate_history(self) -> VerificationFailureDiagnosisDocument:
        ids = [item.diagnosis_id for item in self.diagnoses]
        if len(ids) != len(set(ids)):
            raise ValueError("diagnosis IDs must be unique")
        attempts_by_scope: dict[tuple[str, int, str], list[int]] = {}
        for item in self.diagnoses:
            scope = (
                item.identity.task_id,
                item.identity.plan_revision,
                item.identity.stage_id,
            )
            attempts_by_scope.setdefault(scope, []).append(item.diagnosis_attempt)
        for attempts in attempts_by_scope.values():
            if attempts != list(range(1, len(attempts) + 1)):
                raise ValueError("diagnosis attempts must be ordered and contiguous")
            if len(attempts) > MAX_VERIFICATION_FAILURE_DIAGNOSES:
                raise ValueError("diagnosis history exceeds its fixed bound")
        return self


class VerificationFailureControllerDecision(BaseModel):
    """Controller-owned mapping from diagnosis to a fixed disposition."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    disposition: VerificationFailureDisposition
    failure_class: VerificationFailureAttribution
    automatic: bool
    reason: str = Field(min_length=1)


def _digest(payload: object) -> str:
    encoded = json.dumps(
        payload,
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
    ).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


def verification_failure_diagnosis_id(
    *,
    identity: VerificationFailureDiagnosisIdentity,
    diagnosis_attempt: int,
) -> str:
    return "VFDIAG-" + _digest(
        {
            "identity": identity.model_dump(mode="json"),
            "diagnosis_attempt": diagnosis_attempt,
        }
    )


def build_verification_failure_diagnosis_identity(
    *,
    task_id: str,
    plan_revision: int,
    stage_id: str,
    development_attempt: int,
    commands: list[str],
    source_result: VerificationRunResult,
) -> VerificationFailureDiagnosisIdentity:
    """Bind a diagnosis to Controller-owned PLAN and verifier facts."""

    if source_result.stage_id != stage_id:
        raise VerificationFailureDiagnosisError(
            "source verification stage does not match the PLAN stage"
        )
    if source_result.status != "failed" or source_result.passed:
        raise VerificationFailureDiagnosisError(
            "only an executed failed verification result can be diagnosed"
        )
    if len(source_result.commands) != len(commands):
        raise VerificationFailureDiagnosisError(
            "source result does not cover the exact verifier definition"
        )
    for index, command_result in enumerate(source_result.commands):
        if command_result.command != commands[index]:
            raise VerificationFailureDiagnosisError(
                "source result command provenance does not match "
                f"the definition at index {index}"
            )
    return VerificationFailureDiagnosisIdentity(
        task_id=task_id,
        plan_revision=plan_revision,
        stage_id=stage_id,
        development_attempt=development_attempt,
        verification_definition_digest=verification_definition_digest(commands),
        source_result_digest=source_failure_occurrence_digest(source_result),
    )


def map_verification_failure_diagnosis(
    diagnosis: VerificationFailureDiagnosis,
) -> VerificationFailureControllerDecision:
    """Map diagnostic evidence to a fixed route without model authority."""

    if diagnosis.attribution == "PRODUCT_DEFECT":
        return VerificationFailureControllerDecision(
            disposition="DEVELOPMENT_REPAIR",
            failure_class="PRODUCT_DEFECT",
            automatic=True,
            reason="validated diagnosis attributes the failed check to product",
        )
    if diagnosis.attribution == "VERIFICATION_INFRASTRUCTURE":
        return VerificationFailureControllerDecision(
            disposition="VERIFICATION_REPAIR",
            failure_class="VERIFICATION_INFRASTRUCTURE",
            automatic=True,
            reason="validated diagnosis attributes the failed check to verifier",
        )
    if diagnosis.diagnosis_attempt < MAX_VERIFICATION_FAILURE_DIAGNOSES:
        return VerificationFailureControllerDecision(
            disposition="DIAGNOSIS_RETRY",
            failure_class="UNRESOLVED",
            automatic=True,
            reason="attribution remains unresolved within the diagnosis bound",
        )
    return VerificationFailureControllerDecision(
        disposition="FAILURE_ESCALATION",
        failure_class="UNRESOLVED",
        automatic=False,
        reason="verification failure attribution exhausted its fixed bound",
    )


def verification_failure_diagnosis_path(task_directory: Path) -> Path:
    return task_directory / _FILENAME


def load_verification_failure_diagnoses(
    task_directory: Path,
) -> VerificationFailureDiagnosisDocument:
    path = verification_failure_diagnosis_path(task_directory)
    if not path.exists():
        return VerificationFailureDiagnosisDocument()
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
        return VerificationFailureDiagnosisDocument.model_validate(payload)
    except (OSError, json.JSONDecodeError, ValidationError) as exc:
        raise VerificationFailureDiagnosisError(
            f"invalid verification failure diagnosis history: {exc}"
        ) from exc


def _save_document(
    task_directory: Path,
    document: VerificationFailureDiagnosisDocument,
) -> Path:
    target = verification_failure_diagnosis_path(task_directory)
    target.parent.mkdir(parents=True, exist_ok=True)
    encoded = json.dumps(
        document.model_dump(mode="json"), ensure_ascii=False, indent=2
    ) + "\n"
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


def record_verification_failure_diagnosis(
    *,
    task_directory: Path,
    identity: VerificationFailureDiagnosisIdentity,
    attribution: VerificationFailureAttribution,
    evidence: tuple[VerificationFailureDiagnosticEvidence, ...],
    rationale: str,
    created_at: str | None = None,
) -> VerificationFailureDiagnosis:
    """Validate and append one diagnosis, consuming a fixed attempt slot."""

    document = load_verification_failure_diagnoses(task_directory)
    scope = (identity.task_id, identity.plan_revision, identity.stage_id)
    scoped = [
        item
        for item in document.diagnoses
        if (
            item.identity.task_id,
            item.identity.plan_revision,
            item.identity.stage_id,
        )
        == scope
    ]
    for item in scoped:
        if item.identity.source_result_digest == identity.source_result_digest:
            if item.identity != identity:
                raise VerificationFailureDiagnosisError(
                    "source result digest conflicts with diagnosis identity"
                )
            return item
    diagnosis_attempt = len(scoped) + 1
    if diagnosis_attempt > MAX_VERIFICATION_FAILURE_DIAGNOSES:
        raise VerificationFailureDiagnosisError(
            "verification failure diagnosis bound is exhausted"
        )
    diagnosis = VerificationFailureDiagnosis(
        diagnosis_id=verification_failure_diagnosis_id(
            identity=identity,
            diagnosis_attempt=diagnosis_attempt,
        ),
        diagnosis_attempt=diagnosis_attempt,
        identity=identity,
        attribution=attribution,
        evidence=evidence,
        rationale=rationale,
        created_at=created_at or datetime.now(UTC).isoformat(),
    )
    _save_document(
        task_directory,
        VerificationFailureDiagnosisDocument(
            diagnoses=(*document.diagnoses, diagnosis)
        ),
    )
    return diagnosis


__all__ = [
    "MAX_VERIFICATION_FAILURE_DIAGNOSES",
    "VerificationFailureControllerDecision",
    "VerificationFailureDiagnosis",
    "VerificationFailureDiagnosisDocument",
    "VerificationFailureDiagnosisError",
    "VerificationFailureDiagnosticEvidence",
    "build_verification_failure_diagnosis_identity",
    "load_verification_failure_diagnoses",
    "map_verification_failure_diagnosis",
    "record_verification_failure_diagnosis",
    "verification_failure_diagnosis_path",
]
