import subprocess
from pathlib import Path

from langchain_core.runnables import Runnable
from langgraph.graph import END, START, StateGraph

from long_agent_orchestrator.budget import BudgetLimits
from long_agent_orchestrator.budgeted_claude_runner import (
    BudgetedClaudeRunner,
)
from long_agent_orchestrator.recovery import recover_step
from long_agent_orchestrator.task_runtime import TaskRuntimeContext
from long_agent_orchestrator.task_state import (
    TaskState,
    create_initial_task_state,
)


def _run_git(
    repository_path: Path,
    *arguments: str,
) -> None:
    subprocess.run(
        ["git", *arguments],
        cwd=repository_path,
        check=True,
        capture_output=True,
        text=True,
    )


def _initialize_repository(tmp_path: Path) -> None:
    _run_git(tmp_path, "init")
    _run_git(
        tmp_path,
        "config",
        "user.email",
        "test@example.com",
    )
    _run_git(
        tmp_path,
        "config",
        "user.name",
        "Test User",
    )

    generated_path = tmp_path / "generated.py"
    generated_path.write_text(
        """def answer() -> int:
    return 41
""",
        encoding="utf-8",
    )

    _run_git(tmp_path, "add", "generated.py")
    _run_git(tmp_path, "commit", "-m", "Initial implementation")


def _create_recovery_state(
    tmp_path: Path,
    *,
    attempts: int = 1,
    include_failure_context: bool = True,
) -> TaskState:
    state = create_initial_task_state(
        task_id="recover-001",
        repository_path=str(tmp_path),
        task_description="实现返回 42 的 answer 函数",
        base_commit="abc123",
    )
    state["phase"] = "recover"
    state["run_status"] = "running"
    state["claude_session_id"] = "review-session"
    state["session_generation"] = 1
    state["modified_files"] = ["generated.py"]
    state["budget_usage"] = {
        "calls": 3,
        "cost_usd": 0.4,
        "input_tokens": 2800,
        "output_tokens": 350,
        "total_tokens": 3150,
        "runtime_seconds": 25.0,
    }
    state["plan"] = [
        {
            "step_id": "step-001",
            "title": "实现 answer 函数",
            "description": "让 answer 函数返回 42。",
            "target_files": ["generated.py"],
            "acceptance_criteria": [
                "answer 函数返回 42",
            ],
            "verification_commands": [
                ('python -c "from generated import answer; assert answer() == 42"'),
            ],
            "dependencies": [],
            "status": "in_progress",
            "attempts": attempts,
            "max_attempts": 3,
        }
    ]

    if include_failure_context:
        state["latest_test_summary"] = "Step step-001 verification: FAIL\nExit code: 1"
        state["last_error"] = "The answer function returned 41 instead of 42."

    return state


def _build_recovery_graph() -> Runnable[TaskState, TaskState]:
    builder = StateGraph(
        TaskState,
        context_schema=TaskRuntimeContext,
    )
    builder.add_node("recover_step", recover_step)
    builder.add_edge(START, "recover_step")
    builder.add_edge("recover_step", END)

    return builder.compile()


