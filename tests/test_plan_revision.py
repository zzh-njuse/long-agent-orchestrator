"""Tests for the strict PLAN revision request contract."""

import json
from datetime import UTC, datetime
from pathlib import Path

import pytest
from pydantic import ValidationError

from long_agent_orchestrator.autonomous_plan import (
    AutonomousPlanDocument,
    AutonomousPlanStage,
)
from long_agent_orchestrator.plan_revision import (
    PlanRevisionRequest,
    PlanRevisionRequestJsonError,
    PlanRevisionRequestSchemaError,
    clear_plan_revision_request,
    load_plan_revision_request,
    plan_revision_request_path,
    save_plan_revision_request,
)


def _proposed_plan(
    *,
    task_id: str = "task-1",
    revision: int = 2,
) -> AutonomousPlanDocument:
    return AutonomousPlanDocument(
        task_id=task_id,
        objective="Complete the revised task.",
        revision=revision,
        stages=[
            AutonomousPlanStage(
                stage_id="stage-001",
                title="Revised stage",
                objective="Implement the revised stage.",
                acceptance_criteria=["The revised behavior works."],
                verification_commands=["pytest -q"],
            )
        ],
    )


def _request() -> PlanRevisionRequest:
    return PlanRevisionRequest(
        request_id="revision-request-1",
        task_id="task-1",
        base_revision=1,
        requested_by_stage_id="stage-001",
        created_at=datetime(2026, 7, 29, tzinfo=UTC),
        summary="Revise the verification coverage.",
        rationale="The current PLAN cannot verify the required behavior.",
        change_types=["verification_commands"],
        proposed_plan=_proposed_plan(),
    )


def test_plan_revision_request_round_trip(tmp_path: Path) -> None:
    request = _request()

    saved_path = save_plan_revision_request(tmp_path, request)
    loaded = load_plan_revision_request(tmp_path)

    assert saved_path == plan_revision_request_path(tmp_path)
    assert loaded == request


def test_missing_plan_revision_request_returns_none(
    tmp_path: Path,
) -> None:
    assert load_plan_revision_request(tmp_path) is None


def test_clear_plan_revision_request(tmp_path: Path) -> None:
    save_plan_revision_request(tmp_path, _request())

    clear_plan_revision_request(tmp_path)

    assert load_plan_revision_request(tmp_path) is None


def test_invalid_json_is_rejected(tmp_path: Path) -> None:
    path = plan_revision_request_path(tmp_path)
    path.parent.mkdir(parents=True)
    path.write_text("{invalid", encoding="utf-8")

    with pytest.raises(PlanRevisionRequestJsonError):
        load_plan_revision_request(tmp_path)


def test_unknown_field_is_rejected(tmp_path: Path) -> None:
    payload = _request().model_dump(mode="json")
    payload["unexpected"] = True

    path = plan_revision_request_path(tmp_path)
    path.parent.mkdir(parents=True)
    path.write_text(json.dumps(payload), encoding="utf-8")

    with pytest.raises(PlanRevisionRequestSchemaError):
        load_plan_revision_request(tmp_path)


def test_proposed_plan_task_id_must_match() -> None:
    with pytest.raises(ValidationError, match="task_id must match"):
        PlanRevisionRequest(
            **{
                **_request().model_dump(),
                "proposed_plan": _proposed_plan(task_id="other-task"),
            }
        )


def test_proposed_revision_must_increment_once() -> None:
    with pytest.raises(
        ValidationError,
        match="base_revision \\+ 1",
    ):
        PlanRevisionRequest(
            **{
                **_request().model_dump(),
                "proposed_plan": _proposed_plan(revision=4),
            }
        )


def test_duplicate_change_types_are_rejected() -> None:
    with pytest.raises(ValidationError, match="duplicates"):
        PlanRevisionRequest(
            **{
                **_request().model_dump(),
                "change_types": [
                    "objective",
                    "objective",
                ],
            }
        )


