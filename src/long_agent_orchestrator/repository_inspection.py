"""Repository inspection with Controller-owned mechanical facts.

Ownership split (audit MB-011):

- The Controller mechanically obtains authoritative repository/Git facts
  (``is_git_repo``, ``working_directory``, ``current_branch``,
  ``head_commit``, ``working_tree_clean``, ``top_level_entries``) by
  running Git itself.  Model output can never override or forge them.
- The model contributes only genuinely semantic inspection that needs
  judgment: ``detected_languages``, ``build_files``,
  ``test_locations``.

Repository/Git facts required for authority fail closed: a Git failure
blocks the task instead of being guessed.  A plain non-git directory is
a truthful mechanical fact, not a failure, and keeps its historical
behavior of continuing to planning.

The assembled in-memory ``RepositoryInspection`` shape is unchanged for
downstream legacy planning and checkpoints.
"""

from __future__ import annotations

import os
from dataclasses import dataclass

from langgraph.runtime import Runtime
from pydantic import BaseModel, ConfigDict, Field, ValidationError

from long_agent_orchestrator.budget import BudgetUsage
from long_agent_orchestrator.checkpoint import (
    GitCheckpointError,
    _is_git_repository,
    _run_git,
    _working_tree_status,
)
from long_agent_orchestrator.task_runtime import TaskRuntimeContext
from long_agent_orchestrator.task_state import (
    BudgetUsageState,
    RepositoryInspection,
    TaskState,
)
from long_agent_orchestrator.timeouts import (
    READ_ONLY_CLAUDE_TIMEOUT_SECONDS,
)


class RepositoryFactsError(RuntimeError):
    """Controller-side collection of authoritative Git facts failed."""


class SemanticRepositoryInspection(
    BaseModel
):
    """Model-owned semantic repository understanding, semantics only.

    Mechanical Git/system facts are deliberately absent: the Controller
    already owns them, so the model can neither echo nor contradict
    them.
    """

    model_config = ConfigDict(
        extra="forbid",
    )

    detected_languages: list[
        str
    ] = Field(
        default_factory=list,
    )

    build_files: list[
        str
    ] = Field(
        default_factory=list,
    )

    test_locations: list[
        str
    ] = Field(
        default_factory=list,
    )


SEMANTIC_INSPECTION_SCHEMA = (
    SemanticRepositoryInspection
    .model_json_schema()
)


@dataclass(
    frozen=True,
)
class MechanicalRepositoryFacts:
    """Controller-derived authoritative repository/Git facts."""

    is_git_repo: bool

    working_directory: str

    current_branch: str

    head_commit: str

    working_tree_clean: bool

    top_level_entries: (
        list[str]
    )


def _top_level_entries(
    repository_path: str,
) -> list[str]:
    try:
        return sorted(
            entry
            for entry in os.listdir(
                repository_path
            )
            if not (
                entry
                .startswith(
                    "."
                )
            )
        )
    except OSError as exc:
        raise RepositoryFactsError(
            "Unable to list repository "
            f"directory {repository_path}: "
            f"{exc}"
        ) from exc


def collect_mechanical_repository_facts(
    repository_path: str,
) -> MechanicalRepositoryFacts:
    """Obtain authoritative repository/Git facts mechanically.

    Reuses the existing checkpoint Git helpers (timeout, no terminal
    prompt).  Missing facts on a real Git repository fail closed; a
    non-git directory reports the truthful absence instead.
    """

    top_level_entries = _top_level_entries(
        repository_path
    )

    if not _is_git_repository(
        repository_path
    ):
        return MechanicalRepositoryFacts(
            is_git_repo=False,
            working_directory=(
                repository_path
            ),
            current_branch="",
            head_commit="",
            working_tree_clean=(
                False
            ),
            top_level_entries=(
                top_level_entries
            ),
        )

    try:
        current_branch = _run_git(
            repository_path,
            "branch",
            "--show-current",
        )

        head_commit = _run_git(
            repository_path,
            "rev-parse",
            "HEAD",
        )

        working_tree_clean = (
            _working_tree_status(
                repository_path
            )
            == ""
        )
    except GitCheckpointError as exc:
        raise RepositoryFactsError(
            "Authoritative Git facts "
            "are required and cannot "
            f"be guessed: {exc}"
        ) from exc

    return MechanicalRepositoryFacts(
        is_git_repo=True,
        working_directory=(
            repository_path
        ),
        current_branch=(
            current_branch
        ),
        head_commit=(
            head_commit
        ),
        working_tree_clean=(
            working_tree_clean
        ),
        top_level_entries=(
            top_level_entries
        ),
    )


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
    """Collect Controller facts, then ask the model for semantic inspection."""

    try:
        facts = (
            collect_mechanical_repository_facts(
                state[
                    "repository_path"
                ]
            )
        )
    except RepositoryFactsError as exc:
        return {
            "phase": "blocked",
            "run_status": "blocked",
            "retry_count": (
                state[
                    "retry_count"
                ]
                + 1
            ),
            "consecutive_failures": (
                state[
                    "consecutive_failures"
                ]
                + 1
            ),
            "failure_kind": (
                "process_error"
            ),
            "last_error": str(
                exc
            ),
        }

    prompt = """
对当前工作目录进行只读代码仓库检查。

要求：
1. 不得修改、创建或删除任何文件。
2. 使用只读命令查看顶层目录、文件结构和常见配置。
3. 判断主要编程语言。
4. 查找常见构建文件和测试目录。
5. Git 状态、当前分支和 HEAD Commit 由外层控制器直接读取，无需你提供，也不要在结果中包含。
6. 严格按照提供的 JSON Schema 返回结果。
""".strip()

    runtime.context.runner.restore_usage(_budget_usage_from_state(state["budget_usage"]))

    outcome = runtime.context.runner.run(
        prompt,
        json_schema=SEMANTIC_INSPECTION_SCHEMA,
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
        semantic = (
            SemanticRepositoryInspection
            .model_validate(
                result
                .structured_output
            )
        )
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

    # The Controller assembles the final inspection object: mechanical
    # Git/system facts from its own collection, semantic understanding
    # from the model.  The model has no field through which it could
    # override a Git fact.
    inspection = RepositoryInspection(
        is_git_repo=(
            facts
            .is_git_repo
        ),
        working_directory=(
            facts
            .working_directory
        ),
        current_branch=(
            facts
            .current_branch
        ),
        head_commit=(
            facts
            .head_commit
        ),
        working_tree_clean=(
            facts
            .working_tree_clean
        ),
        top_level_entries=(
            facts
            .top_level_entries
        ),
        detected_languages=(
            semantic
            .detected_languages
        ),
        build_files=(
            semantic
            .build_files
        ),
        test_locations=(
            semantic
            .test_locations
        ),
    )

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
