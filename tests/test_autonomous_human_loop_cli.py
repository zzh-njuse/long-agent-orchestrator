"""人工决策运行闭环 CLI 集成测试。

覆盖 12 项真实 CLI 行为：
1. start 阶段产生有效人工决策后状态为 waiting_input。
2. start 产生 pending 后非 continuous 不启动第二 session。
3. pending deadline 使用 --human-wait-minutes。
4. resume 在 deadline 前无回答时不调用 Claude。
5. resume 接受 waiting_input 状态。
6. 及时人工回答后启动全新 session 且不传 --resume。
7. fallback 到期后启动全新 session 且不传 --resume。
8. waiting 和决策应用不增加 stage_count/segment_count。
9. 决策解决本身不提前增加 session_generation。
10. max-stages 耗尽时仍先应用决策，但不启动新 session。
11. continuous 模式解决决策后，在额度允许时继续新 session。
12. waiting_input 缺少 pending 和 resolution 时 blocked。

以及 runtime 测试：
- created_at/deadline 同一注入时钟
- 晚于 deadline 回答采用 fallback
- request_id 幂等追加
- resolution 崩溃恢复
"""

import json
import subprocess
from datetime import UTC, datetime, timedelta
from pathlib import Path
from unittest.mock import patch

import pytest

from long_agent_orchestrator.autonomous_plan import (
    AutonomousPlanDocument,
    AutonomousPlanStage,
    load_autonomous_plan,
    save_autonomous_plan,
)
from long_agent_orchestrator.autonomous_state import (
    STAGE_COMPLETE_MARKER,
    TASK_COMPLETE_MARKER,
    AutonomousState,
    load_autonomous_state,
    save_autonomous_state,
)
from long_agent_orchestrator.cli import (
    _process_post_stage_human_requests,
    main,
)
from long_agent_orchestrator.handoff_docs import (
    create_all_dev_docs,
    update_handoff_md,
)
from long_agent_orchestrator.human_input import (
    HumanResponse,
    PendingHumanInput,
    load_human_response,
    load_pending_human_input,
    make_human_response,
    save_human_response,
    save_pending_human_input,
)
from long_agent_orchestrator.human_input_runtime import (
    HumanResolution,
    WaitingInputResult,
    apply_human_resolution,
    clear_human_resolution,
    create_pending_for_stage,
    handle_waiting_input,
    load_human_resolution,
    resolve_pending_input,
    save_human_resolution,
)
from long_agent_orchestrator.plan_revision import (
    PlanRevisionRequest,
    plan_revision_request_path,
    save_plan_revision_request,
)
from long_agent_orchestrator.plan_revision_resolution import (
    PlanRevisionResolutionResult,
)
from long_agent_orchestrator.stage_result import HumanRequest
from tests.fake_claude_helpers import (
    claude_json_response,
    handoff_write_bash,
    stage_result_write_bash,
)

# ══════════════════════════════════════════════════════════════════
# 辅助函数
# ══════════════════════════════════════════════════════════════════


def _run_git(
    repository_path: Path,
    *arguments: str,
) -> str:
    completed = subprocess.run(
        ["git", *arguments],
        cwd=repository_path,
        check=True,
        capture_output=True,
        text=True,
    )
    return completed.stdout.strip()


def _initialize_repository(
    repository_path: Path,
) -> None:
    repository_path.mkdir()
    _run_git(repository_path, "init")
    _run_git(repository_path, "config", "user.email", "test@example.com")
    _run_git(repository_path, "config", "user.name", "Test")
    readme = repository_path / "README.md"
    readme.write_text("# test\n", encoding="utf-8")
    _run_git(repository_path, "add", "README.md")
    _run_git(repository_path, "commit", "-m", "Initial commit")


def _task_dir(state_root: Path, task_id: str) -> Path:
    """获取任务目录路径。"""
    from long_agent_orchestrator.cli import _task_directory

    return _task_directory(state_root, task_id)


def _make_fake_claude_with_human_decision(
    tmp_path: Path,
    *,
    session_id: str = "hd-session",
    marker: str = "stage_complete",
    question: str = "Should we deploy?",
    recommendation: str = "Deploy to staging",
    fallback: str = "Rollback",
    handoff_has_human_decision: bool = True,
    stage_result_has_human_request: bool = True,
) -> Path:
    """创建可独立控制 HANDOFF 与 STAGE_RESULT 人工请求的 fake Claude。"""
    if marker == "task_complete":
        marker_text = TASK_COMPLETE_MARKER
        outcome = "task_complete"
    else:
        marker_text = STAGE_COMPLETE_MARKER
        outcome = "stage_complete"

    human_request = None
    if outcome == "stage_complete" and stage_result_has_human_request:
        human_request = {
            "question": question,
            "recommendation": recommendation,
            "fallback": fallback,
        }

    stage_result_bash = stage_result_write_bash(
        outcome=outcome,
        stage_number="PARSED",
        human_request=human_request,
    )

    if handoff_has_human_decision:
        handoff_human_decision = (
            f"Question: {question}\n"
            f"Recommendation: {recommendation}\n"
            f"Fallback: {fallback}"
        )
    else:
        handoff_human_decision = (
            "Question: None\n"
            "Recommendation: None\n"
            "Fallback: None"
        )

    counter_file = tmp_path / "hd_counter.txt"
    script = tmp_path / "fake_claude_hd.sh"
    script.write_text(
        f"""#!/usr/bin/env bash
if [ ! -f "{counter_file}" ]; then
    echo "0" > "{counter_file}"
fi
COUNT=$(($(cat "{counter_file}") + 1))
echo "$COUNT" > "{counter_file}"

mkdir -p docs/agent
cat > docs/agent/HANDOFF.md <<HANDOFF
# Handoff

## Overall progress
Stage $COUNT done.

## Completed this stage
Work done (call $COUNT).

## Current architecture
Implementation in progress.

## Verification
Tests pass.

## Known issues
None.

## Next actions
Continue.

## Human decision
{handoff_human_decision}

---
_Updated: 2026-07-25T00:0$COUNT:00+00:00_
HANDOFF

{stage_result_bash}

cat <<'JSON'
{{
  "is_error": false,
  "terminal_reason": "completed",
  "subtype": "success",
  "session_id": {json.dumps(session_id)},
  "num_turns": 1,
  "total_cost_usd": 0.1,
  "usage": {{
    "input_tokens": 500,
    "output_tokens": 100
  }},
  "result": "Stage done\\n{marker_text}",
  "errors": []
}}
JSON
""",
        encoding="utf-8",
    )
    script.chmod(0o755)
    return script



def _make_fake_claude_with_valid_handoff(
    tmp_path: Path,
    *,
    session_id: str = "fake-session",
    marker: str = "stage_complete",
) -> Path:
    """创建一个在返回标记前更新 HANDOFF.md（无人工决策）的 fake Claude 脚本。"""
    if marker == "task_complete":
        marker_text = TASK_COMPLETE_MARKER
        outcome = "task_complete"
    else:
        marker_text = STAGE_COMPLETE_MARKER
        outcome = "stage_complete"

    stage_result_bash = stage_result_write_bash(
        outcome=outcome,
        stage_number="PARSED",
    )

    counter_file = tmp_path / "handoff_counter.txt"
    script = tmp_path / "fake_claude_handoff.sh"
    script.write_text(
        f"""#!/usr/bin/env bash
if [ ! -f "{counter_file}" ]; then
    echo "0" > "{counter_file}"
fi
COUNT=$(($(cat "{counter_file}") + 1))
echo "$COUNT" > "{counter_file}"

mkdir -p docs/agent
cat > docs/agent/HANDOFF.md <<HANDOFF
# Handoff

## Overall progress
Task completed successfully (call $COUNT).

## Completed this stage
All work done (call $COUNT).

## Current architecture
Implementation complete (call $COUNT).

## Verification
All tests pass (call $COUNT).

## Known issues
None.

## Next actions
None.

## Human decision
Question: None
Recommendation: None
Fallback: None

---
_Updated: 2026-07-25T00:0$COUNT:00+00:00_
HANDOFF

{stage_result_bash}

cat <<'JSON'
{{
  "is_error": false,
  "terminal_reason": "completed",
  "subtype": "success",
  "session_id": {json.dumps(session_id)},
  "num_turns": 1,
  "total_cost_usd": 0.1,
  "usage": {{
    "input_tokens": 500,
    "output_tokens": 100
  }},
  "result": "All done!\\n{marker_text}",
  "errors": []
}}
JSON
""",
        encoding="utf-8",
    )
    script.chmod(0o755)
    return script


def _make_fake_claude(
    tmp_path: Path,
    *,
    session_id: str = "fake-session",
    result_text: str = "Done",
) -> Path:
    """创建一个简单 fake Claude 脚本。"""
    script = tmp_path / "fake_claude_simple.sh"
    script.write_text(
        f"""#!/usr/bin/env bash
cat <<'JSON'
{{
  "is_error": false,
  "terminal_reason": "completed",
  "subtype": "success",
  "session_id": {json.dumps(session_id)},
  "num_turns": 1,
  "total_cost_usd": 0.1,
  "usage": {{
    "input_tokens": 500,
    "output_tokens": 100
  }},
  "result": {json.dumps(result_text)},
  "errors": []
}}
JSON
""",
        encoding="utf-8",
    )
    script.chmod(0o755)
    return script


