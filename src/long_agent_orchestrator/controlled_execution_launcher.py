"""linux_namespace_v1 controlled-execution launcher.

This is the low-level process-isolation layer used by future Task-Auditor
controlled execution.

It accepts structured argv only.

It does not:
- interpret Requirement semantics;
- translate natural language into commands;
- persist Evidence;
- persist Check Results;
- enable Phase B execution requests.

The caller must provide a disposable Project Snapshot workspace.
"""

from __future__ import annotations

import os
import signal
import subprocess
import sys
import tempfile
import time
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Literal

from long_agent_orchestrator.controlled_execution_sandbox import (
    SandboxProviderName,
    probe_linux_namespace_sandbox,
)

SandboxExecutionStatus = Literal[
    "passed",
    "failed",
    "timeout",
    "setup_error",
]

_DEFAULT_TIMEOUT_SECONDS = 30.0
_DEFAULT_MAX_OUTPUT_CHARACTERS = 30_000


class ControlledExecutionLauncherError(RuntimeError):
    """Base controlled-execution launcher error."""


class ControlledExecutionSandboxUnavailable(ControlledExecutionLauncherError):
    """The required process-isolation provider is unavailable."""


class ControlledExecutionWorkspaceError(ControlledExecutionLauncherError):
    """The supplied disposable workspace is invalid."""


class ControlledExecutionRequestError(ControlledExecutionLauncherError):
    """The Controller-approved argv is structurally invalid."""


@dataclass(
    frozen=True,
    slots=True,
)
class SandboxExecutionResult:
    """Factual in-memory result of one sandboxed command attempt."""

    provider: SandboxProviderName
    status: SandboxExecutionStatus
    argv: tuple[str, ...]
    workspace: Path
    exit_code: int
    stdout: str
    stderr: str
    duration_seconds: float

    @property
    def success(
        self,
    ) -> bool:
        return self.status == "passed"


def _truncate(
    text: str,
    *,
    max_characters: int,
) -> str:
    if max_characters < 1:
        raise ValueError("max_characters must be positive")

    if len(text) <= max_characters:
        return text

    omitted = len(text) - max_characters

    return f"... truncated {omitted} leading characters\n" + text[-max_characters:]


def _validate_argv(
    argv: Sequence[str],
) -> tuple[str, ...]:
    if isinstance(
        argv,
        (
            str,
            bytes,
        ),
    ):
        raise ControlledExecutionRequestError("argv must be a sequence of arguments, not a string")

    normalized: list[str] = []

    for index, argument in enumerate(argv):
        if not isinstance(
            argument,
            str,
        ):
            raise ControlledExecutionRequestError(f"argv[{index}] must be a string")

        if not argument:
            raise ControlledExecutionRequestError(f"argv[{index}] must not be empty")

        if "\x00" in argument:
            raise ControlledExecutionRequestError(f"argv[{index}] contains NUL")

        normalized.append(argument)

    if not normalized:
        raise ControlledExecutionRequestError("argv must not be empty")

    return tuple(normalized)


def _validate_workspace(
    workspace: Path,
) -> Path:
    if workspace.is_symlink():
        raise ControlledExecutionWorkspaceError("execution workspace must not be a symlink")

    try:
        resolved = workspace.resolve(strict=True)
    except FileNotFoundError as exc:
        raise ControlledExecutionWorkspaceError(
            f"execution workspace does not exist: {workspace}"
        ) from exc

    if not resolved.is_dir():
        raise ControlledExecutionWorkspaceError(
            f"execution workspace is not a directory: {resolved}"
        )

    return resolved


def _worker_path() -> Path:
    worker = Path(__file__).with_name("_controlled_execution_worker.py").resolve(strict=True)

    if not worker.is_file():
        raise ControlledExecutionLauncherError(
            f"controlled execution worker is unavailable: {worker}"
        )

    return worker


def _unshare_command(
    *,
    root: Path,
    workspace: Path,
    argv: tuple[str, ...],
) -> tuple[str, ...]:
    return (
        "unshare",
        "--user",
        "--map-root-user",
        "--mount",
        "--pid",
        "--fork",
        "--ipc",
        "--uts",
        "--net",
        sys.executable,
        str(_worker_path()),
        "--root",
        str(root),
        "--workspace",
        str(workspace),
        "--",
        *argv,
    )


