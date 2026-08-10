"""Finite Auditor protocol correction budgets, durable per Audit Cycle.

Design basis: docs/audit-repair-loop.md §39 and
docs/task-auditor-protocol.md §24/§51.

Protocol correction budgets are independent from:

- autonomous Development repair rounds (repair_round);
- Development retry;
- transport-level API retry;
- execution/environment recovery.

A protocol correction is one Controller rejection of a protocol-invalid
Auditor candidate (Phase A audit plan, or final Audit Result) followed by
one fresh correction attempt. Budgets therefore bound Auditor protocol
repair, never product repair.

Lifecycle: one budget instance exists per Audit Cycle and is persisted in
that cycle's directory, so resume within the same cycle cannot reset it.
A fresh Audit Cycle (after repair or Requirement revision) receives a fresh
budget, matching the design's per-cycle protocol-repair semantics.

Default budget values are implementation policy (the design intentionally
leaves them unfixed). This implementation ruling chooses 2 corrections for
each surface: the initial candidate plus at most 2 corrections, i.e. at
most 3 candidate generations per Audit Cycle per surface.
"""

from __future__ import annotations

import json
import os
import tempfile
from pathlib import Path

from pydantic import BaseModel, Field

from long_agent_orchestrator.audit_runtime import (
    audit_cycle_directory,
)

DEFAULT_MAX_PHASE_A_PROTOCOL_REPAIRS = 2
DEFAULT_MAX_PHASE_B_PROTOCOL_REPAIRS = 2
DEFAULT_MAX_AUDIT_RESULT_PROTOCOL_REPAIRS = 2

_PROTOCOL_CORRECTIONS_FILENAME = (
    "protocol-corrections.json"
)

SCHEMA_VERSION = 1


class AuditProtocolBudgetError(
    RuntimeError
):
    """Base error for Auditor protocol correction budget accounting."""


class AuditProtocolBudgetExhaustedError(
    AuditProtocolBudgetError
):
    """The Auditor repeatedly produced protocol-invalid output.

    This is an Auditor/protocol failure. It must not be misreported as a
    product Requirement failure; the Controller escalates through
    HUMAN_REQUIRED with human_required_reason = audit_protocol_failed.
    """

    def __init__(
        self,
        *,
        phase: str,
        corrections_used: int,
        max_corrections: int,
        last_error: str,
    ) -> None:
        self.phase = phase
        self.corrections_used = corrections_used
        self.max_corrections = max_corrections
        self.last_error = last_error

        super().__init__(
            "Auditor protocol correction budget "
            f"exhausted in {phase}: "
            f"{corrections_used}/{max_corrections} "
            f"corrections consumed; last rejection: "
            f"{last_error}"
        )


class AuditProtocolCorrectionRecord(
    BaseModel
):
    """Durable per-Audit-Cycle protocol correction accounting."""

    model_config = {"frozen": True}

    schema_version: int = SCHEMA_VERSION

    task_id: str

    audit_cycle: int = Field(ge=1)

    phase_a_protocol_corrections: int = Field(
        default=0,
        ge=0,
    )

    phase_b_protocol_corrections: int = Field(
        default=0,
        ge=0,
    )

    audit_result_protocol_corrections: int = (
        Field(
            default=0,
            ge=0,
        )
    )


def protocol_correction_record_path(
    task_directory: Path,
    *,
    audit_cycle: int,
) -> Path:
    """Return the durable protocol correction record path for one cycle."""

    return (
        audit_cycle_directory(
            task_directory,
            audit_cycle,
        )
        / _PROTOCOL_CORRECTIONS_FILENAME
    )


def load_protocol_correction_record(
    task_directory: Path,
    *,
    audit_cycle: int,
    expected_task_id: str,
) -> AuditProtocolCorrectionRecord | None:
    """Load the durable correction record, or None before first rejection."""

    path = protocol_correction_record_path(
        task_directory,
        audit_cycle=audit_cycle,
    )

    if not path.is_file():
        return None

    record = (
        AuditProtocolCorrectionRecord.model_validate_json(
            path.read_text(
                encoding="utf-8"
            )
        )
    )

    if record.task_id != expected_task_id:
        raise AuditProtocolBudgetError(
            "protocol correction record belongs to "
            f"task {record.task_id!r}, not "
            f"{expected_task_id!r}"
        )

    if record.audit_cycle != audit_cycle:
        raise AuditProtocolBudgetError(
            "protocol correction record references "
            f"audit cycle {record.audit_cycle}, not "
            f"{audit_cycle}"
        )

    return record