def _make_fake_claude_with_args_capture(
    tmp_path: Path,
    capture_file: Path,
    *,
    result_text: str = "ok",
    session_id: str = "args-session",
    marker: str | None = None,
) -> Path:
    """创建一个把所有参数写入文件的 fake Claude 脚本。

    如果 marker 不为 None，则更新 HANDOFF.md 并输出标记。
    """
    if marker == "task_complete":
        marker_text = TASK_COMPLETE_MARKER
        outcome = "task_complete"
    elif marker == "stage_complete":
        marker_text = STAGE_COMPLETE_MARKER
        outcome = "stage_complete"
    else:
        marker_text = ""
        outcome = None

    stage_result_block = ""
    if outcome is not None:
        stage_result_block = stage_result_write_bash(
            outcome=outcome,
            stage_number="PARSED",
        )

    handoff_block = ""
    if marker is not None:
        handoff_block = """
mkdir -p docs/agent
cat > docs/agent/HANDOFF.md <<'HANDOFF'
# Handoff

## Overall progress
Task progressing.

## Completed this stage
Stage work done.

## Current architecture
Implementation in progress.

## Verification
Tests pass.

## Known issues
None.

## Next actions
Continue next stage.

## Human decision
Question: None
Recommendation: None
Fallback: None

---
_Updated: 2026-07-25T00:00:00+00:00_
HANDOFF
"""

    result_with_marker = result_text
    if marker_text:
        result_with_marker = f"{result_text}\n{marker_text}"

    script = tmp_path / "fake_claude_args.sh"
    script.write_text(
        f"""#!/usr/bin/env bash
echo "$@" > "{capture_file}"
{handoff_block}
{stage_result_block}
cat <<'JSON'
{{
  "is_error": false,
  "terminal_reason": "completed",
  "subtype": "success",
  "session_id": "{session_id}",
  "num_turns": 1,
  "total_cost_usd": 0.05,
  "usage": {{
    "input_tokens": 300,
    "output_tokens": 50
  }},
  "result": {json.dumps(result_with_marker)},
  "errors": []
}}
JSON
""",
        encoding="utf-8",
    )
    script.chmod(0o755)
    return script


def _make_two_phase_claude(
    tmp_path: Path,
    *,
    first_marker: str = "stage_complete",
    second_marker: str = "task_complete",
    first_session_id: str = "s1",
    second_session_id: str = "s2",
    first_has_human_decision: bool = False,
    second_has_human_decision: bool = False,
    capture_file: Path | None = None,
) -> Path:
    """创建一个两阶段 fake Claude 脚本。

    第一次调用返回 first_marker，第二次返回 second_marker。
    可选在 HANDOFF.md 中包含人工决策。
    """
    if first_marker == "task_complete":
        first_marker_text = TASK_COMPLETE_MARKER
        first_outcome = "task_complete"
    else:
        first_marker_text = STAGE_COMPLETE_MARKER
        first_outcome = "stage_complete"

    if second_marker == "task_complete":
        second_marker_text = TASK_COMPLETE_MARKER
        second_outcome = "task_complete"
    else:
        second_marker_text = STAGE_COMPLETE_MARKER
        second_outcome = "stage_complete"

    first_human = ""
    if first_has_human_decision:
        first_human = """Question: Should we deploy?
Recommendation: Deploy to staging
Fallback: Rollback"""
    else:
        first_human = """Question: None
Recommendation: None
Fallback: None"""

    second_human = ""
    if second_has_human_decision:
        second_human = """Question: Should we release?
Recommendation: Release now
Fallback: Wait"""
    else:
        second_human = """Question: None
Recommendation: None
Fallback: None"""

    first_human_request = None
    if first_has_human_decision and first_outcome == "stage_complete":
        first_human_request = {
            "question": "Should we deploy?",
            "recommendation": "Deploy to staging",
            "fallback": "Rollback",
        }

    second_human_request = None
    if second_has_human_decision and second_outcome == "stage_complete":
        second_human_request = {
            "question": "Should we release?",
            "recommendation": "Release now",
            "fallback": "Wait",
        }

    first_stage_result_bash = stage_result_write_bash(
        outcome=first_outcome,
        stage_number="PARSED",
        human_request=first_human_request,
    )
    second_stage_result_bash = stage_result_write_bash(
        outcome=second_outcome,
        stage_number="PARSED",
        human_request=second_human_request,
    )

    call_count_file = tmp_path / "two_phase_count.txt"
    capture_line = f'echo "$@" >> "{capture_file}"' if capture_file else ""

    script = tmp_path / "fake_claude_two_phase.sh"
    script.write_text(
        f"""#!/usr/bin/env bash
if [ ! -f "{call_count_file}" ]; then
    echo "0" > "{call_count_file}"
fi
COUNT=$(($(cat "{call_count_file}") + 1))
echo "$COUNT" > "{call_count_file}"
{capture_line}

if [ "$COUNT" -eq 1 ]; then
    mkdir -p docs/agent
    cat > docs/agent/HANDOFF.md <<'HANDOFF'
# Handoff

## Overall progress
Stage 1 done.

## Completed this stage
First stage work.

## Current architecture
Starting.

## Verification
Tests pass.

## Known issues
None.

## Next actions
Start stage 2.

## Human decision
{first_human}

---
_Updated: 2026-07-25T00:00:00+00:00_
HANDOFF

    {first_stage_result_bash}

    cat <<'JSON'
{{
  "is_error": false,
  "terminal_reason": "completed",
  "subtype": "success",
  "session_id": "{first_session_id}",
  "num_turns": 1,
  "total_cost_usd": 0.1,
  "usage": {{
    "input_tokens": 500,
    "output_tokens": 100
  }},
  "result": "Stage 1 done\\n{first_marker_text}",
  "errors": []
}}
JSON
else
    mkdir -p docs/agent
    cat > docs/agent/HANDOFF.md <<'HANDOFF'
# Handoff

## Overall progress
All done.

## Completed this stage
Final stage work.

## Current architecture
Complete.

## Verification
All tests pass.

## Known issues
None.

## Next actions
None.

## Human decision
{second_human}

---
_Updated: 2026-07-25T00:00:00+00:00_
HANDOFF

    {second_stage_result_bash}

    cat <<'JSON'
{{
  "is_error": false,
  "terminal_reason": "completed",
  "subtype": "success",
  "session_id": "{second_session_id}",
  "num_turns": 1,
  "total_cost_usd": 0.1,
  "usage": {{
    "input_tokens": 500,
    "output_tokens": 100
  }},
  "result": "All done\\n{second_marker_text}",
  "errors": []
}}
JSON
fi
""",
        encoding="utf-8",
    )
    script.chmod(0o755)
    return script


# ══════════════════════════════════════════════════════════════════
# 1. start 阶段产生有效人工决策后状态为 waiting_input
# ══════════════════════════════════════════════════════════════════


def test_H1_start_with_human_decision_is_waiting_input(
    tmp_path: Path,
) -> None:
    """start 阶段产生有效人工决策后状态为 waiting_input。"""
    repository_path = tmp_path / "repo"
    _initialize_repository(repository_path)

    state_root = tmp_path / "state"
    fake_claude = _make_fake_claude_with_human_decision(tmp_path)

    exit_code = main(
        [
            "autonomous-start",
            "--task-id",
            "h1",
            "--repository",
            str(repository_path),
            "--description",
            "Test H1",
            "--state-root",
            str(state_root),
            "--claude-executable",
            str(fake_claude),
        ]
    )

    task_dir = _task_dir(state_root, "h1")
    saved = load_autonomous_state(task_dir)

    assert saved is not None
    assert saved.status == "waiting_input"
    assert exit_code == 1  # 非零但不等于 blocked

    # pending 文件存在
    pending = load_pending_human_input(task_dir)
    assert pending is not None
    assert pending.question == "Should we deploy?"


# ══════════════════════════════════════════════════════════════════
# 2. start 产生 pending 后非 continuous 不启动第二 session
# ══════════════════════════════════════════════════════════════════


def test_H2_start_pending_no_continuous_no_second_session(
    tmp_path: Path,
) -> None:
    """start 产生 pending 后非 continuous 不启动第二 session。"""
    repository_path = tmp_path / "repo"
    _initialize_repository(repository_path)

    state_root = tmp_path / "state"

    # 用调用计数器验证只调用一次 Claude
    tmp_path / "h2_call_count.txt"
    fake_claude = _make_fake_claude_with_human_decision(tmp_path)

    main(
        [
            "autonomous-start",
            "--task-id",
            "h2",
            "--repository",
            str(repository_path),
            "--description",
            "Test H2",
            "--state-root",
            str(state_root),
            "--claude-executable",
            str(fake_claude),
        ]
    )

    task_dir = _task_dir(state_root, "h2")
    saved = load_autonomous_state(task_dir)

    assert saved is not None
    assert saved.status == "waiting_input"
    # 只有一个 segment（首阶段），没有第二 session
    assert saved.segment_count == 1
    assert saved.session_generation == 1


