from pathlib import Path

from langchain_core.runnables import Runnable
from langgraph.graph import END, START, StateGraph

from long_agent_orchestrator.task_state import (
    TaskState,
    create_initial_task_state,
)
from long_agent_orchestrator.verification import verify_step


def _create_verification_state(
    tmp_path: Path,
    command: str,
) -> TaskState:
    state = create_initial_task_state(
        task_id="verify-001",
        repository_path=str(tmp_path),
        task_description="验证生成的 answer 函数",
        base_commit="abc123",
    )
    state["phase"] = "verify"
    state["run_status"] = "running"
    state["plan"] = [
        {
            "step_id": "step-001",
            "title": "实现 answer 函数",
            "description": "创建并验证 answer 函数。",
            "target_files": ["generated.py"],
            "acceptance_criteria": [
                "answer 函数返回 42",
            ],
            "verification_commands": [command],
            "dependencies": [],
            "status": "in_progress",
            "attempts": 1,
            "max_attempts": 3,
        }
    ]

    return state


def _build_verification_graph() -> Runnable[TaskState, TaskState]:
    builder = StateGraph(TaskState)
    builder.add_node("verify_step", verify_step)
    builder.add_edge(START, "verify_step")
    builder.add_edge("verify_step", END)

    return builder.compile()


def test_verify_step_passes_successful_command(
    tmp_path: Path,
) -> None:
    generated_file = tmp_path / "generated.py"
    generated_file.write_text(
        """def answer() -> int:
    return 42
""",
        encoding="utf-8",
    )

    state = _create_verification_state(
        tmp_path,
        ('python -c "from generated import answer; assert answer() == 42"'),
    )

    result = _build_verification_graph().invoke(state)

    assert result["phase"] == "review"
    assert result["run_status"] == "running"
    assert result["plan"][0]["status"] == "in_progress"

    assert result["latest_test_summary"] is not None
    assert "verification: PASS" in result["latest_test_summary"]
    assert "Exit code: 0" in result["latest_test_summary"]

    assert result["consecutive_failures"] == 0
    assert result["failure_kind"] is None
    assert result["last_error"] is None


def test_verify_step_routes_failure_to_recovery(
    tmp_path: Path,
) -> None:
    state = _create_verification_state(
        tmp_path,
        'python -c "raise SystemExit(3)"',
    )

    result = _build_verification_graph().invoke(state)

    assert result["phase"] == "recover"
    assert result["run_status"] == "running"
    assert result["plan"][0]["status"] == "in_progress"

    assert result["latest_test_summary"] is not None
    assert "verification: FAIL" in result["latest_test_summary"]
    assert "Exit code: 3" in result["latest_test_summary"]

    assert result["retry_count"] == 1
    assert result["consecutive_failures"] == 1
    assert result["failure_kind"] == "process_error"
    assert result["last_error"] == result["latest_test_summary"]


def test_verify_step_rejects_dangerous_command(
    tmp_path: Path,
) -> None:
    state = _create_verification_state(
        tmp_path,
        "git reset --hard",
    )

    result = _build_verification_graph().invoke(state)

    assert result["phase"] == "recover"
    assert result["failure_kind"] == "permission_denied"
    assert result["latest_test_summary"] is not None
    assert "not allowed" in result["latest_test_summary"]
