"""Verification Preflight 回归测试。

预检必须在执行开始前拦截确定性可判定的验证定义问题：

- 命令策略违规（Shell 管道等拼接运算符、被禁止的可执行程序、
  git 子命令白名单）；
- 验证器契约错误（畸形定义、缺失必填字段、非法形状）；
- 执行前即可确定的安装/前提错误（仓库路径不存在）。

预检失败不是产品失败：验证器不得执行，不得产生执行证据。
"""

import sys
from pathlib import Path

import pytest

from long_agent_orchestrator.autonomous_plan import (
    AutonomousPlanStage,
)
from long_agent_orchestrator.autonomous_state import (
    AutonomousState,
)
from long_agent_orchestrator.cli import (
    _build_retry_failure_context,
    _record_external_stage_verification,
)
from long_agent_orchestrator.verification import (
    VerificationPreflightFailure,
    load_verification_preflight_failure,
    load_verification_result,
    preflight_verification_commands,
    run_verification_commands,
    save_verification_preflight_failure,
    verification_preflight_failure_path,
    verification_result_path,
)

_PIPE_COMMAND = (
    "grep -n '^### ' docs/agent/DECISIONS.md | tail -1"
)


def _stage(
    commands: list[str],
    *,
    stage_id: str = "stage-001",
) -> AutonomousPlanStage:
    return AutonomousPlanStage(
        stage_id=stage_id,
        title="Preflight stage",
        objective="Exercise the verification preflight gate.",
        dependencies=[],
        acceptance_criteria=["The check passes."],
        verification_commands=commands,
        status="in_progress",
        attempts=1,
    )


def _sentinel_command(sentinel: Path) -> str:
    return (
        f"{sys.executable} -c "
        f"\"from pathlib import Path; Path('{sentinel}').write_text('ran')\""
    )


# ══════════════════════════════════════════════════════════════════
# 1. 含 "|" 的生成验证命令在执行前被拒绝
# ══════════════════════════════════════════════════════════════════


def test_preflight_rejects_pipe_command(
    tmp_path: Path,
) -> None:
    repository = tmp_path / "repo"
    repository.mkdir()

    failure = preflight_verification_commands(
        stage_id="stage-001",
        commands=[_PIPE_COMMAND],
        repository_path=repository,
    )

    assert failure is not None
    assert failure.category == "command_policy"
    assert failure.stage_id == "stage-001"
    assert failure.command_index == 1
    assert failure.command == _PIPE_COMMAND
    assert "Shell operators" in failure.reason
    assert "|" in failure.reason


def test_preflight_gate_blocks_pipe_command_before_execution(
    tmp_path: Path,
) -> None:
    repository = tmp_path / "repo"
    repository.mkdir()
    task_directory = tmp_path / "state"

    sentinel = repository / "sentinel.txt"

    # 第一条命令策略合法且会写出哨兵文件；第二条包含管道。
    # 预检必须拦截整个定义：任何命令都不得执行。
    _record_external_stage_verification(
        task_directory=task_directory,
        repository_path=repository,
        plan_stage=_stage(
            [
                _sentinel_command(sentinel),
                _PIPE_COMMAND,
            ]
        ),
    )

    assert not sentinel.exists()
    assert not verification_result_path(task_directory).exists()

    failure = load_verification_preflight_failure(
        task_directory,
    )

    assert failure is not None
    assert failure.category == "command_policy"
    assert failure.command_index == 2
    assert failure.command == _PIPE_COMMAND


def test_preflight_rejects_blocked_executable_and_git_subcommand(
    tmp_path: Path,
) -> None:
    repository = tmp_path / "repo"
    repository.mkdir()

    blocked = preflight_verification_commands(
        stage_id="stage-001",
        commands=["git reset --hard"],
        repository_path=repository,
    )

    assert blocked is not None
    assert blocked.category == "command_policy"
    assert "Git subcommand" in blocked.reason

    interpreter = preflight_verification_commands(
        stage_id="stage-001",
        commands=["bash -c 'echo unsafe'"],
        repository_path=repository,
    )

    assert interpreter is not None
    assert interpreter.category == "command_policy"
    assert "not allowed" in interpreter.reason


# ══════════════════════════════════════════════════════════════════
# 2. 合法验证命令通过预检并正常执行
# ══════════════════════════════════════════════════════════════════


def test_preflight_accepts_valid_command(
    tmp_path: Path,
) -> None:
    repository = tmp_path / "repo"
    repository.mkdir()

    failure = preflight_verification_commands(
        stage_id="stage-001",
        commands=[
            f"{sys.executable} -c \"print('preflight-ok')\"",
            "git status --short",
        ],
        repository_path=repository,
    )

    assert failure is None


