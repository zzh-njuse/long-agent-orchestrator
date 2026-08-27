"""Explicit operator recovery from Auditor protocol HUMAN_REQUIRED.

Ordinary autonomous-resume must never escape HUMAN_REQUIRED automatically.

This module provides one narrow Controller-owned recovery seam for:

    HUMAN_REQUIRED(audit_protocol_failed)
        -> fresh Project Snapshot
        -> fresh Audit Cycle
        -> fresh Requirement State
        -> paused + plan_exhausted

The operation invokes no model and never mutates or deletes historical Audit
Cycle artifacts.

A small Controller journal makes the transition recoverable if the process
stops after fresh-cycle bootstrap but before AutonomousState is cleared.
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Literal, cast

from long_agent_orchestrator.audit_runtime import (
    AuditContextDocument,
    bootstrap_audit_runtime,
    load_active_requirement_revision,
    load_audit_context,
)
from long_agent_orchestrator.autonomous_state import (
    AutonomousState,
    clear_durable_session_identity,
    save_autonomous_state,
)
from long_agent_orchestrator.requirement_state import (
    RequirementStateDocument,
    load_requirement_state,
    requirement_state_matches_context,
)
from long_agent_orchestrator.runtime_json import (
    RuntimeJsonError,
    atomic_write_json,
    load_json_object,
)

_SCHEMA_VERSION = 1

RecoveryJournalStatus = Literal[
    "prepared",
    "bootstrapped",
    "completed",
]


class AuditProtocolFreshCycleRecoveryError(
    RuntimeError
):
    """Explicit fresh-audit recovery cannot proceed safely."""


@dataclass(
    frozen=True,
    slots=True,
)
class AuditProtocolFreshCycleRecoveryResult:
    """Result of one explicit operator fresh-audit recovery."""

    state: AutonomousState
    source_audit_cycle: int
    audit_cycle: int
    requirement_revision_id: str
    project_snapshot_id: str
    resumed_recovery: bool


@dataclass(
    frozen=True,
    slots=True,
)
class _RecoveryJournal:
    source_audit_cycle: int
    target_audit_cycle: int
    requirement_revision_id: str
    source_project_snapshot_id: str
    human_required_at: str
    status: RecoveryJournalStatus
    project_snapshot_id: str | None


def _journal_root(
    task_directory: Path,
) -> Path:
    return (
        task_directory
        / "audit"
        / "operator-recoveries"
    )


def _journal_path(
    task_directory: Path,
    *,
    source_audit_cycle: int,
) -> Path:
    return (
        _journal_root(task_directory)
        / (
            f"cycle-{source_audit_cycle:03d}"
            "-fresh-audit.json"
        )
    )


def _journal_payload(
    journal: _RecoveryJournal,
) -> dict[str, object]:
    return {
        "schema_version": _SCHEMA_VERSION,
        "source_audit_cycle": (
            journal.source_audit_cycle
        ),
        "target_audit_cycle": (
            journal.target_audit_cycle
        ),
        "requirement_revision_id": (
            journal.requirement_revision_id
        ),
        "source_project_snapshot_id": (
            journal.source_project_snapshot_id
        ),
        "human_required_reason": (
            "audit_protocol_failed"
        ),
        "human_required_at": (
            journal.human_required_at
        ),
        "status": journal.status,
        "project_snapshot_id": (
            journal.project_snapshot_id
        ),
    }


def _write_journal(
    task_directory: Path,
    journal: _RecoveryJournal,
) -> None:
    root = _journal_root(
        task_directory
    )
    root.mkdir(
        parents=True,
        exist_ok=True,
    )

    atomic_write_json(
        _journal_path(
            task_directory,
            source_audit_cycle=(
                journal.source_audit_cycle
            ),
        ),
        _journal_payload(journal),
    )


def _parse_journal(
    payload: dict[str, object],
) -> _RecoveryJournal:
    expected_keys = {
        "schema_version",
        "source_audit_cycle",
        "target_audit_cycle",
        "requirement_revision_id",
        "source_project_snapshot_id",
        "human_required_reason",
        "human_required_at",
        "status",
        "project_snapshot_id",
    }

    if set(payload) != expected_keys:
        raise AuditProtocolFreshCycleRecoveryError(
            "fresh-audit recovery journal "
            "has unexpected fields"
        )

    if (
        payload["schema_version"]
        != _SCHEMA_VERSION
    ):
        raise AuditProtocolFreshCycleRecoveryError(
            "fresh-audit recovery journal "
            "schema version is unsupported"
        )

    if (
        payload["human_required_reason"]
        != "audit_protocol_failed"
    ):
        raise AuditProtocolFreshCycleRecoveryError(
            "fresh-audit recovery journal "
            "has unexpected HUMAN_REQUIRED reason"
        )

    source_cycle = payload[
        "source_audit_cycle"
    ]
    target_cycle = payload[
        "target_audit_cycle"
    ]

    if (
        isinstance(source_cycle, bool)
        or not isinstance(
            source_cycle,
            int,
        )
        or source_cycle <= 0
    ):
        raise AuditProtocolFreshCycleRecoveryError(
            "fresh-audit recovery journal "
            "source cycle is invalid"
        )

    if (
        isinstance(target_cycle, bool)
        or not isinstance(
            target_cycle,
            int,
        )
        or target_cycle
        != source_cycle + 1
    ):
        raise AuditProtocolFreshCycleRecoveryError(
            "fresh-audit recovery journal "
            "target cycle is invalid"
        )

    revision = payload[
        "requirement_revision_id"
    ]
    source_snapshot = payload[
        "source_project_snapshot_id"
    ]
    human_required_at = payload[
        "human_required_at"
    ]
    status = payload["status"]
    target_snapshot = payload[
        "project_snapshot_id"
    ]

    if (
        not isinstance(revision, str)
        or not revision.strip()
        or not isinstance(
            source_snapshot,
            str,
        )
        or not source_snapshot.strip()
        or not isinstance(
            human_required_at,
            str,
        )
        or not human_required_at.strip()
    ):
        raise AuditProtocolFreshCycleRecoveryError(
            "fresh-audit recovery journal "
            "identity fields are invalid"
        )

    if status not in {
        "prepared",
        "bootstrapped",
        "completed",
    }:
        raise AuditProtocolFreshCycleRecoveryError(
            "fresh-audit recovery journal "
            "status is invalid"
        )

    if (
        target_snapshot is not None
        and (
            not isinstance(
                target_snapshot,
                str,
            )
            or not target_snapshot.strip()
        )
    ):
        raise AuditProtocolFreshCycleRecoveryError(
            "fresh-audit recovery journal "
            "target snapshot is invalid"
        )

    return _RecoveryJournal(
        source_audit_cycle=source_cycle,
        target_audit_cycle=target_cycle,
        requirement_revision_id=(
            revision
        ),
        source_project_snapshot_id=(
            source_snapshot
        ),
        human_required_at=(
            human_required_at
        ),
        status=status,
        project_snapshot_id=(
            target_snapshot
        ),
    )


def _load_matching_journal(
    task_directory: Path,
    *,
    human_required_at: str,
) -> _RecoveryJournal | None:
    root = _journal_root(
        task_directory
    )

    if not root.exists():
        return None

    if not root.is_dir():
        raise AuditProtocolFreshCycleRecoveryError(
            "fresh-audit recovery journal "
            "root is not a directory"
        )

    matches: list[
        _RecoveryJournal
    ] = []

    for path in sorted(
        root.glob(
            "cycle-*-fresh-audit.json"
        )
    ):
        try:
            payload = load_json_object(
                path
            )
        except RuntimeJsonError as exc:
            raise (
                AuditProtocolFreshCycleRecoveryError(
                    "fresh-audit recovery journal "
                    f"is unreadable: {path}"
                )
            ) from exc

        journal = _parse_journal(
            payload
        )

        if (
            journal.human_required_at
            == human_required_at
        ):
            matches.append(
                journal
            )

    if len(matches) > 1:
        raise AuditProtocolFreshCycleRecoveryError(
            "multiple fresh-audit recovery "
            "journals match the same "
            "HUMAN_REQUIRED transition"
        )

    if not matches:
        return None

    return matches[0]


def _validate_context_binding(
    *,
    state: RequirementStateDocument,
    context: AuditContextDocument,
    audit_cycle: int,
) -> None:
    if not requirement_state_matches_context(
        state=state,
        requirement_revision_id=(
            context.requirement_revision_id
        ),
        project_snapshot_id=(
            context.project_snapshot_id
        ),
        audit_cycle=audit_cycle,
    ):
        raise AuditProtocolFreshCycleRecoveryError(
            "Requirement State does not "
            "match the expected Audit Cycle"
        )


def _clear_human_required(
    state: AutonomousState,
) -> AutonomousState:
    recovered = state.model_copy(
        deep=True
    )

    recovered.status = "paused"
    recovered.human_required_reason = None
    recovered.human_required_detail = None
    recovered.human_required_at = None

    recovered.handoff_ready = False
    recovered.pending_input_type = (
        "stage_decision"
    )
    recovered.pending_human_verification_cycle = (
        None
    )

    recovered.last_stage_result = (
        "plan_exhausted"
    )
    recovered.failure_kind = None
    recovered.last_error = None
    recovered.last_plan_error = None

    clear_durable_session_identity(recovered)
    recovered.current_stage_session_id = (
        None
    )

    recovered.active_call = False
    recovered.active_call_kind = None
    recovered.active_call_started_at = None
    recovered.active_call_pid = None
    recovered.active_resume_session_id = None
    recovered.active_claude_executable = None
    recovered.active_context_guard_level = (
        None
    )
    recovered.orchestrator_pid = None

    return recovered


def recover_audit_protocol_failure_to_fresh_cycle(
    *,
    state: AutonomousState,
    repository_path: Path,
    task_directory: Path,
) -> AuditProtocolFreshCycleRecoveryResult:
    """Explicitly replace one failed Audit Cycle with a fresh cycle.

    The caller must hold the task-level autonomous lock.

    This operation is intentionally narrower than autonomous-resume:
    only HUMAN_REQUIRED(audit_protocol_failed) is accepted.

    No model invocation occurs.
    """

    if state.status != "human_required":
        raise AuditProtocolFreshCycleRecoveryError(
            "fresh audit requires "
            "status='human_required'"
        )

    if (
        state.human_required_reason
        != "audit_protocol_failed"
    ):
        raise AuditProtocolFreshCycleRecoveryError(
            "fresh audit only supports "
            "HUMAN_REQUIRED(audit_protocol_failed)"
        )

    human_required_at = (
        state.human_required_at
    )

    if (
        human_required_at is None
        or not human_required_at.strip()
    ):
        raise AuditProtocolFreshCycleRecoveryError(
            "audit_protocol_failed state "
            "is missing human_required_at"
        )

    matching = _load_matching_journal(
        task_directory,
        human_required_at=(
            human_required_at
        ),
    )

    resumed_recovery = (
        matching is not None
    )

    if matching is None:
        requirement_state = (
            load_requirement_state(
                task_directory=(
                    task_directory
                )
            )
        )

        source_cycle = (
            requirement_state.audit_cycle
        )

        source_context = (
            load_audit_context(
                task_directory=(
                    task_directory
                ),
                audit_cycle=(
                    source_cycle
                ),
            )
        )

        _validate_context_binding(
            state=requirement_state,
            context=source_context,
            audit_cycle=source_cycle,
        )

        active = (
            load_active_requirement_revision(
                task_directory=(
                    task_directory
                )
            )
        )

        if active is None:
            raise (
                AuditProtocolFreshCycleRecoveryError(
                    "fresh audit requires an "
                    "active Requirement Revision"
                )
            )

        active_pointer, _ = active

        if (
            active_pointer
            .requirement_revision_id
            != source_context
            .requirement_revision_id
        ):
            raise (
                AuditProtocolFreshCycleRecoveryError(
                    "active Requirement Revision "
                    "changed after the failed "
                    "Audit Cycle"
                )
            )

        matching = _RecoveryJournal(
            source_audit_cycle=(
                source_cycle
            ),
            target_audit_cycle=(
                source_cycle + 1
            ),
            requirement_revision_id=(
                source_context
                .requirement_revision_id
            ),
            source_project_snapshot_id=(
                source_context
                .project_snapshot_id
            ),
            human_required_at=(
                human_required_at
            ),
            status="prepared",
            project_snapshot_id=None,
        )

        target_directory = (
            task_directory
            / "audit"
            / (
                "cycle-"
                f"{matching.target_audit_cycle:03d}"
            )
        )

        if target_directory.exists():
            raise (
                AuditProtocolFreshCycleRecoveryError(
                    "target fresh Audit Cycle "
                    "already exists without a "
                    "matching recovery journal"
                )
            )

        _write_journal(
            task_directory,
            matching,
        )

    # Revalidate active Requirement Revision on every recovery attempt.
    # This is intentionally repeated after journal preparation so a
    # resumed recovery cannot bootstrap under a different active revision.
    active = (
        load_active_requirement_revision(
            task_directory=(
                task_directory
            )
        )
    )

    if active is None:
        raise (
            AuditProtocolFreshCycleRecoveryError(
                "fresh audit requires an "
                "active Requirement Revision"
            )
        )

    active_pointer, _ = active

    if (
        active_pointer
        .requirement_revision_id
        != matching
        .requirement_revision_id
    ):
        raise (
            AuditProtocolFreshCycleRecoveryError(
                "active Requirement Revision "
                "changed after the failed "
                "Audit Cycle"
            )
        )

    source_context = (
        load_audit_context(
            task_directory=(
                task_directory
            ),
            audit_cycle=(
                matching
                .source_audit_cycle
            ),
        )
    )

    if (
        source_context
        .requirement_revision_id
        != matching
        .requirement_revision_id
        or source_context
        .project_snapshot_id
        != matching
        .source_project_snapshot_id
    ):
        raise AuditProtocolFreshCycleRecoveryError(
            "fresh-audit recovery journal "
            "does not match its source "
            "Audit Cycle"
        )

    target_directory = (
        task_directory
        / "audit"
        / (
            "cycle-"
            f"{matching.target_audit_cycle:03d}"
        )
    )

    if target_directory.exists():
        target_context = (
            load_audit_context(
                task_directory=(
                    task_directory
                ),
                audit_cycle=(
                    matching
                    .target_audit_cycle
                ),
            )
        )

        if (
            target_context
            .requirement_revision_id
            != matching
            .requirement_revision_id
        ):
            raise (
                AuditProtocolFreshCycleRecoveryError(
                    "existing recovery target "
                    "Audit Cycle has unexpected "
                    "identity"
                )
            )

        current_requirement_state = (
            load_requirement_state(
                task_directory=(
                    task_directory
                )
            )
        )

        _validate_context_binding(
            state=(
                current_requirement_state
            ),
            context=target_context,
            audit_cycle=(
                matching
                .target_audit_cycle
            ),
        )
    else:
        if (
            matching.status
            != "prepared"
        ):
            raise (
                AuditProtocolFreshCycleRecoveryError(
                    "recovery journal says fresh "
                    "Audit Cycle was bootstrapped "
                    "but target cycle is missing"
                )
            )

        bootstrap = (
            bootstrap_audit_runtime(
                repository_path=(
                    repository_path
                ),
                task_directory=(
                    task_directory
                ),
            )
        )

        if bootstrap is None:
            raise (
                AuditProtocolFreshCycleRecoveryError(
                    "active Requirement Revision "
                    "disappeared during fresh "
                    "Audit bootstrap"
                )
            )

        target_context = (
            bootstrap.audit_context
        )

        if (
            target_context.audit_cycle
            != matching
            .target_audit_cycle
            or target_context
            .requirement_revision_id
            != matching
            .requirement_revision_id
        ):
            raise (
                AuditProtocolFreshCycleRecoveryError(
                    "fresh Audit bootstrap "
                    "allocated unexpected identity"
                )
            )

    bootstrapped = _RecoveryJournal(
        source_audit_cycle=(
            matching.source_audit_cycle
        ),
        target_audit_cycle=(
            matching.target_audit_cycle
        ),
        requirement_revision_id=(
            matching.requirement_revision_id
        ),
        source_project_snapshot_id=(
            matching
            .source_project_snapshot_id
        ),
        human_required_at=(
            matching.human_required_at
        ),
        status="bootstrapped",
        project_snapshot_id=(
            target_context
            .project_snapshot_id
        ),
    )

    _write_journal(
        task_directory,
        bootstrapped,
    )

    recovered_state = (
        _clear_human_required(
            state
        )
    )

    save_autonomous_state(
        recovered_state,
        task_directory,
    )

    completed = _RecoveryJournal(
        source_audit_cycle=(
            bootstrapped
            .source_audit_cycle
        ),
        target_audit_cycle=(
            bootstrapped
            .target_audit_cycle
        ),
        requirement_revision_id=(
            bootstrapped
            .requirement_revision_id
        ),
        source_project_snapshot_id=(
            bootstrapped
            .source_project_snapshot_id
        ),
        human_required_at=(
            bootstrapped
            .human_required_at
        ),
        status="completed",
        project_snapshot_id=(
            bootstrapped
            .project_snapshot_id
        ),
    )

    _write_journal(
        task_directory,
        completed,
    )

    return (
        AuditProtocolFreshCycleRecoveryResult(
            state=recovered_state,
            source_audit_cycle=(
                completed
                .source_audit_cycle
            ),
            audit_cycle=(
                completed
                .target_audit_cycle
            ),
            requirement_revision_id=(
                completed
                .requirement_revision_id
            ),
            project_snapshot_id=(
                cast(
                    str,
                    completed
                    .project_snapshot_id,
                )
            ),
            resumed_recovery=(
                resumed_recovery
            ),
        )
    )


__all__ = [
    "AuditProtocolFreshCycleRecoveryError",
    "AuditProtocolFreshCycleRecoveryResult",
    "recover_audit_protocol_failure_to_fresh_cycle",
]