def test_recover_step_fixes_current_step(
    tmp_path: Path,
) -> None:
    _initialize_repository(tmp_path)

    fake_claude = tmp_path.parent / f"{tmp_path.name}-fake-claude-recovery.sh"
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
  "session_id": "recovery-session",
  "num_turns": 4,
  "total_cost_usd": 0.12,
  "usage": {
    "input_tokens": 800,
    "output_tokens": 120
  },
  "structured_output": {
    "summary": "Corrected answer to return 42."
  }
}
JSON
""",
        encoding="utf-8",
    )
    fake_claude.chmod(0o755)

    runner = BudgetedClaudeRunner(
        working_directory=tmp_path,
        run_directory=(tmp_path.parent / f"{tmp_path.name}-runs-success"),
        executable=str(fake_claude),
        limits=BudgetLimits(max_total_tokens=10_000),
    )

    result = _build_recovery_graph().invoke(
        _create_recovery_state(tmp_path),
        context=TaskRuntimeContext(runner=runner),
    )

    assert result["phase"] == "verify"
    assert result["run_status"] == "running"

    assert result["plan"][0]["status"] == "in_progress"
    assert result["plan"][0]["attempts"] == 2

    assert result["modified_files"] == ["generated.py"]
    assert "return 42" in (tmp_path / "generated.py").read_text(encoding="utf-8")

    assert result["budget_usage"]["calls"] == 4
    assert result["budget_usage"]["input_tokens"] == 3600
    assert result["budget_usage"]["output_tokens"] == 470
    assert result["budget_usage"]["total_tokens"] == 4070

    assert result["claude_session_id"] == "recovery-session"
    assert result["consecutive_failures"] == 0
    assert result["failure_kind"] is None
    assert result["last_error"] is None


def test_recover_step_blocks_at_attempt_limit(
    tmp_path: Path,
) -> None:
    _initialize_repository(tmp_path)

    runner = BudgetedClaudeRunner(
        working_directory=tmp_path,
        run_directory=tmp_path / "runs-limit",
        executable="/missing/claude",
        limits=BudgetLimits(max_total_tokens=10_000),
    )

    result = _build_recovery_graph().invoke(
        _create_recovery_state(
            tmp_path,
            attempts=3,
        ),
        context=TaskRuntimeContext(runner=runner),
    )

    assert result["phase"] == "blocked"
    assert result["run_status"] == "blocked"
    assert result["plan"][0]["attempts"] == 3
    assert result["failure_kind"] == "process_error"

    last_error = result["last_error"]

    assert isinstance(last_error, str)
    assert "maximum attempt count" in last_error

    assert result["budget_usage"]["calls"] == 3


def test_recover_step_requires_failure_context(
    tmp_path: Path,
) -> None:
    _initialize_repository(tmp_path)

    runner = BudgetedClaudeRunner(
        working_directory=tmp_path,
        run_directory=tmp_path / "runs-no-context",
        executable="/missing/claude",
        limits=BudgetLimits(max_total_tokens=10_000),
    )

    result = _build_recovery_graph().invoke(
        _create_recovery_state(
            tmp_path,
            include_failure_context=False,
        ),
        context=TaskRuntimeContext(runner=runner),
    )

    assert result["phase"] == "blocked"
    assert result["run_status"] == "blocked"
    assert result["failure_kind"] == "unknown"
    assert result["last_error"] == ("Recovery failure context is missing")

    assert result["plan"][0]["attempts"] == 1
    assert result["budget_usage"]["calls"] == 3


def test_recovery_report_schema_contains_only_consumed_semantics() -> None:
    from long_agent_orchestrator.recovery import (
        RECOVERY_SCHEMA,
    )

    properties = RECOVERY_SCHEMA[
        "properties"
    ]

    # modified_files / tests_run / notes were validated then discarded
    # and recomputed from Controller/Git facts, so the model-facing
    # schema no longer offers them.  summary stays available for the
    # report protocol.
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


def test_recover_step_rejects_removed_report_fields(
    tmp_path: Path,
) -> None:
    _initialize_repository(tmp_path)

    fake_claude = tmp_path.parent / f"{tmp_path.name}-fake-claude-echo.sh"

    fake_claude.write_text(
        """#!/usr/bin/env bash
cat <<'JSON'
{
  "is_error": false,
  "terminal_reason": "completed",
  "subtype": "success",
  "session_id": "recovery-echo-session",
  "num_turns": 4,
  "total_cost_usd": 0.12,
  "usage": {
    "input_tokens": 800,
    "output_tokens": 120
  },
  "structured_output": {
    "summary": "Corrected answer to return 42.",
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

    runner = BudgetedClaudeRunner(
        working_directory=tmp_path,
        run_directory=(tmp_path.parent / f"{tmp_path.name}-runs-echo"),
        executable=str(fake_claude),
        limits=BudgetLimits(max_total_tokens=10_000),
    )

    result = _build_recovery_graph().invoke(
        _create_recovery_state(tmp_path),
        context=TaskRuntimeContext(runner=runner),
    )

    assert result["phase"] == "blocked"
    assert result["failure_kind"] == "invalid_json"

    last_error = result["last_error"]

    assert isinstance(last_error, str)
    assert "modified_files" in last_error

    assert result["plan"][0]["attempts"] == 2