def test_valid_command_passes_preflight_and_executes(
    tmp_path: Path,
) -> None:
    repository = tmp_path / "repo"
    repository.mkdir()
    task_directory = tmp_path / "state"

    command = f"{sys.executable} -c \"print('gate-ok')\""

    _record_external_stage_verification(
        task_directory=task_directory,
        repository_path=repository,
        plan_stage=_stage([command]),
    )

    result = load_verification_result(task_directory)

    assert result.passed is True
    assert result.status == "passed"
    assert len(result.commands) == 1
    assert result.commands[0].command == command
    assert "gate-ok" in result.commands[0].stdout

    # 成功进入执行后不得残留预检失败记录。
    assert (
        load_verification_preflight_failure(
            task_directory,
        )
        is None
    )


# ══════════════════════════════════════════════════════════════════
# 3. 畸形验证器契约在执行前被拒绝
# ══════════════════════════════════════════════════════════════════


@pytest.mark.parametrize(
    "commands",
    [
        [],
        ["   "],
        ["valid-command", 123],
    ],
)
def test_preflight_rejects_malformed_contract(
    tmp_path: Path,
    commands: list[str],
) -> None:
    repository = tmp_path / "repo"
    repository.mkdir()

    failure = preflight_verification_commands(
        stage_id="stage-001",
        commands=commands,
        repository_path=repository,
    )

    assert failure is not None
    assert failure.category == "verifier_contract"


def test_preflight_rejects_string_command_sequence(
    tmp_path: Path,
) -> None:
    repository = tmp_path / "repo"
    repository.mkdir()

    failure = preflight_verification_commands(
        stage_id="stage-001",
        commands="python --version",
        repository_path=repository,
    )

    assert failure is not None
    assert failure.category == "verifier_contract"
    assert "sequence of command strings" in failure.reason


def test_preflight_rejects_blank_stage_id(
    tmp_path: Path,
) -> None:
    repository = tmp_path / "repo"
    repository.mkdir()

    failure = preflight_verification_commands(
        stage_id="  ",
        commands=["python --version"],
        repository_path=repository,
    )

    assert failure is not None
    assert failure.category == "verifier_contract"
    assert "stage_id" in failure.reason


def test_preflight_gate_blocks_malformed_contract(
    tmp_path: Path,
) -> None:
    repository = tmp_path / "repo"
    repository.mkdir()
    task_directory = tmp_path / "state"

    sentinel = repository / "sentinel.txt"

    _record_external_stage_verification(
        task_directory=task_directory,
        repository_path=repository,
        plan_stage=_stage(
            [
                _sentinel_command(sentinel),
                "   ",
            ]
        ),
    )

    assert not sentinel.exists()
    assert not verification_result_path(task_directory).exists()

    failure = load_verification_preflight_failure(
        task_directory,
    )

    assert failure is not None
    assert failure.category == "verifier_contract"
    assert failure.command_index == 2


# ══════════════════════════════════════════════════════════════════
# 确定性安装/前提错误
# ══════════════════════════════════════════════════════════════════


def test_preflight_rejects_missing_repository_directory(
    tmp_path: Path,
) -> None:
    failure = preflight_verification_commands(
        stage_id="stage-001",
        commands=["python --version"],
        repository_path=tmp_path / "missing-repository",
    )

    assert failure is not None
    assert failure.category == "setup_precondition"
    assert "not a directory" in failure.reason


def test_preflight_gate_blocks_missing_repository(
    tmp_path: Path,
) -> None:
    task_directory = tmp_path / "state"

    _record_external_stage_verification(
        task_directory=task_directory,
        repository_path=tmp_path / "missing-repository",
        plan_stage=_stage(["python --version"]),
    )

    assert not verification_result_path(task_directory).exists()

    failure = load_verification_preflight_failure(
        task_directory,
    )

    assert failure is not None
    assert failure.category == "setup_precondition"


# ══════════════════════════════════════════════════════════════════
# 4. 预检失败不产生执行工件/证据
# ══════════════════════════════════════════════════════════════════


