"""autonomous-answer CLI 命令和 status 显示的集成测试。

覆盖：
1. answer 命令没有 pending 时失败
2. answer 命令空 message 失败
3. answer 命令成功写入匹配 response
4. answer 命令可覆盖尚未消费的 response
5. answer 命令不获取主 autonomous.lock
6. 独立 human-input.lock 可以防止并发写
7. status 显示 pending 信息
8. JSON status 包含 pending 信息
9. status 无 pending 时保持旧输出兼容
"""

import json
from pathlib import Path

import pytest

from long_agent_orchestrator.autonomous_state import (
    AutonomousState,
    save_autonomous_state,
)
from long_agent_orchestrator.cli import main
from long_agent_orchestrator.human_input import (
    PendingHumanInput,
    save_pending_human_input,
)


# ── 辅助 ──


def _task_dir(state_root: Path, task_id: str) -> Path:
    """获取任务目录路径。"""
    from long_agent_orchestrator.cli import _task_directory

    return _task_directory(state_root, task_id)


def _save_state(task_dir: Path, *, task_id: str = "answer-test") -> None:
    """保存一个基本的 AutonomousState。"""
    state = AutonomousState(
        task_id=task_id,
        repository_path="/tmp/fake-repo",
        task_description="Test task",
        base_commit="abc123",
    )
    save_autonomous_state(state, task_dir)


def _save_pending(
    task_dir: Path,
    *,
    task_id: str = "answer-test",
    request_id: str = "req-001",
) -> PendingHumanInput:
    """保存一个 pending-human-input.json。"""
    pending = PendingHumanInput(
        schema_version=1,
        request_id=request_id,
        task_id=task_id,
        question="Should we deploy?",
        recommendation="Deploy to staging",
        fallback="Rollback",
        created_at="2026-01-01T00:00:00+00:00",
        deadline="2026-01-02T00:00:00+00:00",
        stage_number=1,
    )
    save_pending_human_input(pending, task_dir)
    return pending


# ══════════════════════════════════════════════════════════════════
# 一、autonomous-answer 命令
# ══════════════════════════════════════════════════════════════════


def test_answer_no_pending_fails(tmp_path: Path) -> None:
    """answer 命令没有 pending 时失败。"""
    state_root = tmp_path / "state"
    task_id = "no-pending-task"
    task_dir = _task_dir(state_root, task_id)
    task_dir.mkdir(parents=True)
    _save_state(task_dir, task_id=task_id)

    exit_code = main(
        [
            "autonomous-answer",
            "--task-id",
            task_id,
            "--state-root",
            str(state_root),
            "--message",
            "Yes",
        ]
    )

    assert exit_code == 2  # ValueError → exit 2


def test_answer_empty_message_fails(tmp_path: Path) -> None:
    """answer 命令空 message 失败。"""
    state_root = tmp_path / "state"
    task_id = "empty-msg-task"
    task_dir = _task_dir(state_root, task_id)
    task_dir.mkdir(parents=True)
    _save_state(task_dir, task_id=task_id)
    _save_pending(task_dir, task_id=task_id)

    exit_code = main(
        [
            "autonomous-answer",
            "--task-id",
            task_id,
            "--state-root",
            str(state_root),
            "--message",
            "   ",  # 空白
        ]
    )

    assert exit_code == 2  # ValueError → exit 2