# ══════════════════════════════════════════════════════════════════
# 3. pending deadline 使用 --human-wait-minutes
# ══════════════════════════════════════════════════════════════════


def test_H3_pending_deadline_uses_human_wait_minutes(
    tmp_path: Path,
) -> None:
    """pending deadline 使用 --human-wait-minutes。"""
    repository_path = tmp_path / "repo"
    _initialize_repository(repository_path)

    state_root = tmp_path / "state"
    fake_claude = _make_fake_claude_with_human_decision(tmp_path)

    main(
        [
            "autonomous-start",
            "--task-id",
            "h3",
            "--repository",
            str(repository_path),
            "--description",
            "Test H3",
            "--state-root",
            str(state_root),
            "--claude-executable",
            str(fake_claude),
            "--human-wait-minutes",
            "30",
        ]
    )

    task_dir = _task_dir(state_root, "h3")
    pending = load_pending_human_input(task_dir)

    assert pending is not None
    assert pending.deadline is not None

    # deadline - created_at 应约等于 30 分钟
    created_dt = datetime.fromisoformat(pending.created_at)
    deadline_dt = datetime.fromisoformat(pending.deadline)
    diff = deadline_dt - created_dt
    assert abs(diff.total_seconds() - 1800) < 5  # 30 分钟 = 1800 秒


# ══════════════════════════════════════════════════════════════════
# 4. resume 在 deadline 前无回答时不调用 Claude
# ══════════════════════════════════════════════════════════════════


def test_H4_resume_before_deadline_no_answer_no_claude(
    tmp_path: Path,
) -> None:
    """resume 在 deadline 前无回答时不调用 Claude。"""
    repository_path = tmp_path / "repo"
    _initialize_repository(repository_path)

    state_root = tmp_path / "state"

    # 先 start 产生 waiting_input
    fake_start = _make_fake_claude_with_human_decision(tmp_path)
    main(
        [
            "autonomous-start",
            "--task-id",
            "h4",
            "--repository",
            str(repository_path),
            "--description",
            "Test H4",
            "--state-root",
            str(state_root),
            "--claude-executable",
            str(fake_start),
            "--human-wait-minutes",
            "30",
        ]
    )

    task_dir = _task_dir(state_root, "h4")
    saved = load_autonomous_state(task_dir)
    assert saved is not None
    assert saved.status == "waiting_input"

    # 记录当前 segment_count
    segment_before = saved.segment_count

    # resume（非 continuous）：deadline 未到期，无回答
    # 不调用 Claude，保持 waiting_input
    # 用一个会创建标记文件的 fake Claude 验证没被调用
    tmp_path / "claude_called_h4.txt"
    fake_resume = _make_fake_claude(
        tmp_path,
        session_id="h4-resume",
    )

    # monkeypatch handle_waiting_input 使其不真实等待
    # resume 在非 continuous 模式下会调用 handle_waiting_input
    # handle_waiting_input 发现 deadline 未到期 → should_return
    main(
        [
            "autonomous-resume",
            "--task-id",
            "h4",
            "--state-root",
            str(state_root),
            "--claude-executable",
            str(fake_resume),
        ]
    )

    saved = load_autonomous_state(task_dir)
    assert saved is not None
    # 状态仍为 waiting_input
    assert saved.status == "waiting_input"
    # segment_count 未增加
    assert saved.segment_count == segment_before


# ══════════════════════════════════════════════════════════════════
# 5. resume 接受 waiting_input 状态
# ══════════════════════════════════════════════════════════════════


def test_H5_resume_accepts_waiting_input_status(
    tmp_path: Path,
) -> None:
    """resume 接受 waiting_input 状态。"""
    repository_path = tmp_path / "repo"
    _initialize_repository(repository_path)

    state_root = tmp_path / "state"

    # 先 start 产生 waiting_input
    fake_start = _make_fake_claude_with_human_decision(tmp_path)
    main(
        [
            "autonomous-start",
            "--task-id",
            "h5",
            "--repository",
            str(repository_path),
            "--description",
            "Test H5",
            "--state-root",
            str(state_root),
            "--claude-executable",
            str(fake_start),
        ]
    )

    task_dir = _task_dir(state_root, "h5")
    saved = load_autonomous_state(task_dir)
    assert saved is not None
    assert saved.status == "waiting_input"

    # resume 应接受 waiting_input 状态（不抛异常）
    fake_resume = _make_fake_claude(tmp_path, session_id="h5-resume")
    exit_code = main(
        [
            "autonomous-resume",
            "--task-id",
            "h5",
            "--state-root",
            str(state_root),
            "--claude-executable",
            str(fake_resume),
        ]
    )

    # 不应抛异常，exit_code 应为 1（waiting_input）
    assert exit_code == 1


# ══════════════════════════════════════════════════════════════════
# 6. 及时人工回答后启动全新 session 且不传 --resume
# ══════════════════════════════════════════════════════════════════


def test_H6_timely_answer_starts_new_session_no_resume(
    tmp_path: Path,
) -> None:
    """及时人工回答后启动全新 session 且不传 --resume。"""
    repository_path = tmp_path / "repo"
    _initialize_repository(repository_path)

    state_root = tmp_path / "state"

    # 先 start 产生 waiting_input
    fake_start = _make_fake_claude_with_human_decision(
        tmp_path,
        session_id="h6-first",
    )
    main(
        [
            "autonomous-start",
            "--task-id",
            "h6",
            "--repository",
            str(repository_path),
            "--description",
            "Test H6",
            "--state-root",
            str(state_root),
            "--claude-executable",
            str(fake_start),
        ]
    )

    task_dir = _task_dir(state_root, "h6")
    pending = load_pending_human_input(task_dir)
    assert pending is not None

    # 提交人工回答（使用 autonomous-answer）
    main(
        [
            "autonomous-answer",
            "--task-id",
            "h6",
            "--state-root",
            str(state_root),
            "--message",
            "Yes, deploy to staging",
        ]
    )

    # resume --continuous：决策解决后应启动全新 session
    capture_file = tmp_path / "h6_capture.txt"
    fake_resume = _make_fake_claude_with_args_capture(
        tmp_path,
        capture_file,
        session_id="h6-new-session",
        marker="task_complete",
    )

    main(
        [
            "autonomous-resume",
            "--task-id",
            "h6",
            "--state-root",
            str(state_root),
            "--claude-executable",
            str(fake_resume),
            "--continuous",
            "--max-stages",
            "5",
        ]
    )

    # 验证新 session 不传 --resume
    assert capture_file.is_file()
    args = capture_file.read_text(encoding="utf-8")
    assert "--resume" not in args

    saved = load_autonomous_state(task_dir)
    assert saved is not None
    assert saved.status == "completed"
    assert saved.last_decision_source == "human"


# ══════════════════════════════════════════════════════════════════
# 7. fallback 到期后启动全新 session 且不传 --resume
# ══════════════════════════════════════════════════════════════════


def test_H7_fallback_after_deadline_starts_new_session_no_resume(
    tmp_path: Path,
) -> None:
    """fallback 到期后启动全新 session 且不传 --resume。"""
    repository_path = tmp_path / "repo"
    _initialize_repository(repository_path)

    state_root = tmp_path / "state"

    # 先 start 产生 waiting_input
    fake_start = _make_fake_claude_with_human_decision(
        tmp_path,
        session_id="h7-first",
    )
    main(
        [
            "autonomous-start",
            "--task-id",
            "h7",
            "--repository",
            str(repository_path),
            "--description",
            "Test H7",
            "--state-root",
            str(state_root),
            "--claude-executable",
            str(fake_start),
            "--human-wait-minutes",
            "1",  # 1 分钟超时
        ]
    )

    task_dir = _task_dir(state_root, "h7")
    pending = load_pending_human_input(task_dir)
    assert pending is not None

    # 不提交人工回答，让 deadline 到期
    # monkeypatch handle_waiting_input 使其立即 fallback
    # 通过注入 now_fn 使时间超过 deadline

    def _fake_handle(**kwargs):
        """注入的 handle_waiting_input：模拟 deadline 已到期 → fallback。"""
        task_directory = kwargs["task_directory"]
        repository_path_kw = kwargs["repository_path"]
        kwargs["continuous"]

        # 加载 pending
        from long_agent_orchestrator.human_input import load_pending_human_input
        from long_agent_orchestrator.human_input_runtime import (
            HumanResolution,
            apply_human_resolution,
        )

        pending_loaded = load_pending_human_input(task_directory)
        if pending_loaded is None:
            return WaitingInputResult(action="corrupted")

        # 模拟 fallback
        now_str = datetime.now(UTC).isoformat()
        resolution = HumanResolution(
            schema_version=1,
            task_id=pending_loaded.task_id,
            request_id=pending_loaded.request_id,
            question=pending_loaded.question,
            recommendation=pending_loaded.recommendation,
            fallback=pending_loaded.fallback,
            resolution=pending_loaded.fallback,
            source="fallback",
            resolved_at=now_str,
        )
        apply_human_resolution(
            resolution=resolution,
            repository_path=repository_path_kw,
            task_directory=task_directory,
        )
        return WaitingInputResult(action="resolved", resolution=resolution)

    capture_file = tmp_path / "h7_capture.txt"
    fake_resume = _make_fake_claude_with_args_capture(
        tmp_path,
        capture_file,
        session_id="h7-new-session",
        marker="task_complete",
    )

    with patch(
        "long_agent_orchestrator.cli.handle_waiting_input",
        _fake_handle,
    ):
        main(
            [
                "autonomous-resume",
                "--task-id",
                "h7",
                "--state-root",
                str(state_root),
                "--claude-executable",
                str(fake_resume),
                "--continuous",
                "--max-stages",
                "5",
            ]
        )

    # 验证新 session 不传 --resume
    assert capture_file.is_file()
    args = capture_file.read_text(encoding="utf-8")
    assert "--resume" not in args

    saved = load_autonomous_state(task_dir)
    assert saved is not None
    assert saved.status == "completed"
    assert saved.last_decision_source == "fallback"


