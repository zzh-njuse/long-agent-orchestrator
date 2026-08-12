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
from long_agent_orchestrator.timeouts import (
    CONTROLLED_EXECUTION_TIMEOUT_SECONDS,
)

SandboxExecutionStatus = Literal[
    "passed",
    "failed",
    "timeout",
    "setup_error",
]

_DEFAULT_TIMEOUT_SECONDS = CONTROLLED_EXECUTION_TIMEOUT_SECONDS
_DEFAULT_MAX_OUTPUT_CHARACTERS = 30_000


class ControlledExecutionLauncherError(RuntimeError):
    """Base controlled-execution launcher error."""


class ControlledExecutionSandboxUnavailable(ControlledExecutionLauncherError):
    """The required process-isolation provider is unavailable."""


class ControlledExecutionWorkspaceError(ControlledExecutionLauncherError):
    """The supplied disposable workspace is invalid."""


class ControlledExecutionRequestError(ControlledExecutionLauncherError):
    """The Controller-approved argv is structurally invalid."""


class ControlledExecutionBindMountError(ControlledExecutionLauncherError):
    """A verified read-only environment binding is structurally invalid."""


@dataclass(
    frozen=True,
    slots=True,
)
class SandboxReadOnlyBindMount:
    """One Controller-verified read-only sandbox bind mount.

    The source is a host directory verified by the verification-environment
    capability layer. The target is the absolute sandbox path where it is
    exposed read-only. Bindings are verification-environment state, never
    Product State.
    """

    source: Path
    target: str


@dataclass(
    frozen=True,
    slots=True,
)
class SandboxCopyOnWriteBindMount:
    """One immutable host dependency exposed through sandbox-local COW.

    The host source remains immutable. Writes are confined to an ephemeral
    sandbox-local overlay or disposable workspace copy.
    """

    source: Path
    target: str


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


def _validate_read_only_binds(
    read_only_binds: Sequence[SandboxReadOnlyBindMount],
) -> tuple[
    tuple[
        str,
        str,
    ],
    ...,
]:
    validated: list[
        tuple[
            str,
            str,
        ]
    ] = []

    targets: set[str] = set()

    for bind in read_only_binds:
        # Sources verified by the capability layer may legitimately be
        # directory symlinks (managed interpreter shims, linked
        # dependency caches). The mount always uses the resolved target,
        # so no path can escape the verified identity.
        try:
            resolved = bind.source.resolve(strict=True)
        except FileNotFoundError as exc:
            raise ControlledExecutionBindMountError(
                "read-only bind source does not exist: "
                f"{bind.source}"
            ) from exc

        if not resolved.is_dir():
            raise ControlledExecutionBindMountError(
                "read-only bind source is not a directory: "
                f"{resolved}"
            )

        target = bind.target

        if not target.startswith("/"):
            raise ControlledExecutionBindMountError(
                f"read-only bind target must be absolute: {target}"
            )

        parts = target.split("/")

        if "" in parts[1:] or ".." in parts:
            raise ControlledExecutionBindMountError(
                f"read-only bind target is not canonical: {target}"
            )

        if target == "/":
            raise ControlledExecutionBindMountError(
                "read-only bind target must not be the sandbox root"
            )

        if target in targets:
            raise ControlledExecutionBindMountError(
                f"duplicate read-only bind target: {target}"
            )

        targets.add(target)

        validated.append(
            (
                str(resolved),
                target,
            )
        )

    return tuple(validated)


def _unshare_command(
    *,
    root: Path,
    workspace: Path,
    argv: tuple[str, ...],
    read_only_binds: tuple[
        tuple[
            str,
            str,
        ],
        ...,
    ],
    copy_on_write_binds: tuple[
        tuple[
            str,
            str,
        ],
        ...,
    ],
) -> tuple[str, ...]:
    binding_arguments: list[str] = []

    for source, target in read_only_binds:
        binding_arguments.extend(
            (
                "--bind-ro",
                f"{source}:{target}",
            )
        )

    for source, target in copy_on_write_binds:
        binding_arguments.extend(
            (
                "--bind-cow",
                f"{source}:{target}",
            )
        )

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
        *binding_arguments,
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
    read_only_binds: Sequence[SandboxReadOnlyBindMount] = (),
    copy_on_write_binds: Sequence[SandboxCopyOnWriteBindMount] = (),
) -> SandboxExecutionResult:
    """Execute one Controller-approved argv in linux_namespace_v1.

    The provided workspace is the only writable product tree intentionally
    exposed inside the chroot. Controller-verified dependency surfaces may
    additionally be exposed either read-only or through a sandbox-local
    ephemeral writable layer. Host dependency sources remain immutable and
    dependency state is never part of Product State.

    This function does not implement Auditor command-policy approval. The caller
    must not expose it directly as a general model tool.
    """
    if timeout_seconds <= 0:
        raise ValueError("timeout_seconds must be positive")

    if max_output_characters < 1:
        raise ValueError("max_output_characters must be positive")

    normalized_argv = _validate_argv(argv)

    resolved_workspace = _validate_workspace(workspace)

    validated_binds = _validate_read_only_binds(
        read_only_binds
    )

    validated_copy_on_write_binds = (
        _validate_read_only_binds(
            tuple(
                SandboxReadOnlyBindMount(
                    source=bind.source,
                    target=bind.target,
                )
                for bind in copy_on_write_binds
            )
        )
    )

    read_only_targets = {
        target
        for _source, target in validated_binds
    }
    copy_on_write_targets = {
        target
        for _source, target in validated_copy_on_write_binds
    }

    overlapping_targets = (
        read_only_targets
        & copy_on_write_targets
    )

    if overlapping_targets:
        raise ControlledExecutionBindMountError(
            "sandbox bind target cannot be both "
            "read-only and copy-on-write: "
            + ", ".join(sorted(overlapping_targets))
        )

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
        read_only_binds=(validated_binds),
        copy_on_write_binds=(
            validated_copy_on_write_binds
        ),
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

        if returncode == 125 and stderr.startswith(
            "SANDBOX_ENVIRONMENT_UNAVAILABLE:"
        ):
            detail = stderr.removeprefix(
                "SANDBOX_ENVIRONMENT_UNAVAILABLE:"
            ).strip()

            raise ControlledExecutionSandboxUnavailable(
                detail
                or "controlled execution environment unavailable"
            )

        if returncode == 125 and stderr.startswith(
            "SANDBOX_SETUP_ERROR:"
        ):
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
