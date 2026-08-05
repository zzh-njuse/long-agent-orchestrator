"""Tests for immutable Human Requirement verification requests."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from long_agent_orchestrator.human_verification_request import (
    HumanVerificationRequestConflictError,
    HumanVerificationRequestContextError,
    HumanVerificationRequestDocument,
    HumanVerificationRequirement,
    create_human_verification_request,
    human_verification_request_path,
    load_human_verification_request,
)
from long_agent_orchestrator.requirement_state import (
    RequirementStateDocument,
    RequirementStateEntry,
    save_requirement_state,
)
from long_agent_orchestrator.task_audit_runtime_decision import (
    TaskAuditRuntimeAction,
    TaskAuditRuntimeDecision,
)


def _task(
    tmp_path: Path,
) -> Path:
    task = (
        tmp_path
        / "task"
    )

    (
        task
        / "audit"
        / "cycle-001"
    ).mkdir(
        parents=True
    )

    return task


def _state() -> RequirementStateDocument:
    return (
        RequirementStateDocument(
            schema_version=1,
            requirement_revision_id=(
                "REQREV-000001"
            ),
            project_snapshot_id=(
                "SNAP-000001"
            ),
            audit_cycle=1,
            requirements={
                "REQ-HYBRID": (
                    RequirementStateEntry(
                        requirement_id=(
                            "REQ-HYBRID"
                        ),
                        required=True,
                        verification=(
                            "hybrid"
                        ),
                        automated_status=(
                            "verified"
                        ),
                        human_status=(
                            "pending"
                        ),
                        final_status=(
                            "pending"
                        ),
                    )
                ),
                "REQ-MANUAL": (
                    RequirementStateEntry(
                        requirement_id=(
                            "REQ-MANUAL"
                        ),
                        required=True,
                        verification=(
                            "manual"
                        ),
                        automated_status=(
                            "not_required"
                        ),
                        human_status=(
                            "pending"
                        ),
                        final_status=(
                            "pending"
                        ),
                    )
                ),
                "REQ-OPTIONAL": (
                    RequirementStateEntry(
                        requirement_id=(
                            "REQ-OPTIONAL"
                        ),
                        required=False,
                        verification=(
                            "manual"
                        ),
                        automated_status=(
                            "not_required"
                        ),
                        human_status=(
                            "pending"
                        ),
                        final_status=(
                            "pending"
                        ),
                    )
                ),
            },
        )
    )


def _decision(
    *,
    action: str = (
        "human_required"
    ),
    pending: tuple[
        str,
        ...
    ] = (
        "REQ-HYBRID",
        "REQ-MANUAL",
    ),
) -> TaskAuditRuntimeDecision:
    if action == "human_required":
        resolved_action: TaskAuditRuntimeAction = (
            "human_required"
        )
    elif action == "repair_required":
        resolved_action = (
            "repair_required"
        )
    else:
        resolved_action = (
            "complete"
        )

    return (
        TaskAuditRuntimeDecision(
            action=resolved_action,
            task_id="task-1",
            audit_cycle=1,
            requirement_revision_id=(
                "REQREV-000001"
            ),
            project_snapshot_id=(
                "SNAP-000001"
            ),
            blocking_requirement_ids=(
                ()
            ),
            pending_requirement_ids=(
                pending
            ),
        )
    )


def _install_state(
    task: Path,
    state: (
        RequirementStateDocument
        | None
    ) = None,
) -> None:
    save_requirement_state(
        task_directory=task,
        state=(
            _state()
            if state is None
            else state
        ),
    )


def test_create_request_binds_exact_pending_required_human_requirements(
    tmp_path: Path,
) -> None:
    task = _task(
        tmp_path
    )

    _install_state(
        task
    )

    request = (
        create_human_verification_request(
            task_directory=task,
            decision=_decision(),
            now_fn=lambda: (
                "2026-08-05T09:00:00+00:00"
            ),
        )
    )

    assert (
        request.request_id
        == "HVRQ-000001"
    )

    assert (
        request.task_id
        == "task-1"
    )

    assert (
        request.audit_cycle
        == 1
    )

    assert (
        request
        .requirement_revision_id
        == "REQREV-000001"
    )

    assert (
        request.project_snapshot_id
        == "SNAP-000001"
    )

    assert [
        (
            item.requirement_id,
            item.verification,
        )
        for item in (
            request.requirements
        )
    ] == [
        (
            "REQ-HYBRID",
            "hybrid",
        ),
        (
            "REQ-MANUAL",
            "manual",
        ),
    ]

    assert (
        request.created_at
        == "2026-08-05T09:00:00+00:00"
    )

    assert (
        human_verification_request_path(
            task,
            audit_cycle=1,
        ).is_file()
    )


def test_create_request_is_idempotent_for_same_audit_cycle(
    tmp_path: Path,
) -> None:
    task = _task(
        tmp_path
    )

    _install_state(
        task
    )

    first = (
        create_human_verification_request(
            task_directory=task,
            decision=_decision(),
            now_fn=lambda: (
                "2026-08-05T09:00:00+00:00"
            ),
        )
    )

    second = (
        create_human_verification_request(
            task_directory=task,
            decision=_decision(),
            now_fn=lambda: (
                "2026-08-05T10:00:00+00:00"
            ),
        )
    )

    assert second == first

    assert (
        second.created_at
        == "2026-08-05T09:00:00+00:00"
    )


def test_optional_human_requirement_is_not_requested(
    tmp_path: Path,
) -> None:
    task = _task(
        tmp_path
    )

    _install_state(
        task
    )

    request = (
        create_human_verification_request(
            task_directory=task,
            decision=_decision(),
        )
    )

    assert (
        "REQ-OPTIONAL"
        not in {
            item.requirement_id
            for item in (
                request.requirements
            )
        }
    )


def test_non_human_runtime_action_is_rejected(
    tmp_path: Path,
) -> None:
    task = _task(
        tmp_path
    )

    _install_state(
        task
    )

    with pytest.raises(
        HumanVerificationRequestContextError,
        match="human_required",
    ):
        create_human_verification_request(
            task_directory=task,
            decision=_decision(
                action=(
                    "repair_required"
                )
            ),
        )


def test_decision_pending_set_must_exactly_match_requirement_state(
    tmp_path: Path,
) -> None:
    task = _task(
        tmp_path
    )

    _install_state(
        task
    )

    with pytest.raises(
        HumanVerificationRequestContextError,
        match=(
            "do not exactly match"
        ),
    ):
        create_human_verification_request(
            task_directory=task,
            decision=_decision(
                pending=(
                    "REQ-MANUAL",
                )
            ),
        )


def test_hybrid_must_be_automatically_verified_before_human_request(
    tmp_path: Path,
) -> None:
    task = _task(
        tmp_path
    )

    state = _state()

    hybrid = (
        state.requirements[
            "REQ-HYBRID"
        ]
    )

    updated = (
        state.model_copy(
            update={
                "requirements": {
                    **state.requirements,
                    "REQ-HYBRID": (
                        hybrid.model_copy(
                            update={
                                "automated_status": (
                                    "pending"
                                ),
                                "final_status": (
                                    "pending"
                                ),
                            }
                        )
                    ),
                }
            }
        )
    )

    _install_state(
        task,
        updated,
    )

    with pytest.raises(
        HumanVerificationRequestContextError,
        match=(
            "automated_status=verified"
        ),
    ):
        create_human_verification_request(
            task_directory=task,
            decision=_decision(),
        )


def test_request_identity_must_match_requirement_state(
    tmp_path: Path,
) -> None:
    task = _task(
        tmp_path
    )

    _install_state(
        task
    )

    decision = (
        TaskAuditRuntimeDecision(
            action="human_required",
            task_id="task-1",
            audit_cycle=1,
            requirement_revision_id=(
                "REQREV-000999"
            ),
            project_snapshot_id=(
                "SNAP-000001"
            ),
            blocking_requirement_ids=(),
            pending_requirement_ids=(
                "REQ-HYBRID",
                "REQ-MANUAL",
            ),
        )
    )

    with pytest.raises(
        HumanVerificationRequestContextError,
        match=(
            "does not match Task Audit"
        ),
    ):
        create_human_verification_request(
            task_directory=task,
            decision=decision,
        )


def test_existing_immutable_request_conflict_fails_closed(
    tmp_path: Path,
) -> None:
    task = _task(
        tmp_path
    )

    _install_state(
        task
    )

    request = (
        create_human_verification_request(
            task_directory=task,
            decision=_decision(),
            now_fn=lambda: (
                "2026-08-05T09:00:00+00:00"
            ),
        )
    )

    path = (
        human_verification_request_path(
            task,
            audit_cycle=1,
        )
    )

    payload = json.loads(
        path.read_text(
            encoding="utf-8"
        )
    )

    payload[
        "project_snapshot_id"
    ] = "SNAP-000999"

    path.write_text(
        json.dumps(
            payload,
            ensure_ascii=False,
            indent=2,
        )
        + "\n",
        encoding="utf-8",
    )

    with pytest.raises(
        HumanVerificationRequestConflictError,
        match=(
            "does not match current"
        ),
    ):
        create_human_verification_request(
            task_directory=task,
            decision=_decision(),
        )

    assert (
        request.project_snapshot_id
        == "SNAP-000001"
    )


def test_load_rejects_wrong_expected_task(
    tmp_path: Path,
) -> None:
    task = _task(
        tmp_path
    )

    _install_state(
        task
    )

    create_human_verification_request(
        task_directory=task,
        decision=_decision(),
    )

    with pytest.raises(
        HumanVerificationRequestContextError,
        match=(
            "task_id does not match"
        ),
    ):
        load_human_verification_request(
            task_directory=task,
            audit_cycle=1,
            expected_task_id=(
                "different-task"
            ),
        )


def test_schema_requires_timezone_aware_created_at() -> None:
    with pytest.raises(
        ValueError,
        match=(
            "timezone information"
        ),
    ):
        HumanVerificationRequestDocument(
            schema_version=1,
            request_id=(
                "HVRQ-000001"
            ),
            task_id="task-1",
            audit_cycle=1,
            requirement_revision_id=(
                "REQREV-000001"
            ),
            project_snapshot_id=(
                "SNAP-000001"
            ),
            requirements=(
                HumanVerificationRequirement(
                    requirement_id=(
                        "REQ-MANUAL"
                    ),
                    verification=(
                        "manual"
                    ),
                ),
            ),
            created_at=(
                "2026-08-05T09:00:00"
            ),
        )
