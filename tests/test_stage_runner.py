"""阶段运行器语义的单元测试。

覆盖：
13. max_turns 只增加 segment_count
14. no_marker 只增加 segment_count
15. STAGE_COMPLETE 同时增加 segment_count 和 stage_count
16. TASK_COMPLETE 同时增加 segment_count 和 stage_count
17. 异常收尾成功只把同一个阶段计算一次
18. 现有测试继续通过（由 pytest 全量运行保证）
"""

from pathlib import Path

from long_agent_orchestrator.autonomous_state import AutonomousState
from long_agent_orchestrator.budget import BudgetUsage
from long_agent_orchestrator.stage_runner import (
    NO_MARKER_RESULT,
    STAGE_COMPLETE_RESULT,
    TASK_COMPLETE_RESULT,
    parse_stage_result,
    recovery_prompt,
    update_state_after_stage,
)


def _make_state() -> AutonomousState:
    """创建一个用于测试的初始状态。"""
    return AutonomousState(
        task_id="test-task",
        repository_path="/tmp/repo",
        task_description="Test",
        base_commit="abc123",
    )


# ══════════════════════════════════════════════════════════════════
# 测试 13: max_turns 只增加 segment_count
# ══════════════════════════════════════════════════════════════════


def test_max_turns_only_increments_segment_count() -> None:
    state = _make_state()
    assert state.segment_count == 0
    assert state.stage_count == 0

    update_state_after_stage(
        state,
        stage_result=NO_MARKER_RESULT,
        session_id="session-1",
        is_new_session=True,
        budget_usage=BudgetUsage(),
        log_path=None,
        result_text="",
        failure_kind="max_turns",
        last_error=None,
    )

    assert state.segment_count == 1
    assert state.stage_count == 0
    assert state.last_stage_result == "max_turns"


# ══════════════════════════════════════════════════════════════════
# 测试 14: no_marker 只增加 segment_count
# ══════════════════════════════════════════════════════════════════


def test_no_marker_only_increments_segment_count() -> None:
    state = _make_state()
    assert state.segment_count == 0
    assert state.stage_count == 0

    update_state_after_stage(
        state,
        stage_result=NO_MARKER_RESULT,
        session_id="session-1",
        is_new_session=True,
        budget_usage=BudgetUsage(),
        log_path=None,
        result_text="Did some work but no marker",
        failure_kind=None,
        last_error=None,
    )

    assert state.segment_count == 1
    assert state.stage_count == 0
    assert state.last_stage_result == "no_marker"


# ══════════════════════════════════════════════════════════════════
# 测试 15: STAGE_COMPLETE 同时增加 segment_count 和 stage_count
# ══════════════════════════════════════════════════════════════════


def test_stage_complete_increments_both_counts() -> None:
    state = _make_state()
    assert state.segment_count == 0
    assert state.stage_count == 0

    update_state_after_stage(
        state,
        stage_result=STAGE_COMPLETE_RESULT,
        session_id="session-1",
        is_new_session=True,
        budget_usage=BudgetUsage(),
        log_path=None,
        result_text="<LONG_AGENT_STAGE_COMPLETE>",
        failure_kind=None,
        last_error=None,
    )

    assert state.segment_count == 1
    assert state.stage_count == 1
    assert state.last_stage_result == "stage_complete"


# ══════════════════════════════════════════════════════════════════
# 测试 16: TASK_COMPLETE 同时增加 segment_count 和 stage_count
# ══════════════════════════════════════════════════════════════════


def test_task_complete_increments_both_counts() -> None:
    state = _make_state()
    assert state.segment_count == 0
    assert state.stage_count == 0

    update_state_after_stage(
        state,
        stage_result=TASK_COMPLETE_RESULT,
        session_id="session-1",
        is_new_session=True,
        budget_usage=BudgetUsage(),
        log_path=None,
        result_text="<LONG_AGENT_TASK_COMPLETE>",
        failure_kind=None,
        last_error=None,
    )

    assert state.segment_count == 1
    assert state.stage_count == 1
    assert state.last_stage_result == "task_complete"


# ══════════════════════════════════════════════════════════════════
# 测试 17: 异常收尾成功只把同一个阶段计算一次
# ══════════════════════════════════════════════════════════════════


