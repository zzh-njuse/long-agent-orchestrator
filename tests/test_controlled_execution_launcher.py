"""Tests for linux_namespace_v1 controlled execution."""

from __future__ import annotations

import os
from pathlib import Path

import pytest

import long_agent_orchestrator.controlled_execution_launcher as launcher_module
from long_agent_orchestrator.controlled_execution_launcher import (
    ControlledExecutionRequestError,
    ControlledExecutionSandboxUnavailable,
    ControlledExecutionWorkspaceError,
    run_linux_namespace_command,
)
from long_agent_orchestrator.controlled_execution_sandbox import (
    LinuxNamespaceSandboxCapability,
    probe_linux_namespace_sandbox,
)


def _available_capability() -> LinuxNamespaceSandboxCapability:
    return LinuxNamespaceSandboxCapability(
        provider="linux_namespace_v1",
        available=True,
        system="Linux",
        required_tools=(
            "unshare",
            "mount",
            "chroot",
        ),
        missing_tools=(),
        user_namespace=True,
        full_namespace=True,
        private_mounts=True,
        reason=None,
    )


def test_empty_argv_is_rejected(
    tmp_path: Path,
) -> None:
    workspace = tmp_path / "workspace"
    workspace.mkdir()

    with pytest.raises(
        ControlledExecutionRequestError,
        match="must not be empty",
    ):
        run_linux_namespace_command(
            workspace=workspace,
            argv=(),
        )


def test_string_argv_is_rejected(
    tmp_path: Path,
) -> None:
    workspace = tmp_path / "workspace"
    workspace.mkdir()

    with pytest.raises(
        ControlledExecutionRequestError,
        match="not a string",
    ):
        run_linux_namespace_command(
            workspace=workspace,
            argv="python3",
        )


def test_symlink_workspace_is_rejected(
    tmp_path: Path,
) -> None:
    real = tmp_path / "real"
    real.mkdir()

    workspace = tmp_path / "workspace"
    workspace.symlink_to(
        real,
        target_is_directory=True,
    )

    with pytest.raises(
        ControlledExecutionWorkspaceError,
        match="symlink",
    ):
        run_linux_namespace_command(
            workspace=workspace,
            argv=(
                "/usr/bin/python3",
                "-V",
            ),
        )


