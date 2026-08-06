from pathlib import Path

import pytest
from langchain_core.runnables import RunnableConfig

from long_agent_orchestrator.budget import BudgetLimits
from long_agent_orchestrator.budgeted_claude_runner import (
    BudgetedClaudeRunner,
)
from long_agent_orchestrator.checkpoint_serialization import (
    open_checkpoint_saver,
)
from long_agent_orchestrator.task_graph import build_task_graph
from long_agent_orchestrator.task_launcher import run_task
from long_agent_orchestrator.task_runtime import TaskRuntimeContext
from long_agent_orchestrator.task_state import (
    TaskState,
    create_initial_task_state,
)


def _create_runtime_context(
    tmp_path: Path,
) -> TaskRuntimeContext:
    runner = BudgetedClaudeRunner(
        working_directory=tmp_path,
        run_directory=tmp_path / "logs",
        executable="/missing/claude",
        limits=BudgetLimits(
            max_total_tokens=100_000,
        ),
    )

    return TaskRuntimeContext(runner=runner)


def _persist_terminal_state(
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

    assert result["phase"] == "done"


def test_run_task_loads_persisted_terminal_state(
    tmp_path: Path,
) -> None:
    database_path = tmp_path / "checkpoints.sqlite3"
    runtime_context = _create_runtime_context(tmp_path)

    state = create_initial_task_state(
        task_id="persisted-task",
        repository_path=str(tmp_path),
        task_description="已经完成的测试任务",
        base_commit="abc123",
    )
    state["phase"] = "done"
    state["run_status"] = "completed"

    _persist_terminal_state(
        database_path,
        state,
        runtime_context,
    )

    outcome = run_task(
        task_id="persisted-task",
        database_path=database_path,
        runtime_context=runtime_context,
    )

    assert outcome.resumed is True
    assert outcome.invoked is False

    assert outcome.state["task_id"] == "persisted-task"
    assert outcome.state["phase"] == "done"
    assert outcome.state["run_status"] == "completed"

    # 可执行文件不存在但没有报错，证明没有重复调用 Claude。
    assert outcome.state["budget_usage"]["calls"] == 0


def test_run_task_requires_metadata_for_new_task(
    tmp_path: Path,
) -> None:
    runtime_context = _create_runtime_context(tmp_path)

    with pytest.raises(
        ValueError,
        match="repository_path is required",
    ):
        run_task(
            task_id="new-task",
            database_path=(tmp_path / "new-task.sqlite3"),
            runtime_context=runtime_context,
        )


def test_run_task_rejects_blank_task_id(
    tmp_path: Path,
) -> None:
    runtime_context = _create_runtime_context(tmp_path)

    with pytest.raises(
        ValueError,
        match="task_id must not be blank",
    ):
        run_task(
            task_id="   ",
            database_path=(tmp_path / "blank-task.sqlite3"),
            runtime_context=runtime_context,
        )
