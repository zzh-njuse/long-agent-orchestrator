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


class CriterionReview(BaseModel):
    """单条验收标准的审查结果。"""

    model_config = ConfigDict(extra="forbid")

    criterion_index: int = Field(ge=0)
    passed: bool
    evidence: str = Field(min_length=1)


class ReviewReport(BaseModel):
    """当前计划步骤的审查报告。"""

    model_config = ConfigDict(extra="forbid")

    approved: bool
    summary: str = Field(min_length=1)
    criteria: list[CriterionReview] = Field(min_length=1)
    required_fixes: list[str] = Field(default_factory=list)


REVIEW_SCHEMA = ReviewReport.model_json_schema()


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

    return terminal_reason or "Unknown review failure"


def _validate_review_report(
    report: ReviewReport,
    current_step: PlanStep,
) -> None:
    expected_indexes = set(range(len(current_step["acceptance_criteria"])))
    actual_indexes = [criterion.criterion_index for criterion in report.criteria]

    if len(actual_indexes) != len(set(actual_indexes)):
        raise ValueError("Review contains duplicate criterion indexes")

    if set(actual_indexes) != expected_indexes:
        raise ValueError(
            "Review criterion indexes do not match the current "
            f"acceptance criteria: expected {sorted(expected_indexes)}, "
            f"received {sorted(actual_indexes)}"
        )

    all_criteria_passed = all(criterion.passed for criterion in report.criteria)

    if report.approved:
        if not all_criteria_passed:
            raise ValueError("Approved review contains failed acceptance criteria")

        if report.required_fixes:
            raise ValueError("Approved review cannot contain required fixes")

    elif all_criteria_passed and not report.required_fixes:
        raise ValueError("Rejected review must contain a failed criterion or required fix")


def _format_review_summary(
    report: ReviewReport,
    current_step: PlanStep,
) -> str:
    status = "APPROVED" if report.approved else "REJECTED"

    lines = [
        f"Step {current_step['step_id']} review: {status}",
        report.summary,
    ]

    for criterion_review in sorted(
        report.criteria,
        key=lambda item: item.criterion_index,
    ):
        criterion = current_step["acceptance_criteria"][criterion_review.criterion_index]
        criterion_status = "PASS" if criterion_review.passed else "FAIL"

        lines.extend(
            [
                "",
                (f"Criterion {criterion_review.criterion_index}: {criterion_status}"),
                criterion,
                f"Evidence: {criterion_review.evidence}",
            ]
        )

    if report.required_fixes:
        lines.append("")
        lines.append("Required fixes:")

        for required_fix in report.required_fixes:
            lines.append(f"- {required_fix}")

    return "\n".join(lines)


def review_step(
    state: TaskState,
    runtime: Runtime[TaskRuntimeContext],
) -> dict[str, object]:
    """只读审查当前步骤是否满足验收标准。"""

    plan = _copy_plan(state["plan"])
    current_step_index = state["current_step_index"]

    if not plan:
        return {
            "phase": "blocked",
            "run_status": "blocked",
            "failure_kind": "unknown",
            "last_error": "Review plan is empty",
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
                f"Step {current_step['step_id']} cannot be reviewed "
                f"while its status is {current_step['status']}"
            ),
            "consecutive_failures": (state["consecutive_failures"] + 1),
        }

    if not current_step["acceptance_criteria"]:
        return {
            "phase": "blocked",
            "run_status": "blocked",
            "failure_kind": "unknown",
            "last_error": (f"Step {current_step['step_id']} has no acceptance criteria"),
            "consecutive_failures": (state["consecutive_failures"] + 1),
        }

    if state["latest_test_summary"] is None:
        return {
            "phase": "blocked",
            "run_status": "blocked",
            "failure_kind": "unknown",
            "last_error": "Verification summary is missing",
            "consecutive_failures": (state["consecutive_failures"] + 1),
        }

    runtime.context.runner.restore_usage(_budget_usage_from_state(state["budget_usage"]))

    indexed_criteria = [
        {
            "criterion_index": index,
            "criterion": criterion,
        }
        for index, criterion in enumerate(current_step["acceptance_criteria"])
    ]

    prompt = f"""
你正在审查长期自主编程任务中的一个已执行步骤。

总体任务：
{state["task_description"]}

当前步骤：
{json.dumps(current_step, ensure_ascii=False, indent=2)}

本次任务检测到的修改文件：
{json.dumps(state["modified_files"], ensure_ascii=False, indent=2)}

验收标准及其固定索引：
{json.dumps(indexed_criteria, ensure_ascii=False, indent=2)}

自动验证结果：
{state["latest_test_summary"]}

审查要求：
1. 只读检查当前代码仓库和 Git 工作区，不得修改任何文件。
2. 检查实际代码，不要仅根据执行报告或文件名作出判断。
3. 逐条判断验收标准是否满足。
4. criterion_index 必须使用上面给出的固定索引。
5. 每条标准必须给出具体证据，例如文件、函数、测试结果或行为。
6. 只有所有验收标准均通过且不存在必须修复的问题时，
   approved 才能为 true。
7. 如果 approved 为 false，required_fixes 必须说明具体修复内容。
8. 不得执行 git commit、git reset、git clean 或其他写操作。
9. 严格按照提供的 JSON Schema 返回结果。
""".strip()

    outcome = runtime.context.runner.run(
        prompt,
        json_schema=REVIEW_SCHEMA,
        max_turns=20,
        timeout_seconds=READ_ONLY_CLAUDE_TIMEOUT_SECONDS,
        resume_session_id=state["claude_session_id"],
        effort="max",
        task_id=state["task_id"],
        node_name="review_step",
        metadata={
            "phase": state["phase"],
            "step_id": current_step["step_id"],
            "step_index": current_step_index,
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
            "last_error": "Review returned no structured output",
            "consecutive_failures": (state["consecutive_failures"] + 1),
        }

    try:
        report = ReviewReport.model_validate(result.structured_output)
        _validate_review_report(report, current_step)
    except (ValidationError, ValueError) as exc:
        return {
            **common_update,
            "phase": "blocked",
            "run_status": "blocked",
            "failure_kind": "invalid_json",
            "last_error": str(exc),
            "consecutive_failures": (state["consecutive_failures"] + 1),
        }

    review_summary = _format_review_summary(
        report,
        current_step,
    )

    if not report.approved:
        return {
            **common_update,
            "phase": "recover",
            "run_status": "running",
            "latest_review_summary": review_summary,
            "retry_count": state["retry_count"] + 1,
            "consecutive_failures": (state["consecutive_failures"] + 1),
            "failure_kind": "process_error",
            "last_error": review_summary,
        }

    current_step["status"] = "completed"

    return {
        **common_update,
        "phase": "checkpoint",
        "run_status": "running",
        "latest_review_summary": review_summary,
        "consecutive_failures": 0,
        "failure_kind": None,
        "last_error": None,
    }