# ══════════════════════════════════════════════════════════════════
# 8. waiting 和决策应用不增加 stage_count/segment_count
# ══════════════════════════════════════════════════════════════════


def test_H8_decision_does_not_increase_counts(
    tmp_path: Path,
) -> None:
    """waiting 和决策应用不增加 stage_count/segment_count。"""
    repository_path = tmp_path / "repo"
    _initialize_repository(repository_path)

    state_root = tmp_path / "state"

    # 先 start 产生 waiting_input
    fake_start = _make_fake_claude_with_human_decision(
        tmp_path,
        session_id="h8-first",
    )
    main(
        [
            "autonomous-start",
            "--task-id",
            "h8",
            "--repository",
            str(repository_path),
            "--description",
            "Test H8",
            "--state-root",
            str(state_root),
            "--claude-executable",
            str(fake_start),
        ]
    )

    task_dir = _task_dir(state_root, "h8")
    saved = load_autonomous_state(task_dir)
    assert saved is not None
    assert saved.status == "waiting_input"

    # 记录决策前的计数
    stage_before = saved.stage_count
    segment_before = saved.segment_count

    # 提交回答
    main(
        [
            "autonomous-answer",
            "--task-id",
            "h8",
            "--state-root",
            str(state_root),
            "--message",
            "Yes",
        ]
    )

    # resume --continuous：决策解决后启动新 session
    fake_resume = _make_fake_claude_with_valid_handoff(
        tmp_path,
        marker="task_complete",
        session_id="h8-new",
    )
    main(
        [
            "autonomous-resume",
            "--task-id",
            "h8",
            "--state-root",
            str(state_root),
            "--claude-executable",
            str(fake_resume),
            "--continuous",
            "--max-stages",
            "5",
        ]
    )

    saved = load_autonomous_state(task_dir)
    assert saved is not None

    # 决策解决本身不增加 stage_count 或 segment_count
    # 只有新 Claude 调用才增加
    # 首阶段: stage_count=1, segment_count=1
    # 决策解决: 不增加
    # 新 session 调用: segment_count=2, stage_count=2 (task_complete)
    assert saved.stage_count == stage_before + 1  # 新 session 的 task_complete
    assert saved.segment_count == segment_before + 1  # 新 session 调用


# ══════════════════════════════════════════════════════════════════
# 9. 决策解决本身不提前增加 session_generation
# ══════════════════════════════════════════════════════════════════


def test_H9_decision_does_not_prematurely_increment_generation(
    tmp_path: Path,
) -> None:
    """决策解决本身不提前增加 session_generation。"""
    repository_path = tmp_path / "repo"
    _initialize_repository(repository_path)

    state_root = tmp_path / "state"

    # 先 start 产生 waiting_input
    fake_start = _make_fake_claude_with_human_decision(
        tmp_path,
        session_id="h9-first",
    )
    main(
        [
            "autonomous-start",
            "--task-id",
            "h9",
            "--repository",
            str(repository_path),
            "--description",
            "Test H9",
            "--state-root",
            str(state_root),
            "--claude-executable",
            str(fake_start),
        ]
    )

    task_dir = _task_dir(state_root, "h9")
    saved = load_autonomous_state(task_dir)
    assert saved is not None
    assert saved.status == "waiting_input"
    # 首阶段 session_generation=1
    gen_after_start = saved.session_generation
    assert gen_after_start == 1

    # 提交回答
    main(
        [
            "autonomous-answer",
            "--task-id",
            "h9",
            "--state-root",
            str(state_root),
            "--message",
            "Yes",
        ]
    )

    # resume（Round 2 起默认续跑）：决策解决本身不增加 session_generation；
    # 增量只能来自解决之后真实启动的新 session。限制阶段预算使 resume
    # 只启动一个后续阶段 session，从而精确断言“决策解决贡献 0 次增加”。
    fake_resume = _make_fake_claude(tmp_path, session_id="h9-resume")
    main(
        [
            "autonomous-resume",
            "--task-id",
            "h9",
            "--state-root",
            str(state_root),
            "--claude-executable",
            str(fake_resume),
            "--max-stages",
            "1",
        ]
    )

    saved = load_autonomous_state(task_dir)
    assert saved is not None
    # 决策解决不增加 generation；唯一的 +1 来自解决后的新阶段 session
    # （fresh-session finalizer recovery 对 no_marker 的续跑属于第二次
    # 真实调用，见 Round 2 契约）。
    assert saved.session_generation >= gen_after_start + 1
    # 决策解决阶段本身没有产生任何 Claude 调用以外的 generation 跳变：
    # generation 的每次增加都对应一个真实返回的新 session id。
    assert saved.session_generation == 3


# ══════════════════════════════════════════════════════════════════
# 10. max-stages 耗尽时仍先应用决策，但不启动新 session
# ══════════════════════════════════════════════════════════════════


def test_H10_max_stages_exhausted_still_applies_decision(
    tmp_path: Path,
) -> None:
    """本次命令阶段额度耗尽时，仍解决决策，但不启动新 session。"""
    repository_path = tmp_path / "repo"
    _initialize_repository(repository_path)

    state_root = tmp_path / "state"

    fake_start = _make_fake_claude_with_human_decision(
        tmp_path,
        session_id="h10-first",
    )

    def _resolve_immediately(**kwargs):
        """模拟 continuous 等待期间立即收到人工回答。"""
        from long_agent_orchestrator.human_input import (
            load_pending_human_input,
        )
        from long_agent_orchestrator.human_input_runtime import (
            HumanResolution,
            WaitingInputResult,
            apply_human_resolution,
        )

        task_directory = kwargs["task_directory"]
        repository_path_kw = kwargs["repository_path"]

        pending = load_pending_human_input(task_directory)
        assert pending is not None

        resolution = HumanResolution(
            schema_version=1,
            task_id=pending.task_id,
            request_id=pending.request_id,
            question=pending.question,
            recommendation=pending.recommendation,
            fallback=pending.fallback,
            resolution="Yes, deploy",
            source="human",
            resolved_at=datetime.now(UTC).isoformat(),
        )

        apply_human_resolution(
            resolution=resolution,
            repository_path=repository_path_kw,
            task_directory=task_directory,
        )

        return WaitingInputResult(
            action="resolved",
            resolution=resolution,
        )

    # 本次命令最多启动1个正常开发阶段。
    # 首阶段产生决策后立即解决，但阶段额度已耗尽，
    # 因此不得再启动第二个Claude session。
    with patch(
        "long_agent_orchestrator.cli.handle_waiting_input",
        _resolve_immediately,
    ):
        exit_code = main(
            [
                "autonomous-start",
                "--task-id",
                "h10",
                "--repository",
                str(repository_path),
                "--description",
                "Test H10",
                "--state-root",
                str(state_root),
                "--claude-executable",
                str(fake_start),
                "--continuous",
                "--max-stages",
                "1",
            ]
        )

    task_dir = _task_dir(state_root, "h10")
    saved = load_autonomous_state(task_dir)

    assert saved is not None
    assert exit_code == 1

    # 决策已应用。
    assert saved.last_decision_source == "human"

    # 阶段额度耗尽：暂停，但不启动第二个session。
    assert saved.status == "paused"
    assert saved.handoff_ready is True

    # 仅首阶段调用过Claude。
    assert saved.stage_count == 1
    assert saved.segment_count == 1
    assert saved.session_generation == 1
    assert saved.claude_session_id == "h10-first"

    # 决策相关临时文件已经清理。
    assert load_pending_human_input(task_dir) is None