def test_preflight_failure_produces_no_execution_evidence(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    repository = tmp_path / "repo"
    repository.mkdir()
    task_directory = tmp_path / "state"

    def _fail_if_executed(**_kwargs: object) -> None:
        raise AssertionError(
            "verification commands must not execute after a "
            "preflight failure"
        )

    monkeypatch.setattr(
        "long_agent_orchestrator.cli.run_verification_commands",
        _fail_if_executed,
    )

    _record_external_stage_verification(
        task_directory=task_directory,
        repository_path=repository,
        plan_stage=_stage([_PIPE_COMMAND]),
    )

    assert not verification_result_path(task_directory).exists()
    assert (
        verification_preflight_failure_path(
            task_directory,
        ).is_file()
    )


# ══════════════════════════════════════════════════════════════════
# 5. 现有验证流程保持不变
# ══════════════════════════════════════════════════════════════════


def test_run_verification_commands_still_reports_in_execution_rejection(
    tmp_path: Path,
) -> None:
    """未经过预检门时，底层执行 API 的行为保持原样。"""

    result = run_verification_commands(
        stage_id="stage-001",
        repository_path=tmp_path,
        commands=[_PIPE_COMMAND],
    )

    assert result.passed is False
    assert result.status == "rejected"
    assert result.commands[0].status == "rejected"
    assert result.commands[0].exit_code == 126
    assert "Shell operators" in result.commands[0].stderr


def test_run_verification_commands_contract_errors_still_raise(
    tmp_path: Path,
) -> None:
    with pytest.raises(
        ValueError,
        match="sequence of command strings",
    ):
        run_verification_commands(
            stage_id="stage-001",
            repository_path=tmp_path,
            commands="python --version",
        )

    with pytest.raises(ValueError, match="must not be empty"):
        run_verification_commands(
            stage_id="stage-001",
            repository_path=tmp_path,
            commands=[],
        )


def test_preflight_matches_execution_policy_on_valid_command(
    tmp_path: Path,
) -> None:
    """预检与执行策略一致：预检放行的命令必须真的能执行。"""

    command = f"{sys.executable} -c \"print('consistent')\""

    failure = preflight_verification_commands(
        stage_id="stage-001",
        commands=[command],
        repository_path=tmp_path,
    )

    assert failure is None

    result = run_verification_commands(
        stage_id="stage-001",
        repository_path=tmp_path,
        commands=[command],
    )

    assert result.passed is True


# ══════════════════════════════════════════════════════════════════
# 预检失败记录持久化与修正机制接线
# ══════════════════════════════════════════════════════════════════


def test_preflight_failure_round_trip(
    tmp_path: Path,
) -> None:
    task_directory = tmp_path / "state"

    failure = VerificationPreflightFailure(
        stage_id="stage-009",
        category="command_policy",
        reason="Shell operators are not allowed in verification commands: ['|']",
        command_index=2,
        command=_PIPE_COMMAND,
    )

    path = save_verification_preflight_failure(
        task_directory,
        failure,
    )

    assert path == verification_preflight_failure_path(task_directory)

    loaded = load_verification_preflight_failure(
        task_directory,
    )

    assert loaded == failure
    assert loaded is not None
    assert "stage-009" in loaded.summary
    assert "command_policy" in loaded.summary


def test_load_preflight_failure_returns_none_when_absent(
    tmp_path: Path,
) -> None:
    assert (
        load_verification_preflight_failure(
            tmp_path
        )
        is None
    )


def test_successful_verification_clears_stale_preflight_failure(
    tmp_path: Path,
) -> None:
    repository = tmp_path / "repo"
    repository.mkdir()
    task_directory = tmp_path / "state"

    _record_external_stage_verification(
        task_directory=task_directory,
        repository_path=repository,
        plan_stage=_stage([_PIPE_COMMAND]),
    )

    assert (
        load_verification_preflight_failure(
            task_directory,
        )
        is not None
    )

    _record_external_stage_verification(
        task_directory=task_directory,
        repository_path=repository,
        plan_stage=_stage(
            [f"{sys.executable} -c \"print('fixed')\""],
        ),
    )

    assert (
        load_verification_preflight_failure(
            task_directory,
        )
        is None
    )
    assert load_verification_result(task_directory).passed is True


def _retry_context_state(
    repository: Path,
) -> AutonomousState:
    state = AutonomousState(
        task_id="preflight-retry",
        repository_path=str(repository),
        task_description="Retry after a preflight rejection.",
        base_commit="abc123",
        plan_required=True,
        current_plan_stage_id="stage-001",
        stage_count=1,
    )
    state.status = "paused"
    state.last_stage_result = "verification_invalid"
    state.last_error = (
        "External verification result error: "
        "verification-result.json is missing"
    )
    return state


def test_retry_failure_context_includes_preflight_failure(
    tmp_path: Path,
) -> None:
    """现有修正机制（重试上下文）必须能看到结构化预检失败。"""

    repository = tmp_path / "repo"
    repository.mkdir()
    task_directory = tmp_path / "state"

    _record_external_stage_verification(
        task_directory=task_directory,
        repository_path=repository,
        plan_stage=_stage([_PIPE_COMMAND]),
    )

    context = _build_retry_failure_context(
        state=_retry_context_state(repository),
        task_directory=task_directory,
        expected_stage_id="stage-001",
        human_diagnosis=None,
    )

    assert "Verification Preflight Failure" in context
    assert "not a product failure" in context
    assert "command_policy" in context
    assert _PIPE_COMMAND in context
    assert "Shell operators" in context

    # 有正常执行报告时不得追加预检章节。
    task_directory_two = tmp_path / "state-two"

    _record_external_stage_verification(
        task_directory=task_directory_two,
        repository_path=repository,
        plan_stage=_stage(
            [f"{sys.executable} -c \"print('ok')\""],
        ),
    )

    context_two = _build_retry_failure_context(
        state=_retry_context_state(repository),
        task_directory=task_directory_two,
        expected_stage_id="stage-001",
        human_diagnosis=None,
    )

    assert "Verification Preflight Failure" not in context_two
