import errno
import shlex
import sys
from pathlib import Path

import pytest
from langchain_core.runnables import Runnable
from langgraph.graph import END, START, StateGraph

from long_agent_orchestrator.task_state import (
    TaskState,
    create_initial_task_state,
)
from long_agent_orchestrator.verification import (
    load_verification_result,
    run_verification_command,
    run_verification_commands,
    save_verification_result,
    verification_result_path,
    verify_step,
)


def _create_verification_state(
    tmp_path: Path,
    command: str,
) -> TaskState:
    state = create_initial_task_state(
        task_id="verify-001",
        repository_path=str(tmp_path),
        task_description="验证生成的 answer 函数",
        base_commit="abc123",
    )
    state["phase"] = "verify"
    state["run_status"] = "running"
    state["plan"] = [
        {
            "step_id": "step-001",
            "title": "实现 answer 函数",
            "description": "创建并验证 answer 函数。",
            "target_files": ["generated.py"],
            "acceptance_criteria": [
                "answer 函数返回 42",
            ],
            "verification_commands": [command],
            "dependencies": [],
            "status": "in_progress",
            "attempts": 1,
            "max_attempts": 3,
        }
    ]

    return state


def _build_verification_graph() -> Runnable[TaskState, TaskState]:
    builder = StateGraph(TaskState)
    builder.add_node("verify_step", verify_step)
    builder.add_edge(START, "verify_step")
    builder.add_edge("verify_step", END)

    return builder.compile()


def test_verify_step_passes_successful_command(
    tmp_path: Path,
) -> None:
    generated_file = tmp_path / "generated.py"
    generated_file.write_text(
        """def answer() -> int:
    return 42
""",
        encoding="utf-8",
    )

    state = _create_verification_state(
        tmp_path,
        ('python -c "from generated import answer; assert answer() == 42"'),
    )

    result = _build_verification_graph().invoke(state)

    assert result["phase"] == "review"
    assert result["run_status"] == "running"
    assert result["plan"][0]["status"] == "in_progress"

    assert result["latest_test_summary"] is not None
    assert "verification: PASS" in result["latest_test_summary"]
    assert "Exit code: 0" in result["latest_test_summary"]

    assert result["consecutive_failures"] == 0
    assert result["failure_kind"] is None
    assert result["last_error"] is None


def test_verify_step_routes_failure_to_recovery(
    tmp_path: Path,
) -> None:
    state = _create_verification_state(
        tmp_path,
        'python -c "raise SystemExit(3)"',
    )

    result = _build_verification_graph().invoke(state)

    assert result["phase"] == "recover"
    assert result["run_status"] == "running"
    assert result["plan"][0]["status"] == "in_progress"

    assert result["latest_test_summary"] is not None
    assert "verification: FAIL" in result["latest_test_summary"]
    assert "Exit code: 3" in result["latest_test_summary"]

    assert result["retry_count"] == 1
    assert result["consecutive_failures"] == 1
    assert result["failure_kind"] == "process_error"
    assert result["last_error"] == result["latest_test_summary"]


def test_verify_step_rejects_dangerous_command(
    tmp_path: Path,
) -> None:
    state = _create_verification_state(
        tmp_path,
        "git reset --hard",
    )

    result = _build_verification_graph().invoke(state)

    assert result["phase"] == "recover"
    assert result["failure_kind"] == "permission_denied"
    assert result["latest_test_summary"] is not None
    assert "not allowed" in result["latest_test_summary"]



def _python_command(source: str) -> str:
    return f"{shlex.quote(sys.executable)} -c {shlex.quote(source)}"


def test_external_verification_collects_multiple_failures(
    tmp_path: Path,
) -> None:
    result = run_verification_commands(
        stage_id="stage-004",
        repository_path=tmp_path,
        commands=[
            _python_command("raise SystemExit(3)"),
            _python_command("print('second command ran')"),
        ],
    )

    assert result.passed is False
    assert result.status == "failed"
    assert len(result.commands) == 2
    assert result.commands[0].status == "failed"
    assert result.commands[0].exit_code == 3
    assert result.commands[1].status == "passed"
    assert "second command ran" in result.commands[1].stdout


def test_external_verification_timeout_stops_remaining_commands(
    tmp_path: Path,
) -> None:
    result = run_verification_commands(
        stage_id="stage-001",
        repository_path=tmp_path,
        commands=[
            _python_command("import time; time.sleep(2)"),
            _python_command("print('must not run')"),
        ],
        timeout_seconds=0.05,
    )

    assert result.status == "timeout"
    assert result.passed is False
    assert len(result.commands) == 1
    assert result.commands[0].timed_out is True
    assert result.commands[0].exit_code == 124


