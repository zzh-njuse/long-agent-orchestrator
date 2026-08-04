"""Controlled-execution sandbox capability boundary.

Task-Auditor controlled execution must fail closed unless the Controller can
establish a process-isolation provider.

This module only probes the first provider:

    linux_namespace_v1

It does not execute Auditor-proposed commands.

The provider requires Linux user and mount namespaces plus the namespace
classes intended for the eventual sandbox. It also verifies that mount
propagation can be made private inside the new namespace.

A failed probe MUST NOT cause fallback to ordinary host subprocess execution.
"""

from __future__ import annotations

import platform
import shutil
import subprocess
from dataclasses import dataclass
from typing import Literal

SandboxProviderName = Literal["linux_namespace_v1"]

_PROVIDER_NAME: SandboxProviderName = "linux_namespace_v1"

_REQUIRED_TOOLS = (
    "unshare",
    "mount",
    "chroot",
)

_FULL_NAMESPACE_ARGUMENTS = (
    "unshare",
    "--user",
    "--map-root-user",
    "--mount",
    "--pid",
    "--fork",
    "--ipc",
    "--uts",
    "--net",
)


@dataclass(
    frozen=True,
    slots=True,
)
class LinuxNamespaceSandboxCapability:
    """Controller-observed capability of the Linux namespace provider."""

    provider: SandboxProviderName
    available: bool
    system: str
    required_tools: tuple[str, ...]
    missing_tools: tuple[str, ...]
    user_namespace: bool
    full_namespace: bool
    private_mounts: bool
    reason: str | None


@dataclass(
    frozen=True,
    slots=True,
)
class _ProbeResult:
    success: bool
    returncode: int | None
    stderr: str


def _run_probe(
    arguments: tuple[str, ...],
    *,
    timeout_seconds: float,
) -> _ProbeResult:
    try:
        completed = subprocess.run(
            arguments,
            check=False,
            capture_output=True,
            stdin=subprocess.DEVNULL,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=timeout_seconds,
        )
    except (
        OSError,
        subprocess.TimeoutExpired,
    ) as exc:
        return _ProbeResult(
            success=False,
            returncode=None,
            stderr=str(exc),
        )

    return _ProbeResult(
        success=(completed.returncode == 0),
        returncode=(completed.returncode),
        stderr=(completed.stderr.strip()),
    )


def _unavailable(
    *,
    system: str,
    missing_tools: tuple[str, ...] = (),
    user_namespace: bool = False,
    full_namespace: bool = False,
    private_mounts: bool = False,
    reason: str,
) -> LinuxNamespaceSandboxCapability:
    return LinuxNamespaceSandboxCapability(
        provider=_PROVIDER_NAME,
        available=False,
        system=system,
        required_tools=(_REQUIRED_TOOLS),
        missing_tools=(missing_tools),
        user_namespace=(user_namespace),
        full_namespace=(full_namespace),
        private_mounts=(private_mounts),
        reason=reason,
    )


def probe_linux_namespace_sandbox(
    *,
    timeout_seconds: float = 5.0,
) -> LinuxNamespaceSandboxCapability:
    """Probe whether linux_namespace_v1 can be considered available.

    This is only an environment capability check.

    Successful probing does not authorize execution. The later provider must
    still build the exact filesystem root, mount policy, environment policy,
    timeout handling, and immutable execution provenance.
    """
    if timeout_seconds <= 0:
        raise ValueError("timeout_seconds must be positive")

    system = platform.system()

    if system != "Linux":
        return _unavailable(
            system=system,
            reason=("linux_namespace_v1 requires Linux"),
        )

    missing = tuple(tool for tool in _REQUIRED_TOOLS if shutil.which(tool) is None)

    if missing:
        return _unavailable(
            system=system,
            missing_tools=missing,
            reason=("required sandbox tools are unavailable: " + ", ".join(missing)),
        )

    user_probe = _run_probe(
        (
            "unshare",
            "--user",
            "--map-root-user",
            "true",
        ),
        timeout_seconds=(timeout_seconds),
    )

    if not user_probe.success:
        return _unavailable(
            system=system,
            reason=(
                "unprivileged user namespace "
                "probe failed" + (f": {user_probe.stderr}" if user_probe.stderr else "")
            ),
        )

    full_probe = _run_probe(
        (
            *_FULL_NAMESPACE_ARGUMENTS,
            "true",
        ),
        timeout_seconds=(timeout_seconds),
    )

    if not full_probe.success:
        return _unavailable(
            system=system,
            user_namespace=True,
            reason=(
                "full namespace isolation "
                "probe failed" + (f": {full_probe.stderr}" if full_probe.stderr else "")
            ),
        )

    mount_probe = _run_probe(
        (
            *_FULL_NAMESPACE_ARGUMENTS,
            "mount",
            "--make-rprivate",
            "/",
        ),
        timeout_seconds=(timeout_seconds),
    )

    if not mount_probe.success:
        return _unavailable(
            system=system,
            user_namespace=True,
            full_namespace=True,
            reason=(
                "private mount propagation "
                "probe failed" + (f": {mount_probe.stderr}" if mount_probe.stderr else "")
            ),
        )

    return LinuxNamespaceSandboxCapability(
        provider=_PROVIDER_NAME,
        available=True,
        system=system,
        required_tools=(_REQUIRED_TOOLS),
        missing_tools=(),
        user_namespace=True,
        full_namespace=True,
        private_mounts=True,
        reason=None,
    )
