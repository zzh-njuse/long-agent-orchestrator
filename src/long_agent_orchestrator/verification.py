import json
import shlex
import subprocess
import tempfile
import time
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Literal, cast

from long_agent_orchestrator.task_state import PlanStep, TaskState

_COMMAND_TIMEOUT_SECONDS = 900.0
_MAX_OUTPUT_CHARACTERS = 4000
_VERIFICATION_RESULT_FILENAME = "verification-result.json"

VerificationCommandStatus = Literal[
    "passed",
    "failed",
    "timeout",
    "setup_error",
    "rejected",
]

_SHELL_OPERATORS = {
    "|",
    "||",
    "&&",
    ">",
    ">>",
    "<",
    "<<",
    ";",
}

_BLOCKED_EXECUTABLES = {
    "bash",
    "chmod",
    "chown",
    "cmd",
    "fish",
    "kill",
    "pkill",
    "poweroff",
    "reboot",
    "rm",
    "shutdown",
    "sh",
    "su",
    "sudo",
    "powershell",
    "pwsh",
    "zsh",
}

_ALLOWED_GIT_SUBCOMMANDS = {
    "diff",
    "ls-files",
    "rev-parse",
    "show",
    "status",
}


@dataclass(frozen=True)
class VerificationCommandResult:
    """单条验证命令的结构化执行结果。"""

    command: str
    executed_command: str
    status: VerificationCommandStatus
    exit_code: int | None
    stdout: str
    stderr: str
    duration_seconds: float

    @property
    def success(self) -> bool:
        return self.status == "passed"

    @property
    def timed_out(self) -> bool:
        return self.status == "timeout"

    @property
    def stdout_tail(self) -> str:
        return self.stdout

    @property
    def stderr_tail(self) -> str:
        return self.stderr


@dataclass(frozen=True)
class VerificationRunResult:
    """一个 Stage 的完整外部验证结果。"""

    schema_version: int
    stage_id: str
    repository_path: str
    started_at: str
    completed_at: str
    status: VerificationCommandStatus
    passed: bool
    commands: tuple[VerificationCommandResult, ...]
    error: str | None = None


class VerificationResultJsonError(ValueError):
    """verification-result.json 不是合法 JSON。"""


class VerificationResultSchemaError(ValueError):
    """verification-result.json 不符合预期结构。"""


def _copy_plan(plan: list[PlanStep]) -> list[PlanStep]:
    return [step.copy() for step in plan]


def _as_text(value: str | bytes | None) -> str:
    if value is None:
        return ""

    if isinstance(value, bytes):
        return value.decode("utf-8", errors="replace")

    return value


def _truncate(
    value: str,
    *,
    max_characters: int = _MAX_OUTPUT_CHARACTERS,
) -> str:
    """保留输出尾部，因为最终错误通常位于末尾。"""

    if max_characters < 1:
        raise ValueError("max_characters must be positive")

    if len(value) <= max_characters:
        return value

    omitted = len(value) - max_characters
    return (
        f"... truncated {omitted} leading characters\n"
        + value[-max_characters:]
    )


def _parse_verification_command(command: str) -> list[str]:
    """解析命令，同时拒绝 Shell 拼接和明显危险操作。"""

    try:
        arguments = shlex.split(command)
    except ValueError as exc:
        raise ValueError(f"Invalid command syntax: {exc}") from exc

    if not arguments:
        raise ValueError("Verification command is empty")

    shell_operators = [argument for argument in arguments if argument in _SHELL_OPERATORS]

    if shell_operators:
        raise ValueError(
            f"Shell operators are not allowed in verification commands: {shell_operators}"
        )

    executable = Path(arguments[0]).name

    if executable in _BLOCKED_EXECUTABLES:
        raise ValueError(f"Executable is not allowed during verification: {executable}")

    if executable == "git":
        if len(arguments) < 2:
            raise ValueError("Git verification command has no subcommand")

        subcommand = arguments[1]

        if subcommand not in _ALLOWED_GIT_SUBCOMMANDS:
            raise ValueError(f"Git subcommand is not allowed during verification: {subcommand}")

    return arguments


