import json

import pytest

from long_agent_orchestrator.task_state import create_initial_task_state


def test_create_initial_task_state() -> None:
    state = create_initial_task_state(
        task_id="task-001",
        repository_path="/workspace/project",
        task_description="实现用户登录功能",
        base_commit="abc123",
    )
    assert state["repository_inspection"] is None
    assert state["schema_version"] == 1
    assert state["task_id"] == "task-001"
    assert state["phase"] == "initialize"
    assert state["run_status"] == "pending"

    assert state["base_commit"] == "abc123"
    assert state["checkpoint_commit"] == "abc123"

    assert state["claude_session_id"] is None
    assert state["session_generation"] == 0

    assert state["plan"] == []
    assert state["current_step_index"] == 0

    assert state["budget_usage"]["calls"] == 0
    assert state["budget_usage"]["total_tokens"] == 0
    assert state["blocked_from_phase"] is None


def test_task_state_is_json_serializable() -> None:
    state = create_initial_task_state(
        task_id="task-002",
        repository_path="/workspace/project",
        task_description="修复登录异常",
        base_commit="def456",
    )

    serialized = json.dumps(state, ensure_ascii=False)
    restored = json.loads(serialized)

    assert restored["repository_inspection"] is None
    assert restored["task_id"] == "task-002"
    assert restored["task_description"] == "修复登录异常"
    assert restored["budget_usage"]["total_tokens"] == 0


@pytest.mark.parametrize(
    ("field", "value", "message"),
    [
        ("task_id", " ", "task_id must not be blank"),
        (
            "repository_path",
            "",
            "repository_path must not be blank",
        ),
        (
            "task_description",
            "",
            "task_description must not be blank",
        ),
        ("base_commit", "", "base_commit must not be blank"),
    ],
)
def test_initial_state_rejects_blank_required_fields(
    field: str,
    value: str,
    message: str,
) -> None:
    arguments = {
        "task_id": "task-001",
        "repository_path": "/workspace/project",
        "task_description": "测试任务",
        "base_commit": "abc123",
    }
    arguments[field] = value

    with pytest.raises(ValueError, match=message):
        create_initial_task_state(**arguments)


def test_task_state_accepts_executable_plan_steps() -> None:
    state = create_initial_task_state(
        task_id="task-plan-001",
        repository_path="/workspace/project",
        task_description="实现登录功能",
        base_commit="abc123",
    )

    state["plan"] = [
        {
            "step_id": "step-001",
            "title": "实现登录接口",
            "description": "增加用户登录服务和接口处理。",
            "target_files": [
                "src/auth/service.py",
                "src/auth/routes.py",
            ],
            "acceptance_criteria": [
                "正确凭据可以登录",
                "错误凭据返回明确错误",
            ],
            "verification_commands": [
                "pytest tests/auth",
                "ruff check src/auth tests/auth",
            ],
            "dependencies": [],
            "status": "pending",
            "attempts": 0,
            "max_attempts": 3,
        }
    ]

    step = state["plan"][0]

    assert step["step_id"] == "step-001"
    assert step["status"] == "pending"
    assert step["attempts"] == 0
    assert step["max_attempts"] == 3
    assert step["dependencies"] == []
    assert "pytest tests/auth" in step["verification_commands"]


def test_task_state_records_blocked_source_phase() -> None:
    state = create_initial_task_state(
        task_id="blocked-task",
        repository_path="/workspace/project",
        task_description="测试阻塞来源",
        base_commit="abc123",
    )

    state["phase"] = "blocked"
    state["run_status"] = "blocked"
    state["blocked_from_phase"] = "execute"
    state["failure_kind"] = "timeout"
    state["last_error"] = "Claude Code timed out"

    assert state["phase"] == "blocked"
    assert state["blocked_from_phase"] == "execute"
    assert state["failure_kind"] == "timeout"
