import pytest

from long_agent_orchestrator.task_retry import (
    TaskRetryError,
    prepare_retry_state,
)
from long_agent_orchestrator.task_state import (
    TaskState,
    create_initial_task_state,
)


def _create_blocked_state() -> TaskState:
    state = create_initial_task_state(
        task_id="retry-task",
        repository_path="/workspace/project",
        task_description="测试任务重试",
        base_commit="abc123",
    )
    state["phase"] = "blocked"
    state["run_status"] = "blocked"
    state["blocked_from_phase"] = "execute"
    state["failure_kind"] = "timeout"
    state["last_error"] = "Claude Code timed out"
    state["retry_count"] = 2
    state["consecutive_failures"] = 2
    state["budget_usage"] = {
        "calls": 5,
        "cost_usd": 1.2,
        "input_tokens": 10000,
        "output_tokens": 500,
        "total_tokens": 10500,
        "runtime_seconds": 300.0,
    }
    state["plan"] = [
        {
            "step_id": "step-001",
            "title": "实现功能",
            "description": "实现目标功能。",
            "target_files": ["example.py"],
            "acceptance_criteria": [
                "功能可以正常运行",
            ],
            "verification_commands": [
                "python -m unittest",
            ],
            "dependencies": [],
            "status": "in_progress",
            "attempts": 1,
            "max_attempts": 3,
        }
    ]

    return state


def test_prepare_retry_state_restores_source_phase() -> None:
    state = _create_blocked_state()

    result = prepare_retry_state(state)

    assert result["phase"] == "execute"
    assert result["run_status"] == "running"
    assert result["blocked_from_phase"] is None

    assert result["failure_kind"] is None
    assert result["last_error"] is None
    assert result["consecutive_failures"] == 0

    # 历史累计信息不能被清空。
    assert result["retry_count"] == 2
    assert result["budget_usage"]["calls"] == 5
    assert result["budget_usage"]["total_tokens"] == 10500

    # 当前步骤仍然保持原来的执行进度。
    assert result["plan"][0]["status"] == "in_progress"
    assert result["plan"][0]["attempts"] == 1


def test_prepare_retry_state_requires_blocked_task() -> None:
    state = _create_blocked_state()
    state["phase"] = "execute"
    state["run_status"] = "running"

    with pytest.raises(
        TaskRetryError,
        match="Only blocked tasks",
    ):
        prepare_retry_state(state)


def test_prepare_retry_state_requires_source_phase() -> None:
    state = _create_blocked_state()
    state["blocked_from_phase"] = None

    with pytest.raises(
        TaskRetryError,
        match="no source phase",
    ):
        prepare_retry_state(state)


def test_prepare_retry_state_rejects_structural_failure() -> None:
    state = _create_blocked_state()
    state["failure_kind"] = "permission_denied"

    with pytest.raises(
        TaskRetryError,
        match="not safely retryable",
    ):
        prepare_retry_state(state)
