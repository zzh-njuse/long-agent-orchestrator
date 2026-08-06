from pathlib import Path

from langchain_core.runnables import RunnableConfig
from pydantic import TypeAdapter

from long_agent_orchestrator.checkpoint_serialization import (
    open_checkpoint_saver,
)
from long_agent_orchestrator.task_graph import build_task_graph
from long_agent_orchestrator.task_state import TaskState

_TASK_STATE_ADAPTER = TypeAdapter(TaskState)


def load_task_state(
    *,
    task_id: str,
    database_path: Path,
) -> TaskState | None:
    """从 SQLite 读取指定任务的最新持久化状态。"""

    normalized_task_id = task_id.strip()

    if not normalized_task_id:
        raise ValueError("task_id must not be blank")

    if not database_path.exists():
        return None

    config: RunnableConfig = {
        "configurable": {
            "thread_id": normalized_task_id,
        }
    }

    with open_checkpoint_saver(database_path) as checkpointer:
        graph = build_task_graph().compile(checkpointer=checkpointer)
        snapshot = graph.get_state(config)

    if not snapshot.values:
        return None

    state = _TASK_STATE_ADAPTER.validate_python(snapshot.values)

    if state["task_id"] != normalized_task_id:
        raise RuntimeError("Persisted task_id does not match the requested thread_id")

    return state
