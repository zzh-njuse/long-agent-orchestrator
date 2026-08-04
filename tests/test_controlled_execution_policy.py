"""Tests for Controller-owned controlled-execution command policy."""

from __future__ import annotations

import os
import shutil
from pathlib import Path

import pytest

from long_agent_orchestrator.controlled_execution_policy import (
    COMMAND_POLICY_VERSION,
    DEPENDENCY_POLICY,
    SANDBOX_EXECUTABLE_PATH,
    ControlledExecutionPolicyError,
    approve_controlled_execution_argv,
)

pytestmark = pytest.mark.skipif(
    os.name != "posix",
    reason="controlled execution policy v1 targets Linux/POSIX",
)


def _require_runtime_executable(
    name: str,
) -> str:
    executable = shutil.which(
        name,
        path=SANDBOX_EXECUTABLE_PATH,
    )

    if executable is None:
        pytest.skip(f"sandbox system-runtime executable unavailable: {name}")

    return executable


def test_policy_resolves_bare_system_runtime_executable() -> None:
    _require_runtime_executable("true")

    decision = approve_controlled_execution_argv(
        (
            "true",
            "--help",
        )
    )

    assert decision.policy_version == (COMMAND_POLICY_VERSION)
    assert decision.dependency_policy == (DEPENDENCY_POLICY)
    assert decision.requested_argv == (
        "true",
        "--help",
    )
    assert Path(decision.executable_path).is_absolute()
    assert decision.approved_argv == (
        decision.executable_path,
        "--help",
    )


@pytest.mark.parametrize(
    "executable",
    (
        "sh",
        "bash",
        "env",
        "mount",
        "unshare",
    ),
)
def test_policy_rejects_blocked_runtime_executables(
    executable: str,
) -> None:
    if (
        shutil.which(
            executable,
            path=SANDBOX_EXECUTABLE_PATH,
        )
        is None
    ):
        pytest.skip(f"runtime executable unavailable: {executable}")

    with pytest.raises(
        ControlledExecutionPolicyError,
        match="blocked",
    ):
        approve_controlled_execution_argv(
            (
                executable,
                "--help",
            )
        )


def test_policy_rejects_relative_workspace_executable() -> None:
    with pytest.raises(
        ControlledExecutionPolicyError,
        match="absolute system-runtime path",
    ):
        approve_controlled_execution_argv(("./project-tool",))


def test_policy_rejects_absolute_executable_outside_runtime(
    tmp_path: Path,
) -> None:
    executable = tmp_path / "candidate-tool"

    executable.write_text(
        "#!/bin/sh\nexit 0\n",
        encoding="utf-8",
    )

    executable.chmod(0o755)

    with pytest.raises(
        ControlledExecutionPolicyError,
        match="outside the read-only sandbox system runtime",
    ):
        approve_controlled_execution_argv((str(executable),))


def test_policy_rejects_missing_bare_executable() -> None:
    with pytest.raises(
        ControlledExecutionPolicyError,
        match="unavailable",
    ):
        approve_controlled_execution_argv(("definitely-not-a-real-phase-b-command",))


@pytest.mark.parametrize(
    "argv, expected",
    (
        ((), "argv must not be empty"),
        (("",), "must not be empty"),
        (("python3\x00bad",), "contains NUL"),
    ),
)
def test_policy_rejects_invalid_argv(
    argv: tuple[str, ...],
    expected: str,
) -> None:
    with pytest.raises(
        ControlledExecutionPolicyError,
        match=expected,
    ):
        approve_controlled_execution_argv(argv)


def test_policy_rejects_string_instead_of_argv_sequence() -> None:
    with pytest.raises(
        ControlledExecutionPolicyError,
        match="sequence of arguments",
    ):
        approve_controlled_execution_argv("python3")
