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
    repository_path.mkdir(parents=True, exist_ok=True)

    _run_git(repository_path, "init")
    _run_git(
        repository_path,
        "config",
        "user.email",
        "test@example.com",
    )
    _run_git(
        repository_path,
        "config",
        "user.name",
        "Test User",
    )

    readme_path = repository_path / "README.md"
    readme_path.write_text(
        "# Test repository\n",
        encoding="utf-8",
    )

    _run_git(repository_path, "add", "README.md")
    _run_git(
        repository_path,
        "commit",
        "-m",
        "Initial commit",
    )
    _run_git(repository_path, "branch", "-M", "main")

    return _run_git(
        repository_path,
        "rev-parse",
        "HEAD",
    )


def create_fake_claude(tmp_path: Path) -> Path:
    fake_claude = tmp_path / "fake_claude_task_graph.sh"

    fake_claude.write_text(
        """#!/usr/bin/env bash

prompt=""

while [[ $# -gt 0 ]]; do
    case "$1" in
        -p|--print)
            prompt="${2:-}"
            shift 2
            ;;
        *)
            shift
            ;;
    esac
done

if [[ "$prompt" == *"只读代码仓库检查"* ]]; then
    repository_path="$(pwd)"
    current_branch="$(git branch --show-current)"
    head_commit="$(git rev-parse HEAD)"

    cat <<JSON
{
  "is_error": false,
  "terminal_reason": "completed",
  "subtype": "success",
  "session_id": "graph-task-session",
  "num_turns": 3,
  "total_cost_usd": 0.2,
  "usage": {
    "input_tokens": 1200,
    "output_tokens": 150
  },
  "structured_output": {
    "is_git_repo": true,
    "working_directory": "$repository_path",
    "current_branch": "$current_branch",
    "head_commit": "$head_commit",
    "working_tree_clean": true,
    "top_level_entries": [
      "README.md"
    ],
    "detected_languages": [
      "Python"
    ],
    "build_files": [],
    "test_locations": []
  }
}
JSON
    exit 0
fi

if [[ "$prompt" == *"长期自主编程任务制定执行计划"* ]]; then
    cat <<'JSON'
{
  "is_error": false,
  "terminal_reason": "completed",
  "subtype": "success",
  "session_id": "graph-task-session",
  "num_turns": 4,
  "total_cost_usd": 0.15,
  "usage": {
    "input_tokens": 900,
    "output_tokens": 100
  },
  "structured_output": {
    "steps": [
      {
        "step_id": "step-001",
        "title": "实现 answer 函数",
        "description": "创建 generated.py 并实现 answer 函数。",
        "target_files": [
          "generated.py"
        ],
        "acceptance_criteria": [
          "answer 函数返回 42"
        ],
        "verification_commands": [
          "python -c \\"from generated import answer; assert answer() == 42\\""
        ],
        "dependencies": []
      },
      {
        "step_id": "step-002",
        "title": "增加 answer 验证脚本",
        "description": "创建验证 answer 行为的测试脚本。",
        "target_files": [
          "test_generated.py"
        ],
        "acceptance_criteria": [
          "验证脚本能够正常通过"
        ],
        "verification_commands": [
          "python test_generated.py"
        ],
        "dependencies": [
          "step-001"
        ]
      }
    ]
  }
}
JSON
    exit 0
fi

if [[ "$prompt" == *"单个工作步骤"* ]] &&
   [[ "$prompt" == *'"step_id": "step-001"'* ]]; then
    cat > generated.py <<'PY'
def answer() -> int:
    return 42
PY

    cat <<'JSON'
{
  "is_error": false,
  "terminal_reason": "completed",
  "subtype": "success",
  "session_id": "graph-task-session",
  "num_turns": 5,
  "total_cost_usd": 0.25,
  "usage": {
    "input_tokens": 1500,
    "output_tokens": 200
  },
  "structured_output": {
    "summary": "Implemented answer.",
    "modified_files": [
      "generated.py"
    ],
    "tests_run": [],
    "notes": []
  }
}
JSON
    exit 0
fi

if [[ "$prompt" == *"单个工作步骤"* ]] &&
   [[ "$prompt" == *'"step_id": "step-002"'* ]]; then
    cat > test_generated.py <<'PY'
from generated import answer

assert answer() == 42
PY

    cat <<'JSON'
{
  "is_error": false,
  "terminal_reason": "completed",
  "subtype": "success",
  "session_id": "graph-task-session",
  "num_turns": 5,
  "total_cost_usd": 0.25,
  "usage": {
    "input_tokens": 1500,
    "output_tokens": 200
  },
  "structured_output": {
    "summary": "Added answer verification script.",
    "modified_files": [
      "test_generated.py"
    ],
    "tests_run": [],
    "notes": []
  }
}
JSON
    exit 0
fi

if [[ "$prompt" == *"审查长期自主编程任务"* ]] &&
   [[ "$prompt" == *'"step_id": "step-001"'* ]]; then
    cat <<'JSON'
{
  "is_error": false,
  "terminal_reason": "completed",
  "subtype": "success",
  "session_id": "graph-task-session",
  "num_turns": 3,
  "total_cost_usd": 0.1,
  "usage": {
    "input_tokens": 700,
    "output_tokens": 100
  },
  "structured_output": {
    "approved": true,
    "summary": "The answer implementation is correct.",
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
    exit 0
fi

if [[ "$prompt" == *"审查长期自主编程任务"* ]] &&
   [[ "$prompt" == *'"step_id": "step-002"'* ]]; then
    cat <<'JSON'
{
  "is_error": false,
  "terminal_reason": "completed",
  "subtype": "success",
  "session_id": "graph-task-session",
  "num_turns": 3,
  "total_cost_usd": 0.1,
  "usage": {
    "input_tokens": 700,
    "output_tokens": 100
  },
  "structured_output": {
    "approved": true,
    "summary": "The verification script is correct.",
    "criteria": [
      {
        "criterion_index": 0,
        "passed": true,
        "evidence": "python test_generated.py completed successfully."
      }
    ],
    "required_fixes": []
  }
}
JSON
    exit 0
fi

cat <<'JSON'
{
  "is_error": true,
  "terminal_reason": "api_error",
  "subtype": "error_unexpected_prompt",
  "errors": [
    "Fake Claude received an unexpected prompt"
  ]
}
JSON
exit 1
""",
        encoding="utf-8",
    )
    fake_claude.chmod(0o755)

    return fake_claude


