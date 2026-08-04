"""Controller-owned mechanical policy for Task-Auditor command execution.

The Task Auditor may propose structured argv, but the proposal is
non-authoritative.

This module performs only mechanical command-policy approval. It does not:

- interpret Requirement semantics;
- decide whether a Check is useful;
- materialize an execution workspace;
- execute a command;
- persist execution provenance;
- create Evidence or Check Results.

Policy v1 deliberately exposes only executable files from the read-only system
runtime already mounted by ``linux_namespace_v1``.

Snapshot-excluded project dependency environments such as ``.venv`` and
``node_modules`` are not provisioned by this policy.
"""

from __future__ import annotations

import os
import shutil
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Literal

CommandPolicyVersion = Literal["system_runtime_v1",]

DependencyPolicy = Literal["system_runtime_only",]

COMMAND_POLICY_VERSION: CommandPolicyVersion = "system_runtime_v1"

DEPENDENCY_POLICY: DependencyPolicy = "system_runtime_only"

SANDBOX_EXECUTABLE_PATH = "/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin"

_BLOCKED_EXECUTABLES = frozenset(
    {
        "bash",
        "busybox",
        "capsh",
        "chroot",
        "cmd",
        "dash",
        "env",
        "fish",
        "mount",
        "nsenter",
        "poweroff",
        "powershell",
        "pwsh",
        "reboot",
        "setpriv",
        "sh",
        "shutdown",
        "su",
        "sudo",
        "toybox",
        "umount",
        "unshare",
        "zsh",
    }
)


class ControlledExecutionPolicyError(ValueError):
    """Candidate argv violates Controller-owned execution policy."""


@dataclass(
    frozen=True,
    slots=True,
)
class ApprovedControlledExecutionCommand:
    """Mechanically approved command identity."""

    policy_version: CommandPolicyVersion
    dependency_policy: DependencyPolicy
    requested_argv: tuple[str, ...]
    approved_argv: tuple[str, ...]
    executable_path: str


def _normalize_argv(
    argv: Sequence[str],
) -> tuple[str, ...]:
    if isinstance(
        argv,
        (
            str,
            bytes,
        ),
    ):
        raise ControlledExecutionPolicyError("argv must be a sequence of arguments, not a string")

    normalized: list[str] = []

    for index, argument in enumerate(argv):
        if not isinstance(argument, str):
            raise ControlledExecutionPolicyError(f"argv[{index}] must be a string")

        if not argument:
            raise ControlledExecutionPolicyError(f"argv[{index}] must not be empty")

        if "\x00" in argument:
            raise ControlledExecutionPolicyError(f"argv[{index}] contains NUL")

        normalized.append(argument)

    if not normalized:
        raise ControlledExecutionPolicyError("argv must not be empty")

    return tuple(normalized)


def _runtime_roots() -> tuple[Path, ...]:
    roots: list[Path] = []

    for raw_root in (
        "/usr",
        "/bin",
        "/sbin",
    ):
        root = Path(raw_root)

        if not root.exists():
            continue

        resolved = root.resolve()

        if resolved not in roots:
            roots.append(resolved)

    return tuple(roots)


def _is_under_runtime_root(
    executable: Path,
) -> bool:
    for root in _runtime_roots():
        if executable == root or root in executable.parents:
            return True

    return False


def _resolve_executable(
    executable: str,
) -> Path:
    candidate: str | None

    if "/" in executable:
        path = Path(executable)

        if not path.is_absolute():
            raise ControlledExecutionPolicyError(
                "argv[0] containing '/' must be an absolute system-runtime path"
            )

        candidate = executable
    else:
        candidate = shutil.which(
            executable,
            path=SANDBOX_EXECUTABLE_PATH,
        )

        if candidate is None:
            raise ControlledExecutionPolicyError(
                f"executable is unavailable from the sandbox system-runtime PATH: {executable}"
            )

    try:
        resolved = Path(candidate).resolve(strict=True)
    except FileNotFoundError as exc:
        raise ControlledExecutionPolicyError(f"executable does not exist: {candidate}") from exc

    if not resolved.is_file():
        raise ControlledExecutionPolicyError(f"executable is not a regular file: {resolved}")

    if not _is_under_runtime_root(resolved):
        raise ControlledExecutionPolicyError(
            f"executable is outside the read-only sandbox system runtime: {resolved}"
        )

    if not os.access(
        resolved,
        os.X_OK,
    ):
        raise ControlledExecutionPolicyError(f"executable is not executable: {resolved}")

    executable_name = resolved.name.lower()

    if executable_name in _BLOCKED_EXECUTABLES:
        raise ControlledExecutionPolicyError(
            f"executable is blocked by controlled-execution policy: {executable_name}"
        )

    return resolved


def approve_controlled_execution_argv(
    argv: Sequence[str],
) -> ApprovedControlledExecutionCommand:
    """Mechanically approve one Auditor-proposed argv.

    Policy v1:

    - accepts structured argv only;
    - resolves argv[0] through the same fixed PATH exposed in the sandbox;
    - requires the executable to live in the read-only system runtime;
    - rejects shell, environment-wrapper, namespace, mount, and privilege
      control executables;
    - does not expose workspace-local executables directly;
    - does not provision Snapshot-excluded dependency environments.

    The returned ``approved_argv`` contains the resolved absolute executable
    path so later execution provenance can distinguish requested argv from the
    exact Controller-approved argv.
    """

    requested_argv = _normalize_argv(argv)

    executable = _resolve_executable(requested_argv[0])

    approved_argv = (
        str(executable),
        *requested_argv[1:],
    )

    return ApprovedControlledExecutionCommand(
        policy_version=COMMAND_POLICY_VERSION,
        dependency_policy=DEPENDENCY_POLICY,
        requested_argv=requested_argv,
        approved_argv=approved_argv,
        executable_path=str(executable),
    )
