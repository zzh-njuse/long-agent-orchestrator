from long_agent_orchestrator.autonomous_plan import (
    AutonomousPlanDocument,
    AutonomousPlanStage,
)
from long_agent_orchestrator.repair_plan_proposal import (
    RepairPlanDeltaProposal,
    normalize_repair_plan_delta,
)


def _current_plan() -> AutonomousPlanDocument:
    return AutonomousPlanDocument(
        task_id="task-1",
        objective="Complete the task.",
        revision=2,
        stages=[
            AutonomousPlanStage(
                stage_id="stage-001",
                title="Historical stage",
                objective="Historical objective.",
                dependencies=[],
                acceptance_criteria=[
                    "Historical acceptance.",
                ],
                verification_commands=[
                    "pytest -q",
                ],
                repair_for=[],
                status="completed",
                attempts=1,
                completed_stage_number=1,
                last_summary=(
                    "Historical stage completed."
                ),
            ),
        ],
    )


def _delta() -> RepairPlanDeltaProposal:
    return RepairPlanDeltaProposal(
        repair_request_id="RRQ-000001",
        task_id="task-1",
        base_plan_revision=2,
        appended_stages=(
            AutonomousPlanStage(
                stage_id="stage-002",
                title="Repair stage",
                objective="Repair the blocker.",
                dependencies=[
                    "stage-001",
                ],
                acceptance_criteria=[
                    "Repair is verified.",
                ],
                verification_commands=[
                    "pytest -q",
                ],
                repair_for=[
                    "REQ-001",
                ],
            ),
        ),
    )


def test_model_facing_delta_schema_has_no_full_plan_surface() -> None:
    schema = (
        RepairPlanDeltaProposal
        .model_json_schema()
    )
    properties = schema["properties"]

    assert "appended_stages" in properties
    assert "proposed_plan" not in properties


def test_controller_normalization_preserves_history_exactly() -> None:
    current = _current_plan()

    normalized = normalize_repair_plan_delta(
        delta=_delta(),
        current_plan=current,
    )

    resulting = normalized.proposed_plan

    assert resulting.objective == current.objective
    assert resulting.revision == 3
    assert resulting.stages[0] == current.stages[0]
    assert (
        resulting.stages[0]
        .model_dump(mode="json")
        == current.stages[0]
        .model_dump(mode="json")
    )

    assert len(resulting.stages) == 2
    assert resulting.stages[1].stage_id == "stage-002"
    assert resulting.stages[1].repair_for == [
        "REQ-001",
    ]
