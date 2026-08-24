import errno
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
_VERIFICATION_PREFLIGHT_FAILURE_FILENAME = (
    "verification-preflight-failure.json"
)

VerificationCommandStatus = Literal[
    "passed",
    "failed",
    "timeout",
    "setup_error",
    "rejected",
]

VerificationFailureCause = Literal[
    "transient_launcher_error",
    "launcher_error",
    "repository_unavailable",
]

VERIFICATION_FAILURE_CAUSE_VALUES: tuple[
    VerificationFailureCause,
    ...,
] = (
    "transient_launcher_error",
    "launcher_error",
    "repository_unavailable",
)

_TRANSIENT_LAUNCHER_ERRNOS = frozenset(
    {errno.EAGAIN, errno.EBUSY, errno.ETXTBSY}
)

VerificationPreflightFailureCategory = Literal[
    "command_policy",
    "verifier_contract",
    "setup_precondition",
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
    failure_cause: VerificationFailureCause | None = None
    launcher_errno: int | None = None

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
    failure_cause: VerificationFailureCause | None = None
    launcher_errno: int | None = None


class VerificationResultJsonError(ValueError):
    """verification-result.json 不是合法 JSON。"""


class VerificationResultSchemaError(ValueError):
    """verification-result.json 不符合预期结构。"""


def typed_transient_launcher_failure_index(
    result: VerificationRunResult,
) -> int | None:
    """Validate typed failure metadata and return its transient command."""

    if result.passed != (result.status == "passed"):
        raise VerificationResultSchemaError(
            "passed must agree with the overall status"
        )

    typed_commands = [
        (index, command)
        for index, command in enumerate(result.commands)
        if command.failure_cause is not None
        or command.launcher_errno is not None
    ]

    if result.failure_cause is None:
        if result.launcher_errno is not None or typed_commands:
            raise VerificationResultSchemaError(
                "command and run failure metadata must be present together"
            )
        return None

    if result.status != "setup_error":
        raise VerificationResultSchemaError(
            "typed verification failure requires setup_error status"
        )

    if result.failure_cause == "repository_unavailable":
        if result.launcher_errno is not None or result.commands:
            raise VerificationResultSchemaError(
                "repository_unavailable cannot carry launcher or command facts"
            )
        return None

    if result.failure_cause not in {
        "transient_launcher_error",
        "launcher_error",
    }:
        raise VerificationResultSchemaError(
            f"unsupported typed verification failure: "
            f"{result.failure_cause}"
        )
    if len(typed_commands) != 1:
        raise VerificationResultSchemaError(
            "launcher failure requires exactly one typed command"
        )

    command_index, command = typed_commands[0]
    if (
        command.status != "setup_error"
        or command.failure_cause != result.failure_cause
        or command.launcher_errno != result.launcher_errno
    ):
        raise VerificationResultSchemaError(
            "run failure metadata must match its decisive command"
        )

    decisive_index = next(
        (
            index
            for index, item in enumerate(result.commands)
            if item.status in {
                "timeout",
                "setup_error",
                "rejected",
            }
        ),
        None,
    )
    if decisive_index != command_index:
        raise VerificationResultSchemaError(
            "typed launcher failure is not the decisive command"
        )

    if result.failure_cause == "transient_launcher_error":
        if result.launcher_errno not in _TRANSIENT_LAUNCHER_ERRNOS:
            raise VerificationResultSchemaError(
                "transient launcher failure requires an allowlisted errno"
            )
        return command_index

    if result.launcher_errno in _TRANSIENT_LAUNCHER_ERRNOS:
        raise VerificationResultSchemaError(
            "allowlisted transient errno must use transient_launcher_error"
        )
    return None


def _os_error_failure_cause(
    error: OSError,
) -> VerificationFailureCause:
    if error.errno in _TRANSIENT_LAUNCHER_ERRNOS:
        return "transient_launcher_error"
    return "launcher_error"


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
            failure_cause=_os_error_failure_cause(exc),
            launcher_errno=exc.errno,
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
            failure_cause="repository_unavailable",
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
        failure_cause=(
            decisive_failure.failure_cause
            if decisive_failure is not None
            else None
        ),
        launcher_errno=(
            decisive_failure.launcher_errno
            if decisive_failure is not None
            else None
        ),
    )


@dataclass(frozen=True)
class VerificationPreflightFailure:
    """执行前预检得到的结构化验证定义失败。

    预检失败描述的是验证器（verification definition）的问题，
    绝不是产品失败：调用方不得执行任何验证命令，也不得为该定义
    生成执行报告。``command_index`` 为 1-based；为 None 时表示
    失败属于整个验证定义而不是某条命令。
    """

    stage_id: str
    category: VerificationPreflightFailureCategory
    reason: str
    command_index: int | None = None
    command: str | None = None

    @property
    def summary(self) -> str:
        scope = f"stage {self.stage_id}"
        if self.command_index is not None:
            scope += f" command {self.command_index}"
        return f"{scope} preflight {self.category}: {self.reason}"