def create_context(
    repository_path: Path,
    support_path: Path,
    *,
    run_name: str,
) -> TaskRuntimeContext:
    fake_claude = create_fake_claude(support_path)

    runner = BudgetedClaudeRunner(
        working_directory=repository_path,
        run_directory=support_path / run_name,
        executable=str(fake_claude),
        limits=BudgetLimits(max_total_tokens=100_000),
    )

    return TaskRuntimeContext(runner=runner)


def test_task_graph_inspects_and_persists_repository(
    tmp_path: Path,
) -> None:
    repository_path = tmp_path / "repository"
    base_commit = _initialize_repository(repository_path)

    database_path = tmp_path / "task-checkpoints.sqlite3"

    initial_state = create_initial_task_state(
        task_id="task-graph-001",
        repository_path=str(repository_path),
        task_description="实现 answer 函数并增加验证脚本",
        base_commit=base_commit,
    )

    config: RunnableConfig = {
        "configurable": {
            "thread_id": initial_state["task_id"],
        }
    }

    context = create_context(
        repository_path,
        tmp_path,
        run_name="runs-first",
    )

    builder = build_task_graph()

    with open_checkpoint_saver(database_path) as checkpointer:
        graph = builder.compile(checkpointer=checkpointer)

        result = graph.invoke(
            initial_state,
            config=config,
            context=context,
        )

        saved_state = graph.get_state(config)

    assert result["phase"] == "done"
    assert result["run_status"] == "completed"

    inspection = result["repository_inspection"]

    assert inspection is not None
    assert inspection["is_git_repo"] is True
    assert inspection["working_directory"] == str(repository_path)
    assert inspection["current_branch"] == "main"
    assert inspection["head_commit"] == base_commit
    assert inspection["working_tree_clean"] is True

    assert result["claude_session_id"] == "graph-task-session"
    assert result["session_generation"] == 1

    assert len(result["plan"]) == 2
    assert result["current_step_index"] == 2

    first_step = result["plan"][0]
    second_step = result["plan"][1]

    assert first_step["step_id"] == "step-001"
    assert first_step["status"] == "completed"
    assert first_step["attempts"] == 1

    assert second_step["step_id"] == "step-002"
    assert second_step["status"] == "completed"
    assert second_step["attempts"] == 1
    assert second_step["dependencies"] == ["step-001"]

    assert result["budget_usage"]["calls"] == 6
    assert result["budget_usage"]["input_tokens"] == 6500
    assert result["budget_usage"]["output_tokens"] == 850
    assert result["budget_usage"]["total_tokens"] == 7350

    assert result["modified_files"] == []
    assert result["failure_kind"] is None
    assert result["last_error"] is None

    assert (repository_path / "generated.py").exists()
    assert (repository_path / "test_generated.py").exists()

    head_commit = _run_git(
        repository_path,
        "rev-parse",
        "HEAD",
    )
    commit_count = _run_git(
        repository_path,
        "rev-list",
        "--count",
        "HEAD",
    )

    assert result["checkpoint_commit"] == head_commit
    assert commit_count == "3"
    assert _run_git(repository_path, "status", "--short") == ""

    assert saved_state.values["phase"] == "done"
    assert saved_state.values["run_status"] == "completed"
    assert saved_state.values["current_step_index"] == 2
    assert len(saved_state.values["plan"]) == 2
    assert saved_state.values["budget_usage"]["calls"] == 6
    assert saved_state.values["budget_usage"]["total_tokens"] == 7350
    assert saved_state.values["checkpoint_commit"] == head_commit

    assert database_path.exists()


