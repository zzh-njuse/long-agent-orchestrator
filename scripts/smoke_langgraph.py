from pathlib import Path
from typing import TypedDict

from langchain_core.runnables import RunnableConfig
from langgraph.checkpoint.sqlite import SqliteSaver
from langgraph.graph import END, START, StateGraph


class SmokeState(TypedDict):
    count: int
    message: str


def increment(state: SmokeState) -> dict[str, object]:
    """执行一个简单的状态更新。"""
    return {
        "count": state["count"] + 1,
        "message": "LangGraph and SQLite are working",
    }


def main() -> None:
    database_path = Path(".agent/checkpoints.sqlite3")
    database_path.parent.mkdir(parents=True, exist_ok=True)

    builder = StateGraph(SmokeState)
    builder.add_node("increment", increment)
    builder.add_edge(START, "increment")
    builder.add_edge("increment", END)

    config: RunnableConfig = {
        "configurable": {
            "thread_id": "smoke-test-thread",
        }
    }

    initial_state: SmokeState = {
        "count": 0,
        "message": "",
    }

    with SqliteSaver.from_conn_string(str(database_path)) as checkpointer:
        graph = builder.compile(checkpointer=checkpointer)

        result = graph.invoke(
            initial_state,
            config=config,
        )

        saved_state = graph.get_state(config)

    print("Execution result:", result)
    print("Saved state:", saved_state.values)
    print("Checkpoint database:", database_path.resolve())


if __name__ == "__main__":
    main()