def run_verification_command(
    command: str,
    repository_path: str | Path,
    *,
    timeout_seconds: float = _COMMAND_TIMEOUT_SECONDS,
    max_output_characters: int = _MAX_OUTPUT_CHARACTERS,
) -> VerificationCommandResult:
    """安全执行一条验证命令，并将所有结果分类返回。

    本函数使用 ``shell=False``，拒绝 Shell 拼接和危险可执行程序。
    命令拒绝、启动失败和超时都作为结构化结果返回，不向上抛出。
    """

    if timeout_seconds <= 0:
        raise ValueError("timeout_seconds must be positive")
    if max_output_characters < 1:
        raise ValueError("max_output_characters must be positive")

    started = time.monotonic()

    try:
        arguments = _parse_verification_command(command)
    except ValueError as exc:
        return VerificationCommandResult(
            command=command,
            executed_command=command,
            status="rejected",
            exit_code=126,
            stdout="",
            stderr=str(exc),
            duration_seconds=max(0.0, time.monotonic() - started),
        )

    executed_command = shlex.join(arguments)

    try:
        completed = subprocess.run(
            arguments,
            cwd=Path(repository_path),
            check=False,
            capture_output=True,
            stdin=subprocess.DEVNULL,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=timeout_seconds,
        )
    except subprocess.TimeoutExpired as exc:
        return VerificationCommandResult(
            command=command,
            executed_command=executed_command,
            status="timeout",
            exit_code=124,
            stdout=_truncate(
                _as_text(exc.stdout),
                max_characters=max_output_characters,
            ),
            stderr=_truncate(
                _as_text(exc.stderr),
                max_characters=max_output_characters,
            ),
            duration_seconds=max(0.0, time.monotonic() - started),
        )
    except OSError as exc:
        return VerificationCommandResult(
            command=command,
            executed_command=executed_command,
            status="setup_error",
            exit_code=127,
            stdout="",
            stderr=_truncate(
                str(exc),
                max_characters=max_output_characters,
            ),
            duration_seconds=max(0.0, time.monotonic() - started),
        )

    status: VerificationCommandStatus = (
        "passed" if completed.returncode == 0 else "failed"
    )

    return VerificationCommandResult(
        command=command,
        executed_command=executed_command,
        status=status,
        exit_code=completed.returncode,
        stdout=_truncate(
            completed.stdout,
            max_characters=max_output_characters,
        ),
        stderr=_truncate(
            completed.stderr,
            max_characters=max_output_characters,
        ),
        duration_seconds=max(0.0, time.monotonic() - started),
    )


def _run_verification_command(
    command: str,
    repository_path: str,
) -> VerificationCommandResult:
    """旧 TaskGraph 使用的兼容包装。"""

    return run_verification_command(
        command,
        repository_path,
    )


def run_verification_commands(
    *,
    stage_id: str,
    commands: Sequence[str],
    repository_path: str | Path,
    timeout_seconds: float = _COMMAND_TIMEOUT_SECONDS,
    max_output_characters: int = _MAX_OUTPUT_CHARACTERS,
    stop_on_failure: bool = False,
) -> VerificationRunResult:
    """在指定仓库执行一个 Stage 的验证命令。

    普通测试或构建失败默认不会阻止后续命令运行，以便一次收集完整
    失败面。遇到超时、环境启动错误或安全策略拒绝时立即停止。
    """

    normalized_stage_id = stage_id.strip()
    if not normalized_stage_id:
        raise ValueError("stage_id must not be blank")
    if isinstance(commands, (str, bytes)):
        raise ValueError(
            "commands must be a sequence of command strings, not one string"
        )
    if not commands:
        raise ValueError("commands must not be empty")

    for index, command in enumerate(commands):
        if not isinstance(command, str):
            raise ValueError(
                f"commands[{index}] must be a string"
            )
        if not command.strip():
            raise ValueError(
                f"commands[{index}] must not be blank"
            )

    repository = Path(repository_path).expanduser().resolve()
    started_at = datetime.now(UTC).isoformat()

    if not repository.is_dir():
        completed_at = datetime.now(UTC).isoformat()
        error = f"Repository path is not a directory: {repository}"
        return VerificationRunResult(
            schema_version=1,
            stage_id=normalized_stage_id,
            repository_path=str(repository),
            started_at=started_at,
            completed_at=completed_at,
            status="setup_error",
            passed=False,
            commands=(),
            error=error,
        )

    results: list[VerificationCommandResult] = []

    for command in commands:
        result = run_verification_command(
            command,
            repository,
            timeout_seconds=timeout_seconds,
            max_output_characters=max_output_characters,
        )
        results.append(result)

        if result.status in {"timeout", "setup_error", "rejected"}:
            break
        if stop_on_failure and not result.success:
            break

    infrastructure_failure = next(
        (
            result
            for result in results
            if result.status in {
                "timeout",
                "setup_error",
                "rejected",
            }
        ),
        None,
    )
    ordinary_failure = next(
        (
            result
            for result in results
            if result.status == "failed"
        ),
        None,
    )
    decisive_failure = infrastructure_failure or ordinary_failure
    overall_status: VerificationCommandStatus = (
        decisive_failure.status
        if decisive_failure is not None
        else "passed"
    )

    return VerificationRunResult(
        schema_version=1,
        stage_id=normalized_stage_id,
        repository_path=str(repository),
        started_at=started_at,
        completed_at=datetime.now(UTC).isoformat(),
        status=overall_status,
        passed=decisive_failure is None,
        commands=tuple(results),
    )


