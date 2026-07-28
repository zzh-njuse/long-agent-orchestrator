from pathlib import Path

from langgraph.graph import END, START, StateGraph

from long_agent_orchestrator.budget import BudgetLimits
from long_agent_orchestrator.budgeted_claude_runner import (
    BudgetedClaudeRunner,
)
from long_agent_orchestrator.planning import plan_task
from long_agent_orchestrator.task_runtime import TaskRuntimeContext
from long_agent_orchestrator.task_state import (
    TaskState,
    create_initial_task_state,
)


def test_plan_task_generates_executable_steps(tmp_path: Path) -> None:
    fake_claude = tmp_path / "fake_claude.sh"

    fake_claude.write_text(
        """#!/usr/bin/env bash
cat <<'JSON'
{
  "is_error": false,
  "terminal_reason": "completed",
  "subtype": "success",
  "session_id": "inspection-session",
  "num_turns": 3,
  "usage": {
    "input_tokens": 500,
    "output_tokens": 50
  },
  "structured_output": {
    "steps": [
      {
        "step_id": "step-001",
        "title": "增加配置模型",
        "description": "定义并验证应用配置。",
        "target_files": ["src/app/config.py"],
        "acceptance_criteria": ["配置可以被正确加载"],
        "verification_commands": ["pytest tests/test_config.py"],
        "dependencies": []
      },
      {
        "step_id": "step-002",
        "title": "接入应用入口",
        "description": "在应用入口加载配置。",
        "target_files": ["src/app/main.py"],
        "acceptance_criteria": ["应用可以正常启动"],
        "verification_commands": ["pytest"],
        "dependencies": ["step-001"]
      }
    ]
  }
}
JSON
""",
        encoding="utf-8",
    )
    fake_claude.chmod(0o755)

    runner = BudgetedClaudeRunner(
        working_directory=tmp_path,
        run_directory=tmp_path / "runs",
        executable=str(fake_claude),
        limits=BudgetLimits(max_total_tokens=10_000),
    )

    state = create_initial_task_state(
        task_id="plan-001",
        repository_path=str(tmp_path),
        task_description="增加应用配置功能",
        base_commit="abc123",
    )
    state["phase"] = "plan"
    state["run_status"] = "running"
    state["claude_session_id"] = "inspection-session"
    state["session_generation"] = 1
    state["repository_inspection"] = {
        "is_git_repo": True,
        "working_directory": str(tmp_path),
        "current_branch": "main",
        "head_commit": "abc123",
        "working_tree_clean": True,
        "top_level_entries": ["src", "tests"],
        "detected_languages": ["Python"],
        "build_files": ["pyproject.toml"],
        "test_locations": ["tests"],
    }

    builder = StateGraph(
        TaskState,
        context_schema=TaskRuntimeContext,
    )
    builder.add_node("plan_task", plan_task)
    builder.add_edge(START, "plan_task")
    builder.add_edge("plan_task", END)

    result = builder.compile().invoke(
        state,
        context=TaskRuntimeContext(runner=runner),
    )

    assert result["phase"] == "execute"
    assert result["run_status"] == "running"
    assert len(result["plan"]) == 2

    first_step = result["plan"][0]
    second_step = result["plan"][1]

    assert first_step["step_id"] == "step-001"
    assert first_step["status"] == "pending"
    assert first_step["attempts"] == 0
    assert first_step["max_attempts"] == 3

    assert second_step["dependencies"] == ["step-001"]
    assert result["current_step_index"] == 0
    assert result["budget_usage"]["calls"] == 1
    assert result["budget_usage"]["total_tokens"] == 550
    assert result["failure_kind"] is None