def preflight_verification_commands(
    *,
    stage_id: str,
    commands: Sequence[str],
    repository_path: str | Path,
) -> VerificationPreflightFailure | None:
    """在执行开始前确定性地校验一个 Stage 的验证定义。

    只报告无需执行任何命令即可判定的失败，且与
    ``run_verification_commands`` 使用同一套机械规则与判定顺序：

    - ``verifier_contract``：验证定义本身不完整或形状非法
      （stage 标识为空、commands 不是字符串序列、为空、含非字符串
      或空白条目）；
    - ``setup_precondition``：执行前即可确定的环境前提缺失
      （仓库路径不是目录）；
    - ``command_policy``：与 ``run_verification_command`` 相同的
      命令策略（shlex 语法、Shell 拼接运算符、被禁止的可执行程序、
      git 子命令白名单）。

    可执行文件是否存在、命令是否超时等只有执行才能回答的问题
    故意不在预检范围内：它们仍由执行阶段分类为 setup_error /
    timeout 并生成正常的执行报告。

    返回 None 表示定义可以进入执行；返回结构化失败表示调用方必须
    原地停止：不执行验证器、不写 verification-result.json，将本
    失败交回现有修正机制处理。
    """

    if not isinstance(stage_id, str) or not stage_id.strip():
        return VerificationPreflightFailure(
            stage_id=str(stage_id),
            category="verifier_contract",
            reason="stage_id must not be blank",
        )

    if isinstance(commands, (str, bytes)):
        return VerificationPreflightFailure(
            stage_id=stage_id,
            category="verifier_contract",
            reason=(
                "commands must be a sequence of command strings, "
                "not one string"
            ),
        )

    if not commands:
        return VerificationPreflightFailure(
            stage_id=stage_id,
            category="verifier_contract",
            reason="commands must not be empty",
        )

    validated_commands: list[str] = []

    for index, command in enumerate(commands, start=1):
        # 模型生成的定义是不可信输入：尽管类型标注为 str，
        # 仍必须在运行时逐一确认元素类型。
        command_text: object = command

        if not isinstance(command_text, str):
            return VerificationPreflightFailure(
                stage_id=stage_id,
                category="verifier_contract",
                reason=f"commands[{index - 1}] must be a string",
                command_index=index,
            )

        if not command_text.strip():
            return VerificationPreflightFailure(
                stage_id=stage_id,
                category="verifier_contract",
                reason=f"commands[{index - 1}] must not be blank",
                command_index=index,
                command=command_text,
            )

        validated_commands.append(command_text)

    repository = Path(repository_path).expanduser().resolve()

    if not repository.is_dir():
        return VerificationPreflightFailure(
            stage_id=stage_id,
            category="setup_precondition",
            reason=f"Repository path is not a directory: {repository}",
        )

    for index, command_text in enumerate(validated_commands, start=1):
        try:
            _parse_verification_command(command_text)
        except ValueError as exc:
            return VerificationPreflightFailure(
                stage_id=stage_id,
                category="command_policy",
                reason=str(exc),
                command_index=index,
                command=command_text,
            )

    return None


class VerificationPreflightJsonError(ValueError):
    """verification-preflight-failure.json 不是合法 JSON。"""


class VerificationPreflightSchemaError(ValueError):
    """verification-preflight-failure.json 不符合预期结构。"""


def verification_preflight_failure_path(
    task_directory: Path,
) -> Path:
    """返回任务状态目录中的验证预检失败记录路径。"""

    return (
        task_directory
        / _VERIFICATION_PREFLIGHT_FAILURE_FILENAME
    )


def _preflight_failure_to_dict(
    failure: VerificationPreflightFailure,
    *,
    detected_at: str,
) -> dict[str, object]:
    return {
        "schema_version": 1,
        "stage_id": failure.stage_id,
        "category": failure.category,
        "reason": failure.reason,
        "command_index": failure.command_index,
        "command": failure.command,
        "detected_at": detected_at,
    }


