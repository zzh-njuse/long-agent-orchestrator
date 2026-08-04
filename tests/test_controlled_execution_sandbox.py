"""Tests for the controlled-execution sandbox capability boundary."""

from __future__ import annotations

import pytest

import long_agent_orchestrator.controlled_execution_sandbox as sandbox_module
from long_agent_orchestrator.controlled_execution_sandbox import (
    LinuxNamespaceSandboxCapability,
    probe_linux_namespace_sandbox,
)


def _all_tools(
    _: str,
) -> str:
    return "/usr/bin/tool"


def test_non_linux_fails_closed(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(
        sandbox_module.platform,
        "system",
        lambda: "Windows",
    )

    capability = probe_linux_namespace_sandbox()

    assert capability.available is False
    assert capability.system == "Windows"
    assert capability.reason == "linux_namespace_v1 requires Linux"


def test_missing_required_tool_fails_closed(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(
        sandbox_module.platform,
        "system",
        lambda: "Linux",
    )

    def which(
        tool: str,
    ) -> str | None:
        if tool == "chroot":
            return None

        return f"/usr/bin/{tool}"

    monkeypatch.setattr(
        sandbox_module.shutil,
        "which",
        which,
    )

    capability = probe_linux_namespace_sandbox()

    assert capability.available is False
    assert capability.missing_tools == ("chroot",)


def test_user_namespace_failure_fails_closed(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(
        sandbox_module.platform,
        "system",
        lambda: "Linux",
    )

    monkeypatch.setattr(
        sandbox_module.shutil,
        "which",
        _all_tools,
    )

    monkeypatch.setattr(
        sandbox_module,
        "_run_probe",
        lambda *args, **kwargs: sandbox_module._ProbeResult(
            success=False,
            returncode=1,
            stderr="operation not permitted",
        ),
    )

    capability = probe_linux_namespace_sandbox()

    assert capability.available is False
    assert capability.user_namespace is False
    assert "user namespace" in (capability.reason or "")


def test_full_namespace_failure_is_distinct(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(
        sandbox_module.platform,
        "system",
        lambda: "Linux",
    )

    monkeypatch.setattr(
        sandbox_module.shutil,
        "which",
        _all_tools,
    )

    calls = 0

    def probe(
        *args: object,
        **kwargs: object,
    ) -> sandbox_module._ProbeResult:
        nonlocal calls
        calls += 1

        return sandbox_module._ProbeResult(
            success=(calls == 1),
            returncode=(0 if calls == 1 else 1),
            stderr=("" if calls == 1 else "namespace unavailable"),
        )

    monkeypatch.setattr(
        sandbox_module,
        "_run_probe",
        probe,
    )

    capability = probe_linux_namespace_sandbox()

    assert capability.available is False
    assert capability.user_namespace is True
    assert capability.full_namespace is False
    assert "full namespace" in (capability.reason or "")


def test_private_mount_failure_is_distinct(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(
        sandbox_module.platform,
        "system",
        lambda: "Linux",
    )

    monkeypatch.setattr(
        sandbox_module.shutil,
        "which",
        _all_tools,
    )

    calls = 0

    def probe(
        *args: object,
        **kwargs: object,
    ) -> sandbox_module._ProbeResult:
        nonlocal calls
        calls += 1

        return sandbox_module._ProbeResult(
            success=(calls < 3),
            returncode=(0 if calls < 3 else 1),
            stderr=("" if calls < 3 else "mount denied"),
        )

    monkeypatch.setattr(
        sandbox_module,
        "_run_probe",
        probe,
    )

    capability = probe_linux_namespace_sandbox()

    assert capability.available is False
    assert capability.user_namespace is True
    assert capability.full_namespace is True
    assert capability.private_mounts is False
    assert "mount" in (capability.reason or "")


def test_success_requires_all_namespace_probes(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(
        sandbox_module.platform,
        "system",
        lambda: "Linux",
    )

    monkeypatch.setattr(
        sandbox_module.shutil,
        "which",
        _all_tools,
    )

    observed: list[tuple[str, ...]] = []

    def probe(
        arguments: tuple[str, ...],
        *,
        timeout_seconds: float,
    ) -> sandbox_module._ProbeResult:
        assert timeout_seconds == 5.0

        observed.append(arguments)

        return sandbox_module._ProbeResult(
            success=True,
            returncode=0,
            stderr="",
        )

    monkeypatch.setattr(
        sandbox_module,
        "_run_probe",
        probe,
    )

    capability = probe_linux_namespace_sandbox()

    assert isinstance(
        capability,
        LinuxNamespaceSandboxCapability,
    )
    assert capability.available is True
    assert capability.provider == ("linux_namespace_v1")
    assert capability.user_namespace is True
    assert capability.full_namespace is True
    assert capability.private_mounts is True
    assert capability.reason is None

    assert len(observed) == 3

    assert observed[0] == (
        "unshare",
        "--user",
        "--map-root-user",
        "true",
    )

    assert "--mount" in observed[1]
    assert "--pid" in observed[1]
    assert "--ipc" in observed[1]
    assert "--uts" in observed[1]
    assert "--net" in observed[1]

    assert observed[2][-3:] == (
        "mount",
        "--make-rprivate",
        "/",
    )


def test_timeout_must_be_positive() -> None:
    with pytest.raises(
        ValueError,
        match="positive",
    ):
        probe_linux_namespace_sandbox(
            timeout_seconds=0,
        )
