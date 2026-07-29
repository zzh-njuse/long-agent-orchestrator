"""human_input 模块的单元测试。

覆盖：
1. 三个字段均为 None 时返回无需决策
2. 完整 Question/Recommendation/Fallback 解析成功
3. 缺 Question 失败
4. 缺 Recommendation 失败
5. 缺 Fallback 失败
6. 部分字段为 None 失败
7. pending 原子保存和读取
8. response 原子保存和读取
9. consume 匹配 response 成功并删除文件
10. request_id 不匹配时拒绝消费
11. task_id 不匹配时拒绝消费
12. clear 不存在文件时成功
13. wait 函数收到匹配回答后返回并消费
14. wait 函数忽略不匹配回答
15. wait 函数超时返回 None
16. wait 测试不真实 sleep
17. human-input.lock 可以防止并发写
18. HANDOFF.md 不存在时抛 FileNotFoundError
19. Human decision 段缺失时抛 ValueError
20. 空字段时抛 ValueError
"""

import json
from pathlib import Path

import pytest

from long_agent_orchestrator.handoff_docs import (
    create_all_dev_docs,
    update_handoff_md,
)
from long_agent_orchestrator.human_input import (
    HumanDecision,
    HumanInputLockAcquireError,
    HumanResponse,
    PendingHumanInput,
    acquire_human_input_lock,
    clear_human_response,
    clear_pending_human_input,
    consume_human_response,
    load_human_response,
    load_pending_human_input,
    make_human_response,
    make_pending_human_input,
    read_human_decision,
    release_human_input_lock,
    save_human_response,
    save_pending_human_input,
    wait_for_human_response,
)

# ── 辅助 ──


def _repo_path(tmp_path: Path) -> Path:
    return tmp_path / "repo"


def _create_repo_with_handoff(
    tmp_path: Path,
    *,
    human_decision: str = "None",
) -> Path:
    """创建带开发文档的仓库，返回仓库路径。"""
    repo = _repo_path(tmp_path)
    create_all_dev_docs(
        repo,
        task_description="Test task",
        repository_path_str=str(repo),
        base_commit="abc123",
    )
    if human_decision != "None":
        update_handoff_md(
            repo,
            overall_progress="In progress",
            completed_this_stage="Some work",
            current_architecture="Same",
            verification="Tests pass",
            known_issues="None",
            next_actions="Continue",
            human_decision=human_decision,
        )
    return repo


def _make_pending(
    *,
    task_id: str = "test-task",
    request_id: str = "req-001",
    stage_number: int = 1,
) -> PendingHumanInput:
    return PendingHumanInput(
        schema_version=1,
        request_id=request_id,
        task_id=task_id,
        question="Should we deploy?",
        recommendation="Deploy to staging",
        fallback="Rollback",
        created_at="2026-01-01T00:00:00+00:00",
        deadline=None,
        stage_number=stage_number,
    )


def _make_response(
    *,
    request_id: str = "req-001",
    task_id: str = "test-task",
    message: str = "Yes, deploy",
) -> HumanResponse:
    return HumanResponse(
        schema_version=1,
        request_id=request_id,
        task_id=task_id,
        message=message,
        created_at="2026-01-01T00:01:00+00:00",
    )


# ══════════════════════════════════════════════════════════════════
# 一、read_human_decision
# ══════════════════════════════════════════════════════════════════


def test_all_none_returns_no_decision(tmp_path: Path) -> None:
    """三个字段均为 None 时返回无需决策。"""
    repo = _create_repo_with_handoff(tmp_path)
    result = read_human_decision(repo)
    assert result is None


def test_full_fields_parse_success(tmp_path: Path) -> None:
    """完整 Question/Recommendation/Fallback 解析成功。"""
    repo = _create_repo_with_handoff(
        tmp_path,
        human_decision=(
            "Question: Should we deploy?\n"
            "Recommendation: Deploy to staging.\n"
            "Fallback: Rollback."
        ),
    )
    result = read_human_decision(repo)
    assert result is not None
    assert result.question == "Should we deploy?"
    assert result.recommendation == "Deploy to staging."
    assert result.fallback == "Rollback."


