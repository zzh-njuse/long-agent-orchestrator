"""Human Verification Response and Evidence application tests."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from long_agent_orchestrator.evidence_store import (
    list_evidence,
    persist_evidence,
)
from long_agent_orchestrator.human_verification_application import (
    HumanVerificationApplicationConflictError,
    apply_human_verification_response,
)
from long_agent_orchestrator.human_verification_request import (
    create_human_verification_request,
)
from long_agent_orchestrator.human_verification_response import (
    HumanVerificationResponseConflictError,
    HumanVerificationResponseContextError,
    HumanVerificationResponseDocument,
    HumanVerificationResponseEntry,
    persist_human_verification_response,
)
from long_agent_orchestrator.requirement_state import (
    RequirementStateDocument,
    RequirementStateEntry,
    load_requirement_state,
    save_requirement_state,
)
from long_agent_orchestrator.task_audit_runtime_decision import (
    TaskAuditRuntimeDecision,
)


def _setup(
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

    state = (
        RequirementStateDocument(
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
                        verification="hybrid",
                        automated_status=(
                            "verified"
                        ),
                        human_status="pending",
                        final_status="pending",
                    )
                ),
                "REQ-MANUAL": (
                    RequirementStateEntry(
                        requirement_id=(
                            "REQ-MANUAL"
                        ),
                        required=True,
                        verification="manual",
                        automated_status=(
                            "not_required"
                        ),
                        human_status="pending",
                        final_status="pending",
                    )
                ),
            },
        )
    )

    save_requirement_state(
        task_directory=task,
        state=state,
    )

    decision = (
        TaskAuditRuntimeDecision(
            action="human_required",
            task_id="task-1",
            audit_cycle=1,
            requirement_revision_id=(
                "REQREV-000001"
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

    create_human_verification_request(
        task_directory=task,
        decision=decision,
        now_fn=lambda: (
            "2026-08-05T09:00:00+00:00"
        ),
    )

    return task


def _response() -> HumanVerificationResponseDocument:
    return (
        HumanVerificationResponseDocument(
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
            responses=(
                HumanVerificationResponseEntry(
                    requirement_id=(
                        "REQ-HYBRID"
                    ),
                    status="rejected",
                    summary=(
                        "Human observed that "
                        "the interaction still "
                        "does not satisfy the "
                        "required behavior."
                    ),
                    artifacts=(
                        "human://playtest/1",
                    ),
                ),
                HumanVerificationResponseEntry(
                    requirement_id=(
                        "REQ-MANUAL"
                    ),
                    status="verified",
                    summary=(
                        "Human explicitly accepted "
                        "the required manual behavior."
                    ),
                ),
            ),
            created_at=(
                "2026-08-05T09:30:00+00:00"
            ),
        )
    )


def test_response_persists_only_for_exact_request(
    tmp_path: Path,
) -> None:
    task = _setup(
        tmp_path
    )

    response = (
        persist_human_verification_response(
            task_directory=task,
            document=_response(),
        )
    )

    assert (
        response.request_id
        == "HVRQ-000001"
    )


def test_response_accepts_partial_subset(
    tmp_path: Path,
) -> None:
    task = _setup(
        tmp_path
    )

    document = (
        _response().model_copy(
            update={
                "responses": (
                    _response()
                    .responses[0],
                )
            }
        )
    )

    persisted = (
        persist_human_verification_response(
            task_directory=task,
            document=document,
        )
    )

    assert tuple(
        item.requirement_id
        for item in (
            persisted.responses
        )
    ) == (
        "REQ-HYBRID",
    )


def test_response_rejects_unknown_requirement(
    tmp_path: Path,
) -> None:
    task = _setup(
        tmp_path
    )

    document = (
        _response().model_copy(
            update={
                "responses": (
                    HumanVerificationResponseEntry(
                        requirement_id=(
                            "REQ-UNKNOWN"
                        ),
                        status="verified",
                        summary=(
                            "Not part of "
                            "this HVRQ."
                        ),
                    ),
                )
            }
        )
    )

    with pytest.raises(
        HumanVerificationResponseContextError,
        match="unknown",
    ):
        persist_human_verification_response(
            task_directory=task,
            document=document,
        )


def test_response_identical_retry_is_idempotent(
    tmp_path: Path,
) -> None:
    task = _setup(
        tmp_path
    )

    first = (
        persist_human_verification_response(
            task_directory=task,
            document=_response(),
        )
    )

    retry = (
        _response().model_copy(
            update={
                "created_at": (
                    "2026-08-05T10:00:00+00:00"
                )
            }
        )
    )

    second = (
        persist_human_verification_response(
            task_directory=task,
            document=retry,
        )
    )

    assert second == first


def test_response_conflicting_decision_fails_closed(
    tmp_path: Path,
) -> None:
    task = _setup(
        tmp_path
    )

    persist_human_verification_response(
        task_directory=task,
        document=_response(),
    )

    conflict = (
        _response().model_copy(
            update={
                "responses": (
                    HumanVerificationResponseEntry(
                        requirement_id=(
                            "REQ-MANUAL"
                        ),
                        status="rejected",
                        summary=(
                            "Attempted "
                            "silent authority "
                            "rewrite."
                        ),
                    ),
                )
            }
        )
    )

    with pytest.raises(
        HumanVerificationResponseConflictError,
        match=(
            "cannot be "
            "silently rewritten"
        ),
    ):
        persist_human_verification_response(
            task_directory=task,
            document=conflict,
        )


def test_application_creates_human_evidence_and_updates_state(
    tmp_path: Path,
) -> None:
    task = _setup(
        tmp_path
    )

    persist_human_verification_response(
        task_directory=task,
        document=_response(),
    )

    result = (
        apply_human_verification_response(
            task_directory=task,
            audit_cycle=1,
            expected_task_id=(
                "task-1"
            ),
            now_fn=lambda: (
                "2026-08-05T09:31:00+00:00"
            ),
        )
    )

    assert (
        result.requirement_state_changed
        is True
    )

    assert (
        result.commit_created
        is True
    )

    state = load_requirement_state(
        task_directory=task
    )

    assert (
        state.requirements[
            "REQ-HYBRID"
        ].human_status
        == "rejected"
    )

    assert (
        state.requirements[
            "REQ-HYBRID"
        ].final_status
        == "blocked"
    )

    assert (
        state.requirements[
            "REQ-MANUAL"
        ].human_status
        == "verified"
    )

    assert (
        state.requirements[
            "REQ-MANUAL"
        ].final_status
        == "verified"
    )

    evidence = list_evidence(
        task_directory=task,
        audit_cycle=1,
    )

    assert len(evidence) == 2

    hybrid = next(
        item
        for item in evidence
        if (
            item.requirement_id
            == "REQ-HYBRID"
        )
    )

    manual = next(
        item
        for item in evidence
        if (
            item.requirement_id
            == "REQ-MANUAL"
        )
    )

    assert hybrid.producer == "human"
    assert (
        hybrid.type
        == "human_observation"
    )
    assert (
        hybrid.result
        == "contradicts"
    )

    assert hybrid.details == {
        "human_verification_request_id": (
            "HVRQ-000001"
        ),
        "human_verification_status": (
            "rejected"
        ),
    }

    assert (
        hybrid.artifacts
        == [
            "human://playtest/1",
        ]
    )

    assert manual.result == "supports"


def test_application_replay_creates_no_duplicate_evidence(
    tmp_path: Path,
) -> None:
    task = _setup(
        tmp_path
    )

    persist_human_verification_response(
        task_directory=task,
        document=_response(),
    )

    first = (
        apply_human_verification_response(
            task_directory=task,
            audit_cycle=1,
            expected_task_id=(
                "task-1"
            ),
        )
    )

    second = (
        apply_human_verification_response(
            task_directory=task,
            audit_cycle=1,
            expected_task_id=(
                "task-1"
            ),
        )
    )

    assert (
        first.commit_created
        is True
    )

    assert (
        second.commit_created
        is False
    )

    assert (
        second.requirement_state_changed
        is False
    )

    assert len(
        list_evidence(
            task_directory=task,
            audit_cycle=1,
        )
    ) == 2

    assert (
        second.commit
        == first.commit
    )


def test_recovery_reuses_evidence_created_before_state_update(
    tmp_path: Path,
) -> None:
    task = _setup(
        tmp_path
    )

    response = (
        persist_human_verification_response(
            task_directory=task,
            document=_response(),
        )
    )

    item = response.responses[0]

    persisted = persist_evidence(
        task_directory=task,
        audit_cycle=1,
        requirement_id=(
            item.requirement_id
        ),
        requirement_revision_id=(
            response.requirement_revision_id
        ),
        project_snapshot_id=(
            response.project_snapshot_id
        ),
        producer="human",
        evidence_type=(
            "human_observation"
        ),
        result="contradicts",
        created_at=(
            response.created_at
        ),
        summary=item.summary,
        details={
            "human_verification_request_id": (
                response.request_id
            ),
            "human_verification_status": (
                "rejected"
            ),
        },
        artifacts=item.artifacts,
    )

    result = (
        apply_human_verification_response(
            task_directory=task,
            audit_cycle=1,
            expected_task_id=(
                "task-1"
            ),
        )
    )

    hybrid = next(
        evidence
        for evidence in (
            result.evidence
        )
        if (
            evidence.requirement_id
            == "REQ-HYBRID"
        )
    )

    assert (
        hybrid.evidence_id
        == persisted.evidence_id
    )

    assert len(
        list_evidence(
            task_directory=task,
            audit_cycle=1,
        )
    ) == 2


def test_conflicting_existing_human_evidence_fails_closed(
    tmp_path: Path,
) -> None:
    task = _setup(
        tmp_path
    )

    response = (
        persist_human_verification_response(
            task_directory=task,
            document=_response(),
        )
    )

    item = response.responses[0]

    persist_evidence(
        task_directory=task,
        audit_cycle=1,
        requirement_id=(
            item.requirement_id
        ),
        requirement_revision_id=(
            response.requirement_revision_id
        ),
        project_snapshot_id=(
            response.project_snapshot_id
        ),
        producer="human",
        evidence_type=(
            "human_observation"
        ),
        result="supports",
        created_at=(
            response.created_at
        ),
        summary=item.summary,
        details={
            "human_verification_request_id": (
                response.request_id
            ),
            "human_verification_status": (
                "rejected"
            ),
        },
        artifacts=item.artifacts,
    )

    with pytest.raises(
        HumanVerificationApplicationConflictError,
        match=(
            "does not exactly match"
        ),
    ):
        apply_human_verification_response(
            task_directory=task,
            audit_cycle=1,
            expected_task_id=(
                "task-1"
            ),
        )


def test_tampered_commit_fails_closed(
    tmp_path: Path,
) -> None:
    task = _setup(
        tmp_path
    )

    persist_human_verification_response(
        task_directory=task,
        document=_response(),
    )

    apply_human_verification_response(
        task_directory=task,
        audit_cycle=1,
        expected_task_id="task-1",
    )

    path = (
        task
        / "audit"
        / "cycle-001"
        / "human-verification"
        / "commit.json"
    )

    payload = json.loads(
        path.read_text(
            encoding="utf-8"
        )
    )

    payload[
        "requirements"
    ][0]["evidence_id"] = (
        "EVID-999999"
    )

    path.write_text(
        json.dumps(
            payload,
            indent=2,
        )
        + "\n",
        encoding="utf-8",
    )

    with pytest.raises(
        HumanVerificationApplicationConflictError,
        match="does not match",
    ):
        apply_human_verification_response(
            task_directory=task,
            audit_cycle=1,
            expected_task_id=(
                "task-1"
            ),
        )
