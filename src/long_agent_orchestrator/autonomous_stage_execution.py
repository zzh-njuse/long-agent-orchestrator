from pathlib import Path

from long_agent_orchestrator.stage_result import (
    StageResultDocument,
    StageResultSnapshot,
)
from long_agent_orchestrator.stage_runner import (
    NO_MARKER_RESULT,
    StageResult,
    resolve_stage_result_from_json,
)


def _structured_stage_result_contract(
    repository_path: Path,
    *,
    expected_stage_number: int,
) -> str:
    """构建每次 Claude 调用都必须遵守的结构化结果协议。

    该协议在 _run_single_stage 中统一追加，因此覆盖：
    - autonomous-start 首阶段
    - 正常新阶段
    - max_turns recovery
    - 兼容 resume 路径
    """
    target = (
        repository_path
        / "docs"
        / "agent"
        / "STAGE_RESULT.json"
    )

    return (
        "## Structured Stage Result Protocol (REQUIRED)\n"
        "\n"
        "Before sending your final response for this invocation, you MUST "
        "create or replace the following file:\n"
        f"{target}\n"
        "\n"
        "This JSON file is the authoritative source for stage completion. "
        "A completion marker in your response is not sufficient.\n"
        "\n"
        "Write valid JSON only, without Markdown fences or comments, using "
        "this exact structure:\n"
        "{\n"
        '  "schema_version": 1,\n'
        f'  "stage_number": {expected_stage_number},\n'
        '  "outcome": "stage_complete",\n'
        '  "summary": "Non-empty summary of work completed in this stage",\n'
        '  "verification": {\n'
        '    "passed": true,\n'
        '    "commands": ["actual verification command that was run"]\n'
        "  },\n"
        '  "human_request": null\n'
        "}\n"
        "\n"
        "Rules:\n"
        f"1. stage_number MUST be exactly {expected_stage_number}.\n"
        "2. outcome MUST be either stage_complete or task_complete.\n"
        "3. Use task_complete only when the entire original task is finished "
        "and verified.\n"
        "4. summary MUST be a non-empty string.\n"
        "5. verification.passed MUST reflect the actual verification result.\n"
        "6. verification.commands MUST list the actual commands you ran; "
        "use [] only when no command was applicable.\n"
        "7. human_request MUST be null when no human decision is required.\n"
        "8. When a human decision is required, outcome MUST be "
        "stage_complete and human_request MUST be:\n"
        "{\n"
        '  "question": "Non-empty question",\n'
        '  "recommendation": "Non-empty recommendation",\n'
        '  "fallback": "Non-empty fallback action"\n'
        "}\n"
        "9. task_complete MUST always use human_request: null.\n"
        "10. task_complete MUST use verification.passed: true. A stage with "
        "failing verification may use stage_complete with verification.passed: false.\n"
        "11. You MUST update this file during this invocation even when a "
        "file from an earlier stage already exists.\n"
        "12. Do not add unknown fields.\n"
        "13. Continue updating HANDOFF.md and DECISIONS.md according to the "
        "stage guardrails; those documents remain human-readable handoff "
        "records, but they do not replace this JSON file.\n"
    )


def _resolve_stage_result_after_run(
    *,
    repository_path: Path,
    expected_stage_number: int,
    snapshot: StageResultSnapshot,
    outcome_success: bool,
    failure_kind: str | None,
    error_text: str,
    require_stage_result_update: bool = True,
) -> tuple[
    StageResult,
    StageResultDocument | None,
    str | None,
    str | None,
]:
    """解释一次 Claude 调用后的结构化阶段结果。

    返回：
        (stage_result, stage_document, last_error, effective_failure_kind)

    max_turns / context_limit 的特殊规则：
    - 若本次调用已经创建或更新了合法 STAGE_RESULT.json，接受该结果；
    - 否则保留原失败类型，交给 fresh-session finalizer 处理。

    这样可避免 Claude 已完成并写入结构化结果，却因为在最终回复前
    达到 turn 上限而被迫进行一次无意义 recovery。
    """
    if failure_kind in {"max_turns", "context_limit", "idle_timeout", "timeout"}:
        (
            candidate_result,
            _resolve_error,
            candidate_document,
        ) = resolve_stage_result_from_json(
            repository_path,
            expected_stage_number=expected_stage_number,
            snapshot=snapshot,
            require_update=require_stage_result_update,
        )

        if (
            candidate_result.is_stage_complete
            or candidate_result.is_task_complete
        ):
            return candidate_result, candidate_document, None, None

        return NO_MARKER_RESULT, None, None, failure_kind

    if not outcome_success:
        last_error = error_text[:500] if error_text else None
        return NO_MARKER_RESULT, None, last_error, failure_kind

    stage_result, resolve_error, stage_document = (
        resolve_stage_result_from_json(
            repository_path,
            expected_stage_number=expected_stage_number,
            snapshot=snapshot,
            require_update=require_stage_result_update,
        )
    )

    if stage_result.is_stage_result_invalid:
        return stage_result, None, resolve_error, failure_kind

    return stage_result, stage_document, None, failure_kind