def test_different_thread_ids_have_independent_states(
    tmp_path: Path,
) -> None:
    first_repository = tmp_path / "first-repository"
    second_repository = tmp_path / "second-repository"

    first_base_commit = _initialize_repository(first_repository)
    second_base_commit = _initialize_repository(second_repository)

    database_path = tmp_path / "independent-checkpoints.sqlite3"

    first_state = create_initial_task_state(
        task_id="task-first",
        repository_path=str(first_repository),
        task_description="在第一个仓库实现 answer 函数并增加验证脚本",
        base_commit=first_base_commit,
    )
    second_state = create_initial_task_state(
        task_id="task-second",
        repository_path=str(second_repository),
        task_description="在第二个仓库实现 answer 函数并增加验证脚本",
        base_commit=second_base_commit,
    )

    first_config: RunnableConfig = {
        "configurable": {
            "thread_id": first_state["task_id"],
        }
    }
    second_config: RunnableConfig = {
        "configurable": {
            "thread_id": second_state["task_id"],
        }
    }

    first_context = create_context(
        first_repository,
        tmp_path,
        run_name="runs-first-thread",
    )
    second_context = create_context(
        second_repository,
        tmp_path,
        run_name="runs-second-thread",
    )

    builder = build_task_graph()

    with open_checkpoint_saver(database_path) as checkpointer:
        graph = builder.compile(checkpointer=checkpointer)

        first_result = graph.invoke(
            first_state,
            config=first_config,
            context=first_context,
        )
        second_result = graph.invoke(
            second_state,
            config=second_config,
            context=second_context,
        )

        saved_first = graph.get_state(first_config)
        saved_second = graph.get_state(second_config)

    # 两个任务都独立完成
    assert first_result["phase"] == "done"
    assert first_result["run_status"] == "completed"

    assert second_result["phase"] == "done"
    assert second_result["run_status"] == "completed"

    # SQLite 中保存的是两个不同 thread_id 的状态
    assert saved_first.values["task_id"] == "task-first"
    assert saved_second.values["task_id"] == "task-second"

    assert saved_first.values["repository_path"] == str(first_repository)
    assert saved_second.values["repository_path"] == str(second_repository)

    assert saved_first.values["task_description"] == ("在第一个仓库实现 answer 函数并增加验证脚本")
    assert saved_second.values["task_description"] == ("在第二个仓库实现 answer 函数并增加验证脚本")

    assert saved_first.values["base_commit"] == first_base_commit
    assert saved_second.values["base_commit"] == second_base_commit

    # 每个任务都独立执行完整的六次 Claude 调用
    assert saved_first.values["budget_usage"]["calls"] == 6
    assert saved_second.values["budget_usage"]["calls"] == 6

    assert saved_first.values["budget_usage"]["total_tokens"] == 7350
    assert saved_second.values["budget_usage"]["total_tokens"] == 7350

    # 每个任务都有自己的完整计划
    assert len(saved_first.values["plan"]) == 2
    assert len(saved_second.values["plan"]) == 2

    assert saved_first.values["current_step_index"] == 2
    assert saved_second.values["current_step_index"] == 2

    assert saved_first.values["plan"][0]["status"] == "completed"
    assert saved_first.values["plan"][1]["status"] == "completed"

    assert saved_second.values["plan"][0]["status"] == "completed"
    assert saved_second.values["plan"][1]["status"] == "completed"

    # 两个仓库分别产生自己的代码文件
    assert (first_repository / "generated.py").exists()
    assert (first_repository / "test_generated.py").exists()

    assert (second_repository / "generated.py").exists()
    assert (second_repository / "test_generated.py").exists()

    # 每个仓库都是：初始 Commit + 两个步骤 Commit
    assert (
        _run_git(
            first_repository,
            "rev-list",
            "--count",
            "HEAD",
        )
        == "3"
    )
    assert (
        _run_git(
            second_repository,
            "rev-list",
            "--count",
            "HEAD",
        )
        == "3"
    )

    assert (
        _run_git(
            first_repository,
            "status",
            "--short",
        )
        == ""
    )
    assert (
        _run_git(
            second_repository,
            "status",
            "--short",
        )
        == ""
    )

    assert database_path.exists()
