from langgraph.runtime import Runtime
from pydantic import TypeAdapter, ValidationError

from long_agent_orchestrator.budget import BudgetUsage
from long_agent_orchestrator.task_runtime import TaskRuntimeContext
from long_agent_orchestrator.task_state import (
    BudgetUsageState,
    RepositoryInspection,
    TaskState,
)
from long_agent_orchestrator.timeouts import (
    READ_ONLY_CLAUDE_TIMEOUT_SECONDS,
)

_INSPECTION_ADAPTER = TypeAdapter(RepositoryInspection)
INSPECTION_SCHEMA = _INSPECTION_ADAPTER.json_schema()


def _budget_usage_from_state(
    usage: BudgetUsageState,
) -> BudgetUsage:
    return BudgetUsage(
        calls=usage["calls"],
        cost_usd=usage["cost_usd"],
        input_tokens=usage["input_tokens"],
        output_tokens=usage["output_tokens"],
        runtime_seconds=usage["runtime_seconds"],
    )


def _budget_usage_to_state(usage: BudgetUsage) -> BudgetUsageState:
    return BudgetUsageState(
        calls=usage.calls,
        cost_usd=usage.cost_usd,
        input_tokens=usage.input_tokens,
        output_tokens=usage.output_tokens,
        total_tokens=usage.total_tokens,
        runtime_seconds=usage.runtime_seconds,
    )


def _error_message(
    *,
    errors: list[str],
    result: str | None,
    stderr: str,
    terminal_reason: str | None,
) -> str:
    if errors:
        return "\n".join(errors)

    if result:
        return result

    if stderr:
        return stderr

    return terminal_reason or "Unknown repository inspection failure"


def inspect_repository(
    state: TaskState,
    runtime: Runtime[TaskRuntimeContext],
) -> dict[str, object]:
    """调用 Claude Code，对目标代码仓库进行只读基础检查。"""

    prompt = """
对当前工作目录进行只读代码仓库检查。

要求：
1. 不得修改、创建或删除任何文件。
2. 使用只读命令检查 Git 状态、当前分支和 HEAD Commit。
3. 查看顶层目录和文件。
4. 判断主要编程语言。
5. 查找常见构建文件和测试目录。
6. 严格按照提供的 JSON Schema 返回结果。
""".strip()

    runtime.context.runner.restore_usage(_budget_usage_from_state(state["budget_usage"]))

    outcome = runtime.context.runner.run(
        prompt,
        json_schema=INSPECTION_SCHEMA,
        max_turns=8,
        effort="max",
        timeout_seconds=READ_ONLY_CLAUDE_TIMEOUT_SECONDS,
        task_id=state["task_id"],
        node_name="inspect_repository",
        metadata={
            "phase": state["phase"],
            "repository_path": state["repository_path"],
        },
    )

    result = outcome.result
    budget_usage = _budget_usage_to_state(outcome.budget_usage)

    common_update: dict[str, object] = {
        "budget_usage": budget_usage,
        "latest_log_path": str(outcome.log_path),
        "claude_session_id": (result.session_id or state["claude_session_id"]),
    }

    if not result.success:
        return {
            **common_update,
            "phase": "blocked",
            "run_status": "blocked",
            "retry_count": state["retry_count"] + 1,
            "consecutive_failures": state["consecutive_failures"] + 1,
            "failure_kind": result.failure_kind or "unknown",
            "last_error": _error_message(
                errors=result.errors,
                result=result.result,
                stderr=result.stderr,
                terminal_reason=result.terminal_reason,
            ),
        }

    if result.structured_output is None:
        return {
            **common_update,
            "phase": "blocked",
            "run_status": "blocked",
            "retry_count": state["retry_count"] + 1,
            "consecutive_failures": state["consecutive_failures"] + 1,
            "failure_kind": "invalid_json",
            "last_error": "Repository inspection returned no structured output",
        }

    try:
        inspection = _INSPECTION_ADAPTER.validate_python(result.structured_output)
    except ValidationError as exc:
        return {
            **common_update,
            "phase": "blocked",
            "run_status": "blocked",
            "retry_count": state["retry_count"] + 1,
            "consecutive_failures": state["consecutive_failures"] + 1,
            "failure_kind": "invalid_json",
            "last_error": str(exc),
        }

    return {
        **common_update,
        "phase": "plan",
        "run_status": "running",
        "repository_inspection": inspection,
        "session_generation": (
            state["session_generation"] + 1
            if result.session_id and result.session_id != state["claude_session_id"]
            else state["session_generation"]
        ),
        "consecutive_failures": 0,
        "failure_kind": None,
        "last_error": None,
    }
