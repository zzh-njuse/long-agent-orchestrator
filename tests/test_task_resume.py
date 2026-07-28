import subprocess
from pathlib import Path

from long_agent_orchestrator.budget import BudgetLimits
from long_agent_orchestrator.budgeted_claude_runner import (
    BudgetedClaudeRunner,
)
from long_agent_orchestrator.task_graph import build_task_graph
from long_agent_orchestrator.task_runtime import TaskRuntimeContext
from long_agent_orchestrator.task_state import create_initial_task_state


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


def _initialize_repository(repository_path: Path) -> str:
    repository_path.mkdir(parents=True)

    _run_git(repository_path, "init")
    _run_git(
        repository_path,
        "config",
        "user.email",
        "resume-test@example.com",
    )
    _run_git(
        repository_path,
        "config",
        "user.name",
        "Resume Test",
    )

    readme_path = repository_path / "README.md"
    readme_path.write_text(
        "# Resume test\n",
        encoding="utf-8",
    )

    _run_git(repository_path, "add", "README.md")
    _run_git(repository_path, "commit", "-m", "Initial commit")

    return _run_git(repository_path, "rev-parse", "HEAD")


def test_task_graph_resumes_directly_from_verify(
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

    fake_claude = support_path / "fake_claude_review.sh"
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
    "summary": "The resumed step satisfies its requirements.",
    "criteria": [
      {
        "criterion_index": 0,
        "passed": true,
        "evidence": "generated.py defines answer and verification passed."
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
        limits=BudgetLimits(max_total_tokens=100_000),
    )

    state = create_initial_task_state(
        task_id="resume-from-verify",
        repository_path=str(repository_path),
        task_description="实现返回 42 的 answer 函数",
        base_commit=base_commit,
    )
    state["phase"] = "verify"
    state["run_status"] = "running"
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

    graph = build_task_graph().compile()

    result = graph.invoke(
        state,
        context=TaskRuntimeContext(runner=runner),
    )

    assert result["phase"] == "done"
    assert result["run_status"] == "completed"
    assert result["current_step_index"] == 1

    assert result["plan"][0]["status"] == "completed"
    assert result["plan"][0]["attempts"] == 1

    # 只调用了 review，没有重复执行 inspect、plan 或 execute。
    assert result["budget_usage"]["calls"] == 4
    assert result["budget_usage"]["input_tokens"] == 3700
    assert result["budget_usage"]["output_tokens"] == 400
    assert result["budget_usage"]["total_tokens"] == 4100

    assert result["session_generation"] == 2
    assert result["checkpoint_commit"] == _run_git(
        repository_path,
        "rev-parse",
        "HEAD",
    )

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


def test_task_graph_records_execute_blocked_source(
    tmp_path: Path,
) -> None:
    runner = BudgetedClaudeRunner(
        working_directory=tmp_path,
        run_directory=tmp_path / "logs-blocked",
        executable="/missing/claude",
        limits=BudgetLimits(max_total_tokens=100_000),
    )

    state = create_initial_task_state(
        task_id="blocked-from-execute",
        repository_path=str(tmp_path),
        task_description="测试执行阶段阻塞来源",
        base_commit="abc123",
    )
    state["phase"] = "execute"
    state["run_status"] = "running"
    state["plan"] = [
        {
            "step_id": "step-001",
            "title": "创建测试文件",
            "description": "创建一个简单测试文件。",
            "target_files": ["example.py"],
            "acceptance_criteria": [
                "example.py 存在",
            ],
            "verification_commands": [
                "python -m unittest",
            ],
            "dependencies": [],
            "status": "pending",
            "attempts": 0,
            "max_attempts": 3,
        }
    ]

    graph = build_task_graph().compile()

    result = graph.invoke(
        state,
        context=TaskRuntimeContext(runner=runner),
    )

    assert result["phase"] == "blocked"
    assert result["run_status"] == "blocked"
    assert result["blocked_from_phase"] == "execute"
    assert result["failure_kind"] == "process_error"
    assert result["plan"][0]["attempts"] == 1
