from typing import Literal, TypedDict

TaskPhase = Literal[
    "initialize",
    "inspect",
    "plan",
    "execute",
    "verify",
    "review",
    "checkpoint",
    "recover",
    "blocked",
    "done",
]

RetryablePhase = Literal[
    "initialize",
    "inspect",
    "plan",
    "execute",
    "verify",
    "review",
    "checkpoint",
    "recover",
]

RunStatus = Literal[
    "pending",
    "running",
    "retrying",
    "blocked",
    "completed",
    "failed",
]

StepStatus = Literal[
    "pending",
    "in_progress",
    "completed",
    "failed",
    "skipped",
]


class PlanStep(TypedDict):
    """计划中的一个有限、可执行、可验证的工作单元。"""

    step_id: str
    title: str
    description: str

    target_files: list[str]
    acceptance_criteria: list[str]
    verification_commands: list[str]
    dependencies: list[str]

    status: StepStatus
    attempts: int
    max_attempts: int


class BudgetUsageState(TypedDict):
    """可以直接保存到 LangGraph Checkpoint 的预算数据。"""

    calls: int
    cost_usd: float
    input_tokens: int
    output_tokens: int
    total_tokens: int
    runtime_seconds: float


class RepositoryInspection(TypedDict):
    """代码仓库基础检查结果。"""

    is_git_repo: bool
    working_directory: str
    current_branch: str
    head_commit: str
    working_tree_clean: bool
    top_level_entries: list[str]
    detected_languages: list[str]
    build_files: list[str]
    test_locations: list[str]


class TaskState(TypedDict):
    """长期编程任务的完整持久化状态。"""

    schema_version: int

    task_id: str
    repository_path: str
    task_description: str

    phase: TaskPhase
    run_status: RunStatus

    plan: list[PlanStep]
    current_step_index: int

    base_commit: str
    checkpoint_commit: str

    claude_session_id: str | None
    session_generation: int

    retry_count: int
    consecutive_failures: int
    last_error: str | None
    failure_kind: str | None
    blocked_from_phase: RetryablePhase | None

    budget_usage: BudgetUsageState

    repository_inspection: RepositoryInspection | None
    modified_files: list[str]
    latest_log_path: str | None
    latest_test_summary: str | None
    latest_review_summary: str | None


def create_initial_task_state(
    *,
    task_id: str,
    repository_path: str,
    task_description: str,
    base_commit: str,
) -> TaskState:
    """创建一个尚未开始执行的新任务状态。"""

    if not task_id.strip():
        raise ValueError("task_id must not be blank")

    if not repository_path.strip():
        raise ValueError("repository_path must not be blank")

    if not task_description.strip():
        raise ValueError("task_description must not be blank")

    if not base_commit.strip():
        raise ValueError("base_commit must not be blank")

    return TaskState(
        schema_version=1,
        task_id=task_id,
        repository_path=repository_path,
        task_description=task_description,
        phase="initialize",
        run_status="pending",
        plan=[],
        current_step_index=0,
        base_commit=base_commit,
        checkpoint_commit=base_commit,
        claude_session_id=None,
        session_generation=0,
        retry_count=0,
        consecutive_failures=0,
        last_error=None,
        failure_kind=None,
        blocked_from_phase=None,
        budget_usage=BudgetUsageState(
            calls=0,
            cost_usd=0.0,
            input_tokens=0,
            output_tokens=0,
            total_tokens=0,
            runtime_seconds=0.0,
        ),
        repository_inspection=None,
        modified_files=[],
        latest_log_path=None,
        latest_test_summary=None,
        latest_review_summary=None,
    )