def test_unavailable_provider_fails_closed(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    workspace = tmp_path / "workspace"
    workspace.mkdir()

    unavailable = LinuxNamespaceSandboxCapability(
        provider=("linux_namespace_v1"),
        available=False,
        system="Linux",
        required_tools=(
            "unshare",
            "mount",
            "chroot",
        ),
        missing_tools=(),
        user_namespace=False,
        full_namespace=False,
        private_mounts=False,
        reason=("namespace unavailable"),
    )

    monkeypatch.setattr(
        launcher_module,
        "probe_linux_namespace_sandbox",
        lambda: unavailable,
    )

    with pytest.raises(
        ControlledExecutionSandboxUnavailable,
        match="namespace unavailable",
    ):
        run_linux_namespace_command(
            workspace=workspace,
            argv=(
                "/usr/bin/python3",
                "-V",
            ),
        )


def _require_live_provider() -> None:
    capability = probe_linux_namespace_sandbox()

    if not capability.available:
        pytest.skip(capability.reason or ("linux namespace sandbox unavailable"))


@pytest.mark.skipif(
    os.name != "posix",
    reason=("linux namespace sandbox requires POSIX"),
)
def test_live_sandbox_supports_isolated_localhost_round_trip(
    tmp_path: Path,
) -> None:
    _require_live_provider()

    workspace = tmp_path / "workspace"
    workspace.mkdir()

    code = """
import socket

addresses = socket.getaddrinfo(
    "localhost",
    0,
    family=socket.AF_INET,
    type=socket.SOCK_STREAM,
)
assert any(address[4][0] == "127.0.0.1" for address in addresses)

server = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
server.bind(("127.0.0.1", 0))
server.listen(1)
port = server.getsockname()[1]

client = socket.create_connection(("localhost", port), timeout=2)
peer, _ = server.accept()
client.sendall(b"request")
assert peer.recv(7) == b"request"
peer.sendall(b"response")
assert client.recv(8) == b"response"
peer.close()
client.close()
server.close()
print("localhost_round_trip=True")
"""

    result = run_linux_namespace_command(
        workspace=workspace,
        argv=(
            "/usr/bin/python3",
            "-c",
            code,
        ),
    )

    assert result.status == "passed"
    assert result.exit_code == 0
    assert "localhost_round_trip=True" in result.stdout


@pytest.mark.skipif(
    os.name != "posix",
    reason=("linux namespace sandbox requires POSIX"),
)
def test_live_sandbox_has_expected_isolation(
    tmp_path: Path,
) -> None:
    _require_live_provider()

    workspace = tmp_path / "workspace"
    workspace.mkdir()

    secret = tmp_path / "host-secret.txt"
    secret.write_text(
        "HOST ONLY\n",
        encoding="utf-8",
    )

    host_net_namespace = os.readlink("/proc/self/ns/net")

    code = """
import errno
import os
import sys

secret = sys.argv[1]
host_net = sys.argv[2]

print("cwd=" + os.getcwd())
print(
    "secret_visible="
    + str(os.path.exists(secret))
)

current_net = os.readlink(
    "/proc/self/ns/net"
)

print(
    "network_changed="
    + str(current_net != host_net)
)

with open(
    "generated.txt",
    "w",
    encoding="utf-8",
) as handle:
    handle.write("sandbox\\n")

try:
    with open(
        "/usr/audit-write-probe",
        "w",
        encoding="utf-8",
    ) as handle:
        handle.write("bad\\n")
except OSError as exc:
    print(
        "usr_read_only="
        + str(
            exc.errno
            in {
                errno.EROFS,
                errno.EACCES,
                errno.EPERM,
            }
        )
    )
else:
    print("usr_read_only=False")
"""

    result = run_linux_namespace_command(
        workspace=workspace,
        argv=(
            "/usr/bin/python3",
            "-c",
            code,
            str(secret),
            host_net_namespace,
        ),
    )

    assert result.status == "passed"
    assert result.exit_code == 0

    assert "cwd=/workspace" in (result.stdout)

    assert "secret_visible=False" in result.stdout

    assert "network_changed=True" in result.stdout

    assert "usr_read_only=True" in result.stdout

    assert (workspace / "generated.txt").read_text(encoding="utf-8") == "sandbox\n"

    assert secret.read_text(encoding="utf-8") == "HOST ONLY\n"

    assert not Path("/usr/audit-write-probe").exists()


@pytest.mark.skipif(
    os.name != "posix",
    reason=("linux namespace sandbox requires POSIX"),
)
def test_live_sandbox_drops_candidate_privileges(
    tmp_path: Path,
) -> None:
    _require_live_provider()

    workspace = tmp_path / "workspace"
    workspace.mkdir()

    code = """
import pathlib
import subprocess

status_lines = {}

for line in pathlib.Path(
    "/proc/self/status"
).read_text(
    encoding="utf-8"
).splitlines():
    if ":" not in line:
        continue

    name, value = line.split(
        ":",
        1,
    )

    status_lines[name] = value.strip()

for name in (
    "CapInh",
    "CapPrm",
    "CapEff",
    "CapBnd",
    "CapAmb",
    "NoNewPrivs",
):
    print(
        name
        + "="
        + status_lines[name]
    )

target = pathlib.Path(
    "/tmp/mount-probe"
)
target.mkdir()

mount_result = subprocess.run(
    [
        "/usr/bin/mount",
        "-t",
        "tmpfs",
        "tmpfs",
        str(target),
    ],
    check=False,
    capture_output=True,
    text=True,
)

print(
    "mount_failed="
    + str(
        mount_result.returncode != 0
    )
)
"""

    result = run_linux_namespace_command(
        workspace=workspace,
        argv=(
            "/usr/bin/python3",
            "-c",
            code,
        ),
    )

    assert result.status == "passed"
    assert result.exit_code == 0

    for name in (
        "CapInh",
        "CapPrm",
        "CapEff",
        "CapBnd",
        "CapAmb",
    ):
        assert f"{name}=0000000000000000" in result.stdout

    assert "NoNewPrivs=1" in result.stdout
    assert "mount_failed=True" in result.stdout


@pytest.mark.skipif(
    os.name != "posix",
    reason=("linux namespace sandbox requires POSIX"),
)
def test_live_sandbox_reports_command_failure(
    tmp_path: Path,
) -> None:
    _require_live_provider()

    workspace = tmp_path / "workspace"
    workspace.mkdir()

    result = run_linux_namespace_command(
        workspace=workspace,
        argv=(
            "/usr/bin/python3",
            "-c",
            ("import sys; print('expected failure'); sys.exit(7)"),
        ),
    )

    assert result.status == "failed"
    assert result.exit_code == 7
    assert "expected failure" in result.stdout


@pytest.mark.skipif(
    os.name != "posix",
    reason=("linux namespace sandbox requires POSIX"),
)
def test_live_sandbox_timeout_kills_command_group(
    tmp_path: Path,
) -> None:
    _require_live_provider()

    workspace = tmp_path / "workspace"
    workspace.mkdir()

    result = run_linux_namespace_command(
        workspace=workspace,
        argv=(
            "/usr/bin/python3",
            "-c",
            ("import time; time.sleep(30)"),
        ),
        timeout_seconds=0.3,
    )

    assert result.status == "timeout"
    assert result.exit_code == 124
