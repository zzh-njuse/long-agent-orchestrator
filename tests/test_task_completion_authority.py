"""Final Controller TASK_COMPLETE authority tests."""

from __future__ import annotations

from dataclasses import replace
from pathlib import Path

import pytest

from long_agent_orchestrator.autonomous_state import (
    AutonomousState,
)
from long_agent_orchestrator.requirement_state import (
    RequirementStateDocument,
    RequirementStateEntry,
    save_requirement_state,
)
from long_agent_orchestrator.task_audit_runtime_decision import (
    TaskAuditRuntimeDecision,
)
from long_agent_orchestrator.task_completion_authority import (
    TaskCompletionAuthorityContextError,
    apply_task_completion_authority,
)


def _autonomous_state() -> AutonomousState:
    return (
        AutonomousState(
            task_id="task-1",
            repository_path="/tmp/repo",
            task_description="task",
            base_commit="abc123",
            status="paused",
            plan_required=True,
            handoff_ready=False,
            last_stage_result=(
                "plan_exhausted"
            ),
            pending_input_type=(
                "requirement_verification"
            ),
            pending_human_verification_cycle=7,
            failure_kind="old-failure",
            last_error="old error",
            last_plan_error="old plan message",
            recovery_required=True,
            recovery_last_failure=(
                "old recovery failure"
            ),
        )
    )


def _entry(
    *,
    requirement_id: str,
    verification: str,
    automated_status: str,
    human_status: str,
    final_status: str,
) -> RequirementStateEntry:
    return RequirementStateEntry(
        requirement_id=(
            requirement_id
        ),
        required=True,
        verification=verification,  # type: ignore[arg-type]
        automated_status=automated_status,  # type: ignore[arg-type]
        human_status=human_status,  # type: ignore[arg-type]
        final_status=final_status,  # type: ignore[arg-type]
    )


def _save_state(
    task_directory: Path,
    *,
    second_final_status: str = "verified",
) -> None:
    state = (
        RequirementStateDocument(
            requirement_revision_id=(
                "REQREV-000001"
            ),
            project_snapshot_id=(
                "SNAP-000010"
            ),
            audit_cycle=7,
            requirements={
                "REQ-AUTO": _entry(
                    requirement_id=(
                        "REQ-AUTO"
                    ),
                    verification="auto",
                    automated_status=(
                        "verified"
                    ),
                    human_status=(
                        "not_required"
                    ),
                    final_status="verified",
                ),
                "REQ-HYBRID": _entry(
                    requirement_id=(
                        "REQ-HYBRID"
                    ),
                    verification="hybrid",
                    automated_status=(
                        "verified"
                    ),
                    human_status=(
                        "verified"
                        if second_final_status
                        == "verified"
                        else (
                            "pending"
                            if second_final_status
                            == "pending"
                            else "rejected"
                        )
                    ),
                    final_status=(
                        second_final_status
                    ),
                ),
            },
        )
    )

    save_requirement_state(
        task_directory=(
            task_directory
        ),
        state=state,
    )


def _decision(
    *,
    action: str = "complete",
) -> TaskAuditRuntimeDecision:
    return (
        TaskAuditRuntimeDecision(
            action=action,  # type: ignore[arg-type]
            task_id="task-1",
            audit_cycle=7,
            requirement_revision_id=(
                "REQREV-000001"
            ),
            project_snapshot_id=(
                "SNAP-000010"
            ),
            blocking_requirement_ids=(),
            pending_requirement_ids=(),
        )
    )


def test_all_required_verified_grants_controller_completion(
    tmp_path: Path,
) -> None:
    task_directory = (
        tmp_path
        / "task"
    )
    task_directory.mkdir()

    _save_state(
        task_directory
    )

    original = (
        _autonomous_state()
    )

    completed = (
        apply_task_completion_authority(
            task_directory=(
                task_directory
            ),
            state=original,
            decision=_decision(),
        )
    )

    assert completed.status == "completed"

    assert (
        completed.last_stage_result
        == "task_complete"
    )

    assert completed.handoff_ready is True

    assert (
        completed.pending_input_type
        == "stage_decision"
    )

    assert (
        completed.pending_human_verification_cycle
        is None
    )

    assert completed.failure_kind is None
    assert completed.last_error is None
    assert completed.last_plan_error is None

    assert (
        completed.recovery_required
        is False
    )

    assert (
        completed.recovery_last_failure
        is None
    )

    assert original.status == "paused"

    assert (
        original.last_stage_result
        == "plan_exhausted"
    )


@pytest.mark.parametrize(
    "final_status",
    [
        "pending",
        "blocked",
    ],
)
def test_incomplete_required_requirement_prohibits_completion(
    tmp_path: Path,
    final_status: str,
) -> None:
    task_directory = (
        tmp_path
        / "task"
    )
    task_directory.mkdir()

    _save_state(
        task_directory,
        second_final_status=(
            final_status
        ),
    )

    with pytest.raises(
        TaskCompletionAuthorityContextError,
        match="TASK_COMPLETE prohibited",
    ):
        apply_task_completion_authority(
            task_directory=(
                task_directory
            ),
            state=_autonomous_state(),
            decision=_decision(),
        )


def test_context_mismatch_prohibits_completion(
    tmp_path: Path,
) -> None:
    task_directory = (
        tmp_path
        / "task"
    )
    task_directory.mkdir()

    _save_state(
        task_directory
    )

    decision = replace(
        _decision(),
        project_snapshot_id=(
            "SNAP-999999"
        ),
    )

    with pytest.raises(
        TaskCompletionAuthorityContextError,
        match="does not match",
    ):
        apply_task_completion_authority(
            task_directory=(
                task_directory
            ),
            state=_autonomous_state(),
            decision=decision,
        )


def test_non_complete_decision_has_no_completion_authority(
    tmp_path: Path,
) -> None:
    task_directory = (
        tmp_path
        / "task"
    )
    task_directory.mkdir()

    _save_state(
        task_directory
    )

    with pytest.raises(
        TaskCompletionAuthorityContextError,
        match="action='complete'",
    ):
        apply_task_completion_authority(
            task_directory=(
                task_directory
            ),
            state=_autonomous_state(),
            decision=_decision(
                action="human_required"
            ),
        )
