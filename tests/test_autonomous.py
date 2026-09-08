"""自主长程运行模式的集成测试。"""

import json
import os
import subprocess
from pathlib import Path

import pytest

from long_agent_orchestrator.autonomous_state import (
    STAGE_COMPLETE_MARKER,
    TASK_COMPLETE_MARKER,
    AutonomousState,
    acquire_autonomous_lock,
    is_task_complete,
    load_autonomous_state,
    release_autonomous_lock,
    save_autonomous_state,
)
from long_agent_orchestrator.cli import main
from long_agent_orchestrator.permissions import (
    AUTONOMOUS_ALLOWED_TOOLS,
    AUTONOMOUS_PERMISSION_MODE,
)
from tests.fake_claude_helpers import (
    claude_json_response,
    handoff_write_bash,
    stage_result_write_bash,
    write_fake_script,
)

# ── 辅助函数 ──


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


def _make_fake_claude_resume(
    tmp_path: Path,
    *,
    resume_session_id: str = "resumed-session",
) -> Path:
    """创建一个解析 --resume 参数并回显的 fake Claude 脚本。

    用于验证 CLI 实际传了 --resume 和正确的 session id。
    """
    script = tmp_path / "fake_claude_resume.sh"
    script.write_text(
        f"""#!/usr/bin/env bash
resume_id=""
while [[ $# -gt 0 ]]; do
    case "$1" in
        --resume)
            resume_id="${{2:-}}"
            shift 2
            ;;
        *)
            shift
            ;;
    esac
done

cat <<JSON
{{
  "is_error": false,
  "terminal_reason": "completed",
  "subtype": "success",
  "session_id": "{resume_session_id}",
  "num_turns": 1,
  "total_cost_usd": 0.05,
  "usage": {{
    "input_tokens": 300,
    "output_tokens": 50
  }},
  "result": "Resumed with session: $resume_id",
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
    append: bool = False,
) -> Path:
    """创建一个把所有参数写入文件的 fake Claude 脚本。

    用于验证 --resume 参数是否被传递。
    """
    script = tmp_path / "fake_claude_args.sh"
    redirect = ">>" if append else ">"
    script.write_text(
        f"""#!/usr/bin/env bash
echo "$@" {redirect} "{capture_file}"
cat <<'JSON'
{{
  "is_error": false,
  "terminal_reason": "completed",
  "subtype": "success",
  "session_id": "args-session",
  "num_turns": 1,
  "total_cost_usd": 0.05,
  "usage": {{
    "input_tokens": 300,
    "output_tokens": 50
  }},
  "result": "ok",
  "errors": []
}}
JSON
""",
        encoding="utf-8",
    )
    script.chmod(0o755)
    return script


# ── 测试 1: autonomous-start 保存 session_id 和预算 ──


def test_autonomous_start_saves_session_and_budget(
    tmp_path: Path,
) -> None:
    repository_path = tmp_path / "repo"
    _initialize_repository(repository_path)

    state_root = tmp_path / "state"
    fake_claude = _make_fake_claude(
        tmp_path,
        session_id="start-session-123",
        total_cost_usd=0.15,
        input_tokens=600,
        output_tokens=120,
    )

    exit_code = main(
        [
            "autonomous-start",
            "--task-id",
            "auto-1",
            "--repository",
            str(repository_path),
            "--description",
            "Implement feature X",
            "--state-root",
            str(state_root),
            "--claude-executable",
            str(fake_claude),
            "--max-turns",
            "30",
        ]
    )

    # 任务完成但无标记：Round 2 起，无结构化结果的正常结束在同一 invocation
    # 内消耗一次有界 finalizer recovery（no_marker 可恢复分类），recovery
    # 失败后 paused → exit 1。
    assert exit_code == 1

    # 读取保存的状态
    from long_agent_orchestrator.cli import _task_directory

    task_dir = _task_directory(state_root, "auto-1")
    saved = load_autonomous_state(task_dir)

    assert saved is not None
    assert saved.task_id == "auto-1"
    # Development session 已持久化（last_development_session_id）；
    # 失败的 fresh-session finalizer 清空可复用的 claude_session_id。
    assert saved.last_development_session_id == "start-session-123"
    assert saved.claude_session_id is None
    assert saved.budget_usage.calls == 2
    assert saved.budget_usage.input_tokens == 1200
    assert saved.budget_usage.output_tokens == 240
    assert saved.budget_usage.cost_usd == 0.30
    assert saved.max_turns == 30
    assert saved.segment_count == 2
    assert saved.recovery_attempted_stage is not None


# ── 测试 2: max_turns 被记录为 paused ──


def test_autonomous_start_max_turns_is_paused(
    tmp_path: Path,
) -> None:
    repository_path = tmp_path / "repo"
    _initialize_repository(repository_path)

    state_root = tmp_path / "state"
    fake_claude = _make_fake_claude_max_turns(
        tmp_path,
        session_id="max-turns-session-456",
    )

    exit_code = main(
        [
            "autonomous-start",
            "--task-id",
            "auto-max-turns",
            "--repository",
            str(repository_path),
            "--description",
            "Long task",
            "--state-root",
            str(state_root),
            "--claude-executable",
            str(fake_claude),
        ]
    )

    # paused → exit 1
    assert exit_code == 1

    from long_agent_orchestrator.cli import _task_directory

    task_dir = _task_directory(state_root, "auto-max-turns")
    saved = load_autonomous_state(task_dir)

    assert saved is not None
    assert saved.status == "paused"
    assert saved.claude_session_id is None
    assert saved.last_development_session_id == "max-turns-session-456"
    assert saved.last_finalizer_session_id == "max-turns-session-456"
    assert saved.failure_kind is None
    assert saved.last_error is None


# ── 测试 3: autonomous-resume 使用相同 session_id ──


@pytest.mark.parametrize(
    ("resume_arguments", "expected_max_turns"),
    [
        ([], 120),
        (["--max-turns", "64"], 64),
    ],
    ids=["inherits-persisted-max-turns", "explicit-max-turns-override"],
)
def test_autonomous_resume_after_failed_finalizer_starts_fresh_session(
    tmp_path: Path,
    resume_arguments: list[str],
    expected_max_turns: int,
) -> None:
    """finalizer 失败后，手动 resume 不恢复旧开发或 finalizer session。

    新契约：
    - start 正常开发调用：segment_count +1；
    - 独立 fresh-session finalizer：segment_count +1；
    - finalizer 仍失败时清空 claude_session_id；
    - 后续手动 resume 从全新 session 开始。
    """
    repository_path = tmp_path / "repo"
    _initialize_repository(repository_path)

    state_root = tmp_path / "state"

    # 先 start，用 max_turns 使其 paused 并保存 session_id
    fake_start = _make_fake_claude_max_turns(
        tmp_path,
        session_id="session-to-resume",
    )

    main(
        [
            "autonomous-start",
            "--task-id",
            "auto-resume",
            "--repository",
            str(repository_path),
            "--description",
            "Task to resume",
            "--state-root",
            str(state_root),
            "--claude-executable",
            str(fake_start),
            "--max-turns",
            "120",
        ]
    )

    # 验证 start 后状态
    from long_agent_orchestrator.cli import _task_directory

    task_dir = _task_directory(state_root, "auto-resume")
    saved = load_autonomous_state(task_dir)
    assert saved is not None
    assert saved.status == "paused"
    assert saved.claude_session_id is None
    assert saved.last_development_session_id == "session-to-resume"
    assert saved.last_finalizer_session_id == "session-to-resume"
    # start 正常调用 + 独立 finalizer → segment_count == 2
    assert saved.segment_count == 2
    # recovery_attempted_stage 已持久化
    assert saved.recovery_attempted_stage is not None

    # 现在 resume，用参数捕获脚本验证不再传 --resume
    capture_file = tmp_path / "captured_args.txt"
    fake_resume = _make_fake_claude_with_args_capture(
        tmp_path,
        capture_file=capture_file,
        append=True,
    )

    main(
        [
            "autonomous-resume",
            "--task-id",
            "auto-resume",
            "--state-root",
            str(state_root),
            "--claude-executable",
            str(fake_resume),
            *resume_arguments,
        ]
    )

    # finalizer 失败后必须启动全新 session。
    assert capture_file.is_file()
    captured_args = capture_file.read_text(encoding="utf-8")
    assert "--resume" not in captured_args
    assert "session-to-resume" not in captured_args
    assert f"--max-turns {expected_max_turns}" in captured_args

    # 验证状态更新
    saved = load_autonomous_state(task_dir)
    assert saved is not None
    # Round 2 起，resume 的 no_marker 开发调用在同一 invocation 内继续
    # 消耗一次有界 fresh-session finalizer recovery：
    # start(dev+recovery=2) + resume(dev+recovery=2) → segment_count = 4。
    assert saved.segment_count == 4
    assert saved.recovery_attempted_stage is not None
    assert saved.max_turns == expected_max_turns


# ── 测试 4: 正常完成但无标记时仍为 paused ──


def test_autonomous_completed_without_marker_is_paused(
    tmp_path: Path,
) -> None:
    repository_path = tmp_path / "repo"
    _initialize_repository(repository_path)

    state_root = tmp_path / "state"
    fake_claude = _make_fake_claude(
        tmp_path,
        result_text="I made progress but need more turns",
    )

    exit_code = main(
        [
            "autonomous-start",
            "--task-id",
            "auto-no-marker",
            "--repository",
            str(repository_path),
            "--description",
            "Task without completion marker",
            "--state-root",
            str(state_root),
            "--claude-executable",
            str(fake_claude),
        ]
    )

    assert exit_code == 1

    from long_agent_orchestrator.cli import _task_directory

    task_dir = _task_directory(state_root, "auto-no-marker")
    saved = load_autonomous_state(task_dir)

    assert saved is not None
    assert saved.status == "paused"


# ── 测试 5: 有完成标记时变为 completed ──


def _make_fake_claude_with_valid_handoff(
    tmp_path: Path,
    *,
    session_id: str = "fake-session",
    marker: str = "task_complete",
    counter_file: Path | None = None,
) -> Path:
    """创建一个在返回标记前更新 HANDOFF.md 和 STAGE_RESULT.json 的 fake Claude 脚本。

    该脚本在仓库工作目录中运行，因此 docs/agent/ 相对路径可用。
    它会：
    - 保持 TASK.md 不变
    - 有效更新 HANDOFF.md（包含所有必需章节和有效 Human decision）
    - 写入 STAGE_RESULT.json（outcome 与 marker 匹配）
    - 保持 DECISIONS.md 不变
    - 然后返回 TASK_COMPLETE 或 STAGE_COMPLETE 标记
    """
    if marker == "task_complete":
        marker_text = TASK_COMPLETE_MARKER
        outcome = "task_complete"
    else:
        marker_text = STAGE_COMPLETE_MARKER
        outcome = "stage_complete"

    # 使用 counter_file 确保每次调用写入不同内容
    if counter_file is None:
        counter_file = tmp_path / "handoff_counter.txt"

    handoff_bash = handoff_write_bash(
        human_decision="Question: None\nRecommendation: None\nFallback: None",
        counter_file=counter_file,
    )
    stage_result_bash = stage_result_write_bash(
        outcome=outcome,
        stage_number="PARSED",
    )
    json_response = claude_json_response(
        session_id=session_id,
        result_text=f"All done!\n{marker_text}",
    )

    script = tmp_path / "fake_claude_handoff.sh"
    return write_fake_script(
        script,
        f"""# 更新 HANDOFF.md 和 STAGE_RESULT.json
{handoff_bash}

{stage_result_bash}

{json_response}
""",
    )


def test_autonomous_completed_with_marker_is_completed(
    tmp_path: Path,
) -> None:
    """TASK_COMPLETE 标记 + 有效交接文档 → completed。

    新契约要求 TASK_COMPLETE 只有在交接文档验证通过时才生效。
    fake Claude 在返回标记前有效更新 HANDOFF.md。
    """
    repository_path = tmp_path / "repo"
    _initialize_repository(repository_path)

    state_root = tmp_path / "state"
    fake_claude = _make_fake_claude_with_valid_handoff(
        tmp_path,
        session_id="complete-session",
        marker="task_complete",
    )

    exit_code = main(
        [
            "autonomous-start",
            "--task-id",
            "auto-complete",
            "--repository",
            str(repository_path),
            "--description",
            "Task that completes",
            "--state-root",
            str(state_root),
            "--claude-executable",
            str(fake_claude),
        ]
    )

    assert exit_code == 0

    from long_agent_orchestrator.cli import _task_directory

    task_dir = _task_directory(state_root, "auto-complete")
    saved = load_autonomous_state(task_dir)

    assert saved is not None
    assert saved.status == "completed"


# ── 测试 5a: 标记存在但无 STAGE_RESULT.json → stage_result_invalid ──


def test_autonomous_marker_only_without_json_is_stage_result_invalid(
    tmp_path: Path,
) -> None:
    """TASK_COMPLETE 标记存在但无 STAGE_RESULT.json → stage_result_invalid (not completed)。

    结构化结果（STAGE_RESULT.json）是阶段完成的唯一事实来源。
    仅存在回复标记不足以判定完成。
    """
    repository_path = tmp_path / "repo"
    _initialize_repository(repository_path)

    state_root = tmp_path / "state"

    # 只写 HANDOFF.md，不写 STAGE_RESULT.json
    counter_file = tmp_path / "handoff_counter_marker_only.txt"
    handoff_bash = handoff_write_bash(
        human_decision="Question: None\nRecommendation: None\nFallback: None",
        counter_file=counter_file,
    )
    json_response = claude_json_response(
        session_id="marker-only-session",
        result_text=f"All done!\n{TASK_COMPLETE_MARKER}",
    )
    script = tmp_path / "fake_claude_marker_only.sh"
    fake_claude = write_fake_script(
        script,
        f"""# 只更新 HANDOFF.md，不写 STAGE_RESULT.json
{handoff_bash}

{json_response}
""",
    )

    exit_code = main(
        [
            "autonomous-start",
            "--task-id",
            "auto-marker-only",
            "--repository",
            str(repository_path),
            "--description",
            "Task with marker but no JSON",
            "--state-root",
            str(state_root),
            "--claude-executable",
            str(fake_claude),
        ]
    )

    # stage_result_invalid → 同一 invocation 内触发一次有界 finalizer
    # recovery（fake 依旧不写 STAGE_RESULT.json → recovery 失败）→
    # paused → exit 1。标记本身永远不足以完成任务。
    assert exit_code == 1

    from long_agent_orchestrator.cli import _task_directory

    task_dir = _task_directory(state_root, "auto-marker-only")
    saved = load_autonomous_state(task_dir)

    assert saved is not None
    assert saved.status == "paused"
    assert saved.status != "completed"
    # stage_result_invalid 已被路由进有界 recovery；recovery 未产出
    # 结构化结果，最终记录为 recovery_incomplete。
    assert saved.last_stage_result == "recovery_incomplete"
    assert saved.recovery_attempted_stage is not None


# ── 测试 5b: 无标记但有效 task_complete JSON → completed ──


def test_autonomous_no_marker_with_task_complete_json_is_completed(
    tmp_path: Path,
) -> None:
    """No marker in result text but valid STAGE_RESULT.json with task_complete → completed。

    STAGE_RESULT.json 是唯一事实来源，回复标记不参与状态转换。
    """
    repository_path = tmp_path / "repo"
    _initialize_repository(repository_path)

    state_root = tmp_path / "state"

    # 写 HANDOFF.md 和 STAGE_RESULT.json (task_complete)，但 result_text 无标记
    counter_file = tmp_path / "handoff_counter_no_marker.txt"
    handoff_bash = handoff_write_bash(
        human_decision="Question: None\nRecommendation: None\nFallback: None",
        counter_file=counter_file,
    )
    stage_result_bash = stage_result_write_bash(
        outcome="task_complete",
        stage_number="PARSED",
    )
    json_response = claude_json_response(
        session_id="json-only-session",
        result_text="All done! (no marker in text)",
    )
    script = tmp_path / "fake_claude_json_only.sh"
    fake_claude = write_fake_script(
        script,
        f"""# 更新 HANDOFF.md 和 STAGE_RESULT.json，但 result 无标记
{handoff_bash}

{stage_result_bash}

{json_response}
""",
    )

    exit_code = main(
        [
            "autonomous-start",
            "--task-id",
            "auto-json-only",
            "--repository",
            str(repository_path),
            "--description",
            "Task with JSON but no marker",
            "--state-root",
            str(state_root),
            "--claude-executable",
            str(fake_claude),
        ]
    )

    # task_complete → completed → exit 0
    assert exit_code == 0

    from long_agent_orchestrator.cli import _task_directory

    task_dir = _task_directory(state_root, "auto-json-only")
    saved = load_autonomous_state(task_dir)

    assert saved is not None
    assert saved.status == "completed"
    assert saved.last_stage_result == "task_complete"


def test_autonomous_status_does_not_invoke_claude(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """autonomous-status 只读状态文件，不调用 Claude。"""
    state_root = tmp_path / "state"

    # 手动创建一个自主状态
    from long_agent_orchestrator.cli import _task_directory

    task_dir = _task_directory(state_root, "status-only")
    task_dir.mkdir(parents=True, exist_ok=True)

    state = AutonomousState(
        task_id="status-only",
        repository_path="/tmp/repo",
        task_description="Status test",
        base_commit="abc123",
        status="paused",
        claude_session_id="status-session",
        segment_count=3,
        max_turns=40,
    )
    save_autonomous_state(state, task_dir)
    before_files = {
        path.relative_to(task_dir): path.read_bytes()
        for path in task_dir.rglob("*")
        if path.is_file()
    }

    # 调用 autonomous-status
    exit_code = main(
        [
            "autonomous-status",
            "--task-id",
            "status-only",
            "--state-root",
            str(state_root),
            "--json",
        ]
    )

    captured = capsys.readouterr()
    assert exit_code == 0
    payload = json.loads(captured.out)
    assert payload["status"] == "paused"
    assert payload["health"] == "paused"
    assert payload["active_process_alive"] is False
    assert payload["claude_session_id"] == "status-session"
    assert payload["segment_count"] == 3
    assert payload["failure_classification"] is None

    after_files = {
        path.relative_to(task_dir): path.read_bytes()
        for path in task_dir.rglob("*")
        if path.is_file()
    }
    assert after_files == before_files
    assert not (task_dir / "events").exists()

    # 不存在 Claude 进程 —— 如果 fake_claude 被调用，说明有 bug
    # (这里通过不提供 --claude-executable 来验证不会尝试调用)


# ── 测试 7: --description 与 --task-file 的互斥校验 ──


def test_autonomous_start_description_and_task_file_mutually_exclusive(
    tmp_path: Path,
) -> None:
    repository_path = tmp_path / "repo"
    _initialize_repository(repository_path)

    state_root = tmp_path / "state"

    # 同时提供 --description 和 --task-file 应该被 argparse 拒绝
    task_file = tmp_path / "task.txt"
    task_file.write_text("File task", encoding="utf-8")

    with pytest.raises(SystemExit) as exc_info:
        main(
            [
                "autonomous-start",
                "--task-id",
                "mutual-excl",
                "--repository",
                str(repository_path),
                "--description",
                "Inline task",
                "--task-file",
                str(task_file),
                "--state-root",
                str(state_root),
            ]
        )

    # argparse 互斥组报错 → exit 2
    assert exc_info.value.code == 2


def test_autonomous_start_task_file_reads_content(
    tmp_path: Path,
) -> None:
    """--task-file 正确读取文件内容作为任务描述。"""
    repository_path = tmp_path / "repo"
    _initialize_repository(repository_path)

    state_root = tmp_path / "state"
    task_file = tmp_path / "task_desc.md"
    task_file.write_text(
        "## Feature Y\n\nImplement feature Y with tests.\n",
        encoding="utf-8",
    )

    fake_claude = _make_fake_claude(tmp_path, result_text="ok")

    main(
        [
            "autonomous-start",
            "--task-id",
            "file-task",
            "--repository",
            str(repository_path),
            "--task-file",
            str(task_file),
            "--state-root",
            str(state_root),
            "--claude-executable",
            str(fake_claude),
        ]
    )

    from long_agent_orchestrator.cli import _task_directory

    task_dir = _task_directory(state_root, "file-task")
    saved = load_autonomous_state(task_dir)

    assert saved is not None
    assert "Feature Y" in saved.task_description
    assert "Implement feature Y" in saved.task_description


def test_autonomous_start_neither_description_nor_task_file(
    tmp_path: Path,
) -> None:
    """不提供 --description 也不提供 --task-file 应该报错。"""
    repository_path = tmp_path / "repo"
    _initialize_repository(repository_path)

    state_root = tmp_path / "state"

    with pytest.raises(SystemExit) as exc_info:
        main(
            [
                "autonomous-start",
                "--task-id",
                "no-desc",
                "--repository",
                str(repository_path),
                "--state-root",
                str(state_root),
            ]
        )

    # argparse required mutually exclusive group → exit 2
    assert exc_info.value.code == 2


# ── 测试 8: 现有测试全部继续通过（由 pytest 全量运行保证） ──
# 这里额外验证自主模式不污染 checkpoints.sqlite3


def test_autonomous_mode_does_not_create_checkpoints(
    tmp_path: Path,
) -> None:
    """自主模式不应创建 checkpoints.sqlite3。"""
    repository_path = tmp_path / "repo"
    _initialize_repository(repository_path)

    state_root = tmp_path / "state"
    fake_claude = _make_fake_claude(tmp_path)

    main(
        [
            "autonomous-start",
            "--task-id",
            "no-checkpoint",
            "--repository",
            str(repository_path),
            "--description",
            "No checkpoint test",
            "--state-root",
            str(state_root),
            "--claude-executable",
            str(fake_claude),
        ]
    )

    from long_agent_orchestrator.cli import _task_directory

    task_dir = _task_directory(state_root, "no-checkpoint")
    assert not (task_dir / "checkpoints.sqlite3").exists()
    assert (task_dir / "autonomous-state.json").exists()


# ── 额外测试: API 错误 → blocked ──


def test_autonomous_api_error_is_blocked(
    tmp_path: Path,
) -> None:
    repository_path = tmp_path / "repo"
    _initialize_repository(repository_path)

    state_root = tmp_path / "state"
    fake_claude = _make_fake_claude(
        tmp_path,
        terminal_reason="api_error",
        is_error=True,
        subtype="error_api",
        errors=["API error occurred"],
        exit_code=1,
    )

    exit_code = main(
        [
            "autonomous-start",
            "--task-id",
            "api-err",
            "--repository",
            str(repository_path),
            "--description",
            "Task that hits API error",
            "--state-root",
            str(state_root),
            "--claude-executable",
            str(fake_claude),
        ]
    )

    assert exit_code == 2

    from long_agent_orchestrator.cli import _task_directory

    task_dir = _task_directory(state_root, "api-err")
    saved = load_autonomous_state(task_dir)

    assert saved is not None
    assert saved.status == "blocked"
    assert saved.failure_kind == "api_error"


# ── 额外测试: autonomous-status 文本输出 ──


def test_autonomous_status_text_output(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    state_root = tmp_path / "state"

    from long_agent_orchestrator.cli import _task_directory

    task_dir = _task_directory(state_root, "text-status")
    task_dir.mkdir(parents=True, exist_ok=True)

    state = AutonomousState(
        task_id="text-status",
        repository_path="/tmp/repo",
        task_description="Text output test",
        base_commit="abc123",
        status="completed",
        claude_session_id="text-session",
        segment_count=5,
        max_turns=40,
        last_call_attempt_count=4,
        last_call_retry_count=3,
        last_call_retry_exhausted=True,
        last_call_retry_delays_seconds=[5.0, 15.0, 45.0],
    )
    save_autonomous_state(state, task_dir)

    exit_code = main(
        [
            "autonomous-status",
            "--task-id",
            "text-status",
            "--state-root",
            str(state_root),
        ]
    )

    captured = capsys.readouterr()
    assert exit_code == 0
    assert "Status: completed" in captured.out
    assert "Failure class: -" in captured.out
    assert "Health: completed" in captured.out
    assert "Session: text-session" in captured.out
    assert "Segments: 5" in captured.out
    assert "Call attempts: 0" in captured.out
    assert "API attempts: 4" in captured.out
    assert "API retries: 3" in captured.out
    assert "Retry exhausted: True" in captured.out
    assert "Retry delays: 5, 15, 45" in captured.out


def test_autonomous_status_classifies_development_blocked(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    from long_agent_orchestrator.cli import _task_directory

    state_root = tmp_path / "state"
    task_dir = _task_directory(state_root, "development-blocked-status")
    task_dir.mkdir(parents=True, exist_ok=True)
    save_autonomous_state(
        AutonomousState(
            task_id="development-blocked-status",
            repository_path="/tmp/repo",
            task_description="Ambiguous development blocker",
            base_commit="abc123",
            status="human_required",
            human_required_reason="development_blocked",
        ),
        task_dir,
    )

    exit_code = main(
        [
            "autonomous-status",
            "--task-id",
            "development-blocked-status",
            "--state-root",
            str(state_root),
            "--json",
        ]
    )

    payload = json.loads(capsys.readouterr().out)
    classification = payload["failure_classification"]
    assert exit_code == 0
    assert classification["failure_class"] == "UNKNOWN_FAILURE"
    assert classification["confidence"] == "weak"
    assert classification["ambiguous"] is True
    assert classification["reason"] == "development_blocked"


def test_autonomous_status_preflight_supersedes_stale_verification_result(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    from long_agent_orchestrator.cli import _task_directory
    from long_agent_orchestrator.verification import (
        VerificationPreflightFailure,
        VerificationRunResult,
        save_verification_preflight_failure,
        save_verification_result,
    )

    state_root = tmp_path / "state"
    task_dir = _task_directory(state_root, "preflight-status")
    task_dir.mkdir(parents=True, exist_ok=True)
    save_autonomous_state(
        AutonomousState(
            task_id="preflight-status",
            repository_path="/tmp/repo",
            task_description="Preflight status",
            base_commit="abc123",
            status="paused",
        ),
        task_dir,
    )
    save_verification_result(
        task_dir,
        VerificationRunResult(
            schema_version=1,
            stage_id="stage-001",
            repository_path="/tmp/repo",
            started_at="2026-01-01T00:00:00+00:00",
            completed_at="2026-01-01T00:00:01+00:00",
            status="failed",
            passed=False,
            commands=(),
            error="stale result",
        ),
    )
    save_verification_preflight_failure(
        task_dir,
        VerificationPreflightFailure(
            stage_id="stage-001",
            category="command_policy",
            reason="shell pipe is forbidden",
            command_index=1,
            command="grep marker file | tail -1",
        ),
    )

    exit_code = main(
        [
            "autonomous-status",
            "--task-id",
            "preflight-status",
            "--state-root",
            str(state_root),
            "--json",
        ]
    )

    payload = json.loads(capsys.readouterr().out)
    classification = payload["failure_classification"]
    assert exit_code == 0
    assert classification["failure_class"] == "VERIFICATION_INFRASTRUCTURE"
    assert classification["reason"] == "command_policy"
    assert classification["signals"] == [
        {
            "name": "preflight_failure_category",
            "value": "command_policy",
        }
    ]


def test_autonomous_status_uses_current_requirement_state(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    from long_agent_orchestrator.cli import _task_directory
    from long_agent_orchestrator.requirement_state import (
        RequirementStateDocument,
        RequirementStateEntry,
        save_requirement_state,
    )

    state_root = tmp_path / "state"
    task_dir = _task_directory(state_root, "requirement-status")
    task_dir.mkdir(parents=True, exist_ok=True)
    save_autonomous_state(
        AutonomousState(
            task_id="requirement-status",
            repository_path="/tmp/repo",
            task_description="Requirement status",
            base_commit="abc123",
            status="paused",
        ),
        task_dir,
    )
    save_requirement_state(
        task_directory=task_dir,
        state=RequirementStateDocument(
            schema_version=1,
            requirement_revision_id="REQREV-000001",
            project_snapshot_id="SNAP-000001",
            audit_cycle=1,
            requirements={
                "REQ-001": RequirementStateEntry(
                    requirement_id="REQ-001",
                    required=True,
                    verification="auto",
                    automated_status="confirmed_gap",
                    human_status="not_required",
                    final_status="blocked",
                )
            },
        ),
    )

    exit_code = main(
        [
            "autonomous-status",
            "--task-id",
            "requirement-status",
            "--state-root",
            str(state_root),
            "--json",
        ]
    )

    payload = json.loads(capsys.readouterr().out)
    classification = payload["failure_classification"]
    assert exit_code == 0
    assert classification["failure_class"] == "PRODUCT_DEFECT"
    assert classification["confidence"] == "deterministic"
    assert classification["ambiguous"] is False
    assert classification["reason"] == "confirmed_gap"


@pytest.mark.parametrize(
    ("artifact", "expected_class", "expected_reason"),
    [
        (
            "preflight",
            "VERIFICATION_INFRASTRUCTURE",
            "preflight_artifact_invalid",
        ),
        (
            "requirement",
            "CONTROL_PLANE_FAILURE",
            "requirement_state_invalid",
        ),
    ],
)
def test_autonomous_status_fails_soft_for_corrupt_observability_artifact(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    artifact: str,
    expected_class: str,
    expected_reason: str,
) -> None:
    from long_agent_orchestrator.cli import _task_directory
    from long_agent_orchestrator.requirement_state import requirement_state_path
    from long_agent_orchestrator.verification import (
        verification_preflight_failure_path,
    )

    state_root = tmp_path / "state"
    task_dir = _task_directory(state_root, f"corrupt-{artifact}-status")
    task_dir.mkdir(parents=True, exist_ok=True)
    save_autonomous_state(
        AutonomousState(
            task_id=f"corrupt-{artifact}-status",
            repository_path="/tmp/repo",
            task_description="Corrupt status artifact",
            base_commit="abc123",
            status="paused",
        ),
        task_dir,
    )

    if artifact == "preflight":
        corrupt_path = verification_preflight_failure_path(task_dir)
    else:
        corrupt_path = requirement_state_path(task_dir)
        corrupt_path.parent.mkdir(parents=True, exist_ok=True)
    corrupt_path.write_text("{not-json\n", encoding="utf-8")

    exit_code = main(
        [
            "autonomous-status",
            "--task-id",
            f"corrupt-{artifact}-status",
            "--state-root",
            str(state_root),
            "--json",
        ]
    )

    payload = json.loads(capsys.readouterr().out)
    classification = payload["failure_classification"]
    assert exit_code == 0
    assert classification["failure_class"] == expected_class
    assert classification["reason"] == expected_reason


# ── 额外测试: 重复 autonomous-start 被拒绝 ──


def test_autonomous_start_rejects_duplicate(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    repository_path = tmp_path / "repo"
    _initialize_repository(repository_path)

    state_root = tmp_path / "state"
    fake_claude = _make_fake_claude(tmp_path)

    main(
        [
            "autonomous-start",
            "--task-id",
            "dup-task",
            "--repository",
            str(repository_path),
            "--description",
            "First run",
            "--state-root",
            str(state_root),
            "--claude-executable",
            str(fake_claude),
        ]
    )

    # 第二次 start 同一 task_id
    exit_code = main(
        [
            "autonomous-start",
            "--task-id",
            "dup-task",
            "--repository",
            str(repository_path),
            "--description",
            "Second run",
            "--state-root",
            str(state_root),
            "--claude-executable",
            str(fake_claude),
        ]
    )

    captured = capsys.readouterr()
    assert exit_code == 2
    assert "already exists" in captured.err


# ── 额外测试: autonomous-resume 拒绝 completed ──


def test_autonomous_resume_rejects_completed(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    state_root = tmp_path / "state"

    from long_agent_orchestrator.cli import _task_directory

    task_dir = _task_directory(state_root, "completed-task")
    task_dir.mkdir(parents=True, exist_ok=True)

    state = AutonomousState(
        task_id="completed-task",
        repository_path="/tmp/repo",
        task_description="Already done",
        base_commit="abc123",
        status="completed",
    )
    save_autonomous_state(state, task_dir)

    exit_code = main(
        [
            "autonomous-resume",
            "--task-id",
            "completed-task",
            "--state-root",
            str(state_root),
        ]
    )

    captured = capsys.readouterr()
    assert exit_code == 2
    assert "Cannot resume" in captured.err


# ── 额外测试: autonomous-status 不存在的任务 ──


def test_autonomous_status_missing_task(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    exit_code = main(
        [
            "autonomous-status",
            "--task-id",
            "missing-auto",
            "--state-root",
            str(tmp_path / "state"),
        ]
    )

    captured = capsys.readouterr()
    assert exit_code == 2
    assert "does not exist" in captured.err


# ── 额外测试: 权限模式验证 ──


def test_autonomous_uses_correct_permission_mode() -> None:
    assert AUTONOMOUS_PERMISSION_MODE == "acceptEdits"


def test_autonomous_allowed_tools_not_empty() -> None:
    assert len(AUTONOMOUS_ALLOWED_TOOLS) > 0
    assert "Read" in AUTONOMOUS_ALLOWED_TOOLS
    assert "Write" in AUTONOMOUS_ALLOWED_TOOLS
    assert "Edit" in AUTONOMOUS_ALLOWED_TOOLS
    assert "mcp__tavily" in AUTONOMOUS_ALLOWED_TOOLS


def test_autonomous_forbids_git_commit() -> None:
    """AUTONOMOUS_ALLOWED_TOOLS 不允许 git commit/reset/clean。"""
    for tool in AUTONOMOUS_ALLOWED_TOOLS:
        assert "commit" not in tool.lower()
        assert "reset" not in tool.lower()
        assert "clean" not in tool.lower()


# ── 额外测试: 状态原子写入 ──


def test_autonomous_state_atomic_write(
    tmp_path: Path,
) -> None:
    """save_autonomous_state 通过临时文件+os.replace 原子写入。"""
    task_dir = tmp_path / "task"
    task_dir.mkdir()

    state = AutonomousState(
        task_id="atomic-test",
        repository_path="/tmp/repo",
        task_description="Atomic write test",
        base_commit="abc",
    )

    path = save_autonomous_state(state, task_dir)
    assert path == task_dir / "autonomous-state.json"
    assert path.is_file()

    # 读取验证
    loaded = load_autonomous_state(task_dir)
    assert loaded is not None
    assert loaded.task_id == "atomic-test"
    assert loaded.schema_version == 1

    # 临时文件应已被清理
    tmp_files = list(task_dir.glob(".autonomous-state-*.tmp"))
    assert len(tmp_files) == 0


# ── 额外测试: dirty repository 被拒绝 ──


def test_autonomous_start_rejects_dirty_repository(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    repository_path = tmp_path / "repo"
    _initialize_repository(repository_path)

    (repository_path / "dirty.txt").write_text("uncommitted\n", encoding="utf-8")

    exit_code = main(
        [
            "autonomous-start",
            "--task-id",
            "dirty-auto",
            "--repository",
            str(repository_path),
            "--description",
            "Dirty repo task",
            "--state-root",
            str(tmp_path / "state"),
        ]
    )

    captured = capsys.readouterr()
    assert exit_code == 2
    assert "clean Git working tree" in captured.err


# ══════════════════════════════════════════════════════════════════
# 新增测试：严格完成标记
# ══════════════════════════════════════════════════════════════════


def test_is_task_complete_marker_on_own_line() -> None:
    """标记独占一行时判定完成。"""
    assert is_task_complete(f"All done!\n{TASK_COMPLETE_MARKER}")
    assert is_task_complete(f"{TASK_COMPLETE_MARKER}\nSome trailing text")
    assert is_task_complete(f"  {TASK_COMPLETE_MARKER}  ")  # 前后空白
    assert is_task_complete(TASK_COMPLETE_MARKER)  # 整个文本就是标记


def test_is_task_complete_marker_inline_is_not_complete() -> None:
    """标记仅在句子中被提及，不作为独立行，不得判定完成。"""
    # 标记嵌入行内
    assert not is_task_complete(f"All done! {TASK_COMPLETE_MARKER}")
    # 标记前后有非空白字符
    assert not is_task_complete(f"prefix{TASK_COMPLETE_MARKER}")
    assert not is_task_complete(f"{TASK_COMPLETE_MARKER}suffix")
    # 标记在段落中提及
    assert not is_task_complete(
        f"To finish, output {TASK_COMPLETE_MARKER} on its own line."
    )


def test_autonomous_marker_inline_remains_paused(
    tmp_path: Path,
) -> None:
    """集成测试：标记仅出现在行内时任务保持 paused。"""
    repository_path = tmp_path / "repo"
    _initialize_repository(repository_path)

    state_root = tmp_path / "state"
    # 标记嵌入行内，不是独立行
    fake_claude = _make_fake_claude(
        tmp_path,
        result_text=f"All done! {TASK_COMPLETE_MARKER}",
    )

    exit_code = main(
        [
            "autonomous-start",
            "--task-id",
            "inline-marker",
            "--repository",
            str(repository_path),
            "--description",
            "Task with inline marker",
            "--state-root",
            str(state_root),
            "--claude-executable",
            str(fake_claude),
        ]
    )

    # paused → exit 1
    assert exit_code == 1

    from long_agent_orchestrator.cli import _task_directory

    task_dir = _task_directory(state_root, "inline-marker")
    saved = load_autonomous_state(task_dir)

    assert saved is not None
    assert saved.status == "paused"


# ══════════════════════════════════════════════════════════════════
# 新增测试：文件锁并发拒绝
# ══════════════════════════════════════════════════════════════════


def test_concurrent_resume_rejected_when_lock_held(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """同一任务锁被占用时拒绝并发 resume。"""
    state_root = tmp_path / "state"

    from long_agent_orchestrator.cli import _task_directory

    task_dir = _task_directory(state_root, "locked-task")
    task_dir.mkdir(parents=True, exist_ok=True)

    # 创建 paused 状态
    state = AutonomousState(
        task_id="locked-task",
        repository_path="/tmp/repo",
        task_description="Locked test",
        base_commit="abc123",
        status="paused",
        claude_session_id="some-session",
    )
    save_autonomous_state(state, task_dir)

    # 手动获取锁（模拟另一个进程持有）
    lock_fd = acquire_autonomous_lock(task_dir)

    try:
        exit_code = main(
            [
                "autonomous-resume",
                "--task-id",
                "locked-task",
                "--state-root",
                str(state_root),
            ]
        )

        captured = capsys.readouterr()
        assert exit_code == 2
        assert "lock held" in captured.err
    finally:
        release_autonomous_lock(lock_fd)


def test_concurrent_start_rejected_when_lock_held(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """同一任务锁被占用时拒绝并发 start。"""
    repository_path = tmp_path / "repo"
    _initialize_repository(repository_path)

    state_root = tmp_path / "state"

    from long_agent_orchestrator.cli import _task_directory

    task_dir = _task_directory(state_root, "locked-start")
    task_dir.mkdir(parents=True, exist_ok=True)

    # 手动获取锁
    lock_fd = acquire_autonomous_lock(task_dir)

    try:
        # autonomous-start 会先检查 existing state（无 → 通过），
        # 再验证 repo（通过），然后尝试获取锁 → 失败
        exit_code = main(
            [
                "autonomous-start",
                "--task-id",
                "locked-start",
                "--repository",
                str(repository_path),
                "--description",
                "Should fail",
                "--state-root",
                str(state_root),
            ]
        )

        captured = capsys.readouterr()
        assert exit_code == 2
        assert "lock held" in captured.err
    finally:
        release_autonomous_lock(lock_fd)


# ══════════════════════════════════════════════════════════════════
# 新增测试：残留 running 状态恢复
# ══════════════════════════════════════════════════════════════════


def test_stale_running_status_can_resume(
    tmp_path: Path,
) -> None:
    """进程释放锁后，残留 running 状态可恢复。"""
    repository_path = tmp_path / "repo"
    _initialize_repository(repository_path)

    state_root = tmp_path / "state"

    from long_agent_orchestrator.cli import _task_directory

    task_dir = _task_directory(state_root, "stale-running")
    task_dir.mkdir(parents=True, exist_ok=True)

    # 模拟残留 running 状态（进程已死，锁已释放）
    state = AutonomousState(
        task_id="stale-running",
        repository_path=str(repository_path),
        task_description="Stale running test",
        base_commit="abc123",
        status="running",
        claude_session_id="old-session",
    )
    save_autonomous_state(state, task_dir)

    # 锁未被占用 → resume 应成功
    fake_claude = _make_fake_claude(
        tmp_path,
        session_id="new-session-after-stale",
        result_text="ok",
    )

    exit_code = main(
        [
            "autonomous-resume",
            "--task-id",
            "stale-running",
            "--state-root",
            str(state_root),
            "--claude-executable",
            str(fake_claude),
        ]
    )

    # 完成但无标记：no_marker 触发一次有界 finalizer recovery → paused
    # → exit 1（Round 2：recovery 不再要求 operator 再 resume 一次）。
    assert exit_code == 1

    saved = load_autonomous_state(task_dir)
    assert saved is not None
    # resume 的开发调用 + 有界 finalizer recovery 各一次。
    assert saved.segment_count == 2
    # session_generation 应增加（开发 session id 不同 + finalizer
    # fresh session）。
    assert saved.session_generation == 2


def test_running_status_with_lock_held_rejected(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """running 状态且锁仍被占用时拒绝 resume。"""
    state_root = tmp_path / "state"

    from long_agent_orchestrator.cli import _task_directory

    task_dir = _task_directory(state_root, "active-running")
    task_dir.mkdir(parents=True, exist_ok=True)

    state = AutonomousState(
        task_id="active-running",
        repository_path="/tmp/repo",
        task_description="Active running test",
        base_commit="abc123",
        status="running",
        claude_session_id="active-session",
    )
    save_autonomous_state(state, task_dir)

    # 模拟另一个进程持有锁
    lock_fd = acquire_autonomous_lock(task_dir)

    try:
        exit_code = main(
            [
                "autonomous-resume",
                "--task-id",
                "active-running",
                "--state-root",
                str(state_root),
            ]
        )

        captured = capsys.readouterr()
        assert exit_code == 2
        assert "currently running" in captured.err
    finally:
        release_autonomous_lock(lock_fd)


# ══════════════════════════════════════════════════════════════════
# 新增测试：blocked 状态恢复
# ══════════════════════════════════════════════════════════════════


def test_blocked_status_can_resume(
    tmp_path: Path,
) -> None:
    """blocked 状态可以 resume，resume 后 fake Claude 写入有效 STAGE_RESULT.json。"""
    repository_path = tmp_path / "repo"
    _initialize_repository(repository_path)

    state_root = tmp_path / "state"

    from long_agent_orchestrator.cli import (
        _prepare_stage,
        _task_directory,
    )
    from long_agent_orchestrator.handoff_docs import create_all_dev_docs

    task_dir = _task_directory(state_root, "blocked-task")
    task_dir.mkdir(parents=True, exist_ok=True)

    state = AutonomousState(
        task_id="blocked-task",
        repository_path=str(repository_path),
        task_description="Blocked test",
        base_commit="abc123",
        status="blocked",
        claude_session_id="blocked-session",
        failure_kind="api_error",
        last_error="some error",
    )
    # 模拟真实 autonomous-start：先创建三份开发文档。
    create_all_dev_docs(
        repository_path,
        task_description=state.task_description,
        repository_path_str=str(repository_path),
        base_commit=state.base_commit,
    )

    save_autonomous_state(state, task_dir)

    # 模拟真实阶段：Claude 调用前保存交接文档快照。
    _prepare_stage(
        repository_path=repository_path,
        task_directory=task_dir,
        state=state,
    )

    # 使用 _make_fake_claude_with_valid_handoff 确保 STAGE_RESULT.json 被写入
    fake_claude = _make_fake_claude_with_valid_handoff(
        tmp_path,
        session_id="resumed-session",
        marker="stage_complete",
    )

    exit_code = main(
        [
            "autonomous-resume",
            "--task-id",
            "blocked-task",
            "--state-root",
            str(state_root),
            "--claude-executable",
            str(fake_claude),
            # 本测试关注 blocked→resume 的单阶段语义；Round 2 起 resume
            # 默认继续多阶段，这里显式限制阶段预算以保持测试焦点。
            "--max-stages",
            "1",
        ]
    )

    # stage_complete → paused（阶段预算边界）→ exit 1
    assert exit_code == 1

    saved = load_autonomous_state(task_dir)
    assert saved is not None
    assert saved.segment_count == 1
    # 恢复后 failure_kind 和 last_error 应被清空
    assert saved.failure_kind is None
    assert saved.last_error is None
    # stage_complete 应被记录
    assert saved.last_stage_result == "stage_complete"
    assert saved.handoff_ready is True


def test_blocked_without_session_id_creates_new_session(
    tmp_path: Path,
) -> None:
    """blocked 且无 session_id 时可创建新 session。"""
    repository_path = tmp_path / "repo"
    _initialize_repository(repository_path)

    state_root = tmp_path / "state"

    from long_agent_orchestrator.cli import _task_directory

    task_dir = _task_directory(state_root, "blocked-no-session")
    task_dir.mkdir(parents=True, exist_ok=True)

    state = AutonomousState(
        task_id="blocked-no-session",
        repository_path=str(repository_path),
        task_description="Blocked no session test",
        base_commit="abc123",
        status="blocked",
        claude_session_id=None,  # 无 session
        failure_kind="api_error",
        last_error="API error",
    )
    save_autonomous_state(state, task_dir)

    # fake Claude 不接收 --resume（因为 session_id 为 None）
    capture_file = tmp_path / "captured_args.txt"
    fake_claude = _make_fake_claude_with_args_capture(
        tmp_path,
        capture_file=capture_file,
    )

    exit_code = main(
        [
            "autonomous-resume",
            "--task-id",
            "blocked-no-session",
            "--state-root",
            str(state_root),
            "--claude-executable",
            str(fake_claude),
        ]
    )

    # 完成但无标记 → paused → exit 1
    assert exit_code == 1

    # 验证 --resume 未被传递（新 session）
    assert capture_file.is_file()
    captured_args = capture_file.read_text(encoding="utf-8")
    assert "--resume" not in captured_args

    saved = load_autonomous_state(task_dir)
    assert saved is not None
    # session_generation 应增加：开发新 session + no_marker 触发的
    # 有界 fresh-session finalizer recovery（Round 2 续跑语义）。
    assert saved.session_generation == 2
    assert saved.segment_count == 2


# ══════════════════════════════════════════════════════════════════
# 新增测试：max-turns 校验
# ══════════════════════════════════════════════════════════════════


def test_max_turns_zero_rejected(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """max-turns 为 0 时拒绝，且不创建状态文件。"""
    repository_path = tmp_path / "repo"
    _initialize_repository(repository_path)

    state_root = tmp_path / "state"

    with pytest.raises(SystemExit) as exc_info:
        main(
            [
                "autonomous-start",
                "--task-id",
                "zero-turns",
                "--repository",
                str(repository_path),
                "--description",
                "Bad max turns",
                "--state-root",
                str(state_root),
                "--max-turns",
                "0",
            ]
        )

    assert exc_info.value.code == 2

    # 状态文件不应存在
    from long_agent_orchestrator.cli import _task_directory

    task_dir = _task_directory(state_root, "zero-turns")
    assert not (task_dir / "autonomous-state.json").exists()


def test_max_turns_negative_rejected(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """max-turns 为负数时拒绝，且不创建状态文件。"""
    repository_path = tmp_path / "repo"
    _initialize_repository(repository_path)

    state_root = tmp_path / "state"

    with pytest.raises(SystemExit) as exc_info:
        main(
            [
                "autonomous-start",
                "--task-id",
                "neg-turns",
                "--repository",
                str(repository_path),
                "--description",
                "Bad max turns",
                "--state-root",
                str(state_root),
                "--max-turns",
                "-1",
            ]
        )

    assert exc_info.value.code == 2

    from long_agent_orchestrator.cli import _task_directory

    task_dir = _task_directory(state_root, "neg-turns")
    assert not (task_dir / "autonomous-state.json").exists()


def test_resume_max_turns_zero_rejected(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """resume 的 max-turns 为 0 时也被拒绝。"""
    state_root = tmp_path / "state"

    from long_agent_orchestrator.cli import _task_directory

    task_dir = _task_directory(state_root, "resume-zero")
    task_dir.mkdir(parents=True, exist_ok=True)

    state = AutonomousState(
        task_id="resume-zero",
        repository_path="/tmp/repo",
        task_description="Resume zero test",
        base_commit="abc123",
        status="paused",
    )
    save_autonomous_state(state, task_dir)

    with pytest.raises(SystemExit) as exc_info:
        main(
            [
                "autonomous-resume",
                "--task-id",
                "resume-zero",
                "--state-root",
                str(state_root),
                "--max-turns",
                "0",
            ]
        )

    assert exc_info.value.code == 2


# ══════════════════════════════════════════════════════════════════
# 新增测试：锁自动释放
# ══════════════════════════════════════════════════════════════════


def test_lock_released_after_start(
    tmp_path: Path,
) -> None:
    """autonomous-start 完成后锁被释放，可再次获取。"""
    repository_path = tmp_path / "repo"
    _initialize_repository(repository_path)

    state_root = tmp_path / "state"
    fake_claude = _make_fake_claude(tmp_path)

    main(
        [
            "autonomous-start",
            "--task-id",
            "lock-release",
            "--repository",
            str(repository_path),
            "--description",
            "Lock release test",
            "--state-root",
            str(state_root),
            "--claude-executable",
            str(fake_claude),
        ]
    )

    from long_agent_orchestrator.cli import _task_directory

    task_dir = _task_directory(state_root, "lock-release")

    # 锁应已释放，可以再次获取
    lock_fd = acquire_autonomous_lock(task_dir)
    release_autonomous_lock(lock_fd)


# ══════════════════════════════════════════════════════════════════
# 新增测试：resume 前状态保存为 running
# ══════════════════════════════════════════════════════════════════


def test_resume_saves_running_before_claude_call(
    tmp_path: Path,
) -> None:
    """autonomous-resume 在调用 Claude 前将状态保存为 running。"""
    repository_path = tmp_path / "repo"
    _initialize_repository(repository_path)

    state_root = tmp_path / "state"

    from long_agent_orchestrator.cli import _task_directory

    task_dir = _task_directory(state_root, "pre-running")
    task_dir.mkdir(parents=True, exist_ok=True)

    # 创建 blocked 状态（带 failure 信息）
    state = AutonomousState(
        task_id="pre-running",
        repository_path=str(repository_path),
        task_description="Pre-running test",
        base_commit="abc123",
        status="blocked",
        claude_session_id="old-session",
        failure_kind="api_error",
        last_error="some error",
    )
    save_autonomous_state(state, task_dir)

    # 使用一个在执行前检查状态文件的 fake Claude（仅首次调用时捕获，
    # Round 2 起 no_marker 会在同一 invocation 内追加 finalizer 调用）
    state_capture = tmp_path / "state_before_claude.json"
    fake_claude_script = tmp_path / "fake_claude_check.sh"
    fake_claude_script.write_text(
        f"""#!/usr/bin/env bash
if [ ! -f "{state_capture}" ]; then
  cp "{task_dir}/autonomous-state.json" "{state_capture}"
fi
cat <<'JSON'
{{
  "is_error": false,
  "terminal_reason": "completed",
  "subtype": "success",
  "session_id": "checked-session",
  "num_turns": 1,
  "total_cost_usd": 0.05,
  "usage": {{
    "input_tokens": 300,
    "output_tokens": 50
  }},
  "result": "ok",
  "errors": []
}}
JSON
""",
        encoding="utf-8",
    )
    fake_claude_script.chmod(0o755)

    exit_code = main(
        [
            "autonomous-resume",
            "--task-id",
            "pre-running",
            "--state-root",
            str(state_root),
            "--claude-executable",
            str(fake_claude_script),
        ]
    )

    assert exit_code == 1  # paused (no marker)

    # 检查 Claude 调用前的状态
    assert state_capture.is_file()
    before_state = json.loads(state_capture.read_text(encoding="utf-8"))
    # v2 权威持久格式（D5 步骤 C）：字段按语义块嵌套
    assert before_state["schema_version"] == 2
    assert before_state["lifecycle"]["status"] == "running"
    assert before_state["failure"]["failure_kind"] is None
    assert before_state["failure"]["last_error"] is None
    assert before_state["invocation"]["active_call"] is True
    assert before_state["invocation"]["active_call_kind"] == "development"
    assert before_state["invocation"]["active_call_sequence"] == 1
    assert before_state["invocation"]["active_call_started_at"] is not None
    assert before_state["invocation"]["orchestrator_pid"] is not None


def test_autonomous_status_reports_active_process_health(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    from datetime import UTC, datetime

    from long_agent_orchestrator.cli import _task_directory

    state_root = tmp_path / "state"
    task_dir = _task_directory(state_root, "active-status")
    task_dir.mkdir(parents=True, exist_ok=True)

    state = AutonomousState(
        task_id="active-status",
        repository_path=str(tmp_path),
        task_description="Active status test",
        base_commit="abc123",
        status="running",
        active_call=True,
        active_call_kind="development",
        active_call_sequence=4,
        active_call_started_at=datetime.now(UTC).isoformat(),
        active_call_pid=os.getpid(),
        orchestrator_pid=os.getpid(),
    )
    save_autonomous_state(state, task_dir)

    exit_code = main(
        [
            "autonomous-status",
            "--task-id",
            "active-status",
            "--state-root",
            str(state_root),
            "--json",
        ]
    )

    payload = json.loads(capsys.readouterr().out)
    assert exit_code == 0
    assert payload["health"] == "active"
    assert payload["active_process_alive"] is True
    assert payload["active_runtime_seconds"] is not None
    assert payload["active_call_kind"] == "development"
    assert payload["active_call_sequence"] == 4


@pytest.mark.parametrize(
    "command",
    [
        "autonomous-start",
        "autonomous-resume",
    ],
)
def test_autonomous_help_renders_context_percentages(
    command: str,
    capsys: pytest.CaptureFixture[str],
) -> None:
    with pytest.raises(SystemExit) as exc_info:
        main([command, "--help"])

    assert exc_info.value.code == 0
    output = capsys.readouterr().out
    assert "70% of 200000" in output
    assert "85% of 200000" in output