def test_answer_success_writes_response(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """answer 命令成功写入匹配 response。"""
    state_root = tmp_path / "state"
    task_id = "answer-ok-task"
    task_dir = _task_dir(state_root, task_id)
    task_dir.mkdir(parents=True)
    _save_state(task_dir, task_id=task_id)
    pending = _save_pending(task_dir, task_id=task_id)

    exit_code = main(
        [
            "autonomous-answer",
            "--task-id",
            task_id,
            "--state-root",
            str(state_root),
            "--message",
            "Yes, deploy to staging",
        ]
    )

    captured = capsys.readouterr()
    assert exit_code == 0
    assert "Answer submitted" in captured.out

    # 验证 response 文件
    from long_agent_orchestrator.human_input import load_human_response

    response = load_human_response(task_dir)
    assert response is not None
    assert response.request_id == pending.request_id
    assert response.task_id == pending.task_id
    assert response.message == "Yes, deploy to staging"


def test_answer_overwrites_existing_response(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """answer 命令可覆盖尚未消费的 response。"""
    state_root = tmp_path / "state"
    task_id = "overwrite-task"
    task_dir = _task_dir(state_root, task_id)
    task_dir.mkdir(parents=True)
    _save_state(task_dir, task_id=task_id)
    _save_pending(task_dir, task_id=task_id)

    # 第一次 answer
    exit_code1 = main(
        [
            "autonomous-answer",
            "--task-id",
            task_id,
            "--state-root",
            str(state_root),
            "--message",
            "First answer",
        ]
    )
    assert exit_code1 == 0

    # 第二次 answer（覆盖）
    exit_code2 = main(
        [
            "autonomous-answer",
            "--task-id",
            task_id,
            "--state-root",
            str(state_root),
            "--message",
            "Updated answer",
        ]
    )

    captured = capsys.readouterr()
    assert exit_code2 == 0
    assert "updated" in captured.out.lower()

    # 验证 response 是更新后的
    from long_agent_orchestrator.human_input import load_human_response

    response = load_human_response(task_dir)
    assert response is not None
    assert response.message == "Updated answer"


def test_answer_does_not_acquire_main_lock(tmp_path: Path) -> None:
    """answer 命令不获取主 autonomous.lock。

    验证方式：先获取主锁，answer 命令仍能成功执行。
    """
    from long_agent_orchestrator.autonomous_state import (
        acquire_autonomous_lock,
        release_autonomous_lock,
    )
    from long_agent_orchestrator.human_input import load_human_response

    state_root = tmp_path / "state"
    task_id = "lock-test-task"
    task_dir = _task_dir(state_root, task_id)
    task_dir.mkdir(parents=True)
    _save_state(task_dir, task_id=task_id)
    _save_pending(task_dir, task_id=task_id)

    # 获取主锁
    main_lock_fd = acquire_autonomous_lock(task_dir)
    try:
        # answer 命令应仍能成功（不获取主锁）
        exit_code = main(
            [
                "autonomous-answer",
                "--task-id",
                task_id,
                "--state-root",
                str(state_root),
                "--message",
                "Yes",
            ]
        )
        assert exit_code == 0

        response = load_human_response(task_dir)
        assert response is not None
        assert response.message == "Yes"
    finally:
        release_autonomous_lock(main_lock_fd)


def test_answer_human_input_lock_prevents_concurrency(tmp_path: Path) -> None:
    """独立 human-input.lock 可以防止并发写。"""
    from long_agent_orchestrator.human_input import (
        HumanInputLockAcquireError,
        acquire_human_input_lock,
        release_human_input_lock,
    )

    state_root = tmp_path / "state"
    task_id = "concurrent-task"
    task_dir = _task_dir(state_root, task_id)
    task_dir.mkdir(parents=True)
    _save_state(task_dir, task_id=task_id)
    _save_pending(task_dir, task_id=task_id)

    # 获取 human-input.lock
    lock_fd = acquire_human_input_lock(task_dir)
    try:
        # answer 命令应无法获取 human-input.lock
        exit_code = main(
            [
                "autonomous-answer",
                "--task-id",
                task_id,
                "--state-root",
                str(state_root),
                "--message",
                "Yes",
            ]
        )
        assert exit_code == 2  # HumanInputLockAcquireError → exit 2
    finally:
        release_human_input_lock(lock_fd)


# ══════════════════════════════════════════════════════════════════
# 二、status 显示
# ══════════════════════════════════════════════════════════════════


def test_status_shows_pending_info(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """status 显示 pending 信息。"""
    state_root = tmp_path / "state"
    task_id = "status-pending-task"
    task_dir = _task_dir(state_root, task_id)
    task_dir.mkdir(parents=True)
    _save_state(task_dir, task_id=task_id)
    _save_pending(task_dir, task_id=task_id)

    exit_code = main(
        [
            "autonomous-status",
            "--task-id",
            task_id,
            "--state-root",
            str(state_root),
        ]
    )

    captured = capsys.readouterr()
    assert exit_code == 0
    assert "Waiting for input: True" in captured.out
    assert "Question: Should we deploy?" in captured.out
    assert "Recommendation: Deploy to staging" in captured.out
    assert "Fallback: Rollback" in captured.out
    assert "Deadline: 2026-01-02T00:00:00+00:00" in captured.out
    assert "Request ID: req-001" in captured.out


def test_json_status_includes_pending_info(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """JSON status 包含 pending 信息。"""
    state_root = tmp_path / "state"
    task_id = "json-status-task"
    task_dir = _task_dir(state_root, task_id)
    task_dir.mkdir(parents=True)
    _save_state(task_dir, task_id=task_id)
    _save_pending(task_dir, task_id=task_id)

    exit_code = main(
        [
            "autonomous-status",
            "--task-id",
            task_id,
            "--state-root",
            str(state_root),
            "--json",
        ]
    )

    captured = capsys.readouterr()
    assert exit_code == 0

    payload = json.loads(captured.out)
    assert payload["waiting_for_input"] is True
    assert payload["question"] == "Should we deploy?"
    assert payload["recommendation"] == "Deploy to staging"
    assert payload["fallback"] == "Rollback"
    assert payload["deadline"] == "2026-01-02T00:00:00+00:00"
    assert payload["request_id"] == "req-001"


def test_status_without_pending_compatible(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """status 无 pending 时保持旧输出兼容。"""
    state_root = tmp_path / "state"
    task_id = "no-pending-status-task"
    task_dir = _task_dir(state_root, task_id)
    task_dir.mkdir(parents=True)
    _save_state(task_dir, task_id=task_id)
    # 不保存 pending

    exit_code = main(
        [
            "autonomous-status",
            "--task-id",
            task_id,
            "--state-root",
            str(state_root),
        ]
    )

    captured = capsys.readouterr()
    assert exit_code == 0
    assert "Waiting for input" not in captured.out
    # 旧输出字段仍存在
    assert "Task:" in captured.out
    assert "Status:" in captured.out


def test_json_status_without_pending_compatible(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """JSON status 无 pending 时不包含新字段。"""
    state_root = tmp_path / "state"
    task_id = "json-no-pending-task"
    task_dir = _task_dir(state_root, task_id)
    task_dir.mkdir(parents=True)
    _save_state(task_dir, task_id=task_id)
    # 不保存 pending

    exit_code = main(
        [
            "autonomous-status",
            "--task-id",
            task_id,
            "--state-root",
            str(state_root),
            "--json",
        ]
    )

    captured = capsys.readouterr()
    assert exit_code == 0

    payload = json.loads(captured.out)
    assert "waiting_for_input" not in payload
    assert "question" not in payload
    # 旧字段仍存在
    assert "task_id" in payload
    assert "status" in payload
