"""自主阶段 CLI 集成测试。

覆盖交接验证、阶段循环、recovery、session 轮换、max-stages 等核心行为。
"""

import json
import subprocess
from pathlib import Path

import pytest

from long_agent_orchestrator.autonomous_plan import (
    AutonomousPlanStage,
    load_autonomous_plan,
)
from long_agent_orchestrator.autonomous_state import (
    STAGE_COMPLETE_MARKER,
    TASK_COMPLETE_MARKER,
    acquire_autonomous_lock,
    load_autonomous_state,
    release_autonomous_lock,
)
from long_agent_orchestrator.cli import (
    _record_external_stage_verification,
    main,
)
from long_agent_orchestrator.handoff_docs import (
    load_stage_snapshot,
)
from long_agent_orchestrator.verification import (
    load_verification_result,
)
from long_agent_orchestrator.verification import (
    run_verification_commands as real_run_verification_commands,
)
from long_agent_orchestrator.verification_definition_admission import (
    load_verification_definition_failure,
)
from long_agent_orchestrator.verification_failure_diagnosis import (
    load_verification_failure_diagnoses,
)
from tests.fake_claude_helpers import stage_result_write_bash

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



@pytest.fixture(autouse=True)
def _disable_transient_api_retry_sleep(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Autonomous 测试保留重试次数，但不执行真实退避等待。"""

    monkeypatch.setattr(
        "long_agent_orchestrator.backend_invoker."
        "BackendInvoker._sleep",
        lambda _self, _delay_seconds: None,
    )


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


def _plan_bootstrap_envelope(plan: dict) -> str:
    """构造 read-only planning 调用的结构化 PLAN 候选 JSON 信封。

    Planning-only bootstrap lifecycle：autonomous-start --persistent-plan
    的第一次调用是只读规划，fake Claude 必须只回答一个带
    ``structured_output`` 的 JSON 结果信封。候选阶段只允许六个语义字段
    （extra="forbid"）；status/attempts/max_attempts 等运行时字段由
    Controller 拥有（normalize_bootstrap_plan 会把 max_attempts 重置为
    默认值 3，与这些夹具一致），因此从测试既有的 ``plan`` dict 派生时
    必须剥掉它们。
    """

    stages = [
        {
            "stage_id": stage["stage_id"],
            "title": stage["title"],
            "objective": stage["objective"],
            "dependencies": list(stage.get("dependencies", [])),
            "acceptance_criteria": list(
                stage["acceptance_criteria"]
            ),
            "verification_commands": list(
                stage["verification_commands"]
            ),
        }
        for stage in plan["stages"]
    ]
    envelope = {
        "is_error": False,
        "terminal_reason": "completed",
        "subtype": "success",
        "session_id": "plan-bootstrap-session",
        "num_turns": 1,
        "total_cost_usd": 0,
        "usage": {},
        "result": "planned",
        "errors": [],
        "structured_output": {
            "objective": plan["objective"],
            "execution_policy": {
                "development_max_turns": 40,
                "rationale": "test fixture fuse",
            },
            "stages": stages,
        },
    }
    return json.dumps(envelope, ensure_ascii=False, indent=2)


def _planning_branch(plan: dict) -> str:
    """构造 fake 脚本最顶部的 read-only planning 分支。

    该分支必须位于调用计数器逻辑和任何 mkdir 之前：规划调用只回答
    结构化候选并立即退出，不触碰任何仓库文件，也绝不计入
    Development 调用计数。
    """

    return (
        'if printf \'%s\' " $* " '
        '| grep -q "read-only planning agent"; then\n'
        "cat <<'PLAN_BOOTSTRAP_JSON'\n"
        f"{_plan_bootstrap_envelope(plan)}\n"
        "PLAN_BOOTSTRAP_JSON\n"
        "exit 0\n"
        "fi\n"
    )


def _answer_plan_gate(
    state_root: Path,
    task_id: str,
    message: str = "approve",
) -> None:
    """写入初始 PLAN 审批等待的人工回答（human-response.json）。"""

    task_directory = _task_dir(state_root, task_id)
    pending = json.loads(
        (task_directory / "pending-human-input.json").read_text(
            encoding="utf-8"
        )
    )
    response = {
        "schema_version": 1,
        "request_id": pending["request_id"],
        "task_id": pending["task_id"],
        "message": message,
        "created_at": "2026-08-30T00:00:00+00:00",
    }
    (task_directory / "human-response.json").write_text(
        json.dumps(response),
        encoding="utf-8",
    )


def _make_fake_claude(
    tmp_path: Path,
    *,
    session_id: str = "fake-session",
    terminal_reason: str = "completed",
    is_error: bool = False,
    result_text: str = "Done",
    subtype: str = "success",
    num_turns: int = 1,
    total_cost_usd: float = 0.1,
    input_tokens: int = 500,
    output_tokens: int = 100,
    exit_code: int = 0,
    errors: list[str] | None = None,
    extra_lines: str = "",
) -> Path:
    """创建一个 fake Claude 脚本，返回指定的 JSON 响应。"""
    script = tmp_path / "fake_claude.sh"
    errors_json = json.dumps(errors or [])
    script.write_text(
        f"""#!/usr/bin/env bash
{extra_lines}
cat <<'JSON'
{{
  "is_error": {json.dumps(is_error)},
  "terminal_reason": {json.dumps(terminal_reason)},
  "subtype": {json.dumps(subtype)},
  "session_id": {json.dumps(session_id)},
  "num_turns": {num_turns},
  "total_cost_usd": {total_cost_usd},
  "usage": {{
    "input_tokens": {input_tokens},
    "output_tokens": {output_tokens}
  }},
  "result": {json.dumps(result_text)},
  "errors": {errors_json}
}}
JSON
""",
        encoding="utf-8",
    )
    script.chmod(0o755)
    return script


def _make_fake_claude_max_turns(
    tmp_path: Path,
    *,
    session_id: str = "max-turns-session",
) -> Path:
    """创建一个返回 max_turns 的 fake Claude 脚本。"""
    return _make_fake_claude(
        tmp_path,
        session_id=session_id,
        terminal_reason="max_turns",
        is_error=True,
        subtype="error_max_turns",
        result_text="",
    )


def _make_fake_claude_with_valid_handoff(
    tmp_path: Path,
    *,
    session_id: str = "fake-session",
    marker: str = "stage_complete",
) -> Path:
    """创建一个在返回标记前更新 HANDOFF.md 的 fake Claude 脚本。

    脚本在仓库工作目录中运行，因此 docs/agent/ 相对路径可用。
    它会：
    - 保持 TASK.md 不变
    - 有效更新 HANDOFF.md（包含所有必需章节和有效 Human decision）
    - 保持 DECISIONS.md 不变
    - 然后返回 STAGE_COMPLETE 或 TASK_COMPLETE 标记

    使用调用计数器确保每次调用写入不同的内容，
    这样连续循环中第二阶段的 HANDOFF.md 不会与快照相同。
    """
    if marker == "task_complete":
        marker_text = TASK_COMPLETE_MARKER
        outcome = "task_complete"
    else:
        marker_text = STAGE_COMPLETE_MARKER
        outcome = "stage_complete"

    counter_file = tmp_path / "handoff_counter.txt"
    stage_result_bash = stage_result_write_bash(
        outcome=outcome,
        stage_number="PARSED",
    )
    script = tmp_path / "fake_claude_handoff.sh"
    script.write_text(
        f"""#!/usr/bin/env bash
# 递增调用计数器
if [ ! -f "{counter_file}" ]; then
    echo "0" > "{counter_file}"
fi
COUNT=$(($(cat "{counter_file}") + 1))
echo "$COUNT" > "{counter_file}"

# 更新 HANDOFF.md：覆盖为有效内容（每次调用使用不同的时间戳）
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


def _make_fake_claude_with_args_capture(
    tmp_path: Path,
    capture_file: Path,
    *,
    result_text: str = "ok",
    session_id: str = "args-session",
) -> Path:
    """创建一个把所有参数写入文件的 fake Claude 脚本。"""
    script = tmp_path / "fake_claude_args.sh"
    script.write_text(
        f"""#!/usr/bin/env bash
echo "$@" > "{capture_file}"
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
  "result": {json.dumps(result_text)},
  "errors": []
}}
JSON
""",
        encoding="utf-8",
    )
    script.chmod(0o755)
    return script


def _make_fake_claude_with_handoff_and_capture(
    tmp_path: Path,
    capture_file: Path,
    *,
    marker: str = "stage_complete",
    session_id: str = "capture-session",
) -> Path:
    """创建一个更新 HANDOFF.md 并捕获参数的 fake Claude 脚本。"""
    if marker == "task_complete":
        marker_text = TASK_COMPLETE_MARKER
    else:
        marker_text = STAGE_COMPLETE_MARKER

    script = tmp_path / "fake_claude_handoff_capture.sh"
    script.write_text(
        f"""#!/usr/bin/env bash
echo "$@" > "{capture_file}"
# 更新 HANDOFF.md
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

cat <<'JSON'
{{
  "is_error": false,
  "terminal_reason": "completed",
  "subtype": "success",
  "session_id": "{session_id}",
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


def _make_fake_claude_api_error(
    tmp_path: Path,
    *,
    session_id: str = "api-error-session",
    num_turns: int = 1,
) -> Path:
    """创建一个返回 API 错误的 fake Claude 脚本。"""
    return _make_fake_claude(
        tmp_path,
        session_id=session_id,
        terminal_reason="api_error",
        is_error=True,
        subtype="error_api",
        num_turns=num_turns,
        errors=["API error occurred"],
        exit_code=1,
    )


def _make_fake_claude_modifying_task_md(
    tmp_path: Path,
    *,
    marker: str = "stage_complete",
    session_id: str = "modify-task-session",
) -> Path:
    """创建一个修改 TASK.md 的 fake Claude 脚本。"""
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

    script = tmp_path / "fake_claude_modify_task.sh"
    script.write_text(
        f"""#!/usr/bin/env bash
# 修改 TASK.md（违反不变性约束）
if [ -f docs/agent/TASK.md ]; then
    echo "MODIFIED" >> docs/agent/TASK.md
fi

{stage_result_bash}

cat <<'JSON'
{{
  "is_error": false,
  "terminal_reason": "completed",
  "subtype": "success",
  "session_id": "{session_id}",
  "num_turns": 1,
  "total_cost_usd": 0.1,
  "usage": {{
    "input_tokens": 500,
    "output_tokens": 100
  }},
  "result": "Done\\n{marker_text}",
  "errors": []
}}
JSON
""",
        encoding="utf-8",
    )
    script.chmod(0o755)
    return script


def _make_fake_claude_rewriting_decisions_md(
    tmp_path: Path,
    *,
    marker: str = "stage_complete",
    session_id: str = "rewrite-decisions-session",
) -> Path:
    """创建一个重写（而非追加）DECISIONS.md 的 fake Claude 脚本。"""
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

    script = tmp_path / "fake_claude_rewrite_decisions.sh"
    script.write_text(
        f"""#!/usr/bin/env bash
# 重写 DECISIONS.md（违反追加约束）
if [ -f docs/agent/DECISIONS.md ]; then
    echo "# Overwritten" > docs/agent/DECISIONS.md
fi

{stage_result_bash}

cat <<'JSON'
{{
  "is_error": false,
  "terminal_reason": "completed",
  "subtype": "success",
  "session_id": "{session_id}",
  "num_turns": 1,
  "total_cost_usd": 0.1,
  "usage": {{
    "input_tokens": 500,
    "output_tokens": 100
  }},
  "result": "Done\\n{marker_text}",
  "errors": []
}}
JSON
""",
        encoding="utf-8",
    )
    script.chmod(0o755)
    return script


def _make_fake_claude_stage_complete_no_handoff_update(
    tmp_path: Path,
    *,
    session_id: str = "no-update-session",
) -> Path:
    """创建一个返回 STAGE_COMPLETE 但不更新 HANDOFF.md 的 fake Claude 脚本。"""
    stage_result_bash = stage_result_write_bash(
        outcome="stage_complete",
        stage_number="PARSED",
    )

    script = tmp_path / "fake_claude_no_handoff_update.sh"
    script.write_text(
        f"""#!/usr/bin/env bash
# 不更新 HANDOFF.md
{stage_result_bash}

cat <<'JSON'
{{
  "is_error": false,
  "terminal_reason": "completed",
  "subtype": "success",
  "session_id": "{session_id}",
  "num_turns": 1,
  "total_cost_usd": 0.1,
  "usage": {{
    "input_tokens": 500,
    "output_tokens": 100
  }},
  "result": "Stage done\\n{STAGE_COMPLETE_MARKER}",
  "errors": []
}}
JSON
""",
        encoding="utf-8",
    )
    script.chmod(0o755)
    return script


def _make_fake_claude_with_handoff_and_resume_capture(
    tmp_path: Path,
    capture_file: Path,
    *,
    marker: str = "stage_complete",
    session_id: str = "resume-capture-session",
) -> Path:
    """创建一个更新 HANDOFF.md、捕获参数、并支持 --resume 检测的 fake Claude。"""
    if marker == "task_complete":
        marker_text = TASK_COMPLETE_MARKER
    else:
        marker_text = STAGE_COMPLETE_MARKER

    script = tmp_path / "fake_claude_handoff_resume.sh"
    script.write_text(
        f"""#!/usr/bin/env bash
echo "$@" > "{capture_file}"
# 更新 HANDOFF.md
mkdir -p docs/agent
cat > docs/agent/HANDOFF.md <<'HANDOFF'
# Handoff

## Overall progress
Task progressing.

## Completed this stage
Recovery completed.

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

cat <<'JSON'
{{
  "is_error": false,
  "terminal_reason": "completed",
  "subtype": "success",
  "session_id": "{session_id}",
  "num_turns": 1,
  "total_cost_usd": 0.1,
  "usage": {{
    "input_tokens": 500,
    "output_tokens": 100
  }},
  "result": "Recovery done\\n{marker_text}",
  "errors": []
}}
JSON
""",
        encoding="utf-8",
    )
    script.chmod(0o755)
    return script


# ══════════════════════════════════════════════════════════════════
# A. 文档与快照
# ══════════════════════════════════════════════════════════════════


def test_A1_start_creates_docs_and_snapshot(
    tmp_path: Path,
) -> None:
    """autonomous-start 创建文档并保存阶段快照。"""
    repository_path = tmp_path / "repo"
    _initialize_repository(repository_path)

    state_root = tmp_path / "state"
    fake_claude = _make_fake_claude(tmp_path)

    main(
        [
            "autonomous-start",
            "--task-id",
            "a1",
            "--repository",
            str(repository_path),
            "--description",
            "Test A1",
            "--state-root",
            str(state_root),
            "--claude-executable",
            str(fake_claude),
        ]
    )

    task_dir = _task_dir(state_root, "a1")

    # 开发文档已创建
    assert (repository_path / "docs" / "agent" / "TASK.md").is_file()
    assert (repository_path / "docs" / "agent" / "HANDOFF.md").is_file()
    assert (repository_path / "docs" / "agent" / "DECISIONS.md").is_file()

    # 阶段快照已保存
    snapshot = load_stage_snapshot(task_dir)
    assert snapshot is not None
    assert snapshot.task_md is not None
    assert snapshot.handoff_md is not None
    assert snapshot.decisions_md is not None


def test_A2_start_fails_when_docs_exist(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """TASK.md、HANDOFF.md 或 DECISIONS.md 任一个已存在时，start 失败。"""
    repository_path = tmp_path / "repo"
    _initialize_repository(repository_path)

    # 预先创建 TASK.md 并提交（保持仓库干净）
    agent_dir = repository_path / "docs" / "agent"
    agent_dir.mkdir(parents=True)
    (agent_dir / "TASK.md").write_text("# Existing task\n", encoding="utf-8")
    _run_git(repository_path, "add", "docs/agent/TASK.md")
    _run_git(repository_path, "commit", "-m", "Add existing TASK.md")

    state_root = tmp_path / "state"

    exit_code = main(
        [
            "autonomous-start",
            "--task-id",
            "a2",
            "--repository",
            str(repository_path),
            "--description",
            "Test A2",
            "--state-root",
            str(state_root),
        ]
    )

    captured = capsys.readouterr()
    assert exit_code == 2
    assert "already exists" in captured.err


def test_A3_no_state_file_on_doc_conflict(
    tmp_path: Path,
) -> None:
    """文档冲突时不创建 autonomous-state.json。"""
    repository_path = tmp_path / "repo"
    _initialize_repository(repository_path)

    agent_dir = repository_path / "docs" / "agent"
    agent_dir.mkdir(parents=True)
    (agent_dir / "HANDOFF.md").write_text("# Existing\n", encoding="utf-8")

    state_root = tmp_path / "state"

    main(
        [
            "autonomous-start",
            "--task-id",
            "a3",
            "--repository",
            str(repository_path),
            "--description",
            "Test A3",
            "--state-root",
            str(state_root),
        ]
    )

    task_dir = _task_dir(state_root, "a3")
    assert not (task_dir / "autonomous-state.json").exists()


def test_A4_no_claude_call_on_doc_conflict(
    tmp_path: Path,
) -> None:
    """文档冲突时不调用 Claude。"""
    repository_path = tmp_path / "repo"
    _initialize_repository(repository_path)

    agent_dir = repository_path / "docs" / "agent"
    agent_dir.mkdir(parents=True)
    (agent_dir / "DECISIONS.md").write_text("# Existing\n", encoding="utf-8")

    state_root = tmp_path / "state"

    # 使用一个会创建标记文件的 fake Claude，验证它没被调用
    marker_file = tmp_path / "claude_was_called.txt"
    fake_claude = _make_fake_claude(
        tmp_path,
        extra_lines=f"touch {marker_file}",
    )

    main(
        [
            "autonomous-start",
            "--task-id",
            "a4",
            "--repository",
            str(repository_path),
            "--description",
            "Test A4",
            "--state-root",
            str(state_root),
            "--claude-executable",
            str(fake_claude),
        ]
    )

    assert not marker_file.exists()


def test_A5_snapshot_uses_atomic_persistence(
    tmp_path: Path,
) -> None:
    """阶段快照使用原子持久化。"""
    repository_path = tmp_path / "repo"
    _initialize_repository(repository_path)

    state_root = tmp_path / "state"
    fake_claude = _make_fake_claude(tmp_path)

    main(
        [
            "autonomous-start",
            "--task-id",
            "a5",
            "--repository",
            str(repository_path),
            "--description",
            "Test A5",
            "--state-root",
            str(state_root),
            "--claude-executable",
            str(fake_claude),
        ]
    )

    task_dir = _task_dir(state_root, "a5")

    # 快照文件存在
    snapshot_path = task_dir / "stage-docs-snapshot.json"
    assert snapshot_path.is_file()

    # 临时文件已被清理
    tmp_files = list(task_dir.glob(".stage-snapshot-*.tmp"))
    assert len(tmp_files) == 0


def test_A6_recovery_uses_original_snapshot(
    tmp_path: Path,
) -> None:
    """recovery 继续使用原阶段快照。"""
    repository_path = tmp_path / "repo"
    _initialize_repository(repository_path)

    state_root = tmp_path / "state"

    # start 返回 max_turns → 触发 recovery
    fake_start = _make_fake_claude_max_turns(
        tmp_path,
        session_id="a6-session",
    )

    main(
        [
            "autonomous-start",
            "--task-id",
            "a6",
            "--repository",
            str(repository_path),
            "--description",
            "Test A6",
            "--state-root",
            str(state_root),
            "--claude-executable",
            str(fake_start),
        ]
    )

    task_dir = _task_dir(state_root, "a6")

    # recovery 后快照仍然存在（recovery 不清理快照）
    snapshot = load_stage_snapshot(task_dir)
    assert snapshot is not None
    assert snapshot.task_md is not None


def test_A7_valid_stage_clears_snapshot(
    tmp_path: Path,
) -> None:
    """有效阶段完成后清理旧快照。"""
    repository_path = tmp_path / "repo"
    _initialize_repository(repository_path)

    state_root = tmp_path / "state"
    fake_claude = _make_fake_claude_with_valid_handoff(
        tmp_path,
        marker="stage_complete",
    )

    main(
        [
            "autonomous-start",
            "--task-id",
            "a7",
            "--repository",
            str(repository_path),
            "--description",
            "Test A7",
            "--state-root",
            str(state_root),
            "--claude-executable",
            str(fake_claude),
        ]
    )

    task_dir = _task_dir(state_root, "a7")

    # 验证通过后快照被清理
    snapshot = load_stage_snapshot(task_dir)
    assert snapshot is None


def test_A8_next_stage_creates_new_snapshot(
    tmp_path: Path,
) -> None:
    """下一新阶段创建新快照。"""
    repository_path = tmp_path / "repo"
    _initialize_repository(repository_path)

    state_root = tmp_path / "state"

    # 首阶段完成 → continuous → 第二阶段
    fake_claude = _make_fake_claude_with_valid_handoff(
        tmp_path,
        marker="stage_complete",
    )

    main(
        [
            "autonomous-start",
            "--task-id",
            "a8",
            "--repository",
            str(repository_path),
            "--description",
            "Test A8",
            "--state-root",
            str(state_root),
            "--claude-executable",
            str(fake_claude),
            "--continuous",
            "--max-stages",
            "2",
        ]
    )

    task_dir = _task_dir(state_root, "a8")
    saved = load_autonomous_state(task_dir)

    # 两个阶段都完成了
    assert saved is not None
    assert saved.stage_count == 2

    # 第二阶段完成后快照被清理
    snapshot = load_stage_snapshot(task_dir)
    assert snapshot is None


# ══════════════════════════════════════════════════════════════════
# B. marker 和交接验证
# ══════════════════════════════════════════════════════════════════


def test_B9_valid_stage_complete_with_handoff_update(
    tmp_path: Path,
) -> None:
    """有效 STAGE_COMPLETE + 有效文档更新后 handoff_ready=True。"""
    repository_path = tmp_path / "repo"
    _initialize_repository(repository_path)

    state_root = tmp_path / "state"
    fake_claude = _make_fake_claude_with_valid_handoff(
        tmp_path,
        marker="stage_complete",
    )

    main(
        [
            "autonomous-start",
            "--task-id",
            "b9",
            "--repository",
            str(repository_path),
            "--description",
            "Test B9",
            "--state-root",
            str(state_root),
            "--claude-executable",
            str(fake_claude),
        ]
    )

    task_dir = _task_dir(state_root, "b9")
    saved = load_autonomous_state(task_dir)

    assert saved is not None
    assert saved.handoff_ready is True
    assert saved.last_stage_result == "stage_complete"


def test_B10_handoff_invalid_when_handoff_md_not_updated(
    tmp_path: Path,
) -> None:
    """HANDOFF.md 未更新时 handoff_invalid。"""
    repository_path = tmp_path / "repo"
    _initialize_repository(repository_path)

    state_root = tmp_path / "state"
    fake_claude = _make_fake_claude_stage_complete_no_handoff_update(
        tmp_path,
        session_id="b10-session",
    )

    main(
        [
            "autonomous-start",
            "--task-id",
            "b10",
            "--repository",
            str(repository_path),
            "--description",
            "Test B10",
            "--state-root",
            str(state_root),
            "--claude-executable",
            str(fake_claude),
        ]
    )

    task_dir = _task_dir(state_root, "b10")
    saved = load_autonomous_state(task_dir)

    assert saved is not None
    assert saved.last_stage_result == "handoff_invalid"
    assert saved.handoff_ready is False


def test_B11_handoff_invalid_when_task_md_modified(
    tmp_path: Path,
) -> None:
    """TASK.md 被修改时 handoff_invalid。"""
    repository_path = tmp_path / "repo"
    _initialize_repository(repository_path)

    state_root = tmp_path / "state"
    fake_claude = _make_fake_claude_modifying_task_md(
        tmp_path,
        marker="stage_complete",
    )

    main(
        [
            "autonomous-start",
            "--task-id",
            "b11",
            "--repository",
            str(repository_path),
            "--description",
            "Test B11",
            "--state-root",
            str(state_root),
            "--claude-executable",
            str(fake_claude),
        ]
    )

    task_dir = _task_dir(state_root, "b11")
    saved = load_autonomous_state(task_dir)

    assert saved is not None
    assert saved.last_stage_result == "handoff_invalid"


def test_B12_handoff_invalid_when_decisions_md_rewritten(
    tmp_path: Path,
) -> None:
    """DECISIONS.md 被改写时 handoff_invalid。"""
    repository_path = tmp_path / "repo"
    _initialize_repository(repository_path)

    state_root = tmp_path / "state"
    fake_claude = _make_fake_claude_rewriting_decisions_md(
        tmp_path,
        marker="stage_complete",
    )

    main(
        [
            "autonomous-start",
            "--task-id",
            "b12",
            "--repository",
            str(repository_path),
            "--description",
            "Test B12",
            "--state-root",
            str(state_root),
            "--claude-executable",
            str(fake_claude),
        ]
    )

    task_dir = _task_dir(state_root, "b12")
    saved = load_autonomous_state(task_dir)

    assert saved is not None
    assert saved.last_stage_result == "handoff_invalid"


def test_B13_handoff_invalid_does_not_increase_stage_count(
    tmp_path: Path,
) -> None:
    """handoff_invalid 不增加 stage_count。"""
    repository_path = tmp_path / "repo"
    _initialize_repository(repository_path)

    state_root = tmp_path / "state"
    fake_claude = _make_fake_claude_stage_complete_no_handoff_update(
        tmp_path,
        session_id="b13-session",
    )

    main(
        [
            "autonomous-start",
            "--task-id",
            "b13",
            "--repository",
            str(repository_path),
            "--description",
            "Test B13",
            "--state-root",
            str(state_root),
            "--claude-executable",
            str(fake_claude),
        ]
    )

    task_dir = _task_dir(state_root, "b13")
    saved = load_autonomous_state(task_dir)

    assert saved is not None
    assert saved.stage_count == 0


def test_B14_handoff_invalid_does_not_start_new_session(
    tmp_path: Path,
) -> None:
    """handoff_invalid 不启动新 session。"""
    repository_path = tmp_path / "repo"
    _initialize_repository(repository_path)

    state_root = tmp_path / "state"
    fake_claude = _make_fake_claude_stage_complete_no_handoff_update(
        tmp_path,
        session_id="b14-session",
    )

    main(
        [
            "autonomous-start",
            "--task-id",
            "b14",
            "--repository",
            str(repository_path),
            "--description",
            "Test B14",
            "--state-root",
            str(state_root),
            "--claude-executable",
            str(fake_claude),
        ]
    )

    task_dir = _task_dir(state_root, "b14")
    saved = load_autonomous_state(task_dir)

    assert saved is not None
    # Round 2 起，handoff_invalid 属于有界 finalizer recovery 的可恢复
    # 分类：同一 invocation 内运行一次 fresh-session finalizer（新的
    # finalizer session，不是新的 Development session）。finalizer 依旧
    # 未更新 handoff → 任务保持 paused，绝不是 completed。
    assert saved.session_generation == 2
    assert saved.segment_count == 2
    assert saved.status == "paused"
    assert saved.status != "completed"
    assert saved.recovery_attempted_stage is not None


def test_B15_task_complete_with_valid_handoff_is_completed(
    tmp_path: Path,
) -> None:
    """TASK_COMPLETE 验证通过才 completed。"""
    repository_path = tmp_path / "repo"
    _initialize_repository(repository_path)

    state_root = tmp_path / "state"
    fake_claude = _make_fake_claude_with_valid_handoff(
        tmp_path,
        marker="task_complete",
    )

    exit_code = main(
        [
            "autonomous-start",
            "--task-id",
            "b15",
            "--repository",
            str(repository_path),
            "--description",
            "Test B15",
            "--state-root",
            str(state_root),
            "--claude-executable",
            str(fake_claude),
        ]
    )

    task_dir = _task_dir(state_root, "b15")
    saved = load_autonomous_state(task_dir)

    assert saved is not None
    assert saved.status == "completed"
    assert exit_code == 0


def test_B16_task_complete_with_invalid_handoff_not_completed(
    tmp_path: Path,
) -> None:
    """TASK_COMPLETE 验证失败时不 completed。"""
    repository_path = tmp_path / "repo"
    _initialize_repository(repository_path)

    state_root = tmp_path / "state"
    # 返回 TASK_COMPLETE 但不更新 HANDOFF.md
    fake_claude = _make_fake_claude(
        tmp_path,
        session_id="b16-session",
        result_text=f"Done\n{TASK_COMPLETE_MARKER}",
        extra_lines=stage_result_write_bash(
            outcome="task_complete",
            stage_number="PARSED",
        ),
    )

    exit_code = main(
        [
            "autonomous-start",
            "--task-id",
            "b16",
            "--repository",
            str(repository_path),
            "--description",
            "Test B16",
            "--state-root",
            str(state_root),
            "--claude-executable",
            str(fake_claude),
        ]
    )

    task_dir = _task_dir(state_root, "b16")
    saved = load_autonomous_state(task_dir)

    assert saved is not None
    assert saved.status == "paused"
    assert saved.last_stage_result == "handoff_invalid"
    assert exit_code == 1


# ══════════════════════════════════════════════════════════════════
# C. recovery
# ══════════════════════════════════════════════════════════════════


def test_C17_completed_without_marker_runs_bounded_recovery_once(
    tmp_path: Path,
) -> None:
    """正常完成但无结构化结果：Round 2 起同一 invocation 内有界 recovery 一次。"""
    repository_path = tmp_path / "repo"
    _initialize_repository(repository_path)

    state_root = tmp_path / "state"
    # 正常完成但无标记 → no_marker 属于可恢复分类，触发一次
    # fresh-session finalizer recovery（recovery 预算 2/stage 之内）。
    fake_claude = _make_fake_claude(
        tmp_path,
        result_text="I made progress",
    )

    main(
        [
            "autonomous-start",
            "--task-id",
            "c17",
            "--repository",
            str(repository_path),
            "--description",
            "Test C17",
            "--state-root",
            str(state_root),
            "--claude-executable",
            str(fake_claude),
        ]
    )

    task_dir = _task_dir(state_root, "c17")
    saved = load_autonomous_state(task_dir)

    assert saved is not None
    # 开发调用 + 一次有界 finalizer recovery；recovery 未产出结构化
    # 结果 → paused（不是 completed，也不是 blocked）。
    assert saved.segment_count == 2
    assert saved.recovery_attempted_stage is not None
    assert saved.status == "paused"


def test_C18_no_marker_recovery_is_bounded(
    tmp_path: Path,
) -> None:
    """no_marker 的 recovery 有界：失败后停止，不无限重试。"""
    repository_path = tmp_path / "repo"
    _initialize_repository(repository_path)

    state_root = tmp_path / "state"
    fake_claude = _make_fake_claude(
        tmp_path,
        result_text="Done but no marker",
    )

    main(
        [
            "autonomous-start",
            "--task-id",
            "c18",
            "--repository",
            str(repository_path),
            "--description",
            "Test C18",
            "--state-root",
            str(state_root),
            "--claude-executable",
            str(fake_claude),
        ]
    )

    task_dir = _task_dir(state_root, "c18")
    saved = load_autonomous_state(task_dir)

    assert saved is not None
    # 同 C17：一次开发调用 + 一次有界 recovery，失败即停。
    assert saved.segment_count == 2
    assert saved.recovery_attempted_stage is not None
    assert saved.status == "paused"


def test_C19_api_error_without_turns_stays_blocked(
    tmp_path: Path,
) -> None:
    """无执行进展的 API 错误重试耗尽后保持 blocked。"""
    repository_path = tmp_path / "repo"
    _initialize_repository(repository_path)

    state_root = tmp_path / "state"
    fake_claude = _make_fake_claude_api_error(
        tmp_path,
        num_turns=0,
    )

    main(
        [
            "autonomous-start",
            "--task-id",
            "c19",
            "--repository",
            str(repository_path),
            "--description",
            "Test C19",
            "--state-root",
            str(state_root),
            "--claude-executable",
            str(fake_claude),
        ]
    )

    task_dir = _task_dir(state_root, "c19")
    saved = load_autonomous_state(task_dir)

    assert saved is not None
    assert saved.status == "blocked"
    assert saved.segment_count == 1
    assert saved.recovery_attempted_stage is None
    assert saved.recovery_required is False
    assert saved.last_call_attempt_count == 4
    assert saved.last_call_retry_count == 3
    assert saved.last_call_retry_exhausted is True


def test_C20_finalizer_uses_fresh_session_and_capped_turns(
    tmp_path: Path,
) -> None:
    """finalizer 使用全新 session，且 turns 被独立硬限制。"""
    repository_path = tmp_path / "repo"
    _initialize_repository(repository_path)

    state_root = tmp_path / "state"

    # 使用一个能捕获参数的 fake Claude
    # 首次调用 max_turns，finalizer 调用也 max_turns
    capture_file = tmp_path / "captured_args.txt"
    script = tmp_path / "fake_claude_c20.sh"
    # 首次调用返回 max_turns，后续调用也返回 max_turns
    # 通过参数捕获验证 finalizer 不传 --resume
    script.write_text(
        f"""#!/usr/bin/env bash
printf '%q ' "$@" >> "{capture_file}"
echo >> "{capture_file}"
cat <<'JSON'
{{
  "is_error": true,
  "terminal_reason": "max_turns",
  "subtype": "error_max_turns",
  "session_id": "c20-session",
  "num_turns": 40,
  "total_cost_usd": 0.1,
  "usage": {{
    "input_tokens": 500,
    "output_tokens": 100
  }},
  "result": "",
  "errors": []
}}
JSON
""",
        encoding="utf-8",
    )
    script.chmod(0o755)

    main(
        [
            "autonomous-start",
            "--task-id",
            "c20",
            "--repository",
            str(repository_path),
            "--description",
            "Test C20",
            "--state-root",
            str(state_root),
            "--claude-executable",
            str(script),
            "--max-turns",
            "60",
        ]
    )

    task_dir = _task_dir(state_root, "c20")
    saved = load_autonomous_state(task_dir)

    assert saved is not None
    assert saved.segment_count == 2  # start + recovery

    # 验证参数捕获文件有两次调用
    assert capture_file.is_file()
    lines = capture_file.read_text(encoding="utf-8").strip().split("\n")
    assert len(lines) == 2

    development_args = lines[0]
    finalizer_args = lines[1]

    # Development 使用用户指定的 60 turns。
    assert "--max-turns 60" in development_args

    # Finalizer 必须是 fresh session，并被硬截断为 30 turns。
    assert "--resume" not in finalizer_args
    assert "c20-session" not in finalizer_args
    assert "--max-turns 30" in finalizer_args
    assert "--max-turns 60" not in finalizer_args


def test_C21_finalizer_increases_session_generation(
    tmp_path: Path,
) -> None:
    """fresh-session finalizer 增加 session_generation。"""
    repository_path = tmp_path / "repo"
    _initialize_repository(repository_path)

    state_root = tmp_path / "state"
    fake_claude = _make_fake_claude_max_turns(
        tmp_path,
        session_id="c21-session",
    )

    main(
        [
            "autonomous-start",
            "--task-id",
            "c21",
            "--repository",
            str(repository_path),
            "--description",
            "Test C21",
            "--state-root",
            str(state_root),
            "--claude-executable",
            str(fake_claude),
        ]
    )

    task_dir = _task_dir(state_root, "c21")
    saved = load_autonomous_state(task_dir)

    assert saved is not None
    # 首阶段新 session → generation=1；finalizer 也是新 session → 2。
    assert saved.session_generation == 2


def test_C22_recovery_increases_segment_count(
    tmp_path: Path,
) -> None:
    """recovery 增加 segment_count。"""
    repository_path = tmp_path / "repo"
    _initialize_repository(repository_path)

    state_root = tmp_path / "state"
    fake_claude = _make_fake_claude_max_turns(
        tmp_path,
        session_id="c22-session",
    )

    main(
        [
            "autonomous-start",
            "--task-id",
            "c22",
            "--repository",
            str(repository_path),
            "--description",
            "Test C22",
            "--state-root",
            str(state_root),
            "--claude-executable",
            str(fake_claude),
        ]
    )

    task_dir = _task_dir(state_root, "c22")
    saved = load_autonomous_state(task_dir)

    assert saved is not None
    # start: segment_count=1, recovery: segment_count=2
    assert saved.segment_count == 2


def test_C23_recovery_success_increases_stage_count_once(
    tmp_path: Path,
) -> None:
    """recovery 成功时 stage_count 只增加一次。"""
    repository_path = tmp_path / "repo"
    _initialize_repository(repository_path)

    state_root = tmp_path / "state"

    # 首次调用返回 max_turns，recovery 返回 STAGE_COMPLETE + 有效 handoff
    # 我们需要一个两阶段的 fake Claude
    call_count_file = tmp_path / "call_count.txt"
    recovery_stage_result_bash = stage_result_write_bash(
        outcome="stage_complete",
        stage_number="PARSED",
    )

    script = tmp_path / "fake_claude_c23.sh"
    script.write_text(
        f"""#!/usr/bin/env bash
# 追踪调用次数
if [ ! -f "{call_count_file}" ]; then
    echo "0" > "{call_count_file}"
fi
COUNT=$(($(cat "{call_count_file}") + 1))
echo "$COUNT" > "{call_count_file}"

if [ "$COUNT" -eq 1 ]; then
    # 首次调用：max_turns
    cat <<'JSON'
{{
  "is_error": true,
  "terminal_reason": "max_turns",
  "subtype": "error_max_turns",
  "session_id": "c23-session",
  "num_turns": 40,
  "total_cost_usd": 0.1,
  "usage": {{
    "input_tokens": 500,
    "output_tokens": 100
  }},
  "result": "",
  "errors": []
}}
JSON
else
    # recovery 调用：STAGE_COMPLETE + 更新 HANDOFF.md
    mkdir -p docs/agent
    cat > docs/agent/HANDOFF.md <<'HANDOFF'
# Handoff

## Overall progress
Stage completed.

## Completed this stage
Work done.

## Current architecture
Implementation in progress.

## Verification
Tests pass.

## Known issues
None.

## Next actions
Continue.

## Human decision
Question: None
Recommendation: None
Fallback: None

---
_Updated: 2026-07-25T00:00:00+00:00_
HANDOFF

    {recovery_stage_result_bash}

    cat <<'JSON'
{{
  "is_error": false,
  "terminal_reason": "completed",
  "subtype": "success",
  "session_id": "c23-session",
  "num_turns": 1,
  "total_cost_usd": 0.05,
  "usage": {{
    "input_tokens": 300,
    "output_tokens": 50
  }},
  "result": "Recovery done\\n{STAGE_COMPLETE_MARKER}",
  "errors": []
}}
JSON
fi
""",
        encoding="utf-8",
    )
    script.chmod(0o755)

    main(
        [
            "autonomous-start",
            "--task-id",
            "c23",
            "--repository",
            str(repository_path),
            "--description",
            "Test C23",
            "--state-root",
            str(state_root),
            "--claude-executable",
            str(script),
            # 本测试聚焦“被恢复阶段的计数只增加一次”；Round 2 起 start
            # 默认续跑后续阶段，这里限制阶段预算保持单阶段窗口。
            "--max-stages",
            "1",
        ]
    )

    task_dir = _task_dir(state_root, "c23")
    saved = load_autonomous_state(task_dir)

    assert saved is not None
    # recovery 成功输出 STAGE_COMPLETE → stage_count=1
    assert saved.stage_count == 1
    assert saved.handoff_ready is True


def test_C24_recovery_max_turns_no_further_recovery(
    tmp_path: Path,
) -> None:
    """recovery 再次 max_turns 后不再恢复。"""
    repository_path = tmp_path / "repo"
    _initialize_repository(repository_path)

    state_root = tmp_path / "state"
    # 两次调用都返回 max_turns
    fake_claude = _make_fake_claude_max_turns(
        tmp_path,
        session_id="c24-session",
    )

    main(
        [
            "autonomous-start",
            "--task-id",
            "c24",
            "--repository",
            str(repository_path),
            "--description",
            "Test C24",
            "--state-root",
            str(state_root),
            "--claude-executable",
            str(fake_claude),
        ]
    )

    task_dir = _task_dir(state_root, "c24")
    saved = load_autonomous_state(task_dir)

    assert saved is not None
    # start + 一次 recovery = 2 segments
    assert saved.segment_count == 2
    assert saved.last_stage_result == "recovery_incomplete"
    # recovery_attempted_stage 已设置
    assert saved.recovery_attempted_stage is not None


def test_C25_resume_recovery_for_same_stage_is_budget_bounded(
    tmp_path: Path,
) -> None:
    """后续 autonomous-resume 对同一阶段的 recovery 受 2 次预算约束。

    Round 2 契约：no_marker/max_turns 类可恢复失败在有预算剩余时由
    同一 invocation 继续消耗预算恢复，不再要求 operator 逐次 resume；
    预算耗尽后停止并交还 operator。
    """
    repository_path = tmp_path / "repo"
    _initialize_repository(repository_path)

    state_root = tmp_path / "state"

    # start 返回 max_turns → recovery 也 max_turns
    fake_start = _make_fake_claude_max_turns(
        tmp_path,
        session_id="c25-session",
    )

    main(
        [
            "autonomous-start",
            "--task-id",
            "c25",
            "--repository",
            str(repository_path),
            "--description",
            "Test C25",
            "--state-root",
            str(state_root),
            "--claude-executable",
            str(fake_start),
        ]
    )

    task_dir = _task_dir(state_root, "c25")
    saved = load_autonomous_state(task_dir)
    assert saved is not None
    assert saved.segment_count == 2
    assert saved.recovery_attempted_stage is not None

    # resume 使用正常完成的 fake Claude
    fake_resume = _make_fake_claude(
        tmp_path,
        session_id="c25-resume-session",
        result_text="Resumed work",
    )

    main(
        [
            "autonomous-resume",
            "--task-id",
            "c25",
            "--state-root",
            str(state_root),
            "--claude-executable",
            str(fake_resume),
        ]
    )

    saved = load_autonomous_state(task_dir)
    assert saved is not None
    # resume 的开发调用（无结构化结果 → no_marker）在同一 invocation 内
    # 继续消耗该阶段剩余的 recovery 预算（2 次中的第 2 次）：
    # start(2) + resume(dev+recovery=2) → segment_count = 4。
    assert saved.segment_count == 4
    assert saved.recovery_attempted_stage is not None
    # 预算耗尽后停止，交还 operator（paused，不是无限循环）。
    assert saved.status == "paused"


def test_C26_recovery_error_is_blocked(
    tmp_path: Path,
) -> None:
    """recovery 错误时 blocked。"""
    repository_path = tmp_path / "repo"
    _initialize_repository(repository_path)

    state_root = tmp_path / "state"

    # 首次调用 max_turns，recovery 调用 API 错误
    call_count_file = tmp_path / "call_count_c26.txt"
    script = tmp_path / "fake_claude_c26.sh"
    script.write_text(
        f"""#!/usr/bin/env bash
if [ ! -f "{call_count_file}" ]; then
    echo "0" > "{call_count_file}"
fi
COUNT=$(($(cat "{call_count_file}") + 1))
echo "$COUNT" > "{call_count_file}"

if [ "$COUNT" -eq 1 ]; then
    cat <<'JSON'
{{
  "is_error": true,
  "terminal_reason": "max_turns",
  "subtype": "error_max_turns",
  "session_id": "c26-session",
  "num_turns": 40,
  "total_cost_usd": 0.1,
  "usage": {{
    "input_tokens": 500,
    "output_tokens": 100
  }},
  "result": "",
  "errors": []
}}
JSON
else
    cat <<'JSON'
{{
  "is_error": true,
  "terminal_reason": "api_error",
  "subtype": "error_api",
  "session_id": "c26-session",
  "num_turns": 1,
  "total_cost_usd": 0.05,
  "usage": {{
    "input_tokens": 300,
    "output_tokens": 50
  }},
  "result": "",
  "errors": ["API error"]
}}
JSON
fi
""",
        encoding="utf-8",
    )
    script.chmod(0o755)

    main(
        [
            "autonomous-start",
            "--task-id",
            "c26",
            "--repository",
            str(repository_path),
            "--description",
            "Test C26",
            "--state-root",
            str(state_root),
            "--claude-executable",
            str(script),
        ]
    )

    task_dir = _task_dir(state_root, "c26")
    saved = load_autonomous_state(task_dir)

    assert saved is not None
    assert saved.status == "blocked"


# ══════════════════════════════════════════════════════════════════
# D. Session Rotation
# ══════════════════════════════════════════════════════════════════


def test_D27_new_session_after_stage_complete(
    tmp_path: Path,
) -> None:
    """有效 STAGE_COMPLETE 后下一阶段使用全新 session。"""
    repository_path = tmp_path / "repo"
    _initialize_repository(repository_path)

    state_root = tmp_path / "state"

    # 首阶段 STAGE_COMPLETE → continuous → 第二阶段
    fake_claude = _make_fake_claude_with_valid_handoff(
        tmp_path,
        marker="stage_complete",
        session_id="d27-session",
    )

    main(
        [
            "autonomous-start",
            "--task-id",
            "d27",
            "--repository",
            str(repository_path),
            "--description",
            "Test D27",
            "--state-root",
            str(state_root),
            "--claude-executable",
            str(fake_claude),
            "--continuous",
            "--max-stages",
            "2",
        ]
    )

    task_dir = _task_dir(state_root, "d27")
    saved = load_autonomous_state(task_dir)

    assert saved is not None
    assert saved.stage_count == 2
    # 第二个阶段是新 session
    assert saved.session_generation == 2


def test_D28_new_stage_no_resume_flag(
    tmp_path: Path,
) -> None:
    """新阶段不传 --resume。"""
    repository_path = tmp_path / "repo"
    _initialize_repository(repository_path)

    state_root = tmp_path / "state"

    # 需要区分两次调用
    call_count_file = tmp_path / "call_count_d28.txt"
    capture1 = tmp_path / "capture1_d28.txt"
    capture2 = tmp_path / "capture2_d28.txt"

    stage_complete_bash = stage_result_write_bash(
        outcome="stage_complete",
        stage_number="PARSED",
    )
    task_complete_bash = stage_result_write_bash(
        outcome="task_complete",
        stage_number="PARSED",
    )

    script = tmp_path / "fake_claude_d28.sh"
    script.write_text(
        f"""#!/usr/bin/env bash
if [ ! -f "{call_count_file}" ]; then
    echo "0" > "{call_count_file}"
fi
COUNT=$(($(cat "{call_count_file}") + 1))
echo "$COUNT" > "{call_count_file}"

if [ "$COUNT" -eq 1 ]; then
    echo "$@" > "{capture1}"
    # 首阶段：STAGE_COMPLETE + 更新 HANDOFF.md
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
Question: None
Recommendation: None
Fallback: None

---
_Updated: 2026-07-25T00:00:00+00:00_
HANDOFF

    {stage_complete_bash}

    cat <<'JSON'
{{
  "is_error": false,
  "terminal_reason": "completed",
  "subtype": "success",
  "session_id": "d28-s1",
  "num_turns": 1,
  "total_cost_usd": 0.1,
  "usage": {{
    "input_tokens": 500,
    "output_tokens": 100
  }},
  "result": "Stage 1 done\\n{STAGE_COMPLETE_MARKER}",
  "errors": []
}}
JSON
else
    echo "$@" > "{capture2}"
    # 第二阶段：TASK_COMPLETE + 更新 HANDOFF.md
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
Question: None
Recommendation: None
Fallback: None

---
_Updated: 2026-07-25T00:00:00+00:00_
HANDOFF

    {task_complete_bash}

    cat <<'JSON'
{{
  "is_error": false,
  "terminal_reason": "completed",
  "subtype": "success",
  "session_id": "d28-s2",
  "num_turns": 1,
  "total_cost_usd": 0.1,
  "usage": {{
    "input_tokens": 500,
    "output_tokens": 100
  }},
  "result": "All done\\n{TASK_COMPLETE_MARKER}",
  "errors": []
}}
JSON
fi
""",
        encoding="utf-8",
    )
    script.chmod(0o755)

    main(
        [
            "autonomous-start",
            "--task-id",
            "d28",
            "--repository",
            str(repository_path),
            "--description",
            "Test D28",
            "--state-root",
            str(state_root),
            "--claude-executable",
            str(script),
            "--continuous",
            "--max-stages",
            "2",
        ]
    )

    # 第二次调用不应包含 --resume
    assert capture2.is_file()
    args2 = capture2.read_text(encoding="utf-8")
    assert "--resume" not in args2


def test_D29_new_stage_uses_new_stage_prompt(
    tmp_path: Path,
) -> None:
    """新阶段使用 new_stage_prompt。"""
    repository_path = tmp_path / "repo"
    _initialize_repository(repository_path)

    state_root = tmp_path / "state"

    # 捕获 prompt 内容（-p 后的第一个参数）
    capture_file = tmp_path / "captured_prompt_d29.txt"
    call_count_file = tmp_path / "call_count_d29.txt"

    stage_complete_bash = stage_result_write_bash(
        outcome="stage_complete",
        stage_number="PARSED",
    )
    task_complete_bash = stage_result_write_bash(
        outcome="task_complete",
        stage_number="PARSED",
    )

    script = tmp_path / "fake_claude_d29.sh"
    script.write_text(
        f"""#!/usr/bin/env bash
if [ ! -f "{call_count_file}" ]; then
    echo "0" > "{call_count_file}"
fi
COUNT=$(($(cat "{call_count_file}") + 1))
echo "$COUNT" > "{call_count_file}"

# 捕获 -p 后的 prompt（简化：捕获整个命令行）
echo "$@" > "{capture_file}_$COUNT"

if [ "$COUNT" -eq 1 ]; then
    mkdir -p docs/agent
    cat > docs/agent/HANDOFF.md <<'HANDOFF'
# Handoff

## Overall progress
Stage 1 done.

## Completed this stage
First stage.

## Current architecture
Starting.

## Verification
Tests pass.

## Known issues
None.

## Next actions
Continue.

## Human decision
Question: None
Recommendation: None
Fallback: None

---
_Updated: 2026-07-25T00:00:00+00:00_
HANDOFF

    {stage_complete_bash}

    cat <<'JSON'
{{
  "is_error": false,
  "terminal_reason": "completed",
  "subtype": "success",
  "session_id": "d29-s1",
  "num_turns": 1,
  "total_cost_usd": 0.1,
  "usage": {{
    "input_tokens": 500,
    "output_tokens": 100
  }},
  "result": "Stage done\\n{STAGE_COMPLETE_MARKER}",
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
Final stage.

## Current architecture
Complete.

## Verification
All tests pass.

## Known issues
None.

## Next actions
None.

## Human decision
Question: None
Recommendation: None
Fallback: None

---
_Updated: 2026-07-25T00:00:00+00:00_
HANDOFF

    {task_complete_bash}

    cat <<'JSON'
{{
  "is_error": false,
  "terminal_reason": "completed",
  "subtype": "success",
  "session_id": "d29-s2",
  "num_turns": 1,
  "total_cost_usd": 0.1,
  "usage": {{
    "input_tokens": 500,
    "output_tokens": 100
  }},
  "result": "All done\\n{TASK_COMPLETE_MARKER}",
  "errors": []
}}
JSON
fi
""",
        encoding="utf-8",
    )
    script.chmod(0o755)

    main(
        [
            "autonomous-start",
            "--task-id",
            "d29",
            "--repository",
            str(repository_path),
            "--description",
            "Test D29",
            "--state-root",
            str(state_root),
            "--claude-executable",
            str(script),
            "--continuous",
            "--max-stages",
            "2",
        ]
    )

    # 第二次调用的 prompt 应包含 "Stage Protocol"（new_stage_prompt 的特征）
    capture2 = tmp_path / "captured_prompt_d29.txt_2"
    assert capture2.is_file()
    args2 = capture2.read_text(encoding="utf-8")
    assert "Stage Protocol" in args2


def test_D30_new_stage_prompt_reads_docs(
    tmp_path: Path,
) -> None:
    """新阶段 Prompt 读取 TASK.md、HANDOFF.md、DECISIONS.md。"""
    repository_path = tmp_path / "repo"
    _initialize_repository(repository_path)

    state_root = tmp_path / "state"

    capture_file = tmp_path / "captured_d30.txt"
    call_count_file = tmp_path / "call_count_d30.txt"

    stage_complete_bash = stage_result_write_bash(
        outcome="stage_complete",
        stage_number="PARSED",
    )
    task_complete_bash = stage_result_write_bash(
        outcome="task_complete",
        stage_number="PARSED",
    )

    script = tmp_path / "fake_claude_d30.sh"
    script.write_text(
        f"""#!/usr/bin/env bash
if [ ! -f "{call_count_file}" ]; then
    echo "0" > "{call_count_file}"
fi
COUNT=$(($(cat "{call_count_file}") + 1))
echo "$COUNT" > "{call_count_file}"

if [ "$COUNT" -eq 1 ]; then
    echo "$@" > "{capture_file}"
    mkdir -p docs/agent
    cat > docs/agent/HANDOFF.md <<'HANDOFF'
# Handoff

## Overall progress
Stage 1 done.

## Completed this stage
First stage.

## Current architecture
Starting.

## Verification
Tests pass.

## Known issues
None.

## Next actions
Continue.

## Human decision
Question: None
Recommendation: None
Fallback: None

---
_Updated: 2026-07-25T00:00:00+00:00_
HANDOFF

    {stage_complete_bash}

    cat <<'JSON'
{{
  "is_error": false,
  "terminal_reason": "completed",
  "subtype": "success",
  "session_id": "d30-s1",
  "num_turns": 1,
  "total_cost_usd": 0.1,
  "usage": {{
    "input_tokens": 500,
    "output_tokens": 100
  }},
  "result": "Stage done\\n{STAGE_COMPLETE_MARKER}",
  "errors": []
}}
JSON
else
    echo "$@" >> "{capture_file}"
    mkdir -p docs/agent
    cat > docs/agent/HANDOFF.md <<'HANDOFF'
# Handoff

## Overall progress
All done.

## Completed this stage
Final stage.

## Current architecture
Complete.

## Verification
All tests pass.

## Known issues
None.

## Next actions
None.

## Human decision
Question: None
Recommendation: None
Fallback: None

---
_Updated: 2026-07-25T00:00:00+00:00_
HANDOFF

    {task_complete_bash}

    cat <<'JSON'
{{
  "is_error": false,
  "terminal_reason": "completed",
  "subtype": "success",
  "session_id": "d30-s2",
  "num_turns": 1,
  "total_cost_usd": 0.1,
  "usage": {{
    "input_tokens": 500,
    "output_tokens": 100
  }},
  "result": "All done\\n{TASK_COMPLETE_MARKER}",
  "errors": []
}}
JSON
fi
""",
        encoding="utf-8",
    )
    script.chmod(0o755)

    main(
        [
            "autonomous-start",
            "--task-id",
            "d30",
            "--repository",
            str(repository_path),
            "--description",
            "Test D30",
            "--state-root",
            str(state_root),
            "--claude-executable",
            str(script),
            "--continuous",
            "--max-stages",
            "2",
        ]
    )

    # 第二次调用的 prompt 应引用三份文档路径
    assert capture_file.is_file()
    all_args = capture_file.read_text(encoding="utf-8")
    # new_stage_prompt 包含 TASK.md、HANDOFF.md、DECISIONS.md 路径
    assert "TASK.md" in all_args
    assert "HANDOFF.md" in all_args
    assert "DECISIONS.md" in all_args


def test_D31_new_stage_prompt_no_full_task_description(
    tmp_path: Path,
) -> None:
    """新阶段 Prompt 不嵌入完整 task_description。"""
    repository_path = tmp_path / "repo"
    _initialize_repository(repository_path)

    state_root = tmp_path / "state"
    task_description = "This is a unique task description for D31 testing"

    capture_file = tmp_path / "captured_d31.txt"
    call_count_file = tmp_path / "call_count_d31.txt"

    stage_complete_bash = stage_result_write_bash(
        outcome="stage_complete",
        stage_number="PARSED",
    )
    task_complete_bash = stage_result_write_bash(
        outcome="task_complete",
        stage_number="PARSED",
    )

    script = tmp_path / "fake_claude_d31.sh"
    script.write_text(
        f"""#!/usr/bin/env bash
if [ ! -f "{call_count_file}" ]; then
    echo "0" > "{call_count_file}"
fi
COUNT=$(($(cat "{call_count_file}") + 1))
echo "$COUNT" > "{call_count_file}"

if [ "$COUNT" -eq 1 ]; then
    mkdir -p docs/agent
    cat > docs/agent/HANDOFF.md <<'HANDOFF'
# Handoff

## Overall progress
Stage 1 done.

## Completed this stage
First stage.

## Current architecture
Starting.

## Verification
Tests pass.

## Known issues
None.

## Next actions
Continue.

## Human decision
Question: None
Recommendation: None
Fallback: None

---
_Updated: 2026-07-25T00:00:00+00:00_
HANDOFF

    {stage_complete_bash}

    cat <<'JSON'
{{
  "is_error": false,
  "terminal_reason": "completed",
  "subtype": "success",
  "session_id": "d31-s1",
  "num_turns": 1,
  "total_cost_usd": 0.1,
  "usage": {{
    "input_tokens": 500,
    "output_tokens": 100
  }},
  "result": "Stage done\\n{STAGE_COMPLETE_MARKER}",
  "errors": []
}}
JSON
else
    echo "$@" > "{capture_file}"
    mkdir -p docs/agent
    cat > docs/agent/HANDOFF.md <<'HANDOFF'
# Handoff

## Overall progress
All done.

## Completed this stage
Final stage.

## Current architecture
Complete.

## Verification
All tests pass.

## Known issues
None.

## Next actions
None.

## Human decision
Question: None
Recommendation: None
Fallback: None

---
_Updated: 2026-07-25T00:00:00+00:00_
HANDOFF

    {task_complete_bash}

    cat <<'JSON'
{{
  "is_error": false,
  "terminal_reason": "completed",
  "subtype": "success",
  "session_id": "d31-s2",
  "num_turns": 1,
  "total_cost_usd": 0.1,
  "usage": {{
    "input_tokens": 500,
    "output_tokens": 100
  }},
  "result": "All done\\n{TASK_COMPLETE_MARKER}",
  "errors": []
}}
JSON
fi
""",
        encoding="utf-8",
    )
    script.chmod(0o755)

    main(
        [
            "autonomous-start",
            "--task-id",
            "d31",
            "--repository",
            str(repository_path),
            "--description",
            task_description,
            "--state-root",
            str(state_root),
            "--claude-executable",
            str(script),
            "--continuous",
            "--max-stages",
            "2",
        ]
    )

    # 第二次调用的 prompt 不应包含完整 task_description
    # new_stage_prompt 不嵌入完整描述，只引用文档路径
    assert capture_file.is_file()
    args2 = capture_file.read_text(encoding="utf-8")
    # task_description 不应直接出现在 prompt 中
    # （它通过 TASK.md 间接引用）
    assert task_description not in args2


def test_D32_new_session_increases_session_generation(
    tmp_path: Path,
) -> None:
    """新 session 增加 session_generation。"""
    repository_path = tmp_path / "repo"
    _initialize_repository(repository_path)

    state_root = tmp_path / "state"

    fake_claude = _make_fake_claude_with_valid_handoff(
        tmp_path,
        marker="stage_complete",
    )

    main(
        [
            "autonomous-start",
            "--task-id",
            "d32",
            "--repository",
            str(repository_path),
            "--description",
            "Test D32",
            "--state-root",
            str(state_root),
            "--claude-executable",
            str(fake_claude),
            "--continuous",
            "--max-stages",
            "2",
        ]
    )

    task_dir = _task_dir(state_root, "d32")
    saved = load_autonomous_state(task_dir)

    assert saved is not None
    assert saved.stage_count == 2
    # 首阶段 session_generation=1, 第二阶段 session_generation=2
    assert saved.session_generation == 2


def test_D33_task_complete_no_further_session(
    tmp_path: Path,
) -> None:
    """TASK_COMPLETE 后不启动任何后续 session。"""
    repository_path = tmp_path / "repo"
    _initialize_repository(repository_path)

    state_root = tmp_path / "state"

    # 返回 TASK_COMPLETE + 有效 handoff
    fake_claude = _make_fake_claude_with_valid_handoff(
        tmp_path,
        marker="task_complete",
    )

    main(
        [
            "autonomous-start",
            "--task-id",
            "d33",
            "--repository",
            str(repository_path),
            "--description",
            "Test D33",
            "--state-root",
            str(state_root),
            "--claude-executable",
            str(fake_claude),
            "--continuous",
            "--max-stages",
            "5",
        ]
    )

    task_dir = _task_dir(state_root, "d33")
    saved = load_autonomous_state(task_dir)

    assert saved is not None
    assert saved.status == "completed"
    # 只有一个阶段，没有启动后续 session
    assert saved.stage_count == 1
    assert saved.segment_count == 1
    assert saved.session_generation == 1


# ══════════════════════════════════════════════════════════════════
# E. max-stages
# ══════════════════════════════════════════════════════════════════


def test_E34_max_stages_1_only_first_stage(
    tmp_path: Path,
) -> None:
    """start --continuous --max-stages 1 只启动首阶段。"""
    repository_path = tmp_path / "repo"
    _initialize_repository(repository_path)

    state_root = tmp_path / "state"

    fake_claude = _make_fake_claude_with_valid_handoff(
        tmp_path,
        marker="stage_complete",
    )

    main(
        [
            "autonomous-start",
            "--task-id",
            "e34",
            "--repository",
            str(repository_path),
            "--description",
            "Test E34",
            "--state-root",
            str(state_root),
            "--claude-executable",
            str(fake_claude),
            "--continuous",
            "--max-stages",
            "1",
        ]
    )

    task_dir = _task_dir(state_root, "e34")
    saved = load_autonomous_state(task_dir)

    assert saved is not None
    # 只有一个阶段
    assert saved.stage_count == 1
    assert saved.segment_count == 1
    # paused（达到限制）
    assert saved.status == "paused"


def test_E35_max_stages_2_at_most_two_stages(
    tmp_path: Path,
) -> None:
    """start --continuous --max-stages 2 最多启动两个正常阶段。"""
    repository_path = tmp_path / "repo"
    _initialize_repository(repository_path)

    state_root = tmp_path / "state"

    fake_claude = _make_fake_claude_with_valid_handoff(
        tmp_path,
        marker="stage_complete",
    )

    main(
        [
            "autonomous-start",
            "--task-id",
            "e35",
            "--repository",
            str(repository_path),
            "--description",
            "Test E35",
            "--state-root",
            str(state_root),
            "--claude-executable",
            str(fake_claude),
            "--continuous",
            "--max-stages",
            "2",
        ]
    )

    task_dir = _task_dir(state_root, "e35")
    saved = load_autonomous_state(task_dir)

    assert saved is not None
    assert saved.stage_count == 2
    assert saved.segment_count == 2


def test_E36_first_stage_counts_toward_max_stages(
    tmp_path: Path,
) -> None:
    """首阶段计入 max-stages。"""
    repository_path = tmp_path / "repo"
    _initialize_repository(repository_path)

    state_root = tmp_path / "state"

    # 首阶段 STAGE_COMPLETE → continuous → 但 max-stages=1 → 不启动第二阶段
    fake_claude = _make_fake_claude_with_valid_handoff(
        tmp_path,
        marker="stage_complete",
    )

    main(
        [
            "autonomous-start",
            "--task-id",
            "e36",
            "--repository",
            str(repository_path),
            "--description",
            "Test E36",
            "--state-root",
            str(state_root),
            "--claude-executable",
            str(fake_claude),
            "--continuous",
            "--max-stages",
            "1",
        ]
    )

    task_dir = _task_dir(state_root, "e36")
    saved = load_autonomous_state(task_dir)

    assert saved is not None
    assert saved.stage_count == 1
    assert saved.status == "paused"


def test_E37_recovery_does_not_count_toward_max_stages(
    tmp_path: Path,
) -> None:
    """recovery 不计入 max-stages。"""
    repository_path = tmp_path / "repo"
    _initialize_repository(repository_path)

    state_root = tmp_path / "state"

    # 首阶段 max_turns → recovery → recovery 也 max_turns → paused
    # recovery 不计入 max-stages
    fake_claude = _make_fake_claude_max_turns(
        tmp_path,
        session_id="e37-session",
    )

    main(
        [
            "autonomous-start",
            "--task-id",
            "e37",
            "--repository",
            str(repository_path),
            "--description",
            "Test E37",
            "--state-root",
            str(state_root),
            "--claude-executable",
            str(fake_claude),
            "--continuous",
            "--max-stages",
            "1",
        ]
    )

    task_dir = _task_dir(state_root, "e37")
    saved = load_autonomous_state(task_dir)

    assert saved is not None
    # recovery 不增加 stage_count
    assert saved.stage_count == 0
    # segment_count = 2 (start + recovery)
    assert saved.segment_count == 2


def test_E38_paused_with_handoff_ready_at_limit(
    tmp_path: Path,
) -> None:
    """达到限制后 paused 且保留 handoff_ready。"""
    repository_path = tmp_path / "repo"
    _initialize_repository(repository_path)

    state_root = tmp_path / "state"

    fake_claude = _make_fake_claude_with_valid_handoff(
        tmp_path,
        marker="stage_complete",
    )

    main(
        [
            "autonomous-start",
            "--task-id",
            "e38",
            "--repository",
            str(repository_path),
            "--description",
            "Test E38",
            "--state-root",
            str(state_root),
            "--claude-executable",
            str(fake_claude),
            "--continuous",
            "--max-stages",
            "1",
        ]
    )

    task_dir = _task_dir(state_root, "e38")
    saved = load_autonomous_state(task_dir)

    assert saved is not None
    assert saved.status == "paused"
    assert saved.handoff_ready is True


def test_E39_resume_continuous_from_handoff(
    tmp_path: Path,
) -> None:
    """resume --continuous 可从有效 handoff 继续下一阶段。"""
    repository_path = tmp_path / "repo"
    _initialize_repository(repository_path)

    state_root = tmp_path / "state"

    # 首阶段 STAGE_COMPLETE → max-stages=1 → paused with handoff
    fake_start = _make_fake_claude_with_valid_handoff(
        tmp_path,
        marker="stage_complete",
    )

    main(
        [
            "autonomous-start",
            "--task-id",
            "e39",
            "--repository",
            str(repository_path),
            "--description",
            "Test E39",
            "--state-root",
            str(state_root),
            "--claude-executable",
            str(fake_start),
            "--continuous",
            "--max-stages",
            "1",
        ]
    )

    task_dir = _task_dir(state_root, "e39")
    saved = load_autonomous_state(task_dir)
    assert saved is not None
    assert saved.status == "paused"
    assert saved.handoff_ready is True

    # resume --continuous → 从 handoff 继续下一阶段
    fake_resume = _make_fake_claude_with_valid_handoff(
        tmp_path,
        marker="task_complete",
    )

    main(
        [
            "autonomous-resume",
            "--task-id",
            "e39",
            "--state-root",
            str(state_root),
            "--claude-executable",
            str(fake_resume),
            "--continuous",
            "--max-stages",
            "2",
        ]
    )

    saved = load_autonomous_state(task_dir)
    assert saved is not None
    assert saved.status == "completed"
    assert saved.stage_count == 2


# ══════════════════════════════════════════════════════════════════
# F. 其他
# ══════════════════════════════════════════════════════════════════


def test_F40_same_lock_held_during_continuous_loop(
    tmp_path: Path,
) -> None:
    """连续循环期间始终持有同一个任务锁。"""
    repository_path = tmp_path / "repo"
    _initialize_repository(repository_path)

    state_root = tmp_path / "state"

    fake_claude = _make_fake_claude_with_valid_handoff(
        tmp_path,
        marker="stage_complete",
    )

    # 启动 continuous 模式
    main(
        [
            "autonomous-start",
            "--task-id",
            "f40",
            "--repository",
            str(repository_path),
            "--description",
            "Test F40",
            "--state-root",
            str(state_root),
            "--claude-executable",
            str(fake_claude),
            "--continuous",
            "--max-stages",
            "2",
        ]
    )

    task_dir = _task_dir(state_root, "f40")

    # 循环结束后锁应已释放
    # 验证：可以再次获取锁
    lock_fd = acquire_autonomous_lock(task_dir)
    release_autonomous_lock(lock_fd)


def test_F41_old_state_without_new_fields(
    tmp_path: Path,
) -> None:
    """旧 state 缺少新增字段时仍可读取。"""
    state_root = tmp_path / "state"
    task_dir = _task_dir(state_root, "f41")
    task_dir.mkdir(parents=True, exist_ok=True)

    # 写入一个缺少 recovery_attempted_stage 的旧状态
    old_state = {
        "schema_version": 1,
        "task_id": "f41",
        "repository_path": "/tmp/repo",
        "task_description": "Old state test",
        "base_commit": "abc123",
        "status": "paused",
        "claude_session_id": "old-session",
        "session_generation": 0,
        "segment_count": 1,
        "max_turns": 40,
        "budget_usage": {
            "calls": 1,
            "total_tokens": 100,
            "cost_usd": 0.05,
            "input_tokens": 50,
            "output_tokens": 50,
        },
        "latest_log_path": None,
        "last_result": None,
        "failure_kind": None,
        "last_error": None,
        "created_at": "2026-01-01T00:00:00+00:00",
        "updated_at": "2026-01-01T00:00:00+00:00",
        "stage_count": 0,
        "current_stage_session_id": None,
        "handoff_ready": False,
        "last_stage_result": None,
        "continuous_run": False,
        # 注意：没有 recovery_attempted_stage
    }

    state_file = task_dir / "autonomous-state.json"
    state_file.write_text(
        json.dumps(old_state, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )

    # 应能正常加载
    loaded = load_autonomous_state(task_dir)
    assert loaded is not None
    assert loaded.task_id == "f41"
    # 新字段使用默认值
    assert loaded.recovery_attempted_stage is None
    assert loaded.pending_input_type == "stage_decision"
    assert loaded.last_call_attempt_count == 0
    assert loaded.last_call_retry_count == 0
    assert loaded.last_call_retry_exhausted is False
    assert loaded.last_call_retry_delays_seconds == []


def test_continuous_missing_stage_result_uses_fresh_finalizer(
    tmp_path: Path,
) -> None:
    repository_path = tmp_path / "repo"
    _initialize_repository(repository_path)
    state_root = tmp_path / "state"
    call_count_file = tmp_path / "calls.txt"
    capture_file = tmp_path / "args.txt"
    result_writer = stage_result_write_bash(
        outcome="stage_complete",
        stage_number="PARSED",
    )

    script = tmp_path / "fake_continuous_finalizer.sh"
    script.write_text(
        f"""#!/usr/bin/env bash
printf '%q ' "$@" >> "{capture_file}"
echo >> "{capture_file}"
if [ ! -f "{call_count_file}" ]; then
  echo 0 > "{call_count_file}"
fi
COUNT=$(($(cat "{call_count_file}") + 1))
echo "$COUNT" > "{call_count_file}"

if [ "$COUNT" -eq 1 ]; then
  echo "development output" > implementation.txt
  cat <<'JSON'
{{
  "is_error": false,
  "terminal_reason": "completed",
  "subtype": "success",
  "session_id": "development-session",
  "num_turns": 3,
  "total_cost_usd": 0,
  "usage": {{}},
  "result": "implemented but forgot structured result",
  "errors": []
}}
JSON
else
  mkdir -p docs/agent
  cat > docs/agent/HANDOFF.md <<'HANDOFF'
# Handoff

## Overall progress
The interrupted stage was finalized.

## Completed this stage
Created implementation.txt.

## Current architecture
Minimal test fixture.

## Verification
Inspected implementation.txt.

## Known issues
None.

## Next actions
Continue in a new development stage.

## Human decision
Question: None
Recommendation: None
Fallback: None

---
_Updated: 2026-07-27T00:00:00+00:00_
HANDOFF
  {result_writer}
  cat <<'JSON'
{{
  "is_error": false,
  "terminal_reason": "completed",
  "subtype": "success",
  "session_id": "finalizer-session",
  "num_turns": 2,
  "total_cost_usd": 0,
  "usage": {{}},
  "result": "finalized",
  "errors": []
}}
JSON
fi
""",
        encoding="utf-8",
    )
    script.chmod(0o755)

    exit_code = main(
        [
            "autonomous-start",
            "--task-id",
            "continuous-finalizer",
            "--repository",
            str(repository_path),
            "--description",
            "Test continuous finalizer",
            "--state-root",
            str(state_root),
            "--claude-executable",
            str(script),
            "--continuous",
            "--max-stages",
            "1",
        ]
    )

    assert exit_code == 1  # max-stages leaves the completed stage paused
    state = load_autonomous_state(
        _task_dir(state_root, "continuous-finalizer")
    )
    assert state is not None
    assert state.segment_count == 2
    assert state.stage_count == 1
    assert state.handoff_ready is True
    assert state.last_stage_result == "stage_complete"
    assert state.last_development_session_id == "development-session"
    assert state.last_finalizer_session_id == "finalizer-session"
    assert state.session_generation == 2
    assert state.active_call is False
    assert state.active_call_sequence == 2

    lines = capture_file.read_text(encoding="utf-8").splitlines()
    assert len(lines) == 2
    assert "--resume" not in lines[1]
    assert "--max-turns" in lines[1]
    assert "12" in lines[1]


def test_api_retry_exhaustion_with_turns_uses_fresh_finalizer(
    tmp_path: Path,
) -> None:
    """瞬时 API 错误重试耗尽且已有进展时，由 fresh finalizer 收尾。"""

    repository_path = tmp_path / "repo"
    _initialize_repository(repository_path)

    state_root = tmp_path / "state"
    call_count_file = tmp_path / "api_retry_recovery_calls.txt"
    capture_file = tmp_path / "api_retry_recovery_args.txt"

    result_writer = stage_result_write_bash(
        outcome="stage_complete",
        stage_number="PARSED",
    )

    script = tmp_path / "fake_api_retry_recovery.sh"
    script.write_text(
        f"""#!/usr/bin/env bash
printf '%q ' "$@" >> "{capture_file}"
echo >> "{capture_file}"

if [ ! -f "{call_count_file}" ]; then
    echo "0" > "{call_count_file}"
fi

COUNT=$(($(cat "{call_count_file}") + 1))
echo "$COUNT" > "{call_count_file}"

if [ "$COUNT" -le 4 ]; then
    if [ "$COUNT" -eq 1 ]; then
        echo "partial implementation" > partial.txt
    fi

    cat <<'JSON'
{{
  "is_error": true,
  "terminal_reason": "api_error",
  "subtype": "error_api",
  "session_id": "development-api-session",
  "num_turns": 2,
  "total_cost_usd": 0.05,
  "usage": {{
    "input_tokens": 100,
    "output_tokens": 10
  }},
  "result": "",
  "errors": ["Temporary upstream API error"]
}}
JSON
    exit 1
fi

mkdir -p docs/agent
cat > docs/agent/HANDOFF.md <<'HANDOFF'
# Handoff

## Overall progress
The interrupted development stage was finalized successfully.

## Completed this stage
Preserved and reviewed the partial implementation.

## Current architecture
Minimal integration-test fixture.

## Verification
Verified partial.txt and the structured stage result.

## Known issues
None.

## Next actions
Continue with the next development stage.

## Human decision
Question: None
Recommendation: None
Fallback: None

---
_Updated: 2026-07-28T00:00:00+00:00_
HANDOFF

{result_writer}

cat <<'JSON'
{{
  "is_error": false,
  "terminal_reason": "completed",
  "subtype": "success",
  "session_id": "fresh-finalizer-session",
  "num_turns": 2,
  "total_cost_usd": 0.1,
  "usage": {{
    "input_tokens": 200,
    "output_tokens": 20
  }},
  "result": "Finalized interrupted development stage.",
  "errors": []
}}
JSON
""",
        encoding="utf-8",
    )
    script.chmod(0o755)

    main(
        [
            "autonomous-start",
            "--task-id",
            "api-retry-recovery",
            "--repository",
            str(repository_path),
            "--description",
            "Test transient API retry recovery",
            "--state-root",
            str(state_root),
            "--claude-executable",
            str(script),
            # 本测试聚焦“API 重试耗尽后的 fresh finalizer 收尾”单阶段
            # 契约；Round 2 起 start 默认续跑后续阶段，这里限制阶段预算。
            "--max-stages",
            "1",
        ]
    )

    task_dir = _task_dir(state_root, "api-retry-recovery")
    saved = load_autonomous_state(task_dir)

    assert saved is not None
    assert saved.status == "paused"
    assert saved.handoff_ready is True
    assert saved.last_stage_result == "stage_complete"
    assert saved.stage_count == 1

    # 一次开发逻辑调用 + 一次 finalizer 逻辑调用。
    assert saved.segment_count == 2

    # 四次开发 API 尝试 + 一次 finalizer 调用。
    assert saved.budget_usage.calls == 5
    assert call_count_file.read_text(encoding="utf-8").strip() == "5"

    assert saved.recovery_required is False
    assert saved.recovery_attempt_count == 0
    assert saved.recovery_last_failure is None

    assert (
        saved.last_development_session_id
        == "development-api-session"
    )
    assert saved.last_finalizer_session_id == "fresh-finalizer-session"

    argument_lines = (
        capture_file.read_text(encoding="utf-8")
        .strip()
        .splitlines()
    )

    assert len(argument_lines) == 5

    # 第一次开发调用是新 session。
    assert "--resume" not in argument_lines[0]

    # 后三次内部重试续接失败的开发 session。
    for retry_args in argument_lines[1:4]:
        assert "--resume" in retry_args
        assert "development-api-session" in retry_args

    # finalizer 必须使用全新 session。
    finalizer_args = argument_lines[4]
    assert "--resume" not in finalizer_args
    assert "development-api-session" not in finalizer_args



def test_external_stage_verification_report_is_recorded(
    tmp_path: Path,
) -> None:
    repository_path = tmp_path / "repo"
    repository_path.mkdir()
    task_directory = tmp_path / "state"

    stage = AutonomousPlanStage(
        stage_id="stage-001",
        title="External verification",
        objective="Generate an authoritative verification report.",
        acceptance_criteria=["The verification command passes."],
        verification_commands=[
            "python -c \"print('external-report')\""
        ],
        status="in_progress",
        attempts=1,
    )

    _record_external_stage_verification(
        task_directory=task_directory,
        repository_path=repository_path,
        plan_stage=stage,
    )

    result = load_verification_result(task_directory)

    assert result.stage_id == "stage-001"
    assert result.passed is True
    assert result.status == "passed"
    assert len(result.commands) == 1
    assert "external-report" in result.commands[0].stdout


def test_development_call_writes_external_verification_report(
    tmp_path: Path,
) -> None:
    repository_path = tmp_path / "repo"
    _initialize_repository(repository_path)
    state_root = tmp_path / "state"

    plan = {
        "schema_version": 1,
        "task_id": "external-verification-wiring",
        "objective": "Test external verification wiring.",
        "revision": 1,
        "stages": [
            {
                "stage_id": "stage-001",
                "title": "Verify wiring",
                "objective": "Write an external verification report.",
                "dependencies": [],
                "acceptance_criteria": ["The command passes."],
                "verification_commands": [
                    "python3 -c \"print('wired-report')\""
                ],
            }
        ],
    }

    fake_claude = _make_fake_claude(
        tmp_path,
        extra_lines=(
            _planning_branch(plan)
            + "\nmkdir -p docs/agent\n"
            "cat > docs/agent/PLAN.json <<'PLAN'\n"
            f"{json.dumps(plan)}\n"
            "PLAN"
        ),
    )

    common = [
        "--task-id",
        "external-verification-wiring",
        "--state-root",
        str(state_root),
        "--claude-executable",
        str(fake_claude),
    ]

    # Planning-only bootstrap：start 只运行一次 read-only planning
    # 调用，然后停在 initial PLAN approval 门槛。
    start_exit = main(
        [
            "autonomous-start",
            "--repository",
            str(repository_path),
            "--description",
            "Test external verification wiring",
            "--persistent-plan",
            *common,
        ]
    )
    assert start_exit == 1

    _answer_plan_gate(state_root, "external-verification-wiring")

    # 批准只记录决定，绝不运行 Development。
    approval_exit = main(["autonomous-resume", *common])
    assert approval_exit == 1

    # Development 只在其后的显式 resume 中运行。
    main(["autonomous-resume", *common])

    result = load_verification_result(
        _task_dir(state_root, "external-verification-wiring")
    )

    assert result.stage_id == "stage-001"
    assert result.passed is True
    assert "wired-report" in result.commands[0].stdout


def test_external_verification_failure_rejects_stage_completion(
    tmp_path: Path,
) -> None:
    repository_path = tmp_path / "repo"
    _initialize_repository(repository_path)
    state_root = tmp_path / "state"

    plan = {
        "schema_version": 1,
        "task_id": "external-verification-failure",
        "objective": "Reject a stage whose external verification fails.",
        "revision": 1,
        "stages": [
            {
                "stage_id": "stage-001",
                "title": "Fail external verification",
                "objective": "Prove the external report is authoritative.",
                "dependencies": [],
                "acceptance_criteria": ["The external command must pass."],
                "verification_commands": [
                    "python3 -c \"raise SystemExit(3)\""
                ],
            }
        ],
    }

    result_writer = stage_result_write_bash(
        outcome="stage_complete",
        stage_number="PARSED",
    )

    script = tmp_path / "fake_external_verification_failure.sh"
    script.write_text(
        f"""#!/usr/bin/env bash
{_planning_branch(plan)}
mkdir -p docs/agent

cat > docs/agent/PLAN.json <<'PLAN'
{json.dumps(plan)}
PLAN

cat > docs/agent/HANDOFF.md <<'HANDOFF'
# Handoff

## Overall progress
The implementation stage claims completion.

## Completed this stage
Created the stage output.

## Current architecture
Minimal integration-test fixture.

## Verification
The model claims verification passed.

## Known issues
None reported by the model.

## Next actions
Use the authoritative external report.

## Human decision
Question: None
Recommendation: None
Fallback: None

---
_Updated: 2026-07-29T00:00:00+00:00_
HANDOFF

{result_writer}

cat <<'JSON'
{{
  "is_error": false,
  "terminal_reason": "completed",
  "subtype": "success",
  "session_id": "external-verification-failure-session",
  "num_turns": 1,
  "total_cost_usd": 0,
  "usage": {{}},
  "result": "Stage completed.",
  "errors": []
}}
JSON
""",
        encoding="utf-8",
    )
    script.chmod(0o755)

    common = [
        "--task-id",
        "external-verification-failure",
        "--state-root",
        str(state_root),
        "--claude-executable",
        str(script),
    ]

    # Planning-only bootstrap：start 只运行一次 read-only planning
    # 调用，然后停在 initial PLAN approval 门槛。
    start_exit = main(
        [
            "autonomous-start",
            "--repository",
            str(repository_path),
            "--description",
            "Test authoritative external verification failure",
            "--persistent-plan",
            *common,
        ]
    )
    assert start_exit == 1

    _answer_plan_gate(state_root, "external-verification-failure")

    # 批准只记录决定，绝不运行 Development。
    approval_exit = main(["autonomous-resume", *common])
    assert approval_exit == 1

    # Development 只在其后的显式 resume 中运行。
    main(["autonomous-resume", *common])

    task_directory = _task_dir(
        state_root,
        "external-verification-failure",
    )
    saved = load_autonomous_state(task_directory)
    verification = load_verification_result(task_directory)

    assert saved is not None
    # 外部验证报告是权威事实来源：完成声明被拒绝。
    assert verification.status == "failed"
    assert saved.stage_count == 0
    assert saved.handoff_ready is False
    assert saved.last_stage_result != "stage_complete"
    # Round 2 起，verification_failed 是既有路由策略中的 same-stage
    # 自动重试分类：同一 invocation 内有界重试（stage-local attempt
    # 预算）后停止。本 fake 的 HANDOFF 时间戳固定，重试轮次经
    # handoff 校验/finalizer 协议路径收敛，最终记录为二者之一。
    assert saved.last_stage_result in {
        "verification_failed",
        "structured_finalizer_invalid",
    }

    retried_plan = load_autonomous_plan(
        repository_path,
        expected_task_id="external-verification-failure",
    )
    assert retried_plan.stages[0].status != "completed"


def test_recovery_prompt_reads_report_without_running_commands(
    tmp_path: Path,
) -> None:
    from long_agent_orchestrator.stage_runner import recovery_prompt

    report_path = tmp_path / "verification-result.json"

    prompt = recovery_prompt(
        tmp_path,
        verification_result_path=report_path,
    )

    assert str(report_path) in prompt
    assert "sole authority for verification status" in prompt
    assert "Do not execute or repeat any verification command" in prompt
    assert "Run only the verification_commands" not in prompt


def test_external_verification_pass_overrides_model_failure_claim(
    tmp_path: Path,
) -> None:
    repository_path = tmp_path / "repo"
    _initialize_repository(repository_path)
    state_root = tmp_path / "state"

    plan = {
        "schema_version": 1,
        "task_id": "external-verification-pass",
        "objective": "Trust the external verification report.",
        "revision": 1,
        "stages": [
            {
                "stage_id": "stage-001",
                "title": "Pass external verification",
                "objective": "Prove the external report is authoritative.",
                "dependencies": [],
                "acceptance_criteria": ["The external command passes."],
                "verification_commands": [
                    "python3 -c \"print('authoritative-pass')\""
                ],
            }
        ],
    }

    result_writer = stage_result_write_bash(
        outcome="task_complete",
        stage_number="PARSED",
    ).replace(
        '"passed": true',
        '"passed": false',
    )

    script = tmp_path / "fake_external_verification_pass.sh"
    script.write_text(
        f"""#!/usr/bin/env bash
{_planning_branch(plan)}
mkdir -p docs/agent

cat > docs/agent/PLAN.json <<'PLAN'
{json.dumps(plan)}
PLAN

cat > docs/agent/HANDOFF.md <<'HANDOFF'
# Handoff

## Overall progress
The task is complete.

## Completed this stage
Completed the planned implementation.

## Current architecture
Minimal integration-test fixture.

## Verification
The model incorrectly claims verification failed.

## Known issues
None.

## Next actions
None.

## Human decision
Question: None
Recommendation: None
Fallback: None

---
_Updated: 2026-07-29T00:00:00+00:00_
HANDOFF

{result_writer}

cat <<'JSON'
{{
  "is_error": false,
  "terminal_reason": "completed",
  "subtype": "success",
  "session_id": "external-verification-pass-session",
  "num_turns": 1,
  "total_cost_usd": 0,
  "usage": {{}},
  "result": "Task completed.",
  "errors": []
}}
JSON
""",
        encoding="utf-8",
    )
    script.chmod(0o755)

    common = [
        "--task-id",
        "external-verification-pass",
        "--state-root",
        str(state_root),
        "--claude-executable",
        str(script),
    ]

    # Planning-only bootstrap：start 只运行一次 read-only planning
    # 调用，然后停在 initial PLAN approval 门槛。
    start_exit = main(
        [
            "autonomous-start",
            "--repository",
            str(repository_path),
            "--description",
            "Test authoritative external verification success",
            "--persistent-plan",
            *common,
        ]
    )
    assert start_exit == 1

    _answer_plan_gate(state_root, "external-verification-pass")

    # 批准只记录决定，绝不运行 Development。
    approval_exit = main(["autonomous-resume", *common])
    assert approval_exit == 1

    # Development 只在其后的显式 resume 中运行。
    main(["autonomous-resume", *common])

    task_directory = _task_dir(
        state_root,
        "external-verification-pass",
    )
    saved = load_autonomous_state(task_directory)
    verification = load_verification_result(task_directory)

    assert saved is not None
    assert verification.status == "passed"
    assert verification.passed is True
    assert saved.stage_count == 1
    assert saved.status == "completed"
    assert saved.last_stage_result == "task_complete"



def test_continuous_verification_failure_retries_same_plan_stage(
    tmp_path: Path,
) -> None:
    repository_path = tmp_path / "repo"
    _initialize_repository(repository_path)

    state_root = tmp_path / "state"
    call_count_file = tmp_path / "verification_retry_calls.txt"

    plan = {
        "schema_version": 1,
        "task_id": "verification-retry",
        "objective": "Retry an ordinary external verification failure.",
        "revision": 1,
        "stages": [
            {
                "stage_id": "stage-001",
                "title": "Retry verification",
                "objective": "Pass verification on the second attempt.",
                "dependencies": [],
                "acceptance_criteria": [
                    "retry-ready.txt exists.",
                ],
                "verification_commands": [
                    "python3 -c \"from pathlib import Path; "
                    "raise SystemExit(0 if "
                    "Path('retry-ready.txt').exists() else 3)\""
                ],
                "max_attempts": 3,
            }
        ],
    }

    first_result = stage_result_write_bash(
        outcome="stage_complete",
        stage_number="PARSED",
    )
    second_result = stage_result_write_bash(
        outcome="task_complete",
        stage_number="PARSED",
    )

    script = tmp_path / "fake_verification_retry.sh"
    script.write_text(
        f"""#!/usr/bin/env bash
{_planning_branch(plan)}
# The constrained semantic diagnostician invocation carries its protocol
# marker in the prompt (argv or stdin). Answer it with one closed
# attribution and touch nothing else: it is read-only and must not be
# counted as a Development call.
PROMPT_ARG=""
PREV=""
for arg in "$@"; do
    if [ "$PREV" = "-p" ]; then
        PROMPT_ARG="$arg"
    fi
    PREV="$arg"
done
if [ -z "$PROMPT_ARG" ]; then
    PROMPT_ARG=$(cat)
fi
case "$PROMPT_ARG" in
    *"constrained semantic diagnostician"*)
        cat <<'DIAG'
{{
  "is_error": false,
  "terminal_reason": "completed",
  "subtype": "success",
  "session_id": "diagnosis-session",
  "num_turns": 1,
  "total_cost_usd": 0,
  "usage": {{}},
  "result": "Diagnosis complete.",
  "structured_output": {{
    "attribution": "PRODUCT_DEFECT",
    "rationale": "retry-ready.txt is absent; the check faithfully encodes acceptance."
  }},
  "errors": []
}}
DIAG
        exit 0
        ;;
esac

if [ ! -f "{call_count_file}" ]; then
    echo 0 > "{call_count_file}"
fi

COUNT=$(($(cat "{call_count_file}") + 1))
echo "$COUNT" > "{call_count_file}"

mkdir -p docs/agent

if [ "$COUNT" -eq 1 ]; then
    cat > docs/agent/PLAN.json <<'PLAN'
{json.dumps(plan)}
PLAN

    {first_result}
else
    echo "ready" > retry-ready.txt
    {second_result}
fi

cat > docs/agent/HANDOFF.md <<HANDOFF
# Handoff

## Overall progress
Verification retry call $COUNT completed.

## Completed this stage
Processed attempt $COUNT for stage-001.

## Current architecture
Minimal verification retry fixture.

## Verification
External verification is authoritative.

## Known issues
None beyond the first expected verification failure.

## Next actions
Retry or finish according to the external report.

## Human decision
Question: None
Recommendation: None
Fallback: None

---
_Updated: 2026-07-29T00:00:0$COUNT+00:00_
HANDOFF

cat <<JSON
{{
  "is_error": false,
  "terminal_reason": "completed",
  "subtype": "success",
  "session_id": "verification-retry-session-$COUNT",
  "num_turns": 1,
  "total_cost_usd": 0,
  "usage": {{}},
  "result": "Completed attempt $COUNT.",
  "errors": []
}}
JSON
""",
        encoding="utf-8",
    )
    script.chmod(0o755)

    common = [
        "--task-id",
        "verification-retry",
        "--state-root",
        str(state_root),
        "--claude-executable",
        str(script),
    ]

    # Planning-only bootstrap：start 只运行一次 read-only planning
    # 调用，然后停在 initial PLAN approval 门槛（--continuous 也停）。
    start_exit = main(
        [
            "autonomous-start",
            "--repository",
            str(repository_path),
            "--description",
            "Test automatic verification retry",
            "--persistent-plan",
            "--continuous",
            "--max-stages",
            "2",
            *common,
        ]
    )
    assert start_exit == 1

    _answer_plan_gate(state_root, "verification-retry")

    # 批准只记录决定，绝不运行 Development。
    approval_exit = main(["autonomous-resume", *common])
    assert approval_exit == 1

    # Development 只在携带原执行标志的显式 resume 中运行。
    exit_code = main(
        [
            "autonomous-resume",
            "--continuous",
            "--max-stages",
            "2",
            *common,
        ]
    )

    task_directory = _task_dir(state_root, "verification-retry")
    saved = load_autonomous_state(task_directory)
    persisted_plan = json.loads(
        (
            repository_path
            / "docs"
            / "agent"
            / "PLAN.json"
        ).read_text(encoding="utf-8")
    )

    assert exit_code == 0
    assert saved is not None
    assert saved.status == "completed"
    assert saved.stage_count == 1
    assert saved.last_stage_result == "task_complete"
    # Two Development calls only: the constrained diagnosis invocation is
    # answered separately and never counted as a Development attempt.
    assert call_count_file.read_text(encoding="utf-8").strip() == "2"

    stage = persisted_plan["stages"][0]
    assert stage["status"] == "completed"
    assert stage["attempts"] == 2

    # The executed failure was diagnosed once, durably, and the Controller
    # mapping of the PRODUCT_DEFECT attribution authorized the retry.
    document = load_verification_failure_diagnoses(task_directory)
    assert len(document.diagnoses) == 1
    recorded = document.diagnoses[0]
    assert recorded.attribution == "PRODUCT_DEFECT"
    assert recorded.diagnosis_attempt == 1



@pytest.mark.parametrize(
    ("expected_status", "verification_command"),
    [
        (
            "timeout",
            "python3 -c \"import time; time.sleep(2)\"",
        ),
        (
            "setup_error",
            "definitely-missing-verification-command",
        ),
    ],
)
def test_verification_infrastructure_failure_does_not_auto_retry(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    expected_status: str,
    verification_command: str,
) -> None:
    repository_path = tmp_path / "repo"
    _initialize_repository(repository_path)

    state_root = tmp_path / "state"
    call_count_file = tmp_path / f"{expected_status}-calls.txt"

    plan = {
        "schema_version": 1,
        "task_id": f"verification-{expected_status}",
        "objective": "Preserve infrastructure verification failures.",
        "revision": 1,
        "stages": [
            {
                "stage_id": "stage-001",
                "title": "Infrastructure verification",
                "objective": "Stop safely without automatic retry.",
                "dependencies": [],
                "acceptance_criteria": [
                    "Infrastructure failures remain visible.",
                ],
                "verification_commands": [verification_command],
                "max_attempts": 3,
            }
        ],
    }

    result_writer = stage_result_write_bash(
        outcome="stage_complete",
        stage_number="PARSED",
    )

    script = tmp_path / f"fake_{expected_status}.sh"
    script.write_text(
        f"""#!/usr/bin/env bash
{_planning_branch(plan)}
if [ ! -f "{call_count_file}" ]; then
    echo 0 > "{call_count_file}"
fi

COUNT=$(($(cat "{call_count_file}") + 1))
echo "$COUNT" > "{call_count_file}"

mkdir -p docs/agent

cat > docs/agent/PLAN.json <<'PLAN'
{json.dumps(plan)}
PLAN

cat > docs/agent/HANDOFF.md <<HANDOFF
# Handoff

## Overall progress
Infrastructure verification attempt $COUNT completed.

## Completed this stage
Produced a structured stage result.

## Current architecture
Minimal infrastructure-failure fixture.

## Verification
The external verification report is authoritative.

## Known issues
External verification status: {expected_status}.

## Next actions
Inspect the external verification failure.

## Human decision
Question: None
Recommendation: None
Fallback: None

---
_Updated: 2026-07-29T00:00:00+00:00_
HANDOFF

{result_writer}

cat <<JSON
{{
  "is_error": false,
  "terminal_reason": "completed",
  "subtype": "success",
  "session_id": "verification-{expected_status}-$COUNT",
  "num_turns": 1,
  "total_cost_usd": 0,
  "usage": {{}},
  "result": "Produced stage result.",
  "errors": []
}}
JSON
""",
        encoding="utf-8",
    )
    script.chmod(0o755)

    def run_with_short_timeout(**kwargs: object) -> object:
        return real_run_verification_commands(
            timeout_seconds=0.05,
            **kwargs,
        )

    monkeypatch.setattr(
        "long_agent_orchestrator.cli.run_verification_commands",
        run_with_short_timeout,
    )

    common = [
        "--task-id",
        f"verification-{expected_status}",
        "--state-root",
        str(state_root),
        "--claude-executable",
        str(script),
    ]

    # Planning-only bootstrap：start 只运行一次 read-only planning
    # 调用，然后停在 initial PLAN approval 门槛（--continuous 也停）。
    start_exit = main(
        [
            "autonomous-start",
            "--repository",
            str(repository_path),
            "--description",
            "Test infrastructure verification handling",
            "--persistent-plan",
            "--continuous",
            "--max-stages",
            "2",
            *common,
        ]
    )
    assert start_exit == 1

    _answer_plan_gate(state_root, f"verification-{expected_status}")

    # 批准只记录决定，绝不运行 Development。
    approval_exit = main(["autonomous-resume", *common])
    assert approval_exit == 1

    # Development 只在携带原执行标志的显式 resume 中运行。
    main(
        [
            "autonomous-resume",
            "--continuous",
            "--max-stages",
            "2",
            *common,
        ]
    )

    task_directory = _task_dir(
        state_root,
        f"verification-{expected_status}",
    )
    saved = load_autonomous_state(task_directory)
    verification = load_verification_result(task_directory)
    persisted_plan = json.loads(
        (
            repository_path
            / "docs"
            / "agent"
            / "PLAN.json"
        ).read_text(encoding="utf-8")
    )

    assert saved is not None
    assert verification.status == expected_status
    assert saved.status == "paused"
    assert saved.stage_count == 0
    assert saved.handoff_ready is False
    assert saved.last_stage_result == f"verification_{expected_status}"
    assert call_count_file.read_text(encoding="utf-8").strip() == "1"

    stage = persisted_plan["stages"][0]
    assert stage["status"] == "pending"
    assert stage["attempts"] == 1


def test_verification_preflight_rejection_blocks_execution(
    tmp_path: Path,
) -> None:
    """预检拒绝的验证命令绝不能进入执行，也不能变成产品验证失败。

    命令策略违规（例如 Shell 管道）在执行开始前是可确定性判定的：
    planning-only bootstrap 阶段，PLAN 准入预检（bootstrap_acceptance
    范围的 canonical no-execution admission）必须在 start 内拦截它，
    不运行任何 Development 调用，不执行任何验证命令，不写
    verification-result.json，只留下结构化定义失败记录。
    """

    repository_path = tmp_path / "repo"
    _initialize_repository(repository_path)

    state_root = tmp_path / "state"
    call_count_file = tmp_path / "preflight-calls.txt"
    verification_command = (
        "grep -n '^### ' docs/agent/DECISIONS.md | tail -1"
    )

    plan = {
        "schema_version": 1,
        "task_id": "verification-preflight",
        "objective": "Reject invalid verification definitions pre-execution.",
        "revision": 1,
        "stages": [
            {
                "stage_id": "stage-001",
                "title": "Preflight rejection",
                "objective": "Stop before executing a policy-violating command.",
                "dependencies": [],
                "acceptance_criteria": [
                    "Preflight failures stay visible.",
                ],
                "verification_commands": [verification_command],
                "max_attempts": 3,
            }
        ],
    }

    result_writer = stage_result_write_bash(
        outcome="stage_complete",
        stage_number="PARSED",
    )

    # Bootstrap PLAN admission 在 start 内拒绝该 PLAN：Development
    # 分支永不被调用，只有 read-only planning 分支会被执行。
    script = tmp_path / "fake_preflight.sh"
    script.write_text(
        f"""#!/usr/bin/env bash
{_planning_branch(plan)}
if [ ! -f "{call_count_file}" ]; then
    echo 0 > "{call_count_file}"
fi

COUNT=$(($(cat "{call_count_file}") + 1))
echo "$COUNT" > "{call_count_file}"

mkdir -p docs/agent

cat > docs/agent/PLAN.json <<'PLAN'
{json.dumps(plan)}
PLAN

cat > docs/agent/HANDOFF.md <<HANDOFF
# Handoff

## Overall progress
Preflight rejection attempt $COUNT completed.

## Completed this stage
Produced a structured stage result.

## Current architecture
Minimal preflight-rejection fixture.

## Verification
Blocked by verification preflight before execution.

## Known issues
The verification command violates command policy.

## Next actions
Fix the verification definition via PLAN revision.

## Human decision
Question: None
Recommendation: None
Fallback: None

---
_Updated: 2026-08-20T00:00:00+00:00_
HANDOFF

{result_writer}

cat <<JSON
{{
  "is_error": false,
  "terminal_reason": "completed",
  "subtype": "success",
  "session_id": "verification-preflight-$COUNT",
  "num_turns": 1,
  "total_cost_usd": 0,
  "usage": {{}},
  "result": "Produced stage result.",
  "errors": []
}}
JSON
""",
        encoding="utf-8",
    )
    script.chmod(0o755)

    start_exit = main(
        [
            "autonomous-start",
            "--task-id",
            "verification-preflight",
            "--repository",
            str(repository_path),
            "--description",
            "Test verification preflight rejection",
            "--state-root",
            str(state_root),
            "--claude-executable",
            str(script),
            "--persistent-plan",
            "--continuous",
            "--max-stages",
            "2",
        ]
    )

    task_directory = _task_dir(
        state_root,
        "verification-preflight",
    )
    saved = load_autonomous_state(task_directory)

    # Bootstrap PLAN 准入在 start 内拒绝：退出码是结构化人工升级 3。
    assert start_exit == 3

    # 无执行证据：Development 与验证器从未运行。
    with pytest.raises(FileNotFoundError):
        load_verification_result(task_directory)

    failure = load_verification_definition_failure(
        task_directory,
    )

    assert failure is not None
    assert failure.source == "plan_admission"
    assert failure.admission_scope == "bootstrap_acceptance"
    assert failure.category == "command_policy"
    assert failure.stage_id == "stage-001"
    assert failure.command_index == 1
    assert failure.command == verification_command
    assert "Shell operators" in failure.reason

    # 不是产品验证失败：没有 verification_rejected / verification_failed。
    assert saved is not None
    assert saved.status == "human_required"
    assert saved.handoff_ready is False
    assert saved.human_required_reason == "verification_infrastructure_unresolved"
    assert saved.human_required_source_last_stage_result == "verification_definition_invalid"
    # Planning 调用只增加 segment_count；stage 与 Development 均未开始。
    assert saved.segment_count == 1
    assert saved.stage_count == 0
    assert not call_count_file.exists()


def test_manual_resume_after_verification_timeout_starts_fresh_stage(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """基础设施超时后的手动 resume 必须重建同一 PLAN stage。"""

    repository_path = tmp_path / "repo"
    _initialize_repository(repository_path)

    state_root = tmp_path / "state"
    task_id = "manual-timeout-retry"

    plan = {
        "schema_version": 1,
        "task_id": task_id,
        "objective": "Retry a timed-out external verification manually.",
        "revision": 1,
        "stages": [
            {
                "stage_id": "stage-001",
                "title": "Manual timeout retry",
                "objective": "Pass verification after manual resume.",
                "dependencies": [],
                "acceptance_criteria": [
                    "retry-ready.txt exists.",
                ],
                "verification_commands": [
                    'python3 -c "import time; '
                    "from pathlib import Path; "
                    "time.sleep(2) if not "
                    "Path('retry-ready.txt').exists() "
                    "else print('ready')\""
                ],
                "max_attempts": 3,
            }
        ],
    }

    first_result = stage_result_write_bash(
        outcome="stage_complete",
        stage_number="PARSED",
    )

    first_script = tmp_path / "fake_initial_timeout.sh"
    first_script.write_text(
        f"""#!/usr/bin/env bash
{_planning_branch(plan)}
mkdir -p docs/agent

cat > docs/agent/PLAN.json <<'PLAN'
{json.dumps(plan)}
PLAN

cat > docs/agent/HANDOFF.md <<'HANDOFF'
# Handoff

## Overall progress
The first development attempt completed.

## Completed this stage
Prepared the verification fixture.

## Current architecture
Minimal manual verification retry fixture.

## Verification
External verification is authoritative.

## Known issues
The first external verification is expected to time out.

## Next actions
Resume manually and retry the same stage.

## Human decision
Question: None
Recommendation: None
Fallback: None

---
_Updated: 2026-07-31T00:00:00+00:00_
HANDOFF

{first_result}

cat <<'JSON'
{{
  "is_error": false,
  "terminal_reason": "completed",
  "subtype": "success",
  "session_id": "stale-timeout-session",
  "num_turns": 1,
  "total_cost_usd": 0,
  "usage": {{}},
  "result": "Initial attempt completed.",
  "errors": []
}}
JSON
""",
        encoding="utf-8",
    )
    first_script.chmod(0o755)

    def run_with_short_timeout(**kwargs: object) -> object:
        return real_run_verification_commands(
            timeout_seconds=0.05,
            **kwargs,
        )

    monkeypatch.setattr(
        "long_agent_orchestrator.cli.run_verification_commands",
        run_with_short_timeout,
    )

    common = [
        "--task-id",
        task_id,
        "--state-root",
        str(state_root),
        "--claude-executable",
        str(first_script),
    ]

    # Planning-only bootstrap：start 只运行一次 read-only planning
    # 调用，然后停在 initial PLAN approval 门槛（--continuous 也停）。
    start_exit = main(
        [
            "autonomous-start",
            "--repository",
            str(repository_path),
            "--description",
            "Test manual retry after verification timeout",
            "--persistent-plan",
            "--continuous",
            "--max-stages",
            "2",
            *common,
        ]
    )
    assert start_exit == 1

    _answer_plan_gate(state_root, task_id)

    # 批准只记录决定，绝不运行 Development。
    approval_exit = main(["autonomous-resume", *common])
    assert approval_exit == 1

    # Development 只在携带原执行标志的显式 resume 中运行；
    # 首次 Development 尝试的验证超时使任务停在 paused。
    first_exit = main(
        [
            "autonomous-resume",
            "--continuous",
            "--max-stages",
            "2",
            *common,
        ]
    )

    task_directory = _task_dir(state_root, task_id)
    first_state = load_autonomous_state(task_directory)
    first_verification = load_verification_result(task_directory)

    assert first_exit != 0
    assert first_state is not None
    assert first_state.status == "paused"
    assert first_state.stage_count == 0
    assert first_state.current_plan_stage_id is None
    assert first_state.last_stage_result == "verification_timeout"
    assert first_state.claude_session_id == "stale-timeout-session"
    assert first_verification.status == "timeout"

    capture_file = tmp_path / "resume-arguments.txt"
    docs_snapshot_seen = tmp_path / "docs-snapshot-seen.txt"
    plan_snapshot_seen = tmp_path / "plan-snapshot-seen.txt"

    second_result = stage_result_write_bash(
        outcome="task_complete",
        stage_number="PARSED",
    )

    resume_script = tmp_path / "fake_manual_timeout_resume.sh"
    resume_script.write_text(
        f"""#!/usr/bin/env bash
printf '%s\\n' "$@" > "{capture_file}"

if [ -f "{task_directory / "stage-docs-snapshot.json"}" ]; then
    echo yes > "{docs_snapshot_seen}"
else
    echo no > "{docs_snapshot_seen}"
fi

if [ -f "{task_directory / "autonomous-plan-snapshot.json"}" ]; then
    echo yes > "{plan_snapshot_seen}"
else
    echo no > "{plan_snapshot_seen}"
fi

echo ready > retry-ready.txt

cat > docs/agent/HANDOFF.md <<'HANDOFF'
# Handoff

## Overall progress
The manually resumed attempt completed successfully.

## Completed this stage
Re-ran the same PLAN stage in a fresh Claude session.

## Current architecture
Minimal manual verification retry fixture.

## Verification
The refreshed external verification passed.

## Known issues
None.

## Next actions
None.

## Human decision
Question: None
Recommendation: None
Fallback: None

---
_Updated: 2026-07-31T00:01:00+00:00_
HANDOFF

{second_result}

cat <<'JSON'
{{
  "is_error": false,
  "terminal_reason": "completed",
  "subtype": "success",
  "session_id": "fresh-timeout-retry-session",
  "num_turns": 1,
  "total_cost_usd": 0,
  "usage": {{}},
  "result": "Manual retry completed.",
  "errors": []
}}
JSON
""",
        encoding="utf-8",
    )
    resume_script.chmod(0o755)

    second_exit = main(
        [
            "autonomous-resume",
            "--task-id",
            task_id,
            "--state-root",
            str(state_root),
            "--claude-executable",
            str(resume_script),
        ]
    )

    saved = load_autonomous_state(task_directory)
    refreshed_verification = load_verification_result(task_directory)
    persisted_plan = json.loads(
        (repository_path / "docs" / "agent" / "PLAN.json").read_text(encoding="utf-8")
    )
    captured_arguments = capture_file.read_text(encoding="utf-8").splitlines()

    assert second_exit == 0
    assert "--resume" not in captured_arguments
    assert "stale-timeout-session" not in captured_arguments
    assert docs_snapshot_seen.read_text(encoding="utf-8").strip() == "yes"
    assert plan_snapshot_seen.read_text(encoding="utf-8").strip() == "yes"

    assert refreshed_verification.status == "passed"
    assert refreshed_verification.passed is True
    assert refreshed_verification.completed_at != first_verification.completed_at

    assert saved is not None
    assert saved.status == "completed"
    assert saved.stage_count == 1
    assert saved.last_stage_result == "task_complete"
    assert saved.current_plan_stage_id is None
    assert saved.claude_session_id == "fresh-timeout-retry-session"
    assert load_stage_snapshot(task_directory) is None

    stage = persisted_plan["stages"][0]
    assert stage["status"] == "completed"
    assert stage["attempts"] == 2


@pytest.mark.parametrize(
    ("mismatch_kind", "expected_plan_progress"),
    [
        pytest.param(
            "completed_count",
            "PLAN completed=0/2",
            id="completed-count",
        ),
        pytest.param(
            "stage_count",
            "PLAN completed=1/3",
            id="stage-count",
        ),
    ],
)
def test_manual_resume_rejects_plan_state_progress_mismatch(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    mismatch_kind: str,
    expected_plan_progress: str,
) -> None:
    """state 与 PLAN 的进度或规模不一致时，resume 必须拒绝。"""

    repository_path = tmp_path / "repo"
    _initialize_repository(repository_path)

    state_root = tmp_path / "state"
    task_id = "plan-state-progress-mismatch"

    plan = {
        "schema_version": 1,
        "task_id": task_id,
        "objective": "Reject inconsistent persistent-plan progress.",
        "revision": 1,
        "stages": [
            {
                "stage_id": "stage-001",
                "title": "First stage",
                "objective": "Complete the first stage.",
                "dependencies": [],
                "acceptance_criteria": [
                    "The first stage passes verification.",
                ],
                "verification_commands": [
                    'python3 -c "print(\'stage one passed\')"',
                ],
                "max_attempts": 3,
            },
            {
                "stage_id": "stage-002",
                "title": "Second stage",
                "objective": "Complete the second stage.",
                "dependencies": ["stage-001"],
                "acceptance_criteria": [
                    "The second stage passes verification.",
                ],
                "verification_commands": [
                    'python3 -c "print(\'stage two passed\')"',
                ],
                "max_attempts": 3,
            },
        ],
    }

    initial_result = stage_result_write_bash(
        outcome="stage_complete",
        stage_number="PARSED",
    )

    initial_script = tmp_path / "fake_plan_consistency_initial.sh"
    initial_script.write_text(
        f"""#!/usr/bin/env bash
{_planning_branch(plan)}
mkdir -p docs/agent

cat > docs/agent/PLAN.json <<'PLAN'
{json.dumps(plan)}
PLAN

cat > docs/agent/HANDOFF.md <<'HANDOFF'
# Handoff

## Overall progress
The first planned stage is complete.

## Completed this stage
Completed the first planned stage.

## Current architecture
Minimal persistent-plan consistency fixture.

## Verification
External verification is authoritative.

## Known issues
None.

## Next actions
Start the second planned stage.

## Human decision
Question: None
Recommendation: None
Fallback: None

---
_Updated: 2026-07-31T00:00:00+00:00_
HANDOFF

{initial_result}

cat <<'JSON'
{{
  "is_error": false,
  "terminal_reason": "completed",
  "subtype": "success",
  "session_id": "plan-consistency-initial-session",
  "num_turns": 1,
  "total_cost_usd": 0,
  "usage": {{}},
  "result": "First stage completed.",
  "errors": []
}}
JSON
""",
        encoding="utf-8",
    )
    initial_script.chmod(0o755)

    common = [
        "--task-id",
        task_id,
        "--state-root",
        str(state_root),
        "--claude-executable",
        str(initial_script),
    ]

    # Planning-only bootstrap：start 只运行一次 read-only planning
    # 调用，然后停在 initial PLAN approval 门槛（--continuous 也停）。
    start_exit = main(
        [
            "autonomous-start",
            "--repository",
            str(repository_path),
            "--description",
            "Test state and PLAN progress consistency",
            "--persistent-plan",
            "--continuous",
            "--max-stages",
            "1",
            *common,
        ]
    )
    assert start_exit == 1

    _answer_plan_gate(state_root, task_id)

    # 批准只记录决定，绝不运行 Development。
    approval_exit = main(["autonomous-resume", *common])
    assert approval_exit == 1

    # Development 只在携带原执行标志的显式 resume 中运行：
    # 完成第一个 stage 后，任务停在 paused。
    first_exit = main(
        [
            "autonomous-resume",
            "--continuous",
            "--max-stages",
            "1",
            *common,
        ]
    )

    task_directory = _task_dir(state_root, task_id)
    state_path = task_directory / "autonomous-state.json"
    plan_path = repository_path / "docs" / "agent" / "PLAN.json"
    verification_path = task_directory / "verification-result.json"

    first_state = load_autonomous_state(task_directory)
    persisted_plan = json.loads(
        plan_path.read_text(encoding="utf-8")
    )

    assert first_exit != 2
    assert first_state is not None
    assert first_state.status == "paused"
    assert first_state.stage_count == 1
    assert first_state.plan_stage_count == 2
    assert first_state.completed_plan_stages == 1
    assert persisted_plan["stages"][0]["status"] == "completed"
    assert persisted_plan["stages"][1]["status"] == "pending"
    assert verification_path.is_file()

    if mismatch_kind == "completed_count":
        # Reproduce the real corruption: state still records 1/2, while
        # PLAN runtime fields have been reset to their initial 0/2 state.
        for stage in persisted_plan["stages"]:
            stage["status"] = "pending"
            stage["attempts"] = 0
            stage["completed_stage_number"] = None
            stage["last_summary"] = None
    elif mismatch_kind == "stage_count":
        # Preserve completed progress but change the PLAN structure from
        # two stages to three. Resume must reject this mismatch as well.
        persisted_plan["stages"].append(
            {
                "stage_id": "stage-003",
                "title": "Unexpected third stage",
                "objective": "Represent an unmirrored PLAN revision.",
                "dependencies": ["stage-002"],
                "acceptance_criteria": [
                    "The unexpected stage is never started.",
                ],
                "verification_commands": [
                    'python3 -c "print(\'must not run\')"',
                ],
                "status": "pending",
                "attempts": 0,
                "max_attempts": 3,
                "completed_stage_number": None,
                "last_summary": None,
            }
        )
    else:
        raise AssertionError(
            f"unexpected mismatch_kind: {mismatch_kind}"
        )

    plan_path.write_text(
        json.dumps(
            persisted_plan,
            ensure_ascii=False,
            indent=2,
        )
        + "\n",
        encoding="utf-8",
    )

    verification_path.unlink()

    resume_called = tmp_path / "resume-called.txt"
    resume_script = tmp_path / "fake_plan_consistency_resume.sh"
    resume_script.write_text(
        f"""#!/usr/bin/env bash
echo called > "{resume_called}"

cat <<'JSON'
{{
  "is_error": false,
  "terminal_reason": "completed",
  "subtype": "success",
  "session_id": "must-not-run",
  "num_turns": 1,
  "total_cost_usd": 0,
  "usage": {{}},
  "result": "This invocation must never happen.",
  "errors": []
}}
JSON
""",
        encoding="utf-8",
    )
    resume_script.chmod(0o755)

    state_before = state_path.read_bytes()
    plan_before = plan_path.read_bytes()

    # Discard output produced by autonomous-start. Only inspect resume.
    capsys.readouterr()

    second_exit = main(
        [
            "autonomous-resume",
            "--task-id",
            task_id,
            "--state-root",
            str(state_root),
            "--claude-executable",
            str(resume_script),
        ]
    )

    captured = capsys.readouterr()

    assert second_exit == 2
    assert "PLAN/state progress mismatch" in captured.err
    assert "state completed=1/2" in captured.err
    assert expected_plan_progress in captured.err

    assert not resume_called.exists()
    assert not verification_path.exists()
    assert not (
        task_directory / "stage-docs-snapshot.json"
    ).exists()
    assert not (
        task_directory / "autonomous-plan-snapshot.json"
    ).exists()

    assert state_path.read_bytes() == state_before
    assert plan_path.read_bytes() == plan_before


def test_C26_handoff_only_finalizer_reuses_valid_stage_result(
    tmp_path: Path,
) -> None:
    """Finalizer 只修复 HANDOFF 时可复用 development 的有效结果。"""
    repository_path = tmp_path / "repo"
    _initialize_repository(repository_path)

    state_root = tmp_path / "state"
    call_count_file = tmp_path / "c26_call_count.txt"

    development_stage_result = stage_result_write_bash(
        outcome="stage_complete",
        stage_number="PARSED",
    )

    script = tmp_path / "fake_claude_c26.sh"
    script.write_text(
        f'''#!/usr/bin/env bash
if [ ! -f "{call_count_file}" ]; then
    echo "0" > "{call_count_file}"
fi

COUNT=$(($(cat "{call_count_file}") + 1))
echo "$COUNT" > "{call_count_file}"

mkdir -p docs/agent

if [ "$COUNT" -eq 1 ]; then
    # Development：写入有效 STAGE_RESULT，
    # 但故意让 HANDOFF 缺少 Known issues。
    cat > docs/agent/HANDOFF.md <<'HANDOFF'
# Handoff

## Overall progress
Stage completed.

## Completed this stage
Work done.

## Current architecture
Implementation in progress.

## Verification
Tests pass.

## Next actions
Continue.

## Human decision
Question: None
Recommendation: None
Fallback: None

---
_Updated: 2026-07-29T00:00:00+00:00_
HANDOFF

    {development_stage_result}
else
    # Finalizer：只修复 HANDOFF，不重写 STAGE_RESULT。
    cat > docs/agent/HANDOFF.md <<'HANDOFF'
# Handoff

## Overall progress
Stage completed.

## Completed this stage
Work done.

## Current architecture
Implementation in progress.

## Verification
Tests pass.

## Known issues
None.

## Next actions
Continue.

## Human decision
Question: None
Recommendation: None
Fallback: None

---
_Updated: 2026-07-29T00:01:00+00:00_
HANDOFF
fi

cat <<JSON
{{
  "is_error": false,
  "terminal_reason": "completed",
  "subtype": "success",
  "session_id": "c26-session-$COUNT",
  "num_turns": 1,
  "total_cost_usd": 0.01,
  "usage": {{
    "input_tokens": 100,
    "output_tokens": 20
  }},
  "result": "Done\\n{STAGE_COMPLETE_MARKER}",
  "errors": []
}}
JSON
''',
        encoding="utf-8",
    )
    script.chmod(0o755)

    main(
        [
            "autonomous-start",
            "--task-id",
            "c26",
            "--repository",
            str(repository_path),
            "--description",
            "Test C26",
            "--state-root",
            str(state_root),
            "--claude-executable",
            str(script),
            "--continuous",
            "--max-stages",
            "1",
        ]
    )

    task_dir = _task_dir(state_root, "c26")
    saved = load_autonomous_state(task_dir)

    assert saved is not None
    assert call_count_file.read_text(
        encoding="utf-8",
    ).strip() == "2"
    assert saved.segment_count == 2
    assert saved.stage_count == 1
    assert saved.handoff_ready is True
    assert saved.last_stage_result == "stage_complete"
    assert saved.recovery_required is False


def test_C27_format_only_handoff_is_repaired_without_finalizer(
    tmp_path: Path,
) -> None:
    """A uniquely decorated heading is repaired without a model call."""
    repository_path = tmp_path / "repo"
    _initialize_repository(repository_path)

    state_root = tmp_path / "state"
    call_count_file = tmp_path / "c27_call_count.txt"

    development_stage_result = stage_result_write_bash(
        outcome="stage_complete",
        stage_number="PARSED",
    )

    script = tmp_path / "fake_claude_c27.sh"
    script.write_text(
        f"""#!/usr/bin/env bash
if [ ! -f "{call_count_file}" ]; then
    echo "0" > "{call_count_file}"
fi

COUNT=$(($(cat "{call_count_file}") + 1))
echo "$COUNT" > "{call_count_file}"

mkdir -p docs/agent

cat > docs/agent/HANDOFF.md <<'HANDOFF'
# Handoff

## Overall progress
Stage completed.

## Completed this stage (015)
Work done.

## Current architecture
Implementation in progress.

## Verification
Tests pass.

## Known issues
None.

## Next actions
Continue.

## Human decision
Question: None
Recommendation: None
Fallback: None

---
_Updated: 2026-07-30T00:00:00+00:00_
HANDOFF

{development_stage_result}

cat <<JSON
{{
  "is_error": false,
  "terminal_reason": "completed",
  "subtype": "success",
  "session_id": "c27-session-$COUNT",
  "num_turns": 1,
  "total_cost_usd": 0.01,
  "usage": {{
    "input_tokens": 100,
    "output_tokens": 20
  }},
  "result": "Done\\n{STAGE_COMPLETE_MARKER}",
  "errors": []
}}
JSON
""",
        encoding="utf-8",
    )
    script.chmod(0o755)

    main(
        [
            "autonomous-start",
            "--task-id",
            "c27",
            "--repository",
            str(repository_path),
            "--description",
            "Test deterministic HANDOFF repair",
            "--state-root",
            str(state_root),
            "--claude-executable",
            str(script),
            "--continuous",
            "--max-stages",
            "1",
        ]
    )

    task_dir = _task_dir(state_root, "c27")
    saved = load_autonomous_state(task_dir)

    assert saved is not None
    assert call_count_file.read_text(
        encoding="utf-8",
    ).strip() == "1"
    assert saved.segment_count == 1
    assert saved.stage_count == 1
    assert saved.handoff_ready is True
    assert saved.last_stage_result == "stage_complete"
    assert saved.recovery_required is False
    assert saved.recovery_attempt_count == 0
    assert saved.last_finalizer_session_id is None

    repaired_handoff = (
        repository_path
        / "docs"
        / "agent"
        / "HANDOFF.md"
    ).read_text(encoding="utf-8")

    assert "## Completed this stage\n" in repaired_handoff
    assert (
        "## Completed this stage (015)"
        not in repaired_handoff
    )
