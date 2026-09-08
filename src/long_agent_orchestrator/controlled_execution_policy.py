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

Policy ``environment_binding_v1`` additionally authorizes executables inside
one Controller-verified project Python environment. Snapshot-excluded
dependency surfaces such as ``node_modules`` remain outside the command
policy itself: they are provisioned as verified read-only execution
environment bindings by the controlled-execution service, never as Product
State.

Automatic dependency installation (npm/pip install and similar) is never
authorized: Phase 4 performs discover/bind/verify/execute-or-escalate only.
"""

from __future__ import annotations

import os
import shutil
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Literal

CommandPolicyVersion = Literal[
    "system_runtime_v1",
    "environment_binding_v1",
]

DependencyPolicy = Literal[
    "system_runtime_only",
    "verified_dependency_binding_v1",
]

COMMAND_POLICY_VERSION: CommandPolicyVersion = "system_runtime_v1"

ENVIRONMENT_COMMAND_POLICY_VERSION: CommandPolicyVersion = (
    "environment_binding_v1"
)

DEPENDENCY_POLICY: DependencyPolicy = "system_runtime_only"

VERIFIED_DEPENDENCY_POLICY: DependencyPolicy = (
    "verified_dependency_binding_v1"
)

SANDBOX_EXECUTABLE_PATH = "/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin"

_BLOCKED_PACKAGE_MANAGER_SUBCOMMANDS = frozenset(
    {
        "install",
        "i",
        "add",
        "ci",
        "update",
        "upgrade",
    }
)

_BLOCKED_PIP_SUBCOMMANDS = frozenset(
    {
        "install",
        "download",
    }
)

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


def normalize_workspace_argv(
    argv: Sequence[str],
    *,
    repository_path: Path,
) -> tuple[str, ...]:
    """Map host repository path arguments into the sandbox workspace.

    Controlled execution chroots the disposable Product Snapshot at
    ``/workspace``.  Auditor candidates may still name the authoritative host
    repository in a standalone argv element (most commonly ``npm --prefix``)
    or as an option value such as ``--prefix=/host/repository``.  Preserve the
    candidate text for provenance, but mechanically translate those bounded
    path forms before classification and execution.

    Deliberately do not rewrite arbitrary substrings such as inline source
    code: interpreting those strings would give the Controller semantic
    authority it does not own.
    """

    requested_argv = _normalize_argv(argv)
    repository = str(repository_path.resolve())
    repository_prefix = f"{repository}/"

    def normalize_path(value: str) -> str:
        if value == repository:
            return "/workspace"
        if value.startswith(repository_prefix):
            return f"/workspace/{value[len(repository_prefix):]}"
        return value

    normalized: list[str] = []

    for index, argument in enumerate(requested_argv):
        if index == 0:
            normalized.append(argument)
            continue

        direct = normalize_path(argument)
        if direct != argument:
            normalized.append(direct)
            continue

        if "=" in argument:
            option, value = argument.split("=", 1)
            normalized_value = normalize_path(value)
            if normalized_value != value:
                normalized.append(f"{option}={normalized_value}")
                continue

        normalized.append(argument)

    return tuple(normalized)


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


@dataclass(
    frozen=True,
    slots=True,
)
class VerifiedProjectEnvironment:
    """One Controller-verified project Python environment.

    Discovery authority belongs to the verification-environment capability
    layer; this is only the mechanically re-checked identity the command
    policy needs to authorize environment executables.

    ``interpreter_trees`` follows the base-interpreter symlink chain: a
    managed interpreter shim may link onward into the real interpreter
    tree, and every distinct tree in that chain authorizes executables.
    """

    venv_root: Path
    interpreter_trees: tuple[Path, ...]


def is_blocked_dependency_installation(
    argv: Sequence[str],
) -> bool:
    """Return True for argv that would install dependencies.

    Automatic installation introduces network access, mutable dependencies,
    supply-chain risk, and non-determinism. It is refused by controlled
    execution policy; provisioning a verification environment is a separate
    future policy decision.
    """

    if len(argv) < 2:
        return False

    executable = Path(argv[0]).name.lower()

    subcommand = argv[1].lower()

    if executable in {
        "npm",
        "yarn",
        "pnpm",
    }:
        return (
            subcommand
            in _BLOCKED_PACKAGE_MANAGER_SUBCOMMANDS
        )

    if executable in {"pip", "pip3"}:
        return subcommand in _BLOCKED_PIP_SUBCOMMANDS

    return False


def is_under_system_runtime_root(
    executable: Path,
) -> bool:
    """Return True when one resolved path is inside the system runtime."""

    for root in _runtime_roots():
        if executable == root or root in executable.parents:
            return True

    return False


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


def _finalize_executable(
    candidate: str,
    *,
    require_system_runtime: bool,
) -> Path:
    try:
        resolved = Path(candidate).resolve(strict=True)
    except FileNotFoundError as exc:
        raise ControlledExecutionPolicyError(f"executable does not exist: {candidate}") from exc

    if not resolved.is_file():
        raise ControlledExecutionPolicyError(f"executable is not a regular file: {resolved}")

    if require_system_runtime and not _is_under_runtime_root(
        resolved
    ):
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

    return _finalize_executable(
        candidate,
        require_system_runtime=True,
    )


def _resolve_verified_environment_executable(
    executable: str,
    verified_project_environment: VerifiedProjectEnvironment,
) -> Path:
    """Verify one absolute executable against a verified environment.

    The candidate must exist, be executable, and live inside the verified
    project environment root (or resolve into the verified base interpreter
    tree). A stale or fabricated capability claim cannot substitute for this
    structural re-check.

    For executables located inside the project environment root the approved
    identity is the invocation path itself, not its symlink-resolved target:
    Python environment semantics (pyvenv.cfg discovery, console-script
    shebangs) depend on the exact invocation path.
    """

    path = Path(executable)

    if not path.is_absolute():
        raise ControlledExecutionPolicyError(
            "environment executables must be absolute paths"
        )

    if ".." in path.parts:
        raise ControlledExecutionPolicyError(
            "environment executables must be canonical paths"
        )

    resolved = _finalize_executable(
        executable,
        require_system_runtime=False,
    )

    venv_root = (
        verified_project_environment.venv_root
    )

    if path == venv_root or venv_root in path.parents:
        return path

    # Venv launcher binaries may be symlinks resolving into one verified
    # base interpreter tree; the venv root and every verified tree
    # authorize the executable.
    if venv_root in resolved.parents:
        return path

    for tree in _resolved_interpreter_trees(
        verified_project_environment
    ):
        if tree == resolved or tree in resolved.parents:
            return path

    raise ControlledExecutionPolicyError(
        "executable is outside the verified project environment: "
        f"{resolved}"
    )


def _resolved_interpreter_trees(
    verified_project_environment: VerifiedProjectEnvironment,
) -> tuple[Path, ...]:
    """Resolve literal chain trees for structural membership checks."""

    resolved: list[Path] = []

    for tree in (
        verified_project_environment
        .interpreter_trees
    ):
        try:
            candidate = tree.resolve(strict=True)
        except FileNotFoundError:
            continue

        if candidate not in resolved:
            resolved.append(candidate)

    return tuple(resolved)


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

    Automatic dependency installation argv is always rejected.

    The returned ``approved_argv`` contains the resolved absolute executable
    path so later execution provenance can distinguish requested argv from the
    exact Controller-approved argv.
    """

    requested_argv = _normalize_argv(argv)

    if is_blocked_dependency_installation(
        requested_argv
    ):
        raise ControlledExecutionPolicyError(
            "automatic dependency installation is not permitted by "
            "controlled execution policy: "
            f"{requested_argv[0]} {requested_argv[1]}"
        )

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