def save_verification_preflight_failure(
    task_directory: Path,
    failure: VerificationPreflightFailure,
) -> Path:
    """原子保存结构化验证预检失败记录。

    该文件不是执行证据：预检失败时没有任何命令被执行，也不存在
    对应的 verification-result.json。文件仅在预检失败时写入，并在
    验证定义修正后成功进入执行时由调用方清除。
    """

    target = verification_preflight_failure_path(task_directory)
    target.parent.mkdir(parents=True, exist_ok=True)

    encoded = (
        json.dumps(
            _preflight_failure_to_dict(
                failure,
                detected_at=datetime.now(UTC).isoformat(),
            ),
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


def load_verification_preflight_failure(
    task_directory: Path,
) -> VerificationPreflightFailure | None:
    """加载持久化的验证预检失败记录；文件不存在时返回 None。"""

    path = verification_preflight_failure_path(task_directory)

    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return None
    except json.JSONDecodeError as exc:
        raise VerificationPreflightJsonError(
            f"Invalid verification preflight failure JSON: {exc}"
        ) from exc

    if not isinstance(raw, dict):
        raise VerificationPreflightSchemaError(
            "verification preflight failure must be a JSON object"
        )

    if raw.get("schema_version") != 1:
        raise VerificationPreflightSchemaError(
            "verification preflight failure schema_version must be 1"
        )

    stage_id = raw.get("stage_id")
    if not isinstance(stage_id, str) or not stage_id.strip():
        raise VerificationPreflightSchemaError(
            "stage_id must be a non-blank string"
        )

    category = raw.get("category")
    valid_categories = {
        "command_policy",
        "verifier_contract",
        "setup_precondition",
    }
    if category not in valid_categories:
        raise VerificationPreflightSchemaError(
            f"invalid verification preflight category: {category!r}"
        )

    reason = raw.get("reason")
    if not isinstance(reason, str) or not reason.strip():
        raise VerificationPreflightSchemaError(
            "reason must be a non-blank string"
        )

    command_index = raw.get("command_index")
    if command_index is not None and (
        not isinstance(command_index, int)
        or isinstance(command_index, bool)
        or command_index < 1
    ):
        raise VerificationPreflightSchemaError(
            "command_index must be a positive integer or null"
        )

    command = raw.get("command")
    if command is not None and not isinstance(command, str):
        raise VerificationPreflightSchemaError(
            "command must be a string or null"
        )

    detected_at = raw.get("detected_at")
    if not isinstance(detected_at, str) or not detected_at.strip():
        raise VerificationPreflightSchemaError(
            "detected_at must be a non-blank string"
        )

    return VerificationPreflightFailure(
        stage_id=stage_id,
        category=cast(
            VerificationPreflightFailureCategory,
            category,
        ),
        reason=reason,
        command_index=command_index,
        command=command,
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
        "failure_cause": result.failure_cause,
        "launcher_errno": result.launcher_errno,
        "commands": [
            {
                "planned_command": command.command,
                "executed_command": command.executed_command,
                "status": command.status,
                "exit_code": command.exit_code,
                "duration_seconds": command.duration_seconds,
                "stdout_tail": command.stdout_tail,
                "stderr_tail": command.stderr_tail,
                "failure_cause": command.failure_cause,
                "launcher_errno": command.launcher_errno,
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


def _parse_failure_metadata(
    data: dict[str, object],
    *,
    status: VerificationCommandStatus,
    field_prefix: str,
) -> tuple[VerificationFailureCause | None, int | None]:
    raw_cause = data.get("failure_cause")
    if raw_cause is None:
        cause = None
    elif (
        not isinstance(raw_cause, str)
        or raw_cause not in VERIFICATION_FAILURE_CAUSE_VALUES
    ):
        raise VerificationResultSchemaError(
            f"{field_prefix}failure_cause must be one of "
            f"{', '.join(VERIFICATION_FAILURE_CAUSE_VALUES)} or null"
        )
    else:
        cause = raw_cause

    raw_errno = data.get("launcher_errno")
    if raw_errno is not None and (
        not isinstance(raw_errno, int)
        or isinstance(raw_errno, bool)
        or raw_errno < 0
    ):
        raise VerificationResultSchemaError(
            f"{field_prefix}launcher_errno must be a "
            "non-negative integer or null"
        )

    launcher_errno = raw_errno

    if cause is not None and status != "setup_error":
        raise VerificationResultSchemaError(
            f"{field_prefix}failure_cause is only valid "
            "when status is setup_error"
        )
    if launcher_errno is not None and cause not in {
        "transient_launcher_error",
        "launcher_error",
    }:
        raise VerificationResultSchemaError(
            f"{field_prefix}launcher_errno requires a launcher failure cause"
        )

    return cause, launcher_errno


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

    failure_cause, launcher_errno = _parse_failure_metadata(
        raw,
        status=cast(
            VerificationCommandStatus,
            status,
        ),
        field_prefix="",
    )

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

        (
            command_failure_cause,
            command_launcher_errno,
        ) = _parse_failure_metadata(
            item,
            status=cast(
                VerificationCommandStatus,
                command_status,
            ),
            field_prefix=f"commands[{index}].",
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
                failure_cause=command_failure_cause,
                launcher_errno=command_launcher_errno,
            )
        )

    if status == "passed" and not parsed_commands:
        raise VerificationResultSchemaError(
            "passed verification must contain command results"
        )

    result = VerificationRunResult(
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
        failure_cause=failure_cause,
        launcher_errno=launcher_errno,
    )
    typed_transient_launcher_failure_index(result)
    return result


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
