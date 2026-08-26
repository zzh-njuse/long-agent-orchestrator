"""SQLite persistence helpers for the autonomous LangGraph migration."""

from dataclasses import dataclass
from pathlib import Path
from typing import Any

from langchain_core.runnables import RunnableConfig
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
from long_agent_orchestrator.checkpoint_serialization import (
    open_checkpoint_saver,
)
from long_agent_orchestrator.plan_revision_resolution import (
    prepare_plan_revision_recovery_state,
)

AUTONOMOUS_GRAPH_DATABASE_NAME = "autonomous-graph.sqlite3"

_AUTONOMOUS_GRAPH_STATE_ADAPTER = TypeAdapter(AutonomousGraphState)


def _validated_graph_state(values: Any) -> AutonomousGraphState:
    """Validate checkpoint/invoke values fail-closed at the graph boundary.

    The LangGraph serializer revives Pydantic envelopes through the
    validating constructor, but falls back to unvalidated
    ``model_construct`` when the payload does not validate, and blocked
    envelopes degrade to raw dictionaries. Revalidating the persisted model
    through its normal validating constructor guarantees neither path can
    smuggle partially initialized state through the checkpoint boundary.
    """

    state = _AUTONOMOUS_GRAPH_STATE_ADAPTER.validate_python(values)

    autonomous_state = AutonomousState.model_validate(
        state["autonomous_state"].model_dump(mode="json"),
    )

    return AutonomousGraphState(
        autonomous_state=autonomous_state,
        stages_started=state["stages_started"],
        max_stages=state["max_stages"],
        next_action=state["next_action"],
        reached_node=state["reached_node"],
        loop_directive=state["loop_directive"],
        # NotRequired: pre-A4 checkpoints legitimately lack the key.
        node_duration_seconds=state.get("node_duration_seconds"),
    )


@dataclass(frozen=True, slots=True)
class AutonomousGraphStepResult:
    """Result of one persisted autonomous control step."""

    next_action: AutonomousNextAction
    autonomous_state: AutonomousState
    loop_directive: AutonomousLoopDirective
    stages_started: int
    # A4 observability: wall-clock seconds of the executed node
    # (None for pre-A4 shapes). Mechanical telemetry only.
    node_duration_seconds: float | None = None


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

    with open_checkpoint_saver(database_path) as checkpointer:
        graph = build_autonomous_graph(
            action_handlers=action_handlers,
        ).compile(
            checkpointer=checkpointer,
        )

        result = graph.invoke(
            graph_input,
            config=config,
        )

    validated_result = _validated_graph_state(result)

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

    with open_checkpoint_saver(database_path) as checkpointer:
        graph = build_autonomous_graph().compile(
            checkpointer=checkpointer,
        )
        snapshot = graph.get_state(config)

    if not snapshot.values:
        return None

    state = _validated_graph_state(snapshot.values)

    if state["autonomous_state"].task_id != normalized_task_id:
        raise RuntimeError("Persisted autonomous task_id does not match thread_id")

    return state


def autonomous_graph_database_path(
    task_directory: Path,
) -> Path:
    """Return the autonomous LangGraph checkpoint database path."""

    return task_directory / AUTONOMOUS_GRAPH_DATABASE_NAME


@dataclass(frozen=True, slots=True)
class AutonomousGraphCheckpointDiagnostics:
    """Read-only view of one task's checkpoint database (A3)."""

    database_exists: bool
    checkpoint_count: int
    latest: AutonomousGraphState | None


def inspect_autonomous_graph_checkpoints(
    *,
    task_id: str,
    database_path: Path,
) -> AutonomousGraphCheckpointDiagnostics:
    """Read-only checkpoint diagnostics for one autonomous task (A3).

    This is the sanctioned read path for the checkpoint database:
    checkpoints remain DIAGNOSTIC EVIDENCE, never the task authority
    (Phase 3E — ``autonomous-state.json`` is the sole authority). The
    function never writes, never resumes, and its output is never
    consumed by routing or budget accounting.
    """

    normalized_task_id = _normalize_task_id(task_id)

    if not database_path.exists():
        return AutonomousGraphCheckpointDiagnostics(
            database_exists=False,
            checkpoint_count=0,
            latest=None,
        )

    config = make_autonomous_graph_config(
        task_id=normalized_task_id,
    )

    with open_checkpoint_saver(database_path) as checkpointer:
        graph = build_autonomous_graph().compile(
            checkpointer=checkpointer,
        )

        checkpoint_count = sum(
            1 for _ in graph.get_state_history(config)
        )
        snapshot = graph.get_state(config)

    if not snapshot.values:
        return AutonomousGraphCheckpointDiagnostics(
            database_exists=True,
            checkpoint_count=checkpoint_count,
            latest=None,
        )

    state = _validated_graph_state(snapshot.values)

    if (
        state["autonomous_state"].task_id
        != normalized_task_id
    ):
        raise RuntimeError(
            "Persisted autonomous task_id does not match "
            "thread_id"
        )

    return AutonomousGraphCheckpointDiagnostics(
        database_exists=True,
        checkpoint_count=checkpoint_count,
        latest=state,
    )


def run_autonomous_graph_control_step(
    *,
    autonomous_state: AutonomousState,
    stages_started: int,
    max_stages: int,
    task_directory: Path,
    action_handlers: AutonomousGraphActionHandlers | None = None,
) -> AutonomousGraphStepResult:
    """Persist and return one autonomous Graph control step."""

    prepared_state = prepare_plan_revision_recovery_state(
        state=autonomous_state,
        task_directory=task_directory,
    )

    result = run_autonomous_graph_once(
        autonomous_state=prepared_state,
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
        loop_directive=result["loop_directive"],
        stages_started=result["stages_started"],
        node_duration_seconds=result.get(
            "node_duration_seconds"
        ),
    )