# ══════════════════════════════════════════════════════════════════
# 11. continuous 模式解决决策后，在额度允许时继续新 session
# ══════════════════════════════════════════════════════════════════


def test_H11_continuous_after_decision_continues_with_budget(
    tmp_path: Path,
) -> None:
    """continuous 模式解决决策后，在额度允许时继续新 session。"""
    repository_path = tmp_path / "repo"
    _initialize_repository(repository_path)

    state_root = tmp_path / "state"

    # 首阶段产生人工决策
    fake_start = _make_fake_claude_with_human_decision(
        tmp_path,
        session_id="h11-first",
    )
    main(
        [
            "autonomous-start",
            "--task-id",
            "h11",
            "--repository",
            str(repository_path),
            "--description",
            "Test H11",
            "--state-root",
            str(state_root),
            "--claude-executable",
            str(fake_start),
        ]
    )

    task_dir = _task_dir(state_root, "h11")
    saved = load_autonomous_state(task_dir)
    assert saved is not None
    assert saved.status == "waiting_input"

    # 提交回答
    main(
        [
            "autonomous-answer",
            "--task-id",
            "h11",
            "--state-root",
            str(state_root),
            "--message",
            "Yes, deploy",
        ]
    )

    # resume --continuous --max-stages 5：
    # 决策解决后启动新 session 继续开发
    fake_resume = _make_fake_claude_with_valid_handoff(
        tmp_path,
        marker="task_complete",
        session_id="h11-new",
    )
    main(
        [
            "autonomous-resume",
            "--task-id",
            "h11",
            "--state-root",
            str(state_root),
            "--claude-executable",
            str(fake_resume),
            "--continuous",
            "--max-stages",
            "5",
        ]
    )

    saved = load_autonomous_state(task_dir)
    assert saved is not None

    # 决策已应用
    assert saved.last_decision_source == "human"
    # 新 session 已启动并完成
    assert saved.status == "completed"
    # session_generation 应为 2（首阶段=1，新 session=2）
    assert saved.session_generation == 2
    # stage_count 应为 2（首阶段 + 新 session 的 task_complete）
    assert saved.stage_count == 2


# ══════════════════════════════════════════════════════════════════
# 12. waiting_input 缺少 pending 和 resolution 时 blocked
# ══════════════════════════════════════════════════════════════════


def test_H12_waiting_input_without_pending_or_resolution_is_blocked(
    tmp_path: Path,
) -> None:
    """waiting_input 缺少 pending 和 resolution 时 blocked。"""
    repository_path = tmp_path / "repo"
    _initialize_repository(repository_path)

    state_root = tmp_path / "state"
    task_id = "h12"
    task_dir = _task_dir(state_root, task_id)
    task_dir.mkdir(parents=True, exist_ok=True)

    # 手动创建 waiting_input 状态，但不创建 pending 或 resolution 文件
    state = AutonomousState(
        task_id=task_id,
        repository_path=str(repository_path),
        task_description="Test H12",
        base_commit="abc123",
        status="waiting_input",
        stage_count=1,
        segment_count=1,
        session_generation=1,
        claude_session_id="h12-session",
        handoff_ready=True,
        last_stage_result="stage_complete",
    )
    save_autonomous_state(state, task_dir)

    # resume 应检测到状态损坏 → blocked
    fake_resume = _make_fake_claude(tmp_path, session_id="h12-resume")
    exit_code = main(
        [
            "autonomous-resume",
            "--task-id",
            task_id,
            "--state-root",
            str(state_root),
            "--claude-executable",
            str(fake_resume),
        ]
    )

    saved = load_autonomous_state(task_dir)
    assert saved is not None
    assert saved.status == "blocked"
    assert exit_code == 2


# ══════════════════════════════════════════════════════════════════
# 13. JSON 有 human_request 时，即使 HANDOFF 写 None 仍进入 waiting_input
# ══════════════════════════════════════════════════════════════════


def test_H13_stage_result_human_request_is_authoritative(
    tmp_path: Path,
) -> None:
    """STAGE_RESULT.human_request 决定是否等待人工输入。"""
    repository_path = tmp_path / "repo"
    _initialize_repository(repository_path)

    state_root = tmp_path / "state"
    fake_claude = _make_fake_claude_with_human_decision(
        tmp_path,
        handoff_has_human_decision=False,
        stage_result_has_human_request=True,
    )

    main(
        [
            "autonomous-start",
            "--task-id",
            "h13",
            "--repository",
            str(repository_path),
            "--description",
            "Test H13",
            "--state-root",
            str(state_root),
            "--claude-executable",
            str(fake_claude),
        ]
    )

    task_dir = _task_dir(state_root, "h13")
    saved = load_autonomous_state(task_dir)
    pending = load_pending_human_input(task_dir)

    assert saved is not None
    assert saved.status == "waiting_input"
    assert pending is not None
    assert pending.question == "Should we deploy?"


# ══════════════════════════════════════════════════════════════════
# 14. JSON human_request=null 时，即使 HANDOFF 有问题也不得等待
# ══════════════════════════════════════════════════════════════════


def test_H14_handoff_human_decision_is_not_authoritative(
    tmp_path: Path,
) -> None:
    """HANDOFF 的人工问题不再驱动 waiting_input。"""
    repository_path = tmp_path / "repo"
    _initialize_repository(repository_path)

    state_root = tmp_path / "state"
    fake_claude = _make_fake_claude_with_human_decision(
        tmp_path,
        handoff_has_human_decision=True,
        stage_result_has_human_request=False,
    )

    main(
        [
            "autonomous-start",
            "--task-id",
            "h14",
            "--repository",
            str(repository_path),
            "--description",
            "Test H14",
            "--state-root",
            str(state_root),
            "--claude-executable",
            str(fake_claude),
        ]
    )

    task_dir = _task_dir(state_root, "h14")
    saved = load_autonomous_state(task_dir)

    assert saved is not None
    assert saved.status == "paused"
    assert saved.handoff_ready is True
    assert saved.last_stage_result == "stage_complete"
    assert load_pending_human_input(task_dir) is None


# ══════════════════════════════════════════════════════════════════
# Runtime 测试
# ══════════════════════════════════════════════════════════════════


def test_R1_created_at_and_deadline_same_injected_clock(
    tmp_path: Path,
) -> None:
    """created_at 和 deadline 使用同一注入时钟。"""
    repository_path = tmp_path / "repo"
    _initialize_repository(repository_path)

    task_dir = tmp_path / "tasks" / "r1"
    task_dir.mkdir(parents=True, exist_ok=True)

    # 创建开发文档
    create_all_dev_docs(
        repository_path,
        task_description="Test R1",
        repository_path_str=str(repository_path),
        base_commit="abc123",
    )
    update_handoff_md(
        repository_path,
        overall_progress="In progress",
        completed_this_stage="Work done",
        current_architecture="Same",
        verification="Tests pass",
        known_issues="None",
        next_actions="Continue",
        human_decision=(
            "Question: Deploy?\n"
            "Recommendation: Yes\n"
            "Fallback: No"
        ),
    )

    # 注入固定时钟
    fixed_time = "2026-07-26T12:00:00+00:00"

    def fixed_clock():
        return fixed_time

    pending = create_pending_for_stage(
        task_id="r1",
        task_directory=task_dir,
        stage_number=1,
        human_wait_minutes=15,
        human_request=HumanRequest(
            question="Deploy?",
            recommendation="Yes",
            fallback="No",
        ),
        now_fn=fixed_clock,
    )

    # created_at 应为注入的固定时间
    assert pending.created_at == fixed_time

    # deadline = created_at + 15 分钟
    expected_deadline = datetime.fromisoformat(fixed_time) + timedelta(minutes=15)
    assert pending.deadline == expected_deadline.isoformat()


def test_R1b_create_pending_requires_structured_human_request(
    tmp_path: Path,
) -> None:
    """create_pending_for_stage 不再接受 HANDOFF 兼容路径。"""
    task_dir = tmp_path / "tasks" / "r1b"
    task_dir.mkdir(parents=True, exist_ok=True)

    with pytest.raises(TypeError, match="human_request"):
        create_pending_for_stage(
            task_id="r1b",
            task_directory=task_dir,
            stage_number=1,
            human_wait_minutes=15,
        )


