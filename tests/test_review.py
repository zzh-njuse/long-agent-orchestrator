from pathlib import Path

from langchain_core.runnables import Runnable
from langgraph.graph import END, START, StateGraph

from long_agent_orchestrator.budget import BudgetLimits
from long_agent_orchestrator.budgeted_claude_runner import (
    BudgetedClaudeRunner,
)
from long_agent_orchestrator.review import review_step
from long_agent_orchestrator.task_runtime import TaskRuntimeContext
from long_agent_orchestrator.task_state import (
    TaskState,
    create_initial_task_state,
)


def _create_fake_claude(
    tmp_path: Path,
    response: str,
) -> Path:
    fake_claude = tmp_path / "fake_claude_review.sh"

    fake_claude.write_text(
        (f"#!/usr/bin/env bash\ncat <<'JSON'\n{response.strip()}\nJSON\n"),
        encoding="utf-8",
    )
    fake_claude.chmod(0o755)

    return fake_claude


def _create_review_state(tmp_path: Path) -> TaskState:
    state = create_initial_task_state(
        task_id="review-001",
        repository_path=str(tmp_path),
        task_description="实现并验证 answer 函数",
        base_commit="abc123",
    )
    state["phase"] = "review"
    state["run_status"] = "running"
    state["claude_session_id"] = "execution-session"
    state["session_generation"] = 1
    state["modified_files"] = ["generated.py"]
    state["latest_test_summary"] = (
        "Step step-001 verification: PASS\nCommand 1: python test\nExit code: 0"
    )
    state["budget_usage"] = {
        "calls": 2,
        "cost_usd": 0.3,
        "input_tokens": 2100,
        "output_tokens": 250,
        "total_tokens": 2350,
        "runtime_seconds": 20.0,
    }
    state["plan"] = [
        {
            "step_id": "step-001",
            "title": "实现 answer 函数",
            "description": "创建 generated.py 并实现 answer。",
            "target_files": ["generated.py"],
            "acceptance_criteria": [
                "answer 函数存在",
                "answer 函数返回 42",
            ],
            "verification_commands": [
                ('python -c "from generated import answer; assert answer() == 42"'),
            ],
            "dependencies": [],
            "status": "in_progress",
            "attempts": 1,
            "max_attempts": 3,
        }
    ]

    return state


def _build_review_graph() -> Runnable[TaskState, TaskState]:
    builder = StateGraph(
        TaskState,
        context_schema=TaskRuntimeContext,
    )
    builder.add_node("review_step", review_step)
    builder.add_edge(START, "review_step")
    builder.add_edge("review_step", END)

    return builder.compile()


def test_review_step_approves_completed_step(
    tmp_path: Path,
) -> None:
    fake_claude = _create_fake_claude(
        tmp_path,
        """
{
  "is_error": false,
  "terminal_reason": "completed",
  "subtype": "success",
  "session_id": "review-session",
  "num_turns": 3,
  "total_cost_usd": 0.1,
  "usage": {
    "input_tokens": 700,
    "output_tokens": 100
  },
  "structured_output": {
    "approved": true,
    "summary": "The implementation satisfies all requirements.",
    "criteria": [
      {
        "criterion_index": 0,
        "passed": true,
        "evidence": "generated.py defines answer."
      },
      {
        "criterion_index": 1,
        "passed": true,
        "evidence": "The verification command passed."
      }
    ],
    "required_fixes": []
  }
}
""",
    )

    runner = BudgetedClaudeRunner(
        working_directory=tmp_path,
        run_directory=tmp_path / "runs-approved",
        executable=str(fake_claude),
        limits=BudgetLimits(max_total_tokens=10_000),
    )

    result = _build_review_graph().invoke(
        _create_review_state(tmp_path),
        context=TaskRuntimeContext(runner=runner),
    )

    assert result["phase"] == "checkpoint"
    assert result["run_status"] == "running"
    assert result["plan"][0]["status"] == "completed"

    assert result["latest_review_summary"] is not None
    assert "review: APPROVED" in result["latest_review_summary"]

    assert result["budget_usage"]["calls"] == 3
    assert result["budget_usage"]["input_tokens"] == 2800
    assert result["budget_usage"]["output_tokens"] == 350
    assert result["budget_usage"]["total_tokens"] == 3150

    assert result["claude_session_id"] == "review-session"
    assert result["consecutive_failures"] == 0
    assert result["failure_kind"] is None
    assert result["last_error"] is None


def test_review_step_routes_rejection_to_recovery(
    tmp_path: Path,
) -> None:
    fake_claude = _create_fake_claude(
        tmp_path,
        """
{
  "is_error": false,
  "terminal_reason": "completed",
  "subtype": "success",
  "session_id": "review-session",
  "num_turns": 3,
  "usage": {
    "input_tokens": 600,
    "output_tokens": 120
  },
  "structured_output": {
    "approved": false,
    "summary": "The implementation does not return the required value.",
    "criteria": [
      {
        "criterion_index": 0,
        "passed": true,
        "evidence": "generated.py defines answer."
      },
      {
        "criterion_index": 1,
        "passed": false,
        "evidence": "answer currently returns 41."
      }
    ],
    "required_fixes": [
      "Change answer so that it returns 42."
    ]
  }
}
""",
    )

    runner = BudgetedClaudeRunner(
        working_directory=tmp_path,
        run_directory=tmp_path / "runs-rejected",
        executable=str(fake_claude),
        limits=BudgetLimits(max_total_tokens=10_000),
    )

    result = _build_review_graph().invoke(
        _create_review_state(tmp_path),
        context=TaskRuntimeContext(runner=runner),
    )

    assert result["phase"] == "recover"
    assert result["run_status"] == "running"
    assert result["plan"][0]["status"] == "in_progress"

    assert result["latest_review_summary"] is not None
    assert "review: REJECTED" in result["latest_review_summary"]
    assert "Change answer" in result["latest_review_summary"]

    assert result["retry_count"] == 1
    assert result["consecutive_failures"] == 1
    assert result["failure_kind"] == "process_error"
    assert result["last_error"] == result["latest_review_summary"]