def test_missing_question_fails(tmp_path: Path) -> None:
    """缺 Question 失败。"""
    repo = _create_repo_with_handoff(
        tmp_path,
        human_decision=(
            "Recommendation: Deploy to staging.\n"
            "Fallback: Rollback."
        ),
    )
    with pytest.raises(ValueError, match="missing"):
        read_human_decision(repo)


def test_missing_recommendation_fails(tmp_path: Path) -> None:
    """缺 Recommendation 失败。"""
    repo = _create_repo_with_handoff(
        tmp_path,
        human_decision=(
            "Question: Should we deploy?\n"
            "Fallback: Rollback."
        ),
    )
    with pytest.raises(ValueError, match="missing"):
        read_human_decision(repo)


def test_missing_fallback_fails(tmp_path: Path) -> None:
    """缺 Fallback 失败。"""
    repo = _create_repo_with_handoff(
        tmp_path,
        human_decision=(
            "Question: Should we deploy?\n"
            "Recommendation: Deploy to staging."
        ),
    )
    with pytest.raises(ValueError, match="missing"):
        read_human_decision(repo)


def test_partial_none_fails(tmp_path: Path) -> None:
    """部分字段为 None 失败。"""
    repo = _create_repo_with_handoff(
        tmp_path,
        human_decision=(
            "Question: Should we deploy?\n"
            "Recommendation: None\n"
            "Fallback: Rollback."
        ),
    )
    with pytest.raises(ValueError, match="None"):
        read_human_decision(repo)


def test_none_case_insensitive(tmp_path: Path) -> None:
    """None 判断忽略大小写。"""
    repo = _create_repo_with_handoff(
        tmp_path,
        human_decision=(
            "Question: NONE\n"
            "Recommendation: none\n"
            "Fallback: None"
        ),
    )
    result = read_human_decision(repo)
    assert result is None


def test_none_with_whitespace(tmp_path: Path) -> None:
    """None 判断忽略前后空白。"""
    repo = _create_repo_with_handoff(
        tmp_path,
        human_decision=(
            "Question:  None  \n"
            "Recommendation:  None  \n"
            "Fallback:  None  "
        ),
    )
    result = read_human_decision(repo)
    assert result is None


def test_empty_field_fails(tmp_path: Path) -> None:
    """空字段时抛 ValueError。"""
    repo = _create_repo_with_handoff(
        tmp_path,
        human_decision=(
            "Question:\n"
            "Recommendation: Deploy.\n"
            "Fallback: Rollback."
        ),
    )
    with pytest.raises(ValueError, match="empty"):
        read_human_decision(repo)


def test_handoff_not_found(tmp_path: Path) -> None:
    """HANDOFF.md 不存在时抛 FileNotFoundError。"""
    repo = _repo_path(tmp_path)
    # 不创建任何文件
    with pytest.raises(FileNotFoundError):
        read_human_decision(repo)


def test_missing_human_decision_section(tmp_path: Path) -> None:
    """Human decision 段缺失时抛 ValueError。"""
    repo = _repo_path(tmp_path)
    repo.mkdir(parents=True, exist_ok=True)
    agent_dir = repo / "docs" / "agent"
    agent_dir.mkdir(parents=True, exist_ok=True)
    handoff = agent_dir / "HANDOFF.md"
    # 写一个没有 Human decision 段的 HANDOFF.md
    handoff.write_text(
        "# Handoff\n\n## Overall progress\nDone.\n",
        encoding="utf-8",
    )
    with pytest.raises(ValueError, match="Human decision"):
        read_human_decision(repo)


