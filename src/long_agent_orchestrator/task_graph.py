from langgraph.graph import END, START, StateGraph
from langgraph.runtime import Runtime

from long_agent_orchestrator.checkpoint import checkpoint_step
from long_agent_orchestrator.execution import execute_step
from long_agent_orchestrator.planning import plan_task
from long_agent_orchestrator.recovery import recover_step
from long_agent_orchestrator.repository_inspection import inspect_repository
from long_agent_orchestrator.review import review_step
from long_agent_orchestrator.task_runtime import TaskRuntimeContext
from long_agent_orchestrator.task_state import (
    RetryablePhase,
    TaskState,
)
from long_agent_orchestrator.verification import verify_step


def initialize_task(state: TaskState) -> dict[str, object]:
    """将新任务切换到代码仓库检查阶段。"""

    return {
        "phase": "inspect",
        "run_status": "running",
        "last_error": None,
        "failure_kind": None,
    }


def _with_blocked_source(
    update: dict[str, object],
    source_phase: RetryablePhase,
) -> dict[str, object]:
    """记录节点从哪个阶段进入 blocked。"""

    if update.get("phase") == "blocked":
        return {
            **update,
            "blocked_from_phase": source_phase,
        }

    return {
        **update,
        "blocked_from_phase": None,
    }


def _initialize_node(
    state: TaskState,
) -> dict[str, object]:
    return _with_blocked_source(
        initialize_task(state),
        "initialize",
    )


def _inspect_repository_node(
    state: TaskState,
    runtime: Runtime[TaskRuntimeContext],
) -> dict[str, object]:
    return _with_blocked_source(
        inspect_repository(state, runtime),
        "inspect",
    )


def _plan_task_node(
    state: TaskState,
    runtime: Runtime[TaskRuntimeContext],
) -> dict[str, object]:
    return _with_blocked_source(
        plan_task(state, runtime),
        "plan",
    )


def _execute_step_node(
    state: TaskState,
    runtime: Runtime[TaskRuntimeContext],
) -> dict[str, object]:
    return _with_blocked_source(
        execute_step(state, runtime),
        "execute",
    )


def _verify_step_node(
    state: TaskState,
) -> dict[str, object]:
    return _with_blocked_source(
        verify_step(state),
        "verify",
    )


def _review_step_node(
    state: TaskState,
    runtime: Runtime[TaskRuntimeContext],
) -> dict[str, object]:
    return _with_blocked_source(
        review_step(state, runtime),
        "review",
    )


def _recover_step_node(
    state: TaskState,
    runtime: Runtime[TaskRuntimeContext],
) -> dict[str, object]:
    return _with_blocked_source(
        recover_step(state, runtime),
        "recover",
    )


def _checkpoint_step_node(
    state: TaskState,
) -> dict[str, object]:
    return _with_blocked_source(
        checkpoint_step(state),
        "checkpoint",
    )


def _route_from_start(state: TaskState) -> str:
    """根据持久化状态决定任务从哪个节点继续。"""

    return state["phase"]


def _route_by_phase(state: TaskState) -> str:
    """根据节点更新后的 phase 选择下一节点。"""

    return state["phase"]


def build_task_graph() -> StateGraph[
    TaskState,
    TaskRuntimeContext,
    TaskState,
    TaskState,
]:
    """构建长期编程任务状态图。"""

    builder = StateGraph(
        TaskState,
        context_schema=TaskRuntimeContext,
    )

    builder.add_node("initialize", _initialize_node)
    builder.add_node(
        "inspect_repository",
        _inspect_repository_node,
    )
    builder.add_node("plan_task", _plan_task_node)
    builder.add_node("execute_step", _execute_step_node)
    builder.add_node("verify_step", _verify_step_node)
    builder.add_node("review_step", _review_step_node)
    builder.add_node("recover_step", _recover_step_node)
    builder.add_node(
        "checkpoint_step",
        _checkpoint_step_node,
    )

    builder.add_conditional_edges(
        START,
        _route_from_start,
        {
            "initialize": "initialize",
            "inspect": "inspect_repository",
            "plan": "plan_task",
            "execute": "execute_step",
            "verify": "verify_step",
            "review": "review_step",
            "recover": "recover_step",
            "checkpoint": "checkpoint_step",
            "blocked": END,
            "done": END,
        },
    )

    builder.add_conditional_edges(
        "initialize",
        _route_by_phase,
        {
            "inspect": "inspect_repository",
            "blocked": END,
        },
    )

    builder.add_conditional_edges(
        "inspect_repository",
        _route_by_phase,
        {
            "plan": "plan_task",
            "blocked": END,
        },
    )

    builder.add_conditional_edges(
        "plan_task",
        _route_by_phase,
        {
            "execute": "execute_step",
            "blocked": END,
        },
    )

    builder.add_conditional_edges(
        "execute_step",
        _route_by_phase,
        {
            "verify": "verify_step",
            "blocked": END,
        },
    )

    builder.add_conditional_edges(
        "verify_step",
        _route_by_phase,
        {
            "review": "review_step",
            "recover": "recover_step",
            "blocked": END,
        },
    )

    builder.add_conditional_edges(
        "review_step",
        _route_by_phase,
        {
            "checkpoint": "checkpoint_step",
            "recover": "recover_step",
            "blocked": END,
        },
    )

    builder.add_conditional_edges(
        "recover_step",
        _route_by_phase,
        {
            "verify": "verify_step",
            "blocked": END,
        },
    )

    builder.add_conditional_edges(
        "checkpoint_step",
        _route_by_phase,
        {
            "execute": "execute_step",
            "done": END,
            "blocked": END,
        },
    )

    return builder