def test_recovery_handoff_success_counts_stage_once() -> None:
    """模拟：正常阶段 max_turns 中断 → 异常收尾成功输出 STAGE_COMPLETE。

    - 第一次调用（max_turns）：segment_count +1, stage_count +0
    - 第二次调用（异常收尾成功）：segment_count +1, stage_count +1
    - 最终 stage_count == 1（同一个阶段只算一次）
    """
    state = _make_state()

    # 第一次：max_turns 中断
    update_state_after_stage(
        state,
        stage_result=NO_MARKER_RESULT,
        session_id="session-1",
        is_new_session=True,
        budget_usage=BudgetUsage(),
        log_path=None,
        result_text="",
        failure_kind="max_turns",
        last_error=None,
    )
    assert state.segment_count == 1
    assert state.stage_count == 0

    # 第二次：异常收尾成功，输出 STAGE_COMPLETE
    update_state_after_stage(
        state,
        stage_result=STAGE_COMPLETE_RESULT,
        session_id="session-1",  # 同一 session
        is_new_session=False,  # 恢复同一 session
        budget_usage=BudgetUsage(),
        log_path=None,
        result_text="<LONG_AGENT_STAGE_COMPLETE>",
        failure_kind=None,
        last_error=None,
        is_recovery_handoff=True,
    )

    assert state.segment_count == 2
    assert state.stage_count == 1  # 同一个阶段只算一次
    assert state.last_stage_result == "stage_complete"


# ══════════════════════════════════════════════════════════════════
# 额外: API 错误不增加 stage_count
# ══════════════════════════════════════════════════════════════════


def test_api_error_only_increments_segment_count() -> None:
    state = _make_state()

    update_state_after_stage(
        state,
        stage_result=NO_MARKER_RESULT,
        session_id="session-1",
        is_new_session=True,
        budget_usage=BudgetUsage(),
        log_path=None,
        result_text="",
        failure_kind="api_error",
        last_error="API error occurred",
    )

    assert state.segment_count == 1
    assert state.stage_count == 0
    assert state.last_stage_result == "error:api_error"


# ══════════════════════════════════════════════════════════════════
# 额外: 权限错误不增加 stage_count
# ══════════════════════════════════════════════════════════════════


def test_permission_error_only_increments_segment_count() -> None:
    state = _make_state()

    update_state_after_stage(
        state,
        stage_result=NO_MARKER_RESULT,
        session_id="session-1",
        is_new_session=True,
        budget_usage=BudgetUsage(),
        log_path=None,
        result_text="",
        failure_kind="permission_error",
        last_error="Permission denied",
    )

    assert state.segment_count == 1
    assert state.stage_count == 0
    assert state.last_stage_result == "error:permission_error"


# ══════════════════════════════════════════════════════════════════
# 额外: session_generation 只统计新 session
# ══════════════════════════════════════════════════════════════════


def test_session_generation_counts_new_session() -> None:
    state = _make_state()
    assert state.session_generation == 0

    # 第一次调用：新 session
    update_state_after_stage(
        state,
        stage_result=STAGE_COMPLETE_RESULT,
        session_id="session-1",
        is_new_session=True,
        budget_usage=BudgetUsage(),
        log_path=None,
        result_text="<LONG_AGENT_STAGE_COMPLETE>",
        failure_kind=None,
        last_error=None,
    )
    assert state.session_generation == 1

    # 恢复同一 session：不增加 session_generation
    update_state_after_stage(
        state,
        stage_result=STAGE_COMPLETE_RESULT,
        session_id="session-1",
        is_new_session=False,
        budget_usage=BudgetUsage(),
        log_path=None,
        result_text="<LONG_AGENT_STAGE_COMPLETE>",
        failure_kind=None,
        last_error=None,
    )
    assert state.session_generation == 1

    # 新 session：增加
    update_state_after_stage(
        state,
        stage_result=STAGE_COMPLETE_RESULT,
        session_id="session-2",
        is_new_session=True,
        budget_usage=BudgetUsage(),
        log_path=None,
        result_text="<LONG_AGENT_STAGE_COMPLETE>",
        failure_kind=None,
        last_error=None,
    )
    assert state.session_generation == 2


def test_session_generation_increments_on_different_session_id() -> None:
    """session_id 与当前不同时也增加 session_generation。"""
    state = _make_state()
    state.claude_session_id = "old-session"

    update_state_after_stage(
        state,
        stage_result=STAGE_COMPLETE_RESULT,
        session_id="new-session",  # 不同的 session_id
        is_new_session=False,  # 未显式标记为新 session
        budget_usage=BudgetUsage(),
        log_path=None,
        result_text="<LONG_AGENT_STAGE_COMPLETE>",
        failure_kind=None,
        last_error=None,
    )
    assert state.session_generation == 1


# ══════════════════════════════════════════════════════════════════
# 额外: 多次调用的累积计数
# ══════════════════════════════════════════════════════════════════


