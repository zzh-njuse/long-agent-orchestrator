import json
import subprocess

from langgraph.runtime import Runtime
from pydantic import BaseModel, ConfigDict, Field, ValidationError

from long_agent_orchestrator.budget import BudgetUsage
from long_agent_orchestrator.permissions import (
    EXECUTION_ALLOWED_TOOLS,
    EXECUTION_PERMISSION_MODE,
)
from long_agent_orchestrator.task_runtime import TaskRuntimeContext
from long_agent_orchestrator.task_state import (
    BudgetUsageState,
    PlanStep,
    TaskState,
)
from long_agent_orchestrator.timeouts import (
    WRITE_CLAUDE_TIMEOUT_SECONDS,
)


class RecoveryReport(BaseModel):
    """Claude Code 修复当前步骤后的结构化报告。

    仅保留真正被消费的语义内容：summary。机械事实不由模型提供：

    - 变更文件由控制器直接从 Git 工作区读取（``_collect_modified_files``），
      历史 ``modified_files`` / ``tests_run`` / ``notes`` 字段经验证后被
      丢弃、从未被读取，因此已从模型面 Schema 移除。
    """

    model_config = ConfigDict(extra="forbid")

    summary: str = Field(min_length=1)


RECOVERY_SCHEMA = RecoveryReport.model_json_schema()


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


def _budget_usage_to_state(
    usage: BudgetUsage,
) -> BudgetUsageState:
    return BudgetUsageState(
        calls=usage.calls,
        cost_usd=usage.cost_usd,
        input_tokens=usage.input_tokens,
        output_tokens=usage.output_tokens,
        total_tokens=usage.total_tokens,
        runtime_seconds=usage.runtime_seconds,
    )


def _copy_plan(plan: list[PlanStep]) -> list[PlanStep]:
    return [step.copy() for step in plan]


def _collect_modified_files(repository_path: str) -> list[str]:
    """读取 Git 工作区中真实发生变动的文件。"""

    try:
        completed = subprocess.run(
            ["git", "status", "--short"],
            cwd=repository_path,
            check=False,
            capture_output=True,
            text=True,
        )
    except OSError:
        return []

    if completed.returncode != 0:
        return []

    modified_files: list[str] = []

    for line in completed.stdout.splitlines():
        if len(line) < 4:
            continue

        path = line[3:].strip()

        if " -> " in path:
            path = path.split(" -> ", maxsplit=1)[1]

        if path:
            modified_files.append(path)

    return sorted(set(modified_files))