def test_chinese_content(tmp_path: Path) -> None:
    """支持中文内容。"""
    repo = _create_repo_with_handoff(
        tmp_path,
        human_decision=(
            "Question: 是否部署到生产环境？\n"
            "Recommendation: 先部署到预发布环境验证。\n"
            "Fallback: 回滚到上一版本。"
        ),
    )
    result = read_human_decision(repo)
    assert result is not None
    assert result.question == "是否部署到生产环境？"
    assert result.recommendation == "先部署到预发布环境验证。"
    assert result.fallback == "回滚到上一版本。"


# ══════════════════════════════════════════════════════════════════
# 二、pending/response 文件操作
# ══════════════════════════════════════════════════════════════════


def test_pending_atomic_save_and_load(tmp_path: Path) -> None:
    """pending 原子保存和读取。"""
    task_dir = tmp_path / "tasks" / "test"
    task_dir.mkdir(parents=True)

    pending = _make_pending()
    save_pending_human_input(pending, task_dir)

    loaded = load_pending_human_input(task_dir)
    assert loaded is not None
    assert loaded.request_id == pending.request_id
    assert loaded.task_id == pending.task_id
    assert loaded.question == pending.question
    assert loaded.recommendation == pending.recommendation
    assert loaded.fallback == pending.fallback
    assert loaded.created_at == pending.created_at
    assert loaded.deadline == pending.deadline
    assert loaded.stage_number == pending.stage_number
    assert loaded.schema_version == 1


def test_response_atomic_save_and_load(tmp_path: Path) -> None:
    """response 原子保存和读取。"""
    task_dir = tmp_path / "tasks" / "test"
    task_dir.mkdir(parents=True)

    response = _make_response()
    save_human_response(response, task_dir)

    loaded = load_human_response(task_dir)
    assert loaded is not None
    assert loaded.request_id == response.request_id
    assert loaded.task_id == response.task_id
    assert loaded.message == response.message
    assert loaded.created_at == response.created_at
    assert loaded.schema_version == 1


def test_consume_matching_response_succeeds(tmp_path: Path) -> None:
    """consume 匹配 response 成功并删除文件。"""
    task_dir = tmp_path / "tasks" / "test"
    task_dir.mkdir(parents=True)

    pending = _make_pending()
    save_pending_human_input(pending, task_dir)

    response = _make_response(
        request_id=pending.request_id,
        task_id=pending.task_id,
    )
    save_human_response(response, task_dir)

    # consume
    result = consume_human_response(task_dir, pending)
    assert result is not None
    assert result.message == "Yes, deploy"

    # response 文件应已删除
    assert load_human_response(task_dir) is None


def test_consume_request_id_mismatch_rejected(tmp_path: Path) -> None:
    """request_id 不匹配时拒绝消费。"""
    task_dir = tmp_path / "tasks" / "test"
    task_dir.mkdir(parents=True)

    pending = _make_pending(request_id="req-001")
    save_pending_human_input(pending, task_dir)

    response = _make_response(request_id="req-999", task_id=pending.task_id)
    save_human_response(response, task_dir)

    result = consume_human_response(task_dir, pending)
    assert result is None

    # response 文件应保留
    assert load_human_response(task_dir) is not None


def test_consume_task_id_mismatch_rejected(tmp_path: Path) -> None:
    """task_id 不匹配时拒绝消费。"""
    task_dir = tmp_path / "tasks" / "test"
    task_dir.mkdir(parents=True)

    pending = _make_pending(task_id="task-A")
    save_pending_human_input(pending, task_dir)

    response = _make_response(
        request_id=pending.request_id,
        task_id="task-B",
    )
    save_human_response(response, task_dir)

    result = consume_human_response(task_dir, pending)
    assert result is None

    # response 文件应保留
    assert load_human_response(task_dir) is not None


def test_clear_pending_nonexistent_ok(tmp_path: Path) -> None:
    """clear pending 不存在文件时成功。"""
    task_dir = tmp_path / "tasks" / "test"
    task_dir.mkdir(parents=True)
    # 不应抛异常
    clear_pending_human_input(task_dir)