def approve_environment_controlled_execution_argv(
    argv: Sequence[str],
    verified_project_environment: (
        VerifiedProjectEnvironment
    ),
) -> ApprovedControlledExecutionCommand:
    """Approve one argv under ``environment_binding_v1`` policy.

    This entry point authorizes absolute executables inside one
    Controller-verified project Python environment (or the read-only system
    runtime). Approval never trusts model claims or stale capability
    checkpoints: the executable identity is structurally re-checked against
    the filesystem at approval time.

    Automatic dependency installation argv is always rejected.
    """

    requested_argv = _normalize_argv(argv)

    if is_blocked_dependency_installation(
        requested_argv
    ):
        raise ControlledExecutionPolicyError(
            "automatic dependency installation is not permitted by "
            "controlled execution policy: "
            f"{requested_argv[0]} {requested_argv[1]}"
        )

    executable_argument = requested_argv[0]

    if "/" not in executable_argument:
        raise ControlledExecutionPolicyError(
            "environment approval requires an absolute executable path"
        )

    venv_root = (
        verified_project_environment.venv_root
    )

    candidate_path = Path(executable_argument)

    if (
        candidate_path.is_absolute()
        and ".." not in candidate_path.parts
        and (
            candidate_path == venv_root
            or venv_root in candidate_path.parents
            or _resolves_into_verified_environment(
                candidate_path,
                verified_project_environment,
            )
        )
    ):
        executable = (
            _resolve_verified_environment_executable(
                executable_argument,
                verified_project_environment,
            )
        )

        policy_version: CommandPolicyVersion = (
            ENVIRONMENT_COMMAND_POLICY_VERSION
        )

        dependency_policy: DependencyPolicy = (
            VERIFIED_DEPENDENCY_POLICY
        )
    elif _is_system_runtime_path_argument(
        executable_argument
    ):
        executable = _resolve_executable(
            executable_argument
        )

        policy_version = COMMAND_POLICY_VERSION
        dependency_policy = DEPENDENCY_POLICY
    else:
        raise ControlledExecutionPolicyError(
            "executable is neither inside the verified project "
            "environment nor the read-only system runtime: "
            f"{executable_argument}"
        )

    approved_argv = (
        str(executable),
        *requested_argv[1:],
    )

    return ApprovedControlledExecutionCommand(
        policy_version=policy_version,
        dependency_policy=dependency_policy,
        requested_argv=requested_argv,
        approved_argv=approved_argv,
        executable_path=str(executable),
    )


def _resolves_into_verified_environment(
    candidate: Path,
    verified_project_environment: VerifiedProjectEnvironment,
) -> bool:
    """Structural membership check for symlinked environment launchers."""

    try:
        resolved = candidate.resolve(strict=True)
    except FileNotFoundError:
        return False

    venv_root = (
        verified_project_environment.venv_root
    )

    if (
        venv_root == resolved
        or venv_root in resolved.parents
    ):
        return True

    return any(
        tree == resolved or tree in resolved.parents
        for tree in _resolved_interpreter_trees(
            verified_project_environment
        )
    )


def _is_system_runtime_path_argument(
    executable: str,
) -> bool:
    """Best-effort structural check before environment fallback routing.

    Absolute paths that can be resolved inside the system runtime keep the
    original ``system_runtime_v1`` approval path even when an environment
    binding is available.
    """

    try:
        resolved = Path(executable).resolve(strict=True)
    except FileNotFoundError:
        return False

    return _is_under_runtime_root(resolved)
