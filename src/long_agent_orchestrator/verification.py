import shlex
import subprocess
from dataclasses import dataclass
from pathlib import Path

from long_agent_orchestrator.task_state import PlanStep, TaskState

_COMMAND_TIMEOUT_SECONDS = 300
_MAX_OUTPUT_CHARACTERS = 4000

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
    "chmod",
    "chown",
    "kill",
    "pkill",
    "poweroff",
    "reboot",
    "rm",
    "shutdown",
    "su",
    "sudo",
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
    """单条验证命令的执行结果。"""

    command: str
    exit_code: int
    stdout: str
    stderr: str
    timed_out: bool = False

    @property
    def success(self) -> bool:
        return not self.timed_out and self.exit_code == 0


def _copy_plan(plan: list[PlanStep]) -> list[PlanStep]:
    return [step.copy() for step in plan]


def _as_text(value: str | bytes | None) -> str:
    if value is None:
        return ""

    if isinstance(value, bytes):
        return value.decode("utf-8", errors="replace")

    return value


def _truncate(value: str) -> str:
    if len(value) <= _MAX_OUTPUT_CHARACTERS:
        return value

    omitted = len(value) - _MAX_OUTPUT_CHARACTERS

    return value[:_MAX_OUTPUT_CHARACTERS] + f"\n... truncated {omitted} characters"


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


def _run_verification_command(
    command: str,
    repository_path: str,
) -> VerificationCommandResult:
    arguments = _parse_verification_command(command)

    try:
        completed = subprocess.run(
            arguments,
            cwd=repository_path,
            check=False,
            capture_output=True,
            text=True,
            timeout=_COMMAND_TIMEOUT_SECONDS,
        )
    except subprocess.TimeoutExpired as exc:
        return VerificationCommandResult(
            command=command,
            exit_code=124,
            stdout=_as_text(exc.stdout),
            stderr=_as_text(exc.stderr),
            timed_out=True,
        )
    except OSError as exc:
        return VerificationCommandResult(
            command=command,
            exit_code=127,
            stdout="",
            stderr=str(exc),
        )

    return VerificationCommandResult(
        command=command,
        exit_code=completed.returncode,
        stdout=completed.stdout,
        stderr=completed.stderr,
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
        try:
            command_result = _run_verification_command(
                command,
                state["repository_path"],
            )
        except ValueError as exc:
            command_result = VerificationCommandResult(
                command=command,
                exit_code=126,
                stdout="",
                stderr=str(exc),
            )
            failure_kind = "permission_denied"

        results.append(command_result)

        if not command_result.success:
            if failure_kind is None:
                failure_kind = "timeout" if command_result.timed_out else "process_error"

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
