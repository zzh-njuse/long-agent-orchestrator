from dataclasses import dataclass
from pathlib import Path
from typing import Final

from langchain_core.runnables import RunnableConfig
from pydantic import TypeAdapter

from long_agent_orchestrator.checkpoint_serialization import (
    open_checkpoint_saver,
)
from long_agent_orchestrator.task_graph import build_task_graph
from long_agent_orchestrator.task_retry import prepare_retry_state
from long_agent_orchestrator.task_runtime import TaskRuntimeContext
from long_agent_orchestrator.task_state import (
    TaskState,
    create_initial_task_state,
)

_TASK_STATE_ADAPTER = TypeAdapter(TaskState)

_TERMINAL_PHASES: Final[frozenset[str]] = frozenset(
    {
        "blocked",
        "done",
    }
)


@dataclass(frozen=True)
class TaskRunResult:
    """一次任务启动或恢复的结果。"""

    state: TaskState
    resumed: bool
    invoked: bool


def _required_new_task_value(
    name: str,
    value: str | None,
) -> str:
    if value is None or not value.strip():
        raise ValueError(f"{name} is required when creating a new task")

    return value.strip()


def run_task(
    *,
    task_id: str,
    database_path: Path,
    runtime_context: TaskRuntimeContext,
    repository_path: str | None = None,
    task_description: str | None = None,
    base_commit: str | None = None,
    recursion_limit: int = 100,
) -> TaskRunResult:
    """创建新任务，或从 SQLite 中恢复已有任务。"""

    normalized_task_id = task_id.strip()

    if not normalized_task_id:
        raise ValueError("task_id must not be blank")

    if recursion_limit <= 0:
        raise ValueError("recursion_limit must be greater than zero")

    database_path.parent.mkdir(
        parents=True,
        exist_ok=True,
    )

    config: RunnableConfig = {
        "configurable": {
            "thread_id": normalized_task_id,
        },
        "recursion_limit": recursion_limit,
    }

    builder = build_task_graph()

    with open_checkpoint_saver(database_path) as checkpointer:
        graph = builder.compile(checkpointer=checkpointer)

        snapshot = graph.get_state(config)

        if snapshot.values:
            state = _TASK_STATE_ADAPTER.validate_python(snapshot.values)
            resumed = True

            if state["task_id"] != normalized_task_id:
                raise RuntimeError("Persisted task_id does not match the requested thread_id")
        else:
            normalized_repository_path = _required_new_task_value(
                "repository_path",
                repository_path,
            )
            normalized_task_description = _required_new_task_value(
                "task_description",
                task_description,
            )
            normalized_base_commit = _required_new_task_value(
                "base_commit",
                base_commit,
            )

            state = create_initial_task_state(
                task_id=normalized_task_id,
                repository_path=normalized_repository_path,
                task_description=normalized_task_description,
                base_commit=normalized_base_commit,
            )
            resumed = False

        if state["phase"] in _TERMINAL_PHASES:
            return TaskRunResult(
                state=state,
                resumed=resumed,
                invoked=False,
            )

        result = graph.invoke(
            state,
            config=config,
            context=runtime_context,
        )

        validated_result = _TASK_STATE_ADAPTER.validate_python(result)

    return TaskRunResult(
        state=validated_result,
        resumed=resumed,
        invoked=True,
    )


def retry_task(
    *,
    task_id: str,
    database_path: Path,
    runtime_context: TaskRuntimeContext,
    recursion_limit: int = 100,
) -> TaskRunResult:
    """解除可重试阻塞状态，并从原失败阶段继续执行。"""

    normalized_task_id = task_id.strip()

    if not normalized_task_id:
        raise ValueError("task_id must not be blank")

    if recursion_limit <= 0:
        raise ValueError("recursion_limit must be greater than zero")

    if not database_path.exists():
        raise ValueError(f"Task does not exist: {normalized_task_id}")

    config: RunnableConfig = {
        "configurable": {
            "thread_id": normalized_task_id,
        },
        "recursion_limit": recursion_limit,
    }

    builder = build_task_graph()

    with open_checkpoint_saver(database_path) as checkpointer:
        graph = builder.compile(checkpointer=checkpointer)

        snapshot = graph.get_state(config)

        if not snapshot.values:
            raise ValueError(f"Task does not exist: {normalized_task_id}")

        state = _TASK_STATE_ADAPTER.validate_python(snapshot.values)

        if state["task_id"] != normalized_task_id:
            raise RuntimeError("Persisted task_id does not match the requested thread_id")

        retry_state = prepare_retry_state(state)

        result = graph.invoke(
            retry_state,
            config=config,
            context=runtime_context,
        )

        validated_result = _TASK_STATE_ADAPTER.validate_python(result)

    return TaskRunResult(
        state=validated_result,
        resumed=True,
        invoked=True,
    )
