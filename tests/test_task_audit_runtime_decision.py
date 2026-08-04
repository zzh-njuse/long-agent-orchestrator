"""Task Audit runtime decision translation tests."""

from __future__ import annotations

from typing import Literal, cast

import pytest

from long_agent_orchestrator.task_audit_runtime_decision import (
    TaskAuditRuntimeDecisionConsistencyError,
    decide_task_audit_runtime,
)
from long_agent_orchestrator.verified_gate import (
    VerifiedGateDecision,
)


def _gate(
    *,
    status: Literal[
        "allowed",
        "blocked",
        "pending",
    ],
    blockers: tuple[
        str,
        ...
    ] = (),
    pending: tuple[
        str,
        ...
    ] = (),
) -> VerifiedGateDecision:
    return VerifiedGateDecision(
        status=status,
        task_id="task-1",
        audit_cycle=7,
        requirement_revision_id=(
            "REQREV-000003"
        ),
        project_snapshot_id=(
            "SNAP-000009"
        ),
        blocking_requirement_ids=(
            blockers
        ),
        pending_requirement_ids=(
            pending
        ),
    )


def test_allowed_maps_to_complete() -> None:
    decision = (
        decide_task_audit_runtime(
            _gate(
                status="allowed",
            )
        )
    )

    assert (
        decision.action
        == "complete"
    )

    assert (
        decision.completion_allowed
        is True
    )


def test_blocked_maps_to_repair_required() -> None:
    decision = (
        decide_task_audit_runtime(
            _gate(
                status="blocked",
                blockers=(
                    "REQ-001",
                    "REQ-004",
                ),
            )
        )
    )

    assert (
        decision.action
        == "repair_required"
    )

    assert (
        decision.completion_allowed
        is False
    )

    assert (
        decision.blocking_requirement_ids
        == (
            "REQ-001",
            "REQ-004",
        )
    )


def test_blocked_precedes_pending_human_requirements() -> None:
    decision = (
        decide_task_audit_runtime(
            _gate(
                status="blocked",
                blockers=(
                    "REQ-001",
                ),
                pending=(
                    "REQ-002",
                ),
            )
        )
    )

    assert (
        decision.action
        == "repair_required"
    )

    assert (
        decision.pending_requirement_ids
        == (
            "REQ-002",
        )
    )


def test_pending_maps_to_human_required() -> None:
    decision = (
        decide_task_audit_runtime(
            _gate(
                status="pending",
                pending=(
                    "REQ-007",
                    "REQ-009",
                ),
            )
        )
    )

    assert (
        decision.action
        == "human_required"
    )

    assert (
        decision.completion_allowed
        is False
    )


def test_identity_is_preserved() -> None:
    decision = (
        decide_task_audit_runtime(
            _gate(
                status="pending",
                pending=(
                    "REQ-007",
                ),
            )
        )
    )

    assert (
        decision.task_id
        == "task-1"
    )

    assert (
        decision.audit_cycle
        == 7
    )

    assert (
        decision.requirement_revision_id
        == "REQREV-000003"
    )

    assert (
        decision.project_snapshot_id
        == "SNAP-000009"
    )


def test_allowed_with_requirements_fails_closed() -> None:
    with pytest.raises(
        TaskAuditRuntimeDecisionConsistencyError,
        match="allowed Verified Gate",
    ):
        decide_task_audit_runtime(
            _gate(
                status="allowed",
                pending=(
                    "REQ-001",
                ),
            )
        )


def test_blocked_without_blocker_fails_closed() -> None:
    with pytest.raises(
        TaskAuditRuntimeDecisionConsistencyError,
        match="at least one blocking",
    ):
        decide_task_audit_runtime(
            _gate(
                status="blocked",
            )
        )


def test_pending_with_blocker_fails_closed() -> None:
    with pytest.raises(
        TaskAuditRuntimeDecisionConsistencyError,
        match="must not contain blocking",
    ):
        decide_task_audit_runtime(
            _gate(
                status="pending",
                blockers=(
                    "REQ-001",
                ),
                pending=(
                    "REQ-002",
                ),
            )
        )


def test_pending_without_pending_requirement_fails_closed() -> None:
    with pytest.raises(
        TaskAuditRuntimeDecisionConsistencyError,
        match="at least one pending",
    ):
        decide_task_audit_runtime(
            _gate(
                status="pending",
            )
        )


def test_unknown_status_fails_closed() -> None:
    gate = _gate(
        status="allowed",
    )

    object.__setattr__(
        gate,
        "status",
        cast(
            Literal[
                "allowed",
                "blocked",
                "pending",
            ],
            "unknown",
        ),
    )

    with pytest.raises(
        TaskAuditRuntimeDecisionConsistencyError,
        match="unsupported",
    ):
        decide_task_audit_runtime(
            gate
        )
