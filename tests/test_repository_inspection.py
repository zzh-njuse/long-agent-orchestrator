from pathlib import Path

import pytest
from langgraph.graph import END, START, StateGraph

from long_agent_orchestrator.budget import BudgetLimits
from long_agent_orchestrator.budgeted_claude_runner import (
    BudgetedClaudeRunner,
)
from long_agent_orchestrator.repository_inspection import inspect_repository
from long_agent_orchestrator.task_runtime import TaskRuntimeContext
from long_agent_orchestrator.task_state import (
    TaskState,
    create_initial_task_state,
)


def test_inspect_repository_updates_task_state(tmp_path: Path) -> None:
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
  "total_cost_usd": 0.2,
  "usage": {
    "input_tokens": 1200,
    "output_tokens": 150
  },
  "structured_output": {
    "is_git_repo": true,
    "working_directory": "/workspace/project",
    "current_branch": "main",
    "head_commit": "abc123",
    "working_tree_clean": true,
    "top_level_entries": ["src", "tests", "pyproject.toml"],
    "detected_languages": ["Python"],
    "build_files": ["pyproject.toml"],
    "test_locations": ["tests"]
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

    context = TaskRuntimeContext(runner=runner)

    initial_state = create_initial_task_state(
        task_id="inspect-001",
        repository_path=str(tmp_path),
        task_description="检查测试仓库",
        base_commit="abc123",
    )
    initial_state["phase"] = "inspect"
    initial_state["run_status"] = "running"

    builder = StateGraph(
        TaskState,
        context_schema=TaskRuntimeContext,
    )
    builder.add_node("inspect_repository", inspect_repository)
    builder.add_edge(START, "inspect_repository")
    builder.add_edge("inspect_repository", END)

    graph = builder.compile()

    result = graph.invoke(
        initial_state,
        context=context,
    )

    assert result["phase"] == "plan"
    assert result["run_status"] == "running"
    assert result["claude_session_id"] == "inspection-session"
    assert result["session_generation"] == 1

    assert result["repository_inspection"] is not None
    assert result["repository_inspection"]["is_git_repo"] is True
    assert result["repository_inspection"]["current_branch"] == "main"
    assert result["repository_inspection"]["head_commit"] == "abc123"
    assert result["repository_inspection"]["detected_languages"] == ["Python"]

    assert result["budget_usage"]["calls"] == 1
    assert result["budget_usage"]["input_tokens"] == 1200
    assert result["budget_usage"]["output_tokens"] == 150
    assert result["budget_usage"]["total_tokens"] == 1350

    assert result["latest_log_path"] is not None
    assert Path(result["latest_log_path"]).exists()
    assert result["failure_kind"] is None
    assert result["last_error"] is None


def test_inspect_repository_restores_persisted_budget(
    tmp_path: Path,
) -> None:
    fake_claude = tmp_path / "fake_claude.sh"

    fake_claude.write_text(
        """#!/usr/bin/env bash
cat <<'JSON'
{
  "is_error": false,
  "terminal_reason": "completed",
  "subtype": "success",
  "session_id": "restored-budget-session",
  "num_turns": 2,
  "total_cost_usd": 0.2,
  "usage": {
    "input_tokens": 1200,
    "output_tokens": 150
  },
  "structured_output": {
    "is_git_repo": true,
    "working_directory": "/workspace/project",
    "current_branch": "main",
    "head_commit": "abc123",
    "working_tree_clean": true,
    "top_level_entries": ["src", "tests"],
    "detected_languages": ["Python"],
    "build_files": ["pyproject.toml"],
    "test_locations": ["tests"]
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
        limits=BudgetLimits(max_total_tokens=20_000),
    )

    context = TaskRuntimeContext(runner=runner)

    initial_state = create_initial_task_state(
        task_id="inspect-budget-restore",
        repository_path=str(tmp_path),
        task_description="测试预算恢复",
        base_commit="abc123",
    )
    initial_state["phase"] = "inspect"
    initial_state["run_status"] = "running"
    initial_state["budget_usage"] = {
        "calls": 3,
        "cost_usd": 0.5,
        "input_tokens": 5000,
        "output_tokens": 500,
        "total_tokens": 5500,
        "runtime_seconds": 10.0,
    }

    builder = StateGraph(
        TaskState,
        context_schema=TaskRuntimeContext,
    )
    builder.add_node("inspect_repository", inspect_repository)
    builder.add_edge(START, "inspect_repository")
    builder.add_edge("inspect_repository", END)

    result = builder.compile().invoke(
        initial_state,
        context=context,
    )

    usage = result["budget_usage"]

    assert usage["calls"] == 4
    assert usage["cost_usd"] == pytest.approx(0.7)
    assert usage["input_tokens"] == 6200
    assert usage["output_tokens"] == 650
    assert usage["total_tokens"] == 6850
    assert usage["runtime_seconds"] >= 10.0


def test_inspect_repository_counts_replacement_session(
    tmp_path: Path,
) -> None:
    fake_claude = tmp_path / "fake_claude.sh"

    fake_claude.write_text(
        """#!/usr/bin/env bash
cat <<'JSON'
{
  "is_error": false,
  "terminal_reason": "completed",
  "subtype": "success",
  "session_id": "replacement-session",
  "num_turns": 2,
  "usage": {
    "input_tokens": 100,
    "output_tokens": 20
  },
  "structured_output": {
    "is_git_repo": true,
    "working_directory": "/workspace/project",
    "current_branch": "main",
    "head_commit": "abc123",
    "working_tree_clean": true,
    "top_level_entries": ["src"],
    "detected_languages": ["Python"],
    "build_files": ["pyproject.toml"],
    "test_locations": ["tests"]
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
        task_id="replacement-session-task",
        repository_path=str(tmp_path),
        task_description="测试替换失败会话",
        base_commit="abc123",
    )
    state["phase"] = "inspect"
    state["run_status"] = "running"
    state["claude_session_id"] = "failed-session"
    state["session_generation"] = 0

    builder = StateGraph(
        TaskState,
        context_schema=TaskRuntimeContext,
    )
    builder.add_node("inspect_repository", inspect_repository)
    builder.add_edge(START, "inspect_repository")
    builder.add_edge("inspect_repository", END)

    result = builder.compile().invoke(
        state,
        context=TaskRuntimeContext(runner=runner),
    )

    assert result["phase"] == "plan"
    assert result["claude_session_id"] == "replacement-session"
    assert result["session_generation"] == 1
