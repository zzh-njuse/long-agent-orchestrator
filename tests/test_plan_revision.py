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
