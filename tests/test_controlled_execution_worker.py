from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace

import pytest

import long_agent_orchestrator._controlled_execution_worker as worker
import long_agent_orchestrator.controlled_execution_launcher as launcher
from long_agent_orchestrator.controlled_execution_launcher import (
    ControlledExecutionSandboxUnavailable,
)


def test_cow_binding_falls_back_to_disposable_copy(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    root = tmp_path / "root"
    root.mkdir()

    source = tmp_path / "node_modules"
    package = source / "example"
    package.mkdir(parents=True)
    (package / "index.js").write_text(
        "module.exports = 42;\n",
        encoding="utf-8",
    )

    def fail_overlay(*_args: str) -> None:
        raise RuntimeError("overlay unavailable")

    monkeypatch.setattr(worker, "_mount", fail_overlay)

    worker._mount_copy_on_write_bindings(
        root,
        [
            (
                str(source),
                "/workspace/node_modules",
            )
        ],
    )

    sandbox_surface = (
        root / "workspace" / "node_modules"
    )

    assert (
        sandbox_surface / "example" / "index.js"
    ).read_text(encoding="utf-8") == (
        "module.exports = 42;\n"
    )

    (sandbox_surface / ".vite").mkdir()
    (
        sandbox_surface
        / ".vite"
        / "cache.marker"
    ).write_text(
        "sandbox-only\n",
        encoding="utf-8",
    )

    assert not (source / ".vite").exists()


def test_cow_binding_fails_closed_when_overlay_and_copy_fail(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    root = tmp_path / "root"
    root.mkdir()

    source = tmp_path / "node_modules"
    source.mkdir()

    monkeypatch.setattr(
        worker,
        "_mount",
        lambda *_args: (_ for _ in ()).throw(
            RuntimeError("overlay unavailable")
        ),
    )

    monkeypatch.setattr(
        worker.shutil,
        "copytree",
        lambda *_args, **_kwargs: (
            (_ for _ in ()).throw(
                OSError("copy unavailable")
            )
        ),
    )

    with pytest.raises(
        worker._SandboxEnvironmentUnavailable,
        match="writable dependency preparation failed",
    ):
        worker._mount_copy_on_write_bindings(
            root,
            [
                (
                    str(source),
                    "/workspace/node_modules",
                )
            ],
        )


def test_worker_setup_error_becomes_sandbox_unavailable(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    workspace = tmp_path / "workspace"
    workspace.mkdir()

    monkeypatch.setattr(
        launcher,
        "probe_linux_namespace_sandbox",
        lambda: SimpleNamespace(
            available=True,
            reason=None,
        ),
    )

    class FakeProcess:
        pid = 12345
        returncode = 125

        def communicate(
            self,
            timeout: float | None = None,
        ) -> tuple[str, str]:
            del timeout
            return (
                "",
                "SANDBOX_ENVIRONMENT_UNAVAILABLE: "
                "writable dependency preparation failed\n",
            )

        def poll(self) -> int:
            return self.returncode

        def wait(self) -> int:
            return self.returncode

    monkeypatch.setattr(
        launcher.subprocess,
        "Popen",
        lambda *_args, **_kwargs: FakeProcess(),
    )

    with pytest.raises(
        ControlledExecutionSandboxUnavailable,
        match="writable dependency preparation failed",
    ):
        launcher.run_linux_namespace_command(
            workspace=workspace,
            argv=(
                "/usr/bin/python3",
                "-V",
            ),
        )


def test_generic_worker_setup_error_remains_setup_error(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    workspace = tmp_path / "workspace"
    workspace.mkdir()

    monkeypatch.setattr(
        launcher,
        "probe_linux_namespace_sandbox",
        lambda: SimpleNamespace(
            available=True,
            reason=None,
        ),
    )

    class FakeProcess:
        pid = 12345
        returncode = 125

        def communicate(
            self,
            timeout: float | None = None,
        ) -> tuple[str, str]:
            del timeout
            return (
                "",
                "SANDBOX_SETUP_ERROR: RuntimeError: ordinary setup failure\n",
            )

        def poll(self) -> int:
            return self.returncode

        def wait(self) -> int:
            return self.returncode

    monkeypatch.setattr(
        launcher.subprocess,
        "Popen",
        lambda *_args, **_kwargs: FakeProcess(),
    )

    result = launcher.run_linux_namespace_command(
        workspace=workspace,
        argv=(
            "/usr/bin/python3",
            "-V",
        ),
    )

    assert result.status == "setup_error"
    assert result.exit_code == 125


def test_runtime_configuration_writes_localhost_only_name_service(
    tmp_path: Path,
) -> None:
    root = tmp_path / "root"

    worker._copy_runtime_configuration(root)
    worker._write_sandbox_name_service_configuration(root)

    assert (root / "etc" / "hosts").read_text(encoding="utf-8") == (
        "127.0.0.1 localhost\n"
        "::1 localhost ip6-localhost ip6-loopback\n"
    )
    assert (root / "etc" / "nsswitch.conf").read_text(
        encoding="utf-8"
    ) == "hosts: files\n"
    assert not (root / "etc" / "resolv.conf").exists()