def test_created_at_requires_timezone() -> None:
    with pytest.raises(ValidationError, match="timezone"):
        PlanRevisionRequest(
            **{
                **_request().model_dump(),
                "created_at": datetime(2026, 7, 29),
            }
        )


def _current_plan() -> AutonomousPlanDocument:
    return AutonomousPlanDocument(
        task_id="task-1",
        objective="Complete the original task.",
        revision=1,
        stages=[
            AutonomousPlanStage(
                stage_id="stage-001",
                title="Original stage",
                objective="Implement the original stage.",
                acceptance_criteria=["Original behavior works."],
                verification_commands=["pytest -q"],
                status="in_progress",
                attempts=1,
            )
        ],
    )


def test_semantic_revision_requires_human_review() -> None:
    from long_agent_orchestrator.plan_revision import (
        screen_plan_revision_request,
    )

    request = _request().model_copy(
        update={
            "change_types": [
                "objective",
                "acceptance_criteria",
                "stage_structure",
            ],
            "proposed_plan": _proposed_plan(),
        }
    )

    result = screen_plan_revision_request(
        _current_plan(),
        request,
    )

    assert result.decision == "human_review"
    assert result.detected_change_types == [
        "acceptance_criteria",
        "objective",
        "stage_structure",
    ]


def test_stale_base_revision_is_rejected() -> None:
    from long_agent_orchestrator.plan_revision import (
        screen_plan_revision_request,
    )

    request = _request().model_copy(
        update={"base_revision": 2}
    )

    result = screen_plan_revision_request(
        _current_plan(),
        request,
    )

    assert result.decision == "rejected"
    assert any("base_revision" in reason for reason in result.reasons)


def test_runtime_field_changes_are_rejected() -> None:
    from long_agent_orchestrator.plan_revision import (
        screen_plan_revision_request,
    )

    proposed = _proposed_plan()
    proposed.stages[0].status = "in_progress"
    proposed.stages[0].attempts = 2

    request = _request().model_copy(
        update={"proposed_plan": proposed}
    )

    result = screen_plan_revision_request(
        _current_plan(),
        request,
    )

    assert result.decision == "rejected"
    assert any("runtime fields" in reason for reason in result.reasons)


def test_mismatched_declared_changes_are_rejected() -> None:
    from long_agent_orchestrator.plan_revision import (
        screen_plan_revision_request,
    )

    request = _request().model_copy(
        update={"change_types": ["objective"]}
    )

    result = screen_plan_revision_request(
        _current_plan(),
        request,
    )

    assert result.decision == "rejected"
    assert any("do not match" in reason for reason in result.reasons)


def test_no_semantic_change_is_rejected() -> None:
    from long_agent_orchestrator.plan_revision import (
        screen_plan_revision_request,
    )

    current = _current_plan()
    proposed = current.model_copy(deep=True)
    proposed.revision = 2

    for stage in proposed.stages:
        stage.status = "pending"
        stage.attempts = 0
        stage.completed_stage_number = None
        stage.last_summary = None

    request = _request().model_copy(
        update={
            "change_types": ["objective"],
            "proposed_plan": proposed,
        }
    )

    result = screen_plan_revision_request(current, request)

    assert result.decision == "rejected"
    assert any("no substantive" in reason for reason in result.reasons)


def test_task_conflict_without_plan_diff_requires_human_review() -> None:
    from long_agent_orchestrator.plan_revision import (
        screen_plan_revision_request,
    )

    current = _current_plan()
    proposed = current.model_copy(deep=True)
    proposed.revision = 2

    for stage in proposed.stages:
        stage.status = "pending"
        stage.attempts = 0
        stage.completed_stage_number = None
        stage.last_summary = None

    request = _request().model_copy(
        update={
            "change_types": ["task_conflict"],
            "proposed_plan": proposed,
        }
    )

    result = screen_plan_revision_request(current, request)

    assert result.decision == "human_review"
    assert result.detected_change_types == []