def test_clear_response_nonexistent_ok(tmp_path: Path) -> None:
    """clear response 不存在文件时成功。"""
    task_dir = tmp_path / "tasks" / "test"
    task_dir.mkdir(parents=True)
    # 不应抛异常
    clear_human_response(task_dir)


def test_pending_json_utf8_chinese(tmp_path: Path) -> None:
    """JSON 使用 UTF-8，保留中文。"""
    task_dir = tmp_path / "tasks" / "test"
    task_dir.mkdir(parents=True)

    pending = PendingHumanInput(
        schema_version=1,
        request_id="req-cn",
        task_id="task-cn",
        question="是否部署？",
        recommendation="先验证再部署",
        fallback="回滚",
        created_at="2026-01-01T00:00:00+00:00",
        deadline=None,
        stage_number=1,
    )
    save_pending_human_input(pending, task_dir)

    # 直接读文件确认 UTF-8
    path = task_dir / "pending-human-input.json"
    raw = path.read_text(encoding="utf-8")
    assert "是否部署？" in raw

    loaded = load_pending_human_input(task_dir)
    assert loaded is not None
    assert loaded.question == "是否部署？"


def test_pending_schema_version_mismatch(tmp_path: Path) -> None:
    """pending schema_version 不匹配时抛 ValueError。"""
    task_dir = tmp_path / "tasks" / "test"
    task_dir.mkdir(parents=True)

    path = task_dir / "pending-human-input.json"
    path.write_text(
        json.dumps(
            {
                "schema_version": 999,
                "request_id": "req-1",
                "task_id": "task-1",
                "question": "Q",
                "recommendation": "R",
                "fallback": "F",
                "created_at": "2026-01-01T00:00:00+00:00",
                "deadline": None,
                "stage_number": 1,
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )

    with pytest.raises(ValueError, match="schema_version"):
        load_pending_human_input(task_dir)


def test_response_schema_version_mismatch(tmp_path: Path) -> None:
    """response schema_version 不匹配时抛 ValueError。"""
    task_dir = tmp_path / "tasks" / "test"
    task_dir.mkdir(parents=True)

    path = task_dir / "human-response.json"
    path.write_text(
        json.dumps(
            {
                "schema_version": 999,
                "request_id": "req-1",
                "task_id": "task-1",
                "message": "Yes",
                "created_at": "2026-01-01T00:00:00+00:00",
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )

    with pytest.raises(ValueError, match="schema_version"):
        load_human_response(task_dir)


def test_pending_missing_required_field(tmp_path: Path) -> None:
    """pending 缺必需字段时抛 ValueError。"""
    task_dir = tmp_path / "tasks" / "test"
    task_dir.mkdir(parents=True)

    path = task_dir / "pending-human-input.json"
    path.write_text(
        json.dumps(
            {
                "schema_version": 1,
                "request_id": "req-1",
                # 缺 task_id
                "question": "Q",
                "recommendation": "R",
                "fallback": "F",
                "created_at": "2026-01-01T00:00:00+00:00",
                "deadline": None,
                "stage_number": 1,
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )

    with pytest.raises(ValueError, match="missing required fields"):
        load_pending_human_input(task_dir)


# ══════════════════════════════════════════════════════════════════
# 三、make_pending_human_input / make_human_response
# ══════════════════════════════════════════════════════════════════


def test_make_pending_generates_request_id() -> None:
    """make_pending_human_input 自动生成不可预测的 request_id。"""
    decision = HumanDecision(
        question="Q", recommendation="R", fallback="F"
    )
    p1 = make_pending_human_input(
        task_id="t1", decision=decision, stage_number=1
    )
    p2 = make_pending_human_input(
        task_id="t1", decision=decision, stage_number=1
    )
    assert p1.request_id != p2.request_id
    assert p1.schema_version == 1
    assert p1.created_at  # 非空


def test_make_response_generates_timestamp() -> None:
    """make_human_response 自动生成时间戳。"""
    r = make_human_response(
        request_id="req-1", task_id="t1", message="Yes"
    )
    assert r.schema_version == 1
    assert r.created_at  # 非空


# ══════════════════════════════════════════════════════════════════
# 四、human-input.lock
# ══════════════════════════════════════════════════════════════════


def test_human_input_lock_prevents_concurrent(tmp_path: Path) -> None:
    """human-input.lock 可以防止并发写。"""
    task_dir = tmp_path / "tasks" / "test"
    task_dir.mkdir(parents=True)

    fd1 = acquire_human_input_lock(task_dir)
    try:
        with pytest.raises(HumanInputLockAcquireError):
            acquire_human_input_lock(task_dir)
    finally:
        release_human_input_lock(fd1)

    # 释放后可以重新获取
    fd2 = acquire_human_input_lock(task_dir)
    release_human_input_lock(fd2)


# ══════════════════════════════════════════════════════════════════
# 五、wait_for_human_response
# ══════════════════════════════════════════════════════════════════


def test_wait_receives_matching_response(tmp_path: Path) -> None:
    """wait 函数收到匹配回答后返回并消费。"""
    task_dir = tmp_path / "tasks" / "test"
    task_dir.mkdir(parents=True)

    pending = _make_pending()
    save_pending_human_input(pending, task_dir)

    response = _make_response(
        request_id=pending.request_id,
        task_id=pending.task_id,
    )

    # 用注入的时钟和 sleep 模拟：
    # 第一次轮询时无 response，sleep 后写入 response，第二次轮询时消费
    call_count = 0

    def fake_monotonic() -> float:
        nonlocal call_count
        return float(call_count)

    def fake_sleep(seconds: float) -> None:
        nonlocal call_count
        call_count += 1
        if call_count == 1:
            # 在第一次 sleep 后写入 response
            save_human_response(response, task_dir)

    result = wait_for_human_response(
        task_dir,
        pending,
        timeout_seconds=10.0,
        poll_interval_seconds=1.0,
        sleep_fn=fake_sleep,
        monotonic_fn=fake_monotonic,
    )

    assert result is not None
    assert result.message == "Yes, deploy"
    # response 已被消费
    assert load_human_response(task_dir) is None


def test_wait_ignores_mismatched_response(tmp_path: Path) -> None:
    """wait 函数忽略不匹配回答。"""
    task_dir = tmp_path / "tasks" / "test"
    task_dir.mkdir(parents=True)

    pending = _make_pending(request_id="req-correct")
    save_pending_human_input(pending, task_dir)

    # 写入不匹配的 response
    wrong_response = _make_response(
        request_id="req-wrong",
        task_id=pending.task_id,
    )
    save_human_response(wrong_response, task_dir)

    monotonic_values = [0.0, 0.5, 15.0]  # 超时
    monotonic_index = 0

    def fake_monotonic() -> float:
        nonlocal monotonic_index
        if monotonic_index < len(monotonic_values):
            val = monotonic_values[monotonic_index]
            monotonic_index += 1
            return val
        return 15.0  # 超时

    def fake_sleep(seconds: float) -> None:
        pass

    result = wait_for_human_response(
        task_dir,
        pending,
        timeout_seconds=10.0,
        poll_interval_seconds=1.0,
        sleep_fn=fake_sleep,
        monotonic_fn=fake_monotonic,
    )

    assert result is None
    # 不匹配的 response 应保留
    assert load_human_response(task_dir) is not None


def test_wait_timeout_returns_none(tmp_path: Path) -> None:
    """wait 函数超时返回 None。"""
    task_dir = tmp_path / "tasks" / "test"
    task_dir.mkdir(parents=True)

    pending = _make_pending()
    save_pending_human_input(pending, task_dir)

    # 不写入任何 response
    monotonic_values = [0.0, 0.5, 1.0, 1.5, 100.0]  # 直接超时
    monotonic_index = 0

    def fake_monotonic() -> float:
        nonlocal monotonic_index
        if monotonic_index < len(monotonic_values):
            val = monotonic_values[monotonic_index]
            monotonic_index += 1
            return val
        return 100.0

    def fake_sleep(seconds: float) -> None:
        pass

    result = wait_for_human_response(
        task_dir,
        pending,
        timeout_seconds=5.0,
        poll_interval_seconds=1.0,
        sleep_fn=fake_sleep,
        monotonic_fn=fake_monotonic,
    )

    assert result is None


def test_wait_no_real_sleep(tmp_path: Path) -> None:
    """wait 测试不真实 sleep — 验证注入的函数被调用而非 time.sleep。"""
    task_dir = tmp_path / "tasks" / "test"
    task_dir.mkdir(parents=True)

    pending = _make_pending()
    save_pending_human_input(pending, task_dir)

    sleep_called = False

    def fake_sleep(seconds: float) -> None:
        nonlocal sleep_called
        sleep_called = True
        # 立即超时
        raise RuntimeError("should not actually sleep")

    def fake_monotonic() -> float:
        return 0.0  # 永远不超时，但 sleep 会抛

    with pytest.raises(RuntimeError, match="should not actually sleep"):
        wait_for_human_response(
            task_dir,
            pending,
            timeout_seconds=100.0,
            poll_interval_seconds=1.0,
            sleep_fn=fake_sleep,
            monotonic_fn=fake_monotonic,
        )

    assert sleep_called



def test_pending_input_type_round_trip(tmp_path: Path) -> None:
    task_dir = tmp_path / "tasks" / "typed"
    task_dir.mkdir(parents=True)

    pending = PendingHumanInput(
        schema_version=1,
        request_id="revision-1",
        task_id="task-1",
        question="Approve the proposed PLAN revision?",
        recommendation="Review the semantic changes.",
        fallback="No automatic fallback",
        created_at="2026-07-29T00:00:00+00:00",
        deadline=None,
        stage_number=1,
        input_type="plan_revision",
    )

    save_pending_human_input(pending, task_dir)
    loaded = load_pending_human_input(task_dir)

    assert loaded is not None
    assert loaded.input_type == "plan_revision"

    payload = json.loads(
        (task_dir / "pending-human-input.json").read_text(
            encoding="utf-8"
        )
    )
    assert payload["input_type"] == "plan_revision"


def test_old_pending_without_input_type_defaults_to_stage_decision(
    tmp_path: Path,
) -> None:
    task_dir = tmp_path / "tasks" / "legacy"
    task_dir.mkdir(parents=True)

    path = task_dir / "pending-human-input.json"
    path.write_text(
        json.dumps(
            {
                "schema_version": 1,
                "request_id": "legacy-request",
                "task_id": "legacy-task",
                "question": "Continue?",
                "recommendation": "Continue",
                "fallback": "Pause",
                "created_at": "2026-01-01T00:00:00+00:00",
                "deadline": None,
                "stage_number": 1,
            }
        ),
        encoding="utf-8",
    )

    loaded = load_pending_human_input(task_dir)

    assert loaded is not None
    assert loaded.input_type == "stage_decision"


def test_invalid_pending_input_type_is_rejected(
    tmp_path: Path,
) -> None:
    task_dir = tmp_path / "tasks" / "invalid-type"
    task_dir.mkdir(parents=True)

    path = task_dir / "pending-human-input.json"
    path.write_text(
        json.dumps(
            {
                "schema_version": 1,
                "request_id": "invalid-request",
                "task_id": "task-1",
                "question": "Continue?",
                "recommendation": "Continue",
                "fallback": "Pause",
                "created_at": "2026-01-01T00:00:00+00:00",
                "deadline": None,
                "stage_number": 1,
                "input_type": "unknown",
            }
        ),
        encoding="utf-8",
    )

    with pytest.raises(ValueError, match="input_type"):
        load_pending_human_input(task_dir)
