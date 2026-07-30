import inspect
from pathlib import Path

from long_agent_orchestrator.autonomous_plan import (
    AutonomousPlanDocument,
    get_plan_stage,
    load_autonomous_plan,
    save_autonomous_plan,
)
from long_agent_orchestrator.autonomous_plan_runtime import (
    apply_plan_progress,
    prepare_next_plan_stage,
)
from long_agent_orchestrator.autonomous_state import (
    AutonomousState,
)
from long_agent_orchestrator.cli import (
    _apply_plan_progress,
    _load_current_plan_stage,
    _prepare_next_plan_stage,
    _sync_plan_state,
)


def make_plan() -> AutonomousPlanDocument:
    return AutonomousPlanDocument.model_validate(
        {
            "schema_version": 1,
            "task_id": "plan-runtime-test",
            "objective": "Test PLAN runtime.",
            "revision": 1,
            "stages": [
                {
                    "stage_id": "stage-001",
                    "title": "First stage",
                    "objective": "Complete stage one.",
                    "dependencies": [],
                    "acceptance_criteria": ["Stage one is complete."],
                    "verification_commands": ["python3 -c \"print('ok')\""],
                }
            ],
        }
    )


def test_prepare_next_plan_stage_persists_runtime(
    tmp_path: Path,
) -> None:
    repository_path = tmp_path / "repo"
    task_directory = tmp_path / "task"

    repository_path.mkdir()
    task_directory.mkdir()

    save_autonomous_plan(
        repository_path,
        make_plan(),
    )

    state = AutonomousState(
        task_id="plan-runtime-test",
        repository_path=str(repository_path),
        task_description="Test PLAN runtime.",
        base_commit="abc123",
        plan_required=True,
    )

    selected = prepare_next_plan_stage(
        state=state,
        repository_path=repository_path,
        task_directory=task_directory,
    )

    assert selected is not None
    assert selected.stage_id == "stage-001"
    assert selected.status == "in_progress"
    assert state.current_plan_stage_id == "stage-001"

    persisted = load_autonomous_plan(
        repository_path,
        expected_task_id="plan-runtime-test",
    )

    assert (
        get_plan_stage(
            persisted,
            "stage-001",
        ).status
        == "in_progress"
    )


def test_cli_plan_runtime_wrappers_are_thin() -> None:
    wrappers = [
        _sync_plan_state,
        _load_current_plan_stage,
        _prepare_next_plan_stage,
        _apply_plan_progress,
    ]

    for wrapper in wrappers:
        source = inspect.getsource(wrapper)

        assert "_runtime(" in source
        assert "load_autonomous_plan(" not in source
        assert "finish_plan_stage(" not in source
        assert "load_verification_result(" not in source

    implementation = inspect.getsource(apply_plan_progress)

    assert "load_verification_result(" in implementation
    assert "finish_plan_stage(" in implementation
    assert "save_autonomous_plan(" in implementation
