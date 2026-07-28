import json

from langgraph.runtime import Runtime
from pydantic import BaseModel, ConfigDict, Field, ValidationError

from long_agent_orchestrator.budget import BudgetUsage
from long_agent_orchestrator.task_runtime import TaskRuntimeContext
from long_agent_orchestrator.task_state import (
    BudgetUsageState,
    PlanStep,
    TaskState,
)
from long_agent_orchestrator.timeouts import (
    READ_ONLY_CLAUDE_TIMEOUT_SECONDS,
)


class GeneratedPlanStep(BaseModel):
    """模型生成的单个计划步骤。"""

    model_config = ConfigDict(extra="forbid")

    step_id: str = Field(min_length=1)
    title: str = Field(min_length=1)
    description: str = Field(min_length=1)

    target_files: list[str] = Field(default_factory=list)
    acceptance_criteria: list[str] = Field(min_length=1)
    verification_commands: list[str] = Field(min_length=1)
    dependencies: list[str] = Field(default_factory=list)


class GeneratedPlan(BaseModel):
    """模型生成的完整执行计划。"""

    model_config = ConfigDict(extra="forbid")

    steps: list[GeneratedPlanStep] = Field(
        min_length=1,
        max_length=20,
    )


PLAN_SCHEMA = GeneratedPlan.model_json_schema()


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


def _validate_plan_order(plan: GeneratedPlan) -> None:
    """要求依赖步骤已在当前步骤之前定义。"""

    seen_step_ids: set[str] = set()

    for step in plan.steps:
        if step.step_id in seen_step_ids:
            raise ValueError(f"Duplicate step_id: {step.step_id}")

        unknown_dependencies = [
            dependency for dependency in step.dependencies if dependency not in seen_step_ids
        ]

        if unknown_dependencies:
            raise ValueError(
                f"Step {step.step_id} has unavailable dependencies: {unknown_dependencies}"
            )

        seen_step_ids.add(step.step_id)


def _error_message(state: TaskState, result_error: str | None) -> str:
    if result_error:
        return result_error

    return state["last_error"] or "Unknown planning failure"


def plan_task(
    state: TaskState,
    runtime: Runtime[TaskRuntimeContext],
) -> dict[str, object]:
    """根据任务描述和仓库检查结果生成可执行计划。"""

    inspection = state["repository_inspection"]

    if inspection is None:
        return {
            "phase": "blocked",
            "run_status": "blocked",
            "failure_kind": "unknown",
            "last_error": "Repository inspection is missing",
            "consecutive_failures": state["consecutive_failures"] + 1,
        }

    runtime.context.runner.restore_usage(_budget_usage_from_state(state["budget_usage"]))

    prompt = f"""
你正在为一个长期自主编程任务制定执行计划。

任务描述：
{state["task_description"]}

代码仓库检查结果：
{json.dumps(inspection, ensure_ascii=False, indent=2)}

要求：
1. 将任务拆成有限、可独立实施和验证的步骤。
2. 每个步骤只处理一个明确工作单元。
3. step_id 使用 step-001、step-002 这样的稳定格式。
4. dependencies 只能引用当前步骤之前已经定义的 step_id。
5. acceptance_criteria 必须是可检查的完成条件。
6. verification_commands 必须给出实际可执行的测试、构建或检查命令。
7. target_files 可以填写预计文件或模块；不确定时可为空列表。
8. 不得修改任何代码或文件，只生成计划。
9. 严格按照提供的 JSON Schema 返回结果。
""".strip()

    outcome = runtime.context.runner.run(
        prompt,
        json_schema=PLAN_SCHEMA,
        max_turns=12,
        resume_session_id=state["claude_session_id"],
        effort="max",
        timeout_seconds=READ_ONLY_CLAUDE_TIMEOUT_SECONDS,
        task_id=state["task_id"],
        node_name="plan_task",
        metadata={
            "phase": state["phase"],
            "repository_path": state["repository_path"],
        },
    )

    result = outcome.result

    common_update: dict[str, object] = {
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
            "consecutive_failures": state["consecutive_failures"] + 1,
            "failure_kind": result.failure_kind or "unknown",
            "last_error": _error_message(
                state,
                "\n".join(result.errors) if result.errors else result.result,
            ),
        }

    if result.structured_output is None:
        return {
            **common_update,
            "phase": "blocked",
            "run_status": "blocked",
            "failure_kind": "invalid_json",
            "last_error": "Planning returned no structured output",
            "consecutive_failures": state["consecutive_failures"] + 1,
        }

    try:
        generated_plan = GeneratedPlan.model_validate(result.structured_output)
        _validate_plan_order(generated_plan)
    except (ValidationError, ValueError) as exc:
        return {
            **common_update,
            "phase": "blocked",
            "run_status": "blocked",
            "failure_kind": "invalid_json",
            "last_error": str(exc),
            "consecutive_failures": state["consecutive_failures"] + 1,
        }

    plan: list[PlanStep] = [
        PlanStep(
            step_id=step.step_id,
            title=step.title,
            description=step.description,
            target_files=step.target_files,
            acceptance_criteria=step.acceptance_criteria,
            verification_commands=step.verification_commands,
            dependencies=step.dependencies,
            status="pending",
            attempts=0,
            max_attempts=3,
        )
        for step in generated_plan.steps
    ]

    return {
        **common_update,
        "phase": "execute",
        "run_status": "running",
        "plan": plan,
        "current_step_index": 0,
        "consecutive_failures": 0,
        "failure_kind": None,
        "last_error": None,
    }