def _atomic_write_record(
    path: Path,
    record: AuditProtocolCorrectionRecord,
) -> None:
    encoded = json.dumps(
        record.model_dump(mode="json"),
        ensure_ascii=False,
        indent=2,
    )

    fd, temporary_path = tempfile.mkstemp(
        dir=path.parent,
        prefix=".protocol-corrections-",
        suffix=".tmp",
    )

    try:
        with os.fdopen(
            fd,
            "w",
            encoding="utf-8",
        ) as handle:
            handle.write(encoded)
            handle.write("\n")
            handle.flush()
            os.fsync(handle.fileno())

        persisted = (
            AuditProtocolCorrectionRecord.model_validate_json(
                Path(temporary_path).read_text(
                    encoding="utf-8"
                )
            )
        )

        if persisted != record:
            raise AuditProtocolBudgetError(
                "temporary protocol correction record "
                "does not match source record"
            )

        os.replace(temporary_path, path)
    except BaseException:
        try:
            os.unlink(temporary_path)
        except OSError:
            pass
        raise


def _record_correction(
    task_directory: Path,
    *,
    audit_cycle: int,
    expected_task_id: str,
    field: str,
) -> AuditProtocolCorrectionRecord:
    existing = load_protocol_correction_record(
        task_directory,
        audit_cycle=audit_cycle,
        expected_task_id=(
            expected_task_id
        ),
    )

    if existing is None:
        existing = (
            AuditProtocolCorrectionRecord(
                task_id=expected_task_id,
                audit_cycle=audit_cycle,
            )
        )

    updated = existing.model_copy(
        update={
            field: getattr(existing, field) + 1,
        }
    )

    path = protocol_correction_record_path(
        task_directory,
        audit_cycle=audit_cycle,
    )

    if not path.parent.is_dir():
        raise AuditProtocolBudgetError(
            "audit cycle directory does not exist: "
            f"{path.parent}"
        )

    _atomic_write_record(path, updated)

    return updated


def record_phase_a_protocol_correction(
    task_directory: Path,
    *,
    audit_cycle: int,
    expected_task_id: str,
) -> AuditProtocolCorrectionRecord:
    """Durably consume one Phase A protocol correction attempt."""

    return _record_correction(
        task_directory,
        audit_cycle=audit_cycle,
        expected_task_id=expected_task_id,
        field="phase_a_protocol_corrections",
    )


def record_phase_b_protocol_correction(
    task_directory: Path,
    *,
    audit_cycle: int,
    expected_task_id: str,
) -> AuditProtocolCorrectionRecord:
    """Durably consume one Phase B protocol correction attempt."""

    return _record_correction(
        task_directory,
        audit_cycle=audit_cycle,
        expected_task_id=expected_task_id,
        field="phase_b_protocol_corrections",
    )


def record_audit_result_protocol_correction(
    task_directory: Path,
    *,
    audit_cycle: int,
    expected_task_id: str,
) -> AuditProtocolCorrectionRecord:
    """Durably consume one final Audit Result protocol correction."""

    return _record_correction(
        task_directory,
        audit_cycle=audit_cycle,
        expected_task_id=expected_task_id,
        field=(
            "audit_result_protocol_corrections"
        ),
    )


__all__ = [
    "DEFAULT_MAX_AUDIT_RESULT_PROTOCOL_REPAIRS",
    "DEFAULT_MAX_PHASE_A_PROTOCOL_REPAIRS",
    "DEFAULT_MAX_PHASE_B_PROTOCOL_REPAIRS",
    "AuditProtocolBudgetError",
    "AuditProtocolBudgetExhaustedError",
    "AuditProtocolCorrectionRecord",
    "load_protocol_correction_record",
    "protocol_correction_record_path",
    "record_audit_result_protocol_correction",
    "record_phase_a_protocol_correction",
    "record_phase_b_protocol_correction",
]