def test_multiple_calls_accumulate_correctly() -> None:
    """模拟完整的阶段序列：stage_complete → max_turns → recovery → stage_complete。"""
    state = _make_state()

    # 阶段 1：正常完成
    update_state_after_stage(
        state,
        stage_result=STAGE_COMPLETE_RESULT,
        session_id="s1",
        is_new_session=True,
        budget_usage=BudgetUsage(),
        log_path=None,
        result_text="<LONG_AGENT_STAGE_COMPLETE>",
        failure_kind=None,
        last_error=None,
    )
    assert state.segment_count == 1
    assert state.stage_count == 1

    # 阶段 2：max_turns 中断
    update_state_after_stage(
        state,
        stage_result=NO_MARKER_RESULT,
        session_id="s2",
        is_new_session=True,
        budget_usage=BudgetUsage(),
        log_path=None,
        result_text="",
        failure_kind="max_turns",
        last_error=None,
    )
    assert state.segment_count == 2
    assert state.stage_count == 1  # max_turns 不增加

    # 阶段 2 异常收尾：成功
    update_state_after_stage(
        state,
        stage_result=STAGE_COMPLETE_RESULT,
        session_id="s2",
        is_new_session=False,
        budget_usage=BudgetUsage(),
        log_path=None,
        result_text="<LONG_AGENT_STAGE_COMPLETE>",
        failure_kind=None,
        last_error=None,
        is_recovery_handoff=True,
    )
    assert state.segment_count == 3
    assert state.stage_count == 2  # 异常收尾成功，同一阶段算一次

    # 阶段 3：正常完成
    update_state_after_stage(
        state,
        stage_result=TASK_COMPLETE_RESULT,
        session_id="s3",
        is_new_session=True,
        budget_usage=BudgetUsage(),
        log_path=None,
        result_text="<LONG_AGENT_TASK_COMPLETE>",
        failure_kind=None,
        last_error=None,
    )
    assert state.segment_count == 4
    assert state.stage_count == 3


# ══════════════════════════════════════════════════════════════════
# 额外: parse_stage_result 基本功能
# ══════════════════════════════════════════════════════════════════


def test_parse_stage_result_task_complete() -> None:
    result = parse_stage_result("Done!\n<LONG_AGENT_TASK_COMPLETE>")
    assert result.is_task_complete
    assert not result.is_stage_complete


def test_parse_stage_result_stage_complete() -> None:
    result = parse_stage_result("Progress!\n<LONG_AGENT_STAGE_COMPLETE>")
    assert not result.is_task_complete
    assert result.is_stage_complete


def test_parse_stage_result_no_marker() -> None:
    result = parse_stage_result("Just some work, no marker")
    assert result.is_no_marker
    assert not result.is_task_complete
    assert not result.is_stage_complete


# ══════════════════════════════════════════════════════════════════
# 额外: 异常收尾失败不增加 stage_count
# ══════════════════════════════════════════════════════════════════


def test_recovery_handoff_failure_no_stage_count() -> None:
    """异常收尾也失败（如 API 错误），stage_count 不增加。"""
    state = _make_state()

    # 第一次：max_turns 中断
    update_state_after_stage(
        state,
        stage_result=NO_MARKER_RESULT,
        session_id="session-1",
        is_new_session=True,
        budget_usage=BudgetUsage(),
        log_path=None,
        result_text="",
        failure_kind="max_turns",
        last_error=None,
    )
    assert state.segment_count == 1
    assert state.stage_count == 0

    # 异常收尾也失败
    update_state_after_stage(
        state,
        stage_result=NO_MARKER_RESULT,
        session_id="session-1",
        is_new_session=False,
        budget_usage=BudgetUsage(),
        log_path=None,
        result_text="",
        failure_kind="api_error",
        last_error="API error",
        is_recovery_handoff=True,
    )

    assert state.segment_count == 2
    assert state.stage_count == 0  # 失败不增加



def test_recovery_prompt_enforces_fast_finalization() -> None:
    prompt = recovery_prompt(Path("/tmp/repository"))

    required_rules = (
        "Read the authoritative external verification report",
        "Do not execute verification commands yourself",
        "Immediately update the recovery handoff",
        "Do NOT modify implementation or test code",
        "Do NOT run tests, builds, linters, type checks",
        "Do NOT create temporary debugging or reproduction scripts",
        "Do NOT invent extra verification commands",
        "Do NOT investigate a verification failure",
    )

    for rule in required_rules:
        assert rule in prompt


def test_recovery_prompt_highlights_authoritative_failure() -> None:
    failure = (
        "handoff_md_section: HANDOFF.md missing required "
        "section: Completed this stage\n"
        "Expected exact heading:\n"
        "## Completed this stage\n"
        "Found non-exact heading:\n"
        "## Completed this stage (015)"
    )

    prompt = recovery_prompt(
        Path("/tmp/repository"),
        expected_stage_number=15,
        recovery_failure=failure,
    )

    assert "## Authoritative Recovery Failure" in prompt
    assert failure in prompt
    assert "fix every listed recovery error" in prompt
    assert "Do not merely summarize or restate" in prompt
    assert "re-read the affected files" in prompt
    assert (
        "confirm that each exact protocol requirement is "
        "satisfied"
        in prompt
    )
