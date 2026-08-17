import subprocess
from pathlib import Path

from langgraph.graph import END, START, StateGraph

from long_agent_orchestrator.budget import BudgetLimits
from long_agent_orchestrator.budgeted_claude_runner import (
    BudgetedClaudeRunner,
)
from long_agent_orchestrator.execution import execute_step
from long_agent_orchestrator.task_runtime import TaskRuntimeContext
from long_agent_orchestrator.task_state import (
    TaskState,
    create_initial_task_state,
)


def _run_git(repository_path: Path, *args: str) -> None:
    subprocess.run(
        ["git", *args],
        cwd=repository_path,
        check=True,
        capture_output=True,
        text=True,
    )


def test_execute_step_modifies_repository(
    tmp_path: Path,
) -> None:
    fake_claude = tmp_path / "fake_claude.sh"

    fake_claude.write_text(
        """#!/usr/bin/env bash

cat > generated.py <<'PY'
def answer() -> int:
    return 42
PY

cat <<'JSON'
{
  "is_error": false,
  "terminal_reason": "completed",
  "subtype": "success",
  "session_id": "execution-session",
  "num_turns": 5,
  "total_cost_usd": 0.25,
  "usage": {
    "input_tokens": 1500,
    "output_tokens": 200
  },
  "structured_output": {
    "summary": "Implemented the requested function."
  }
}
JSON
""",
        encoding="utf-8",
    )
    fake_claude.chmod(0o755)

    readme_path = tmp_path / "README.md"
    readme_path.write_text("# Test repository\n", encoding="utf-8")

    _run_git(tmp_path, "init")
    _run_git(tmp_path, "config", "user.email", "test@example.com")
    _run_git(tmp_path, "config", "user.name", "Test User")
    _run_git(tmp_path, "add", "README.md", "fake_claude.sh")
    _run_git(tmp_path, "commit", "-m", "Initial commit")

    runner = BudgetedClaudeRunner(
        working_directory=tmp_path,
        run_directory=tmp_path.parent / f"{tmp_path.name}-runs",
        executable=str(fake_claude),
        limits=BudgetLimits(max_total_tokens=10_000),
    )

    state = create_initial_task_state(
        task_id="execute-001",
        repository_path=str(tmp_path),
        task_description="增加 answer 函数",
        base_commit="abc123",
    )
    state["phase"] = "execute"
    state["run_status"] = "running"
    state["claude_session_id"] = "planning-session"
    state["session_generation"] = 1
    state["plan"] = [
        {
            "step_id": "step-001",
            "title": "实现 answer 函数",
            "description": "创建 generated.py 并实现 answer。",
            "target_files": ["generated.py"],
            "acceptance_criteria": [
                "answer 函数返回 42",
            ],
            "verification_commands": [
                "python -c 'from generated import answer; assert answer() == 42'",
            ],
            "dependencies": [],
            "status": "pending",
            "attempts": 0,
            "max_attempts": 3,
        }
    ]

    builder = StateGraph(
        TaskState,
        context_schema=TaskRuntimeContext,
    )
    builder.add_node("execute_step", execute_step)
    builder.add_edge(START, "execute_step")
    builder.add_edge("execute_step", END)

    result = builder.compile().invoke(
        state,
        context=TaskRuntimeContext(runner=runner),
    )

    assert result["phase"] == "verify"
    assert result["run_status"] == "running"

    assert result["plan"][0]["status"] == "in_progress"
    assert result["plan"][0]["attempts"] == 1

    assert result["modified_files"] == ["generated.py"]
    assert (tmp_path / "generated.py").exists()

    assert result["budget_usage"]["calls"] == 1
    assert result["budget_usage"]["input_tokens"] == 1500
    assert result["budget_usage"]["output_tokens"] == 200
    assert result["budget_usage"]["total_tokens"] == 1700

    assert result["claude_session_id"] == "execution-session"
    assert result["failure_kind"] is None
    assert result["last_error"] is None


def test_execution_report_schema_contains_only_consumed_semantics() -> None:
    from long_agent_orchestrator.execution import (
        EXECUTION_SCHEMA,
    )

    properties = EXECUTION_SCHEMA[
        "properties"
    ]

    # modified_files / tests_run / notes were validated then discarded
    # and recomputed from Controller/Git facts, so the model-facing
    # schema no longer offers them.  summary stays: it is the one
    # semantic field the report protocol actually consumes.
    assert set(properties) == {
        "summary",
    }

    assert (
        "modified_files"
        not in properties
    )
    assert (
        "tests_run"
        not in properties
    )
    assert "notes" not in properties


def test_execute_step_rejects_removed_report_fields(
    tmp_path: Path,
) -> None:
    fake_claude = tmp_path / "fake_claude_echo.sh"

    fake_claude.write_text(
        """#!/usr/bin/env bash
cat <<'JSON'
{
  "is_error": false,
  "terminal_reason": "completed",
  "subtype": "success",
  "session_id": "echo-session",
  "num_turns": 5,
  "total_cost_usd": 0.25,
  "usage": {
    "input_tokens": 1500,
    "output_tokens": 200
  },
  "structured_output": {
    "summary": "Implemented the requested function.",
    "modified_files": ["generated.py"],
    "tests_run": [],
    "notes": []
  }
}
JSON
""",
        encoding="utf-8",
    )
    fake_claude.chmod(0o755)

    readme_path = tmp_path / "README.md"
    readme_path.write_text("# Test repository\n", encoding="utf-8")

    _run_git(tmp_path, "init")
    _run_git(tmp_path, "config", "user.email", "test@example.com")
    _run_git(tmp_path, "config", "user.name", "Test User")
    _run_git(tmp_path, "add", "README.md", "fake_claude_echo.sh")
    _run_git(tmp_path, "commit", "-m", "Initial commit")

    runner = BudgetedClaudeRunner(
        working_directory=tmp_path,
        run_directory=tmp_path.parent / f"{tmp_path.name}-runs-echo",
        executable=str(fake_claude),
        limits=BudgetLimits(max_total_tokens=10_000),
    )

    state = create_initial_task_state(
        task_id="execute-echo",
        repository_path=str(tmp_path),
        task_description="增加 answer 函数",
        base_commit="abc123",
    )
    state["phase"] = "execute"
    state["run_status"] = "running"
    state["claude_session_id"] = "planning-session"
    state["session_generation"] = 1
    state["plan"] = [
        {
            "step_id": "step-001",
            "title": "实现 answer 函数",
            "description": "创建 generated.py 并实现 answer。",
            "target_files": ["generated.py"],
            "acceptance_criteria": [
                "answer 函数返回 42",
            ],
            "verification_commands": [
                "python -c 'from generated import answer; assert answer() == 42'",
            ],
            "dependencies": [],
            "status": "pending",
            "attempts": 0,
            "max_attempts": 3,
        }
    ]

    builder = StateGraph(
        TaskState,
        context_schema=TaskRuntimeContext,
    )
    builder.add_node("execute_step", execute_step)
    builder.add_edge(START, "execute_step")
    builder.add_edge("execute_step", END)

    result = builder.compile().invoke(
        state,
        context=TaskRuntimeContext(runner=runner),
    )

    assert result["phase"] == "blocked"
    assert result["failure_kind"] == "invalid_json"

    last_error = result["last_error"]

    assert isinstance(last_error, str)
    assert "modified_files" in last_error

    # The attempt was still consumed by the blocked turn.
    assert result["plan"][0]["attempts"] == 1