def _result_error(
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

    return terminal_reason or "Unknown recovery failure"


def recover_step(
    state: TaskState,
    runtime: Runtime[TaskRuntimeContext],
) -> dict[str, object]:
    """根据失败信息修复当前计划步骤。"""

    plan = _copy_plan(state["plan"])
    current_step_index = state["current_step_index"]

    if not plan:
        return {
            "phase": "blocked",
            "run_status": "blocked",
            "failure_kind": "unknown",
            "last_error": "Recovery plan is empty",
            "consecutive_failures": (state["consecutive_failures"] + 1),
        }

    if current_step_index < 0 or current_step_index >= len(plan):
        return {
            "phase": "blocked",
            "run_status": "blocked",
            "failure_kind": "unknown",
            "last_error": (f"Current step index {current_step_index} is outside the plan range"),
            "consecutive_failures": (state["consecutive_failures"] + 1),
        }

    current_step = plan[current_step_index]

    if current_step["status"] != "in_progress":
        return {
            "phase": "blocked",
            "run_status": "blocked",
            "failure_kind": "unknown",
            "last_error": (
                f"Step {current_step['step_id']} cannot be recovered "
                f"while its status is {current_step['status']}"
            ),
            "consecutive_failures": (state["consecutive_failures"] + 1),
        }

    if current_step["attempts"] >= current_step["max_attempts"]:
        return {
            "plan": plan,
            "phase": "blocked",
            "run_status": "blocked",
            "failure_kind": "process_error",
            "last_error": (
                f"Step {current_step['step_id']} has reached its "
                f"maximum attempt count "
                f"({current_step['max_attempts']})"
            ),
            "consecutive_failures": (state["consecutive_failures"] + 1),
        }

    failure_context = (
        state["last_error"] or state["latest_review_summary"] or state["latest_test_summary"]
    )

    if failure_context is None:
        return {
            "plan": plan,
            "phase": "blocked",
            "run_status": "blocked",
            "failure_kind": "unknown",
            "last_error": "Recovery failure context is missing",
            "consecutive_failures": (state["consecutive_failures"] + 1),
        }

    current_step["attempts"] += 1

    runtime.context.runner.restore_usage(_budget_usage_from_state(state["budget_usage"]))

    prompt = f"""
你正在修复长期自主编程任务中一个未通过验证或审查的步骤。

总体任务：
{state["task_description"]}

当前步骤：
{json.dumps(current_step, ensure_ascii=False, indent=2)}

当前检测到的修改文件：
{json.dumps(state["modified_files"], ensure_ascii=False, indent=2)}

最近一次自动验证结果：
{state["latest_test_summary"] or "无"}

最近一次代码审查结果：
{state["latest_review_summary"] or "无"}

需要解决的失败信息：
{failure_context}

修复要求：
1. 只修复当前步骤，不要提前实施后续步骤。
2. 阅读实际代码、测试和错误输出，定位失败的根本原因。
3. 可以创建和修改完成修复所需的代码或测试文件。
4. 不得通过删除测试、跳过测试或降低验收标准来制造通过结果。
5. 不得执行 git commit、git reset、git clean 或覆盖 Git 历史。
6. 不得修改 .git 目录和 .agent 运行状态目录。
7. 保持仓库现有架构、编码风格和测试方式。
8. 修复后可运行与当前问题直接相关的轻量检查。
9. 不要声称修改了实际上没有修改的文件。
10. 严格按照提供的 JSON Schema 返回修复报告。
""".strip()

    outcome = runtime.context.runner.run(
        prompt,
        json_schema=RECOVERY_SCHEMA,
        max_turns=40,
        resume_session_id=state["claude_session_id"],
        timeout_seconds=WRITE_CLAUDE_TIMEOUT_SECONDS,
        effort="max",
        permission_mode=EXECUTION_PERMISSION_MODE,
        allowed_tools=EXECUTION_ALLOWED_TOOLS,
        task_id=state["task_id"],
        node_name="recover_step",
        metadata={
            "phase": state["phase"],
            "step_id": current_step["step_id"],
            "step_index": current_step_index,
            "attempt": current_step["attempts"],
            "repository_path": state["repository_path"],
        },
    )

    result = outcome.result

    common_update: dict[str, object] = {
        "plan": plan,
        "budget_usage": _budget_usage_to_state(outcome.budget_usage),
        "latest_log_path": str(outcome.log_path),
        "claude_session_id": (result.session_id or state["claude_session_id"]),
    }

    if not result.success:
        return {
            **common_update,
            "phase": "blocked",
            "run_status": "blocked",
            "retry_count": state["retry_count"] + 1,
            "consecutive_failures": (state["consecutive_failures"] + 1),
            "failure_kind": result.failure_kind or "unknown",
            "last_error": _result_error(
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
            "failure_kind": "invalid_json",
            "last_error": "Recovery returned no structured output",
            "consecutive_failures": (state["consecutive_failures"] + 1),
        }

    try:
        RecoveryReport.model_validate(result.structured_output)
    except ValidationError as exc:
        return {
            **common_update,
            "phase": "blocked",
            "run_status": "blocked",
            "failure_kind": "invalid_json",
            "last_error": str(exc),
            "consecutive_failures": (state["consecutive_failures"] + 1),
        }

    actual_modified_files = _collect_modified_files(state["repository_path"])
    all_modified_files = sorted(set(state["modified_files"]) | set(actual_modified_files))

    return {
        **common_update,
        "phase": "verify",
        "run_status": "running",
        "modified_files": all_modified_files,
        "consecutive_failures": 0,
        "failure_kind": None,
        "last_error": None,
    }