def test_R2_late_answer_uses_fallback(
    tmp_path: Path,
) -> None:
    """晚于 deadline 回答采用 fallback。"""
    repository_path = tmp_path / "repo"
    _initialize_repository(repository_path)

    task_dir = tmp_path / "tasks" / "r2"
    task_dir.mkdir(parents=True, exist_ok=True)

    create_all_dev_docs(
        repository_path,
        task_description="Test R2",
        repository_path_str=str(repository_path),
        base_commit="abc123",
    )
    update_handoff_md(
        repository_path,
        overall_progress="In progress",
        completed_this_stage="Work done",
        current_architecture="Same",
        verification="Tests pass",
        known_issues="None",
        next_actions="Continue",
        human_decision=(
            "Question: Deploy?\n"
            "Recommendation: Yes\n"
            "Fallback: Rollback"
        ),
    )

    # 创建 pending，deadline 在过去
    now_str = "2026-07-26T12:00:00+00:00"

    def now_clock():
        return now_str

    pending = create_pending_for_stage(
        task_id="r2",
        task_directory=task_dir,
        stage_number=1,
        human_wait_minutes=15,
        human_request=HumanRequest(
            question="Deploy?",
            recommendation="Yes",
            fallback="Rollback",
        ),
        now_fn=now_clock,
    )

    # 提交一个晚于 deadline 的回答
    deadline_dt = datetime.fromisoformat(pending.deadline)
    late_response_time = (deadline_dt + timedelta(minutes=5)).isoformat()


    late_response = HumanResponse(
        schema_version=1,
        request_id=pending.request_id,
        task_id=pending.task_id,
        message="Yes, deploy now",
        created_at=late_response_time,
    )
    save_human_response(late_response, task_dir)

    # resolve：当前时间在 deadline 之后 → 晚回答不采用 → fallback
    now_after_deadline = (deadline_dt + timedelta(minutes=1)).isoformat()

    def after_deadline_clock():
        return now_after_deadline

    resolution = resolve_pending_input(
        task_directory=task_dir,
        pending=pending,
        now_fn=after_deadline_clock,
    )

    assert resolution is not None
    assert resolution.source == "fallback"
    assert resolution.resolution == "Rollback"


def test_R3_request_id_idempotent_append(
    tmp_path: Path,
) -> None:
    """request_id 幂等追加：同一 request_id 不重复追加到 DECISIONS.md。"""
    repository_path = tmp_path / "repo"
    _initialize_repository(repository_path)

    task_dir = tmp_path / "tasks" / "r3"
    task_dir.mkdir(parents=True, exist_ok=True)

    create_all_dev_docs(
        repository_path,
        task_description="Test R3",
        repository_path_str=str(repository_path),
        base_commit="abc123",
    )

    resolution = HumanResolution(
        schema_version=1,
        task_id="r3",
        request_id="req-idempotent-001",
        question="Deploy?",
        recommendation="Yes",
        fallback="No",
        resolution="Yes, deploy",
        source="human",
        resolved_at="2026-07-26T12:00:00+00:00",
    )

    # 第一次应用
    apply_human_resolution(
        resolution=resolution,
        repository_path=repository_path,
        task_directory=task_dir,
    )

    decisions_path = repository_path / "docs" / "agent" / "DECISIONS.md"
    content_after_first = decisions_path.read_text(encoding="utf-8")
    count_first = content_after_first.count("req-idempotent-001")

    # 第二次应用（幂等）
    apply_human_resolution(
        resolution=resolution,
        repository_path=repository_path,
        task_directory=task_dir,
    )

    content_after_second = decisions_path.read_text(encoding="utf-8")
    count_second = content_after_second.count("req-idempotent-001")

    # 同一 request_id 不应重复追加
    assert count_first == count_second


def test_R4_resolution_crash_recovery(
    tmp_path: Path,
) -> None:
    """resolution 崩溃恢复：human-resolution.json 存在时可恢复。"""
    repository_path = tmp_path / "repo"
    _initialize_repository(repository_path)

    task_dir = tmp_path / "tasks" / "r4"
    task_dir.mkdir(parents=True, exist_ok=True)

    create_all_dev_docs(
        repository_path,
        task_description="Test R4",
        repository_path_str=str(repository_path),
        base_commit="abc123",
    )
    update_handoff_md(
        repository_path,
        overall_progress="In progress",
        completed_this_stage="Work done",
        current_architecture="Same",
        verification="Tests pass",
        known_issues="None",
        next_actions="Continue",
        human_decision=(
            "Question: Deploy?\n"
            "Recommendation: Yes\n"
            "Fallback: Rollback"
        ),
    )

    # 模拟崩溃：只保存了 human-resolution.json 但未完成后续步骤
    resolution = HumanResolution(
        schema_version=1,
        task_id="r4",
        request_id="req-crash-001",
        question="Deploy?",
        recommendation="Yes",
        fallback="Rollback",
        resolution="Rollback",
        source="fallback",
        resolved_at="2026-07-26T12:00:00+00:00",
    )
    save_human_resolution(resolution, task_dir)

    # 验证 human-resolution.json 存在
    assert load_human_resolution(task_dir) is not None

    # 调用 handle_waiting_input 应能恢复
    result = handle_waiting_input(
        task_directory=task_dir,
        repository_path=repository_path,
        continuous=False,
        now_fn=lambda: "2026-07-26T12:30:00+00:00",
        sleep_fn=lambda s: None,
        monotonic_fn=lambda: 0.0,
    )

    assert result.should_continue
    assert result.resolution is not None
    assert result.resolution.request_id == "req-crash-001"
    assert result.resolution.source == "fallback"

    # 恢复后 human-resolution.json 应被清理
    assert load_human_resolution(task_dir) is None

    # DECISIONS.md 应包含决策记录
    decisions_path = repository_path / "docs" / "agent" / "DECISIONS.md"
    content = decisions_path.read_text(encoding="utf-8")
    assert "req-crash-001" in content



def test_R5_plan_revision_past_deadline_does_not_fallback(
    tmp_path: Path,
) -> None:
    """PLAN 修订即使 deadline 已过也不得自动采用 fallback。"""
    task_dir = tmp_path / "tasks" / "r5"
    task_dir.mkdir(parents=True)

    pending = PendingHumanInput(
        schema_version=1,
        request_id="revision-r5",
        task_id="r5",
        question="Approve PLAN revision?",
        recommendation="Review the semantic changes.",
        fallback="Approve automatically",
        created_at="2026-07-26T12:00:00+00:00",
        deadline="2026-07-26T12:15:00+00:00",
        stage_number=1,
        input_type="plan_revision",
    )
    save_pending_human_input(pending, task_dir)

    resolution = resolve_pending_input(
        task_directory=task_dir,
        pending=pending,
        now_fn=lambda: "2026-07-26T13:00:00+00:00",
    )

    assert resolution is None
    assert load_human_resolution(task_dir) is None
    assert load_pending_human_input(task_dir) == pending


def test_R6_plan_revision_continuous_returns_without_waiting(
    tmp_path: Path,
) -> None:
    """continuous 模式不得轮询或自动解决 PLAN 修订请求。"""
    repository_path = tmp_path / "repo"
    _initialize_repository(repository_path)

    task_dir = tmp_path / "tasks" / "r6"
    task_dir.mkdir(parents=True)

    pending = PendingHumanInput(
        schema_version=1,
        request_id="revision-r6",
        task_id="r6",
        question="Approve PLAN revision?",
        recommendation="Review the semantic changes.",
        fallback="Approve automatically",
        created_at="2026-07-26T12:00:00+00:00",
        deadline="2026-07-26T12:15:00+00:00",
        stage_number=1,
        input_type="plan_revision",
    )
    save_pending_human_input(pending, task_dir)

    with patch(
        "long_agent_orchestrator.human_input_runtime."
        "wait_for_human_response"
    ) as wait_mock:
        result = handle_waiting_input(
            task_directory=task_dir,
            repository_path=repository_path,
            continuous=True,
            now_fn=lambda: "2026-07-26T13:00:00+00:00",
            sleep_fn=lambda _: pytest.fail("must not sleep"),
            monotonic_fn=lambda: 0.0,
        )

    wait_mock.assert_not_called()
    assert result.should_return
    assert result.pending == pending
    assert result.resolution is None
    assert load_human_resolution(task_dir) is None
    assert load_pending_human_input(task_dir) == pending


def test_R7_plan_revision_accepts_explicit_human_response(
    tmp_path: Path,
) -> None:
    """PLAN 修订只由匹配人工回答解决，即使回答晚于 deadline。"""
    task_dir = tmp_path / "tasks" / "r7"
    task_dir.mkdir(parents=True)

    pending = PendingHumanInput(
        schema_version=1,
        request_id="revision-r7",
        task_id="r7",
        question="Approve PLAN revision?",
        recommendation="Review the semantic changes.",
        fallback="Approve automatically",
        created_at="2026-07-26T12:00:00+00:00",
        deadline="2026-07-26T12:15:00+00:00",
        stage_number=1,
        input_type="plan_revision",
    )
    save_pending_human_input(pending, task_dir)

    save_human_response(
        HumanResponse(
            schema_version=1,
            request_id=pending.request_id,
            task_id=pending.task_id,
            message="Reject this revision.",
            created_at="2026-07-26T13:00:00+00:00",
        ),
        task_dir,
    )

    resolution = resolve_pending_input(
        task_directory=task_dir,
        pending=pending,
        now_fn=lambda: "2026-07-26T13:01:00+00:00",
    )

    assert resolution is not None
    assert resolution.source == "human"
    assert resolution.resolution == "Reject this revision."
    assert resolution.input_type == "plan_revision"



