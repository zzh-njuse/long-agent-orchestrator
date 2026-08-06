import subprocess
from pathlib import Path

from langchain_core.runnables import RunnableConfig

from long_agent_orchestrator.budget import BudgetLimits
from long_agent_orchestrator.budgeted_claude_runner import (
    BudgetedClaudeRunner,
)
from long_agent_orchestrator.checkpoint_serialization import (
    open_checkpoint_saver,
)
from long_agent_orchestrator.task_graph import build_task_graph
from long_agent_orchestrator.task_launcher import retry_task
from long_agent_orchestrator.task_runtime import TaskRuntimeContext
from long_agent_orchestrator.task_state import (
    TaskState,
    create_initial_task_state,
)


def _run_git(
    repository_path: Path,
    *arguments: str,
) -> str:
    completed = subprocess.run(
        ["git", *arguments],
        cwd=repository_path,
        check=True,
        capture_output=True,
        text=True,
    )

    return completed.stdout.strip()


def _initialize_repository(
    repository_path: Path,
) -> str:
    repository_path.mkdir()

    _run_git(repository_path, "init")
    _run_git(
        repository_path,
        "config",
        "user.email",
        "retry-launcher@example.com",
    )
    _run_git(
        repository_path,
        "config",
        "user.name",
        "Retry Launcher Test",
    )

    readme_path = repository_path / "README.md"
    readme_path.write_text(
        "# Retry launcher test\n",
        encoding="utf-8",
    )

    _run_git(repository_path, "add", "README.md")
    _run_git(
        repository_path,
        "commit",
        "-m",
        "Initial commit",
    )

    return _run_git(
        repository_path,
        "rev-parse",
        "HEAD",
    )


def _persist_blocked_state(
    *,
    database_path: Path,
    state: TaskState,
    runtime_context: TaskRuntimeContext,
) -> None:
    config: RunnableConfig = {
        "configurable": {
            "thread_id": state["task_id"],
        }
    }

    with open_checkpoint_saver(database_path) as checkpointer:
        graph = build_task_graph().compile(checkpointer=checkpointer)

        result = graph.invoke(
            state,
            config=config,
            context=runtime_context,
        )

    assert result["phase"] == "blocked"


def test_retry_task_continues_from_blocked_verify(
    tmp_path: Path,
) -> None:
    repository_path = tmp_path / "repository"
    support_path = tmp_path / "support"
    support_path.mkdir()

    base_commit = _initialize_repository(repository_path)

    generated_path = repository_path / "generated.py"
    generated_path.write_text(
        """def answer() -> int:
    return 42
""",
        encoding="utf-8",
    )

    fake_claude = support_path / "fake_review.sh"
    fake_claude.write_text(
        """#!/usr/bin/env bash
cat <<'JSON'
{
  "is_error": false,
  "terminal_reason": "completed",
  "subtype": "success",
  "session_id": "execution-session",
  "num_turns": 2,
  "total_cost_usd": 0.1,
  "usage": {
    "input_tokens": 700,
    "output_tokens": 100
  },
  "structured_output": {
    "approved": true,
    "summary": "The retried step is complete.",
    "criteria": [
      {
        "criterion_index": 0,
        "passed": true,
        "evidence": "generated.py returns 42 and verification passed."
      }
    ],
    "required_fixes": []
  }
}
JSON
""",
        encoding="utf-8",
    )
    fake_claude.chmod(0o755)

    runner = BudgetedClaudeRunner(
        working_directory=repository_path,
        run_directory=support_path / "logs",
        executable=str(fake_claude),
        limits=BudgetLimits(
            max_total_tokens=100_000,
        ),
    )
    runtime_context = TaskRuntimeContext(runner=runner)

    state = create_initial_task_state(
        task_id="retry-persisted-task",
        repository_path=str(repository_path),
        task_description="实现返回 42 的 answer 函数",
        base_commit=base_commit,
    )
    state["phase"] = "blocked"
    state["run_status"] = "blocked"
    state["blocked_from_phase"] = "verify"
    state["failure_kind"] = "timeout"
    state["last_error"] = "Verification timed out"
    state["claude_session_id"] = "execution-session"
    state["session_generation"] = 2
    state["modified_files"] = ["generated.py"]
    state["budget_usage"] = {
        "calls": 3,
        "cost_usd": 0.5,
        "input_tokens": 3000,
        "output_tokens": 300,
        "total_tokens": 3300,
        "runtime_seconds": 30.0,
    }
    state["plan"] = [
        {
            "step_id": "step-001",
            "title": "实现 answer 函数",
            "description": "创建 generated.py。",
            "target_files": ["generated.py"],
            "acceptance_criteria": [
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

    database_path = tmp_path / "checkpoints.sqlite3"

    _persist_blocked_state(
        database_path=database_path,
        state=state,
        runtime_context=runtime_context,
    )

    outcome = retry_task(
        task_id="retry-persisted-task",
        database_path=database_path,
        runtime_context=runtime_context,
    )

    assert outcome.resumed is True
    assert outcome.invoked is True

    result = outcome.state

    assert result["phase"] == "done"
    assert result["run_status"] == "completed"
    assert result["blocked_from_phase"] is None
    assert result["failure_kind"] is None
    assert result["last_error"] is None

    assert result["plan"][0]["status"] == "completed"
    assert result["plan"][0]["attempts"] == 1

    assert result["budget_usage"]["calls"] == 4
    assert result["budget_usage"]["total_tokens"] == 4100

    assert (
        _run_git(
            repository_path,
            "rev-list",
            "--count",
            "HEAD",
        )
        == "2"
    )

    assert (
        _run_git(
            repository_path,
            "status",
            "--short",
        )
        == ""
    )