def test_external_verification_classifies_setup_error(
    tmp_path: Path,
) -> None:
    result = run_verification_command(
        "definitely-not-an-installed-command --version",
        tmp_path,
    )

    assert result.status == "setup_error"
    assert result.success is False
    assert result.exit_code == 127
    assert result.stderr


def test_external_verification_rejects_shell_interpreter(
    tmp_path: Path,
) -> None:
    result = run_verification_command(
        "bash -c 'echo unsafe'",
        tmp_path,
    )

    assert result.status == "rejected"
    assert result.exit_code == 126
    assert "not allowed" in result.stderr


def test_external_verification_preserves_output_tail(
    tmp_path: Path,
) -> None:
    result = run_verification_command(
        _python_command("print('A' * 100 + 'TAIL')"),
        tmp_path,
        max_output_characters=20,
    )

    assert result.status == "passed"
    assert "truncated" in result.stdout
    assert result.stdout.endswith("TAIL\n")


def test_external_verification_result_round_trip(
    tmp_path: Path,
) -> None:
    task_directory = tmp_path / "state"
    repository = tmp_path / "repo"
    repository.mkdir()

    result = run_verification_commands(
        stage_id="stage-002",
        repository_path=repository,
        commands=[_python_command("print('ok')")],
    )

    path = save_verification_result(task_directory, result)

    assert path == verification_result_path(task_directory)
    assert path.is_file()

    loaded = load_verification_result(task_directory)

    assert loaded == result
    assert loaded.passed is True
    assert loaded.status == "passed"
    assert loaded.commands[0].status == "passed"



def test_external_verification_infrastructure_failure_has_priority(
    tmp_path: Path,
) -> None:
    result = run_verification_commands(
        stage_id="stage-003",
        repository_path=tmp_path,
        commands=[
            _python_command("raise SystemExit(3)"),
            _python_command("import time; time.sleep(2)"),
            _python_command("print('must not run')"),
        ],
        timeout_seconds=0.05,
    )

    assert result.passed is False
    assert result.status == "timeout"
    assert len(result.commands) == 2
    assert result.commands[0].status == "failed"
    assert result.commands[1].status == "timeout"


def test_external_verification_rejects_string_command_sequence(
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


def test_external_verification_replaces_invalid_utf8_output(
    tmp_path: Path,
) -> None:
    result = run_verification_command(
        _python_command(
            "import sys; "
            "sys.stdout.buffer.write(b'\\xffTAIL')"
        ),
        tmp_path,
    )

    assert result.status == "passed"
    assert "\ufffdTAIL" in result.stdout


@pytest.mark.parametrize(
    "error_number",
    [errno.EAGAIN, errno.EBUSY, errno.ETXTBSY],
)
def test_external_verification_types_allowlisted_launcher_errors(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    error_number: int,
) -> None:
    def raise_launcher_error(*args: object, **kwargs: object) -> None:
        del args, kwargs
        raise OSError(error_number, "launcher unavailable")

    monkeypatch.setattr(
        "long_agent_orchestrator.verification.subprocess.run",
        raise_launcher_error,
    )

    result = run_verification_commands(
        stage_id="stage-001",
        repository_path=tmp_path,
        commands=["python --version"],
    )

    assert result.status == "setup_error"
    assert result.failure_cause == "transient_launcher_error"
    assert result.launcher_errno == error_number
    assert result.commands[0].failure_cause == result.failure_cause
    assert result.commands[0].launcher_errno == error_number


@pytest.mark.parametrize(
    "error_number",
    [errno.ENOENT, errno.EACCES, errno.ENOMEM],
)
def test_external_verification_does_not_infer_transience_from_text(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    error_number: int,
) -> None:
    def raise_launcher_error(*args: object, **kwargs: object) -> None:
        del args, kwargs
        raise OSError(error_number, "temporary transient retry me")

    monkeypatch.setattr(
        "long_agent_orchestrator.verification.subprocess.run",
        raise_launcher_error,
    )
    result = run_verification_commands(
        stage_id="stage-001",
        repository_path=tmp_path,
        commands=["python --version"],
    )

    assert result.failure_cause == "launcher_error"
    assert result.launcher_errno == error_number