def test_R8_plan_revision_resolution_round_trip(
    tmp_path: Path,
) -> None:
    """human-resolution.json 保留 PLAN 修订请求类型。"""
    task_dir = tmp_path / "tasks" / "r8"
    task_dir.mkdir(parents=True)

    resolution = HumanResolution(
        schema_version=1,
        task_id="r8",
        request_id="revision-r8",
        question="Approve PLAN revision?",
        recommendation="Review the semantic changes.",
        fallback="No automatic fallback.",
        resolution="Approve",
        source="human",
        resolved_at="2026-07-29T08:00:00+00:00",
        input_type="plan_revision",
    )

    save_human_resolution(resolution, task_dir)
    loaded = load_human_resolution(task_dir)

    assert loaded == resolution

    payload = json.loads(
        (task_dir / "human-resolution.json").read_text(
            encoding="utf-8"
        )
    )
    assert payload["input_type"] == "plan_revision"


def test_R9_old_resolution_without_input_type_defaults_to_stage_decision(
    tmp_path: Path,
) -> None:
    """旧 human-resolution.json 缺少类型时保持兼容。"""
    task_dir = tmp_path / "tasks" / "r9"
    task_dir.mkdir(parents=True)

    path = task_dir / "human-resolution.json"
    path.write_text(
        json.dumps(
            {
                "schema_version": 1,
                "task_id": "r9",
                "request_id": "legacy-r9",
                "question": "Continue?",
                "recommendation": "Continue",
                "fallback": "Pause",
                "resolution": "Continue",
                "source": "human",
                "resolved_at": "2026-07-29T08:00:00+00:00",
            }
        ),
        encoding="utf-8",
    )

    loaded = load_human_resolution(task_dir)

    assert loaded is not None
    assert loaded.input_type == "stage_decision"



def test_H15_plan_revision_resolution_uses_specialized_handler(
    tmp_path: Path,
) -> None:
    repository_path = tmp_path / "repo"
    _initialize_repository(repository_path)

    state_root = tmp_path / "state"
    task_id = "h15"
    task_dir = _task_dir(state_root, task_id)
    task_dir.mkdir(parents=True, exist_ok=True)

    state = AutonomousState(
        task_id=task_id,
        repository_path=str(repository_path),
        task_description="Test PLAN revision resolution routing.",
        base_commit="abc123",
        status="waiting_input",
        stage_count=1,
        segment_count=1,
        session_generation=1,
        claude_session_id="old-session",
        current_stage_session_id="old-session",
        handoff_ready=False,
        last_stage_result="plan_revision_pending_input",
        pending_input_type="plan_revision",
        plan_required=True,
        plan_revision=1,
    )
    save_autonomous_state(state, task_dir)

    resolution = HumanResolution(
        schema_version=1,
        task_id=task_id,
        request_id="revision-h15",
        question="Approve PLAN revision?",
        recommendation="Review it.",
        fallback="No fallback.",
        resolution="approve",
        source="human",
        resolved_at="2026-07-29T10:00:00+00:00",
        input_type="plan_revision",
    )

    def fake_apply_plan_revision(
        *,
        state: AutonomousState,
        **_: object,
    ) -> PlanRevisionResolutionResult:
        state.status = "paused"
        state.handoff_ready = True
        state.last_stage_result = "stage_complete"
        state.pending_input_type = "stage_decision"
        state.plan_revision = 2
        return PlanRevisionResolutionResult(
            action="applied",
            decision="approve",
        )

    fake_claude = _make_fake_claude(
        tmp_path,
        session_id="must-not-run",
    )

    with (
        patch(
            "long_agent_orchestrator.cli.handle_waiting_input",
            return_value=WaitingInputResult(
                action="resolved",
                resolution=resolution,
            ),
        ),
        patch(
            "long_agent_orchestrator.cli.apply_plan_revision_resolution",
            side_effect=fake_apply_plan_revision,
        ) as apply_mock,
        # Round 2 起，PLAN 修订应用后 resume 继续进入 deterministic
        # lifecycle 循环。本测试聚焦“修订解决走专用 handler”：用 spy
        # 记录续跑入口（不真正执行阶段机制）。
        patch(
            "long_agent_orchestrator.cli._continuous_loop",
            side_effect=lambda **kwargs: kwargs["state"],
        ) as lifecycle_mock,
    ):
        exit_code = main(
            [
                "autonomous-resume",
                "--task-id",
                task_id,
                "--state-root",
                str(state_root),
                "--claude-executable",
                str(fake_claude),
            ]
        )

    saved = load_autonomous_state(task_dir)

    assert exit_code == 1
    assert apply_mock.call_count == 1
    # 修订应用后，同一 invocation 继续进入 lifecycle 循环。
    assert lifecycle_mock.call_count == 1
    assert saved is not None
    assert saved.status == "paused"
    assert saved.handoff_ready is True
    assert saved.last_stage_result == "stage_complete"
    assert saved.pending_input_type == "stage_decision"
    assert saved.plan_revision == 2
    assert saved.last_decision_source == "human"
    assert saved.claude_session_id is None
    assert saved.current_stage_session_id is None
    assert saved.segment_count == 1



def test_H16_plan_revision_approve_real_cli_end_to_end(
    tmp_path: Path,
) -> None:
    """真实 answer/resume 链路批准并应用 PLAN 修订。"""
    repository_path = tmp_path / "repo"
    _initialize_repository(repository_path)

    # Generic human-resolution application records the decision here.
    agent_docs = repository_path / "docs" / "agent"
    agent_docs.mkdir(parents=True)
    (agent_docs / "DECISIONS.md").write_text(
        "# Decisions\n",
        encoding="utf-8",
    )
    (agent_docs / "TASK.md").write_text(
        "# Task\n\nTest real PLAN revision CLI flow.\n",
        encoding="utf-8",
    )
    (agent_docs / "HANDOFF.md").write_text(
        """# Handoff

## Human decision
Question: None
Recommendation: None
Fallback: None
""",
        encoding="utf-8",
    )

    task_id = "h16"
    state_root = tmp_path / "state"
    task_dir = _task_dir(state_root, task_id)
    task_dir.mkdir(parents=True)

    current_plan = AutonomousPlanDocument(
        task_id=task_id,
        objective="Complete the original task.",
        revision=1,
        stages=[
            AutonomousPlanStage(
                stage_id="stage-001",
                title="Implementation",
                objective="Implement the behavior.",
                acceptance_criteria=["The behavior works."],
                verification_commands=["pytest -q"],
                status="completed",
                attempts=1,
                completed_stage_number=1,
                last_summary="Implementation completed.",
            )
        ],
    )
    save_autonomous_plan(repository_path, current_plan)

    proposed_plan = current_plan.model_copy(deep=True)
    proposed_plan.revision = 2
    proposed_plan.objective = "Complete the approved revised task."

    # The model may propose semantic content only; runtime fields must be
    # neutral and are reconstructed by the Orchestrator after approval.
    for stage in proposed_plan.stages:
        stage.status = "pending"
        stage.attempts = 0
        stage.completed_stage_number = None
        stage.last_summary = None

    request = PlanRevisionRequest(
        request_id="revision-h16",
        task_id=task_id,
        base_revision=1,
        requested_by_stage_id="stage-001",
        created_at=datetime(2026, 7, 29, tzinfo=UTC),
        summary="Revise the overall objective.",
        rationale="The accepted task objective changed.",
        change_types=["objective"],
        proposed_plan=proposed_plan,
    )
    save_plan_revision_request(repository_path, request)

    state = AutonomousState(
        task_id=task_id,
        repository_path=str(repository_path),
        task_description="Test real PLAN revision CLI flow.",
        base_commit=_run_git(repository_path, "rev-parse", "HEAD"),
        status="paused",
        stage_count=1,
        segment_count=1,
        session_generation=1,
        claude_session_id="old-session",
        current_stage_session_id="old-session",
        handoff_ready=False,
        last_stage_result="verification_failed",
        plan_required=True,
        plan_revision=1,
        plan_stage_count=1,
        completed_plan_stages=1,
    )
    save_autonomous_state(state, task_dir)

    # Real post-stage processing creates a no-deadline plan_revision pending.
    action = _process_post_stage_human_requests(
        state=state,
        task_directory=task_dir,
        repository_path=repository_path,
        human_wait_minutes=15,
        stage_document=None,
    )

    pending = load_pending_human_input(task_dir)
    assert action == "waiting_input"
    assert pending is not None
    assert pending.request_id == "revision-h16"
    assert pending.input_type == "plan_revision"
    assert pending.deadline is None

    # Submit through the real CLI command.
    answer_exit = main(
        [
            "autonomous-answer",
            "--task-id",
            task_id,
            "--state-root",
            str(state_root),
            "--message",
            "approve",
        ]
    )

    response = load_human_response(task_dir)
    assert answer_exit == 0
    assert response is not None
    assert response.request_id == "revision-h16"
    assert response.message == "approve"

    # Resume should consume the real response and apply the real request.
    # Round 2 起，修订应用后同一 invocation 继续 deterministic 生命周期：
    # 本任务批准后的 PLAN 已全部完成（历史 stage 不得重开），因此下一
    # 个机械可知动作是 Completion Audit。Claude 的唯一调用必须是该
    # 审计（完成审计协议 prompt），而不是为了“解决人工决策”而调用。
    claude_called = tmp_path / "h16_claude_called"
    claude_prompts = tmp_path / "h16_prompts.txt"
    handoff_counter = tmp_path / "h16_handoff_count.txt"
    fake_claude = tmp_path / "fake_claude_h16.sh"
    fake_claude.write_text(
        f"""#!/usr/bin/env bash
touch "{claude_called}"
printf '%s\\n---CALL---\\n' "$*" >> "{claude_prompts}"
{handoff_write_bash(counter_file=handoff_counter)}
{stage_result_write_bash(outcome="task_complete")}
{claude_json_response(
    session_id="h16-audit-session",
    result_text="Audit complete",
)}
""",
        encoding="utf-8",
    )
    fake_claude.chmod(0o755)

    resume_exit = main(
        [
            "autonomous-resume",
            "--task-id",
            task_id,
            "--state-root",
            str(state_root),
            "--claude-executable",
            str(fake_claude),
        ]
    )

    applied_plan = load_autonomous_plan(
        repository_path,
        expected_task_id=task_id,
    )
    saved = load_autonomous_state(task_dir)

    # 审计接受任务完成：一次 resume 完成“应用修订 + 完成审计”。
    assert resume_exit == 0

    assert applied_plan.revision == 2
    assert applied_plan.objective == "Complete the approved revised task."
    assert applied_plan.stages[0].status == "completed"
    assert applied_plan.stages[0].attempts == 1
    assert applied_plan.stages[0].completed_stage_number == 1
    assert applied_plan.stages[0].last_summary == (
        "Implementation completed."
    )

    assert saved is not None
    assert saved.status == "completed"
    assert saved.plan_revision == 2
    assert saved.completed_plan_stages == 1
    assert saved.last_stage_result == "task_complete"
    assert saved.pending_input_type == "stage_decision"
    assert saved.last_decision_source == "human"
    assert saved.stage_count == 2
    # 修订解决本身零调用；唯一的模型调用是 Completion Audit。
    assert saved.segment_count == 2
    assert saved.session_generation == 2
    assert saved.last_completion_audit_session_id == "h16-audit-session"

    prompts = claude_prompts.read_text(encoding="utf-8")
    assert prompts.count("---CALL---") == 1
    assert "Completion Audit Protocol" in prompts

    # Entire transient request/response pipeline must be cleaned.
    assert load_pending_human_input(task_dir) is None
    assert load_human_response(task_dir) is None
    assert load_human_resolution(task_dir) is None
    assert not plan_revision_request_path(repository_path).exists()

    decisions = (
        repository_path / "docs" / "agent" / "DECISIONS.md"
    ).read_text(encoding="utf-8")
    assert "revision-h16" in decisions
    assert "Human answer: approve" in decisions



