"""Tests for the orchestrator-owned persistent autonomous plan."""

import json
from pathlib import Path

import pytest

from long_agent_orchestrator.autonomous_plan import (
    AutonomousPlanDocument,
    AutonomousPlanSchemaError,
    all_plan_stages_completed,
    autonomous_plan_path,
    begin_plan_stage,
    bootstrap_plan_contract,
    completed_plan_stage_count,
    finish_plan_stage,
    load_autonomous_plan,
    next_ready_plan_stage,
    save_autonomous_plan,
)


def _plan(task_id: str = "task-1") -> AutonomousPlanDocument:
    return AutonomousPlanDocument.model_validate(
        {
            "schema_version": 1,
            "task_id": task_id,
            "objective": "Implement and verify the feature",
            "revision": 1,
            "stages": [
                {
                    "stage_id": "stage-001",
                    "title": "Foundation",
                    "objective": "Build the foundation",
                    "dependencies": [],
                    "acceptance_criteria": ["Foundation exists"],
                    "verification_commands": ["pytest -q"],
                },
                {
                    "stage_id": "stage-002",
                    "title": "Integration",
                    "objective": "Integrate and verify",
                    "dependencies": ["stage-001"],
                    "acceptance_criteria": ["Integration passes"],
                    "verification_commands": ["pytest -q"],
                },
            ],
        }
    )


def test_plan_round_trip_and_runtime_progress(tmp_path: Path) -> None:
    plan = _plan()
    path = save_autonomous_plan(tmp_path, plan)

    assert path == autonomous_plan_path(tmp_path)
    loaded = load_autonomous_plan(tmp_path, expected_task_id="task-1")
    assert next_ready_plan_stage(loaded).stage_id == "stage-001"

    loaded = begin_plan_stage(loaded, "stage-001")
    assert loaded.stages[0].status == "in_progress"
    assert loaded.stages[0].attempts == 1

    loaded = finish_plan_stage(
        loaded,
        stage_id="stage-001",
        stage_number=1,
        summary="Foundation complete",
        verification_passed=True,
    )
    save_autonomous_plan(tmp_path, loaded)

    persisted = load_autonomous_plan(tmp_path, expected_task_id="task-1")
    assert persisted.stages[0].status == "completed"
    assert persisted.stages[0].completed_stage_number == 1
    assert next_ready_plan_stage(persisted).stage_id == "stage-002"
    assert completed_plan_stage_count(persisted) == 1
    assert not all_plan_stages_completed(persisted)


def test_failed_verification_retries_then_blocks() -> None:
    plan = _plan()

    for attempt in range(1, 4):
        plan = begin_plan_stage(plan, "stage-001")
        plan = finish_plan_stage(
            plan,
            stage_id="stage-001",
            stage_number=attempt,
            summary=f"attempt {attempt}",
            verification_passed=False,
        )

    assert plan.stages[0].attempts == 3
    assert plan.stages[0].status == "blocked"
    assert next_ready_plan_stage(plan) is None


def test_plan_rejects_noncontiguous_stage_ids() -> None:
    data = _plan().model_dump(mode="json")
    data["stages"][1]["stage_id"] = "stage-003"

    with pytest.raises(ValueError, match="contiguous"):
        AutonomousPlanDocument.model_validate(data)


def test_plan_rejects_future_dependency() -> None:
    data = _plan().model_dump(mode="json")
    data["stages"][0]["dependencies"] = ["stage-002"]

    with pytest.raises(ValueError, match="not earlier"):
        AutonomousPlanDocument.model_validate(data)


def test_load_rejects_wrong_task_id(tmp_path: Path) -> None:
    save_autonomous_plan(tmp_path, _plan(task_id="actual"))

    with pytest.raises(AutonomousPlanSchemaError, match="task_id"):
        load_autonomous_plan(tmp_path, expected_task_id="expected")


def test_load_rejects_unknown_fields(tmp_path: Path) -> None:
    path = autonomous_plan_path(tmp_path)
    path.parent.mkdir(parents=True)
    data = _plan().model_dump(mode="json")
    data["unexpected"] = True
    path.write_text(json.dumps(data), encoding="utf-8")

    with pytest.raises(AutonomousPlanSchemaError, match="unexpected"):
        load_autonomous_plan(tmp_path)



def test_bootstrap_plan_contract_guides_small_coherent_stages(
    tmp_path: Path,
) -> None:
    prompt = bootstrap_plan_contract(tmp_path, task_id="task-1")

    assert "mid-capability coding model" in prompt
    assert "more small, focused stages" in prompt
    assert "implemented and tested independently" in prompt
    assert "do not split mechanically by criterion count" in prompt
    assert "weapon attachments, compatibility, ammo loading" in prompt
    assert "research external item data" in prompt
    assert "refactor the application architecture" in prompt