def verification_result_path(task_directory: Path) -> Path:
    """返回任务状态目录中的外部验证报告路径。"""

    return task_directory / _VERIFICATION_RESULT_FILENAME


def _verification_result_to_dict(
    result: VerificationRunResult,
) -> dict[str, object]:
    return {
        "schema_version": result.schema_version,
        "stage_id": result.stage_id,
        "repository_path": result.repository_path,
        "started_at": result.started_at,
        "completed_at": result.completed_at,
        "status": result.status,
        "passed": result.passed,
        "error": result.error,
        "commands": [
            {
                "planned_command": command.command,
                "executed_command": command.executed_command,
                "status": command.status,
                "exit_code": command.exit_code,
                "duration_seconds": command.duration_seconds,
                "stdout_tail": command.stdout_tail,
                "stderr_tail": command.stderr_tail,
            }
            for command in result.commands
        ],
    }


def save_verification_result(
    task_directory: Path,
    result: VerificationRunResult,
) -> Path:
    """原子保存 verification-result.json。"""

    target = verification_result_path(task_directory)
    target.parent.mkdir(parents=True, exist_ok=True)

    encoded = (
        json.dumps(
            _verification_result_to_dict(result),
            ensure_ascii=False,
            indent=2,
        )
        + "\n"
    )

    temporary_path: Path | None = None
    try:
        with tempfile.NamedTemporaryFile(
            mode="w",
            encoding="utf-8",
            dir=target.parent,
            prefix=f".{target.name}.",
            suffix=".tmp",
            delete=False,
        ) as handle:
            handle.write(encoded)
            temporary_path = Path(handle.name)

        temporary_path.replace(target)
    finally:
        if temporary_path is not None and temporary_path.exists():
            temporary_path.unlink()

    return target


def _require_string(
    data: dict[str, object],
    key: str,
    *,
    allow_empty: bool = False,
) -> str:
    value = data.get(key)
    if not isinstance(value, str):
        raise VerificationResultSchemaError(f"{key} must be a string")
    if not allow_empty and not value.strip():
        raise VerificationResultSchemaError(f"{key} must not be blank")
    return value


def load_verification_result(
    task_directory: Path,
) -> VerificationRunResult:
    """加载并验证持久化的外部验证报告。"""

    path = verification_result_path(task_directory)

    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except json.JSONDecodeError as exc:
        raise VerificationResultJsonError(
            f"Invalid verification result JSON: {exc}"
        ) from exc

    if not isinstance(raw, dict):
        raise VerificationResultSchemaError(
            "verification result must be a JSON object"
        )

    if raw.get("schema_version") != 1:
        raise VerificationResultSchemaError(
            "verification result schema_version must be 1"
        )

    stage_id = _require_string(raw, "stage_id")
    repository_path = _require_string(raw, "repository_path")
    started_at = _require_string(raw, "started_at")
    completed_at = _require_string(raw, "completed_at")
    status = raw.get("status")

    valid_statuses: set[str] = {
        "passed",
        "failed",
        "timeout",
        "setup_error",
        "rejected",
    }
    if not isinstance(status, str) or status not in valid_statuses:
        raise VerificationResultSchemaError(
            f"invalid verification result status: {status!r}"
        )

    passed = raw.get("passed")
    if not isinstance(passed, bool):
        raise VerificationResultSchemaError("passed must be a bool")
    if passed != (status == "passed"):
        raise VerificationResultSchemaError(
            "passed must agree with the overall status"
        )

    error = raw.get("error")
    if error is not None and not isinstance(error, str):
        raise VerificationResultSchemaError("error must be a string or null")

    command_items = raw.get("commands")
    if not isinstance(command_items, list):
        raise VerificationResultSchemaError("commands must be a list")

    parsed_commands: list[VerificationCommandResult] = []

    for index, item in enumerate(command_items):
        if not isinstance(item, dict):
            raise VerificationResultSchemaError(
                f"commands[{index}] must be an object"
            )

        command_status = item.get("status")
        if (
            not isinstance(command_status, str)
            or command_status not in valid_statuses
        ):
            raise VerificationResultSchemaError(
                f"commands[{index}].status is invalid"
            )

        exit_code = item.get("exit_code")
        if (
            exit_code is not None
            and (
                not isinstance(exit_code, int)
                or isinstance(exit_code, bool)
            )
        ):
            raise VerificationResultSchemaError(
                f"commands[{index}].exit_code must be int or null"
            )

        duration = item.get("duration_seconds")
        if (
            not isinstance(duration, (int, float))
            or isinstance(duration, bool)
            or duration < 0
        ):
            raise VerificationResultSchemaError(
                f"commands[{index}].duration_seconds must be non-negative"
            )

        parsed_commands.append(
            VerificationCommandResult(
                command=_require_string(item, "planned_command"),
                executed_command=_require_string(
                    item,
                    "executed_command",
                ),
                status=cast(
                    VerificationCommandStatus,
                    command_status,
                ),
                exit_code=exit_code,
                stdout=_require_string(
                    item,
                    "stdout_tail",
                    allow_empty=True,
                ),
                stderr=_require_string(
                    item,
                    "stderr_tail",
                    allow_empty=True,
                ),
                duration_seconds=float(duration),
            )
        )

    if status == "passed" and not parsed_commands:
        raise VerificationResultSchemaError(
            "passed verification must contain command results"
        )

    return VerificationRunResult(
        schema_version=1,
        stage_id=stage_id,
        repository_path=repository_path,
        started_at=started_at,
        completed_at=completed_at,
        status=cast(
            VerificationCommandStatus,
            status,
        ),
        passed=passed,
        commands=tuple(parsed_commands),
        error=error,
    )


