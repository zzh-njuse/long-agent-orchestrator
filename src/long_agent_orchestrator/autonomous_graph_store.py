"""SQLite persistence helpers for the autonomous LangGraph migration."""

from dataclasses import dataclass
from pathlib import Path

from langchain_core.runnables import RunnableConfig
from langgraph.checkpoint.sqlite import SqliteSaver
from pydantic import TypeAdapter

from long_agent_orchestrator.autonomous_graph import (
    AutonomousGraphActionHandlers,
    AutonomousGraphState,
    AutonomousLoopDirective,
    build_autonomous_graph,
    create_autonomous_graph_state,
)
from long_agent_orchestrator.autonomous_routing import (
    AutonomousNextAction,
)
from long_agent_orchestrator.autonomous_state import AutonomousState

AUTONOMOUS_GRAPH_DATABASE_NAME = "autonomous-graph.sqlite3"

_AUTONOMOUS_GRAPH_STATE_ADAPTER = TypeAdapter(AutonomousGraphState)


@dataclass(frozen=True, slots=True)
class AutonomousGraphStepResult:
    """Result of one persisted autonomous control step."""

    next_action: AutonomousNextAction
    autonomous_state: AutonomousState
    loop_directive: AutonomousLoopDirective
    stages_started: int


def _normalize_task_id(task_id: str) -> str:
    normalized_task_id = task_id.strip()

    if not normalized_task_id:
        raise ValueError("task_id must not be blank")

    return normalized_task_id


def make_autonomous_graph_config(
    *,
    task_id: str,
    recursion_limit: int = 20,
) -> RunnableConfig:
    """Create the LangGraph runtime configuration for one autonomous task."""

    normalized_task_id = _normalize_task_id(task_id)

    if recursion_limit <= 0:
        raise ValueError("recursion_limit must be greater than zero")

    return {
        "configurable": {
            "thread_id": normalized_task_id,
        },
        "recursion_limit": recursion_limit,
    }


def run_autonomous_graph_once(
    *,
    autonomous_state: AutonomousState,
    stages_started: int,
    max_stages: int,
    database_path: Path,
    recursion_limit: int = 20,
    action_handlers: AutonomousGraphActionHandlers | None = None,
) -> AutonomousGraphState:
    """Run and checkpoint one autonomous routing decision."""

    normalized_task_id = _normalize_task_id(autonomous_state.task_id)

    database_path.parent.mkdir(
        parents=True,
        exist_ok=True,
    )

    config = make_autonomous_graph_config(
        task_id=normalized_task_id,
        recursion_limit=recursion_limit,
    )

    graph_input = create_autonomous_graph_state(
        autonomous_state=autonomous_state,
        stages_started=stages_started,
        max_stages=max_stages,
    )

    with SqliteSaver.from_conn_string(str(database_path)) as checkpointer:
        graph = build_autonomous_graph(
            action_handlers=action_handlers,
        ).compile(
            checkpointer=checkpointer,
        )

        result = graph.invoke(
            graph_input,
            config=config,
        )

    validated_result = _AUTONOMOUS_GRAPH_STATE_ADAPTER.validate_python(result)

    if validated_result["autonomous_state"].task_id != normalized_task_id:
        raise RuntimeError("Persisted autonomous task_id does not match thread_id")

    return validated_result


def load_autonomous_graph_state(
    *,
    task_id: str,
    database_path: Path,
) -> AutonomousGraphState | None:
    """Load the latest autonomous LangGraph checkpoint for a task."""

    normalized_task_id = _normalize_task_id(task_id)

    if not database_path.exists():
        return None

    config = make_autonomous_graph_config(
        task_id=normalized_task_id,
    )

    with SqliteSaver.from_conn_string(str(database_path)) as checkpointer:
        graph = build_autonomous_graph().compile(
            checkpointer=checkpointer,
        )
        snapshot = graph.get_state(config)

    if not snapshot.values:
        return None

    state = _AUTONOMOUS_GRAPH_STATE_ADAPTER.validate_python(snapshot.values)

    if state["autonomous_state"].task_id != normalized_task_id:
        raise RuntimeError("Persisted autonomous task_id does not match thread_id")

    return state


def autonomous_graph_database_path(
    task_directory: Path,
) -> Path:
    """Return the autonomous LangGraph checkpoint database path."""

    return task_directory / AUTONOMOUS_GRAPH_DATABASE_NAME


def run_autonomous_graph_control_step(
    *,
    autonomous_state: AutonomousState,
    stages_started: int,
    max_stages: int,
    task_directory: Path,
    action_handlers: AutonomousGraphActionHandlers | None = None,
) -> AutonomousGraphStepResult:
    """Persist and return one autonomous Graph control step."""

    result = run_autonomous_graph_once(
        autonomous_state=autonomous_state,
        stages_started=stages_started,
        max_stages=max_stages,
        database_path=autonomous_graph_database_path(task_directory),
        action_handlers=action_handlers,
    )

    next_action = result["next_action"]
    reached_node = result["reached_node"]

    if next_action is None:
        raise RuntimeError("LangGraph completed without selecting next_action")

    if reached_node != next_action:
        raise RuntimeError("LangGraph route result did not reach the selected node")

    return AutonomousGraphStepResult(
        next_action=next_action,
        autonomous_state=result["autonomous_state"],
        loop_directive=result.get(
            "loop_directive",
            "legacy",
        ),
        stages_started=result["stages_started"],
    )


def decide_autonomous_next_action_with_graph(
    *,
    autonomous_state: AutonomousState,
    stages_started: int,
    max_stages: int,
    task_directory: Path,
    action_handlers: AutonomousGraphActionHandlers | None = None,
) -> AutonomousNextAction:
    """Compatibility wrapper returning only the selected action."""

    result = run_autonomous_graph_control_step(
        autonomous_state=autonomous_state,
        stages_started=stages_started,
        max_stages=max_stages,
        task_directory=task_directory,
        action_handlers=action_handlers,
    )

    return result.next_action
