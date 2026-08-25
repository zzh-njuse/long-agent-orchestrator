"""Typed capability-driven human_request schema tests (2.4 Step A).

The D2 ruling (2026-08-25) admits a second strict human_request shape:
a capability-driven typed request with a registered kind, closed options,
and a fallback that is one of the options. The legacy three-string shape
keeps its exact behavior.
"""

from pathlib import Path

import pytest

from long_agent_orchestrator.autonomous_state import AutonomousState
from long_agent_orchestrator.cli import _check_and_create_pending
from long_agent_orchestrator.stage_result import (
    HumanRequest,
    StageResultDocument,
    StageResultSchemaError,
    TypedHumanRequest,
    load_stage_result,
    save_stage_result,
    validate_stage_result_document,
)


def _doc(human_request: object) -> dict[str, object]:
    return {
        "schema_version": 1,
        "stage_number": 1,
        "outcome": "stage_complete",
        "summary": "stage work done",
        "verification": {"passed": True, "commands": ["pytest"]},
        "human_request": human_request,
    }


def _typed(**updates: object) -> dict[str, object]:
    base: dict[str, object] = {
        "request_schema": "capability_v1",
        "kind": "engineering_tradeoff",
        "question": "Which execution model should this stage use?",
        "options": [
            {"id": "sync", "summary": "Keep synchronous execution"},
            {"id": "async", "summary": "Switch to async execution"},
        ],
        "fallback_option_id": "sync",
    }
    base.update(updates)
    return base


def test_typed_request_validates_to_closed_shape() -> None:
    document = validate_stage_result_document(_doc(_typed()))

    request = document.human_request
    assert isinstance(request, TypedHumanRequest)
    assert request.request_schema == "capability_v1"
    assert request.kind == "engineering_tradeoff"
    assert request.question == "Which execution model should this stage use?"
    assert tuple(option.id for option in request.options) == ("sync", "async")
    assert request.fallback_option_id == "sync"


def test_typed_request_round_trips_through_disk(tmp_path: Path) -> None:
    document = validate_stage_result_document(_doc(_typed()))

    save_stage_result(tmp_path, document)
    reloaded = load_stage_result(tmp_path)

    assert reloaded == document
    assert isinstance(reloaded.human_request, TypedHumanRequest)


def test_legacy_shape_still_validates_exactly() -> None:
    document = validate_stage_result_document(
        _doc(
            {
                "question": "q",
                "recommendation": "r",
                "fallback": "f",
            }
        )
    )

    assert document.human_request == HumanRequest(
        question="q",
        recommendation="r",
        fallback="f",
    )


@pytest.mark.parametrize(
    "updates",
    (
        {"kind": "unregistered_kind"},
        {"kind": 3},
        {"request_schema": "capability_v2"},
        {"options": []},
        {"options": "sync"},
        {
            "options": [
                {"id": "sync", "summary": "a"},
                {"id": "sync", "summary": "b"},
            ]
        },
        {"options": [{"id": "", "summary": "a"}]},
        {"options": [{"id": "sync", "summary": "  "}]},
        {"options": [{"id": "sync", "summary": "a", "extra": 1}]},
        {"options": [{"summary": "a"}]},
        {"fallback_option_id": "async-but-not-listed"},
        {"fallback_option_id": None},
        {"question": "   "},
        {"recommendation": "legacy field mixed in"},
    ),
)
def test_invalid_typed_shapes_are_rejected(updates: dict[str, object]) -> None:
    with pytest.raises(StageResultSchemaError):
        validate_stage_result_document(_doc(_typed(**updates)))


def test_legacy_shape_with_typed_discriminator_is_rejected() -> None:
    legacy_with_schema = {
        "request_schema": "capability_v1",
        "question": "q",
        "recommendation": "r",
        "fallback": "f",
    }
    with pytest.raises(StageResultSchemaError):
        validate_stage_result_document(_doc(legacy_with_schema))


def test_task_complete_with_typed_request_is_rejected() -> None:
    data = _doc(_typed())
    data["outcome"] = "task_complete"
    with pytest.raises(StageResultSchemaError):
        validate_stage_result_document(data)


def _typed_document() -> StageResultDocument:
    return validate_stage_result_document(_doc(_typed()))


def test_typed_request_is_inert_at_the_producer_seam_in_step_a(
    tmp_path: Path,
) -> None:
    state = AutonomousState(
        task_id="task-1",
        repository_path="/missing/repository",
        task_description="typed decision seam",
        base_commit="abc123",
    )

    created = _check_and_create_pending(
        state=state,
        task_directory=tmp_path,
        human_wait_minutes=15,
        stage_document=_typed_document(),
    )

    assert created is False
    assert state.status == "running"
    assert state.handoff_ready is False
    assert not (tmp_path / "pending-human-input.json").exists()


def test_legacy_request_still_creates_pending(
    tmp_path: Path,
) -> None:
    state = AutonomousState(
        task_id="task-1",
        repository_path="/missing/repository",
        task_description="legacy decision seam",
        base_commit="abc123",
    )
    document = validate_stage_result_document(
        _doc(
            {
                "question": "q",
                "recommendation": "r",
                "fallback": "f",
            }
        )
    )

    created = _check_and_create_pending(
        state=state,
        task_directory=tmp_path,
        human_wait_minutes=15,
        stage_document=document,
    )

    assert created is True
    assert state.status == "waiting_input"
    assert state.pending_input_type == "stage_decision"
    assert (tmp_path / "pending-human-input.json").exists()