def _format_summary(
    step_id: str,
    results: list[VerificationCommandResult],
) -> str:
    passed = all(result.success for result in results)
    lines = [f"Step {step_id} verification: {'PASS' if passed else 'FAIL'}"]

    for index, result in enumerate(results, start=1):
        lines.extend(
            [
                "",
                f"Command {index}: {result.command}",
                f"Exit code: {result.exit_code}",
                f"Timed out: {result.timed_out}",
            ]
        )

        if result.stdout:
            lines.extend(
                [
                    "stdout:",
                    _truncate(result.stdout.rstrip()),
                ]
            )

        if result.stderr:
            lines.extend(
                [
                    "stderr:",
                    _truncate(result.stderr.rstrip()),
                ]
            )

    return "\n".join(lines)


def verify_step(state: TaskState) -> dict[str, object]:
    """执行当前计划步骤声明的验证命令。"""

    plan = _copy_plan(state["plan"])
    current_step_index = state["current_step_index"]

    if not plan:
        return {
            "phase": "blocked",
            "run_status": "blocked",
            "failure_kind": "unknown",
            "last_error": "Verification plan is empty",
            "consecutive_failures": (state["consecutive_failures"] + 1),
        }

    if current_step_index < 0 or current_step_index >= len(plan):
        return {
            "phase": "blocked",
            "run_status": "blocked",
            "failure_kind": "unknown",
            "last_error": (f"Current step index {current_step_index} is outside the plan range"),
            "consecutive_failures": (state["consecutive_failures"] + 1),
        }

    current_step = plan[current_step_index]

    if current_step["status"] != "in_progress":
        return {
            "phase": "blocked",
            "run_status": "blocked",
            "failure_kind": "unknown",
            "last_error": (
                f"Step {current_step['step_id']} cannot be verified "
                f"while its status is {current_step['status']}"
            ),
            "consecutive_failures": (state["consecutive_failures"] + 1),
        }

    commands = current_step["verification_commands"]

    if not commands:
        return {
            "phase": "blocked",
            "run_status": "blocked",
            "failure_kind": "unknown",
            "last_error": (f"Step {current_step['step_id']} has no verification commands"),
            "consecutive_failures": (state["consecutive_failures"] + 1),
        }

    results: list[VerificationCommandResult] = []
    failure_kind: str | None = None

    for command in commands:
        command_result = _run_verification_command(
            command,
            state["repository_path"],
        )
        results.append(command_result)

        if not command_result.success:
            if command_result.status == "rejected":
                failure_kind = "permission_denied"
            elif command_result.status == "timeout":
                failure_kind = "timeout"
            else:
                failure_kind = "process_error"

            break

    summary = _format_summary(
        current_step["step_id"],
        results,
    )

    if failure_kind is not None:
        return {
            "plan": plan,
            "phase": "recover",
            "run_status": "running",
            "latest_test_summary": summary,
            "retry_count": state["retry_count"] + 1,
            "consecutive_failures": (state["consecutive_failures"] + 1),
            "failure_kind": failure_kind,
            "last_error": summary,
        }

    return {
        "plan": plan,
        "phase": "review",
        "run_status": "running",
        "latest_test_summary": summary,
        "consecutive_failures": 0,
        "failure_kind": None,
        "last_error": None,
    }