def test_R10_plan_revision_resolution_survives_generic_cleanup(
    tmp_path: Path,
) -> None:
    """PLAN 修订决定必须保留到专用事务完成。"""
    repository_path = tmp_path / "repo"
    _initialize_repository(repository_path)

    task_dir = tmp_path / "tasks" / "r10"
    task_dir.mkdir(parents=True)

    pending = PendingHumanInput(
        schema_version=1,
        task_id="r10",
        request_id="revision-r10",
        stage_number=1,
        question="Approve PLAN revision?",
        recommendation="Review the proposed PLAN.",
        fallback="No automatic fallback.",
        created_at="2026-07-29T09:00:00+00:00",
        deadline=None,
        input_type="plan_revision",
    )
    save_pending_human_input(pending, task_dir)
    save_human_response(
        make_human_response(
            task_id="r10",
            request_id="revision-r10",
            message="approve",
        ),
        task_dir,
    )

    result = handle_waiting_input(
        task_directory=task_dir,
        repository_path=repository_path,
        continuous=False,
        now_fn=lambda: "2026-07-29T09:02:00+00:00",
    )

    persisted = load_human_resolution(task_dir)

    assert result.should_continue
    assert result.resolution is not None
    assert result.resolution.input_type == "plan_revision"
    assert persisted == result.resolution
    assert load_pending_human_input(task_dir) is None
    assert load_human_response(task_dir) is None



def test_H17_paused_residual_plan_resolution_is_rerouted(
    tmp_path: Path,
) -> None:
    """paused 状态中的残留 PLAN 事务不得启动 Claude。"""
    repository_path = tmp_path / "repo"
    _initialize_repository(repository_path)

    agent_docs = repository_path / "docs" / "agent"
    agent_docs.mkdir(parents=True)
    (agent_docs / "DECISIONS.md").write_text(
        "# Decisions\n",
        encoding="utf-8",
    )
    (agent_docs / "HANDOFF.md").write_text(
        """# Handoff

## Human decision
Question: None
Recommendation: None
Fallback: None
""",
        encoding="utf-8",
    )

    task_id = "h17"
    state_root = tmp_path / "state"
    task_dir = _task_dir(state_root, task_id)
    task_dir.mkdir(parents=True)

    save_autonomous_plan(
        repository_path,
        AutonomousPlanDocument(
            task_id=task_id,
            objective="Recover the interrupted PLAN revision.",
            revision=1,
            stages=[
                AutonomousPlanStage(
                    stage_id="stage-001",
                    title="Implementation",
                    objective="Complete the current implementation.",
                    acceptance_criteria=["Implementation is complete."],
                    verification_commands=["pytest -q"],
                    status="pending",
                )
            ],
        ),
    )

    state = AutonomousState(
        task_id=task_id,
        repository_path=str(repository_path),
        task_description="Recover residual PLAN transaction.",
        base_commit=_run_git(repository_path, "rev-parse", "HEAD"),
        status="paused",
        handoff_ready=True,
        last_stage_result="stage_complete",
        pending_input_type="stage_decision",
        plan_required=True,
        plan_revision=1,
        # 与磁盘上的 PLAN.json 保持一致（1 个 pending stage）。Round 2 起
        # 非 --continuous 的修订应用同样执行 continuous 路径的
        # PLAN/state 一致性校验。
        plan_stage_count=1,
        completed_plan_stages=0,
    )
    save_autonomous_state(state, task_dir)

    resolution = HumanResolution(
        schema_version=1,
        task_id=task_id,
        request_id="revision-h17",
        question="Approve PLAN revision?",
        recommendation="Review it.",
        fallback="No fallback.",
        resolution="approve",
        source="human",
        resolved_at="2026-07-29T10:00:00+00:00",
        input_type="plan_revision",
    )
    save_human_resolution(resolution, task_dir)

    claude_called = tmp_path / "h17_claude_called"
    fake_claude = tmp_path / "fake_claude_h17.sh"
    fake_claude.write_text(
        f"""#!/usr/bin/env bash
touch "{claude_called}"
exit 99
""",
        encoding="utf-8",
    )
    fake_claude.chmod(0o755)

    def fake_plan_revision_resolution(
        *,
        state: AutonomousState,
        **_: object,
    ) -> PlanRevisionResolutionResult:
        assert state.status == "waiting_input"
        assert state.pending_input_type == "plan_revision"
        assert (
            state.last_stage_result
            == "plan_revision_pending_input"
        )

        state.status = "paused"
        state.handoff_ready = True
        state.pending_input_type = "stage_decision"
        state.last_stage_result = "stage_complete"
        state.plan_revision = 2
        clear_human_resolution(task_dir)

        return PlanRevisionResolutionResult(
            action="applied",
            decision="approve",
        )

    with (
        patch(
            "long_agent_orchestrator.cli."
            "apply_plan_revision_resolution",
            side_effect=fake_plan_revision_resolution,
        ) as apply_mock,
        # Round 2 起，残留事务收敛后 resume 继续 lifecycle；本测试聚焦
        # “事务恢复本身不启动 Claude”，用 spy 记录取代真实阶段执行。
        patch(
            "long_agent_orchestrator.cli._continuous_loop",
            side_effect=lambda **kwargs: kwargs["state"],
        ) as lifecycle_mock,
    ):
        exit_code = main(
            [
                "autonomous-resume",
                "--task-id",
                task_id,
                "--state-root",
                str(state_root),
                "--claude-executable",
                str(fake_claude),
            ]
        )

    saved = load_autonomous_state(task_dir)

    assert exit_code == 1
    assert apply_mock.call_count == 1
    # 事务收敛进入了 lifecycle 续跑（Round 2 契约），但事务处理本身
    # 没有任何 Claude 调用。
    assert lifecycle_mock.call_count == 1
    assert not claude_called.exists()
    assert load_human_resolution(task_dir) is None
    assert saved is not None
    assert saved.status == "paused"
    assert saved.plan_revision == 2
