from pathlib import Path
from typing import TypedDict

from langchain_core.runnables import RunnableConfig
from langgraph.graph import END, START, StateGraph

from long_agent_orchestrator.checkpoint_serialization import (
    open_checkpoint_saver,
)


class CheckpointState(TypedDict):
    value: int


def increment(state: CheckpointState) -> dict[str, int]:
    return {"value": state["value"] + 1}


def test_sqlite_checkpoint(tmp_path: Path) -> None:
    database_path = tmp_path / "checkpoints.sqlite3"

    builder = StateGraph(CheckpointState)
    builder.add_node("increment", increment)
    builder.add_edge(START, "increment")
    builder.add_edge("increment", END)

    config: RunnableConfig = {
        "configurable": {
            "thread_id": "pytest-checkpoint-thread",
        }
    }

    initial_state: CheckpointState = {"value": 0}

    with open_checkpoint_saver(database_path) as checkpointer:
        graph = builder.compile(checkpointer=checkpointer)

        result = graph.invoke(initial_state, config=config)
        saved_state = graph.get_state(config)

    assert result["value"] == 1
    assert saved_state.values["value"] == 1
    assert database_path.exists()