def _kill_process_group(
    process: subprocess.Popen[str],
) -> None:
    try:
        os.killpg(
            process.pid,
            signal.SIGKILL,
        )
    except ProcessLookupError:
        return


def run_linux_namespace_command(
    *,
    workspace: Path,
    argv: Sequence[str],
    timeout_seconds: float = (_DEFAULT_TIMEOUT_SECONDS),
    max_output_characters: int = (_DEFAULT_MAX_OUTPUT_CHARACTERS),
) -> SandboxExecutionResult:
    """Execute one Controller-approved argv in linux_namespace_v1.

    The provided workspace is the only writable product tree intentionally
    exposed inside the chroot.

    This function does not implement Auditor command-policy approval. The caller
    must not expose it directly as a general model tool.
    """
    if timeout_seconds <= 0:
        raise ValueError("timeout_seconds must be positive")

    if max_output_characters < 1:
        raise ValueError("max_output_characters must be positive")

    normalized_argv = _validate_argv(argv)

    resolved_workspace = _validate_workspace(workspace)

    capability = probe_linux_namespace_sandbox()

    if not capability.available:
        raise ControlledExecutionSandboxUnavailable(
            capability.reason or ("linux_namespace_v1 is unavailable")
        )

    root = Path(
        tempfile.mkdtemp(
            prefix=("phase-b-sandbox-root."),
            dir=(resolved_workspace.parent),
        )
    )

    command = _unshare_command(
        root=root,
        workspace=(resolved_workspace),
        argv=(normalized_argv),
    )

    started = time.monotonic()

    process: subprocess.Popen[str] | None = None

    try:
        process = subprocess.Popen(
            command,
            cwd=(resolved_workspace.parent),
            stdin=(subprocess.DEVNULL),
            stdout=(subprocess.PIPE),
            stderr=(subprocess.PIPE),
            text=True,
            encoding="utf-8",
            errors="replace",
            start_new_session=True,
        )

        try:
            stdout, stderr = process.communicate(timeout=(timeout_seconds))

        except subprocess.TimeoutExpired:
            _kill_process_group(process)

            stdout, stderr = process.communicate()

            return SandboxExecutionResult(
                provider=("linux_namespace_v1"),
                status="timeout",
                argv=(normalized_argv),
                workspace=(resolved_workspace),
                exit_code=124,
                stdout=_truncate(
                    stdout,
                    max_characters=(max_output_characters),
                ),
                stderr=_truncate(
                    stderr,
                    max_characters=(max_output_characters),
                ),
                duration_seconds=max(
                    0.0,
                    time.monotonic() - started,
                ),
            )

        returncode = process.returncode

        if returncode == 125 and stderr.startswith("SANDBOX_SETUP_ERROR:"):
            status: SandboxExecutionStatus = "setup_error"

        elif returncode == 0:
            status = "passed"

        else:
            status = "failed"

        return SandboxExecutionResult(
            provider=("linux_namespace_v1"),
            status=status,
            argv=(normalized_argv),
            workspace=(resolved_workspace),
            exit_code=(returncode),
            stdout=_truncate(
                stdout,
                max_characters=(max_output_characters),
            ),
            stderr=_truncate(
                stderr,
                max_characters=(max_output_characters),
            ),
            duration_seconds=max(
                0.0,
                time.monotonic() - started,
            ),
        )

    except OSError as exc:
        return SandboxExecutionResult(
            provider=("linux_namespace_v1"),
            status="setup_error",
            argv=(normalized_argv),
            workspace=(resolved_workspace),
            exit_code=127,
            stdout="",
            stderr=_truncate(
                str(exc),
                max_characters=(max_output_characters),
            ),
            duration_seconds=max(
                0.0,
                time.monotonic() - started,
            ),
        )

    finally:
        if process is not None and process.poll() is None:
            _kill_process_group(process)

            process.wait()

        try:
            root.rmdir()
        except OSError:
            # A namespace mount disappears when the child exits.
            # Any unexpected residual host-visible content is deliberately not
            # recursively deleted here.
            pass
