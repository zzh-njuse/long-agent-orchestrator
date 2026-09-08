"""Tests for Controller-owned verification environment capability discovery.

Covers Phase 4 TEST 1-5, TEST 8-10, TEST 12 (capability layer), TEST 15,
and TEST 19 (capability semantics portion).
"""

from __future__ import annotations

import json
import os
import stat
from pathlib import Path

import pytest

import long_agent_orchestrator.verification_environment_capabilities as capabilities
from long_agent_orchestrator.controlled_execution_policy import (
    ControlledExecutionPolicyError,
    VerifiedProjectEnvironment,
    approve_controlled_execution_argv,
    approve_environment_controlled_execution_argv,
    is_blocked_dependency_installation,
)
from long_agent_orchestrator.verification_environment_capabilities import (
    VerificationEnvironmentUnavailableClassification,
    VerificationEnvironmentUnavailableError,
    classify_execution_environment,
    discover_verification_environment,
    load_verification_environment_snapshot,
    persist_verification_environment_snapshot,
    render_verification_environment_capabilities,
    structural_directory_digest,
    verified_project_environment_for,
)

_ENV_CLASSIFICATIONS = frozenset(
    {
        "executable_unavailable",
        "project_dependency_unavailable",
        "browser_unavailable",
        "execution_policy_unavailable",
        "workspace_preparation_failed",
    }
)


def _make_executable(path: Path) -> None:
    path.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
    path.chmod(path.stat().st_mode | stat.S_IEXEC)


def _fake_sandbox_path(
    monkeypatch: pytest.MonkeyPatch,
    directory: Path,
) -> None:
    """Point capability PATH resolution at one mechanical directory."""

    monkeypatch.setattr(
        capabilities,
        "SANDBOX_EXECUTABLE_PATH",
        str(directory),
    )


def _fake_venv(
    repository: Path,
    interpreter_home: Path,
) -> Path:
    venv_root = repository / ".venv"

    (venv_root / "bin").mkdir(parents=True)

    python = venv_root / "bin" / "python"

    _make_executable(python)

    interpreter_home.mkdir(parents=True, exist_ok=True)

    (interpreter_home / "python3").write_text(
        "",
        encoding="utf-8",
    )

    (venv_root / "pyvenv.cfg").write_text(
        f"home = {interpreter_home}\n"
        "implementation = CPython\n"
        "version_info = 3.12\n",
        encoding="utf-8",
    )

    return venv_root


# TEST 1: system Python capability detected.
def test_system_python_capability_detected(
    tmp_path: Path,
) -> None:
    repository = tmp_path / "repository"
    repository.mkdir()

    snapshot = discover_verification_environment(
        repository
    )

    system_python = snapshot.capability("system_python")

    assert system_python is not None
    assert system_python.available
    assert system_python.executable_path is not None
    assert Path(system_python.executable_path).name == (
        "python3"
    )


def test_system_python_missing_is_unavailable(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    repository = tmp_path / "repository"
    repository.mkdir()

    empty_path = tmp_path / "empty-bin"
    empty_path.mkdir()

    _fake_sandbox_path(monkeypatch, empty_path)

    snapshot = discover_verification_environment(
        repository
    )

    system_python = snapshot.capability("system_python")

    assert system_python is not None
    assert not system_python.available
    assert system_python.reason is not None


# TEST 2: valid project .venv capability detected and safely bound.
def test_project_venv_capability_detected(
    tmp_path: Path,
) -> None:
    repository = tmp_path / "repository"
    repository.mkdir()

    interpreter_home = (
        tmp_path / "interpreters" / "python" / "bin"
    )

    venv_root = _fake_venv(
        repository,
        interpreter_home,
    )

    snapshot = discover_verification_environment(
        repository
    )

    venv_capability = snapshot.capability(
        "project_python_environment"
    )

    assert venv_capability is not None
    assert venv_capability.available
    assert venv_capability.identity is not None
    assert str(venv_root.resolve()) in (
        venv_capability.identity
    )
    assert "interpreter_trees=" in venv_capability.identity

    verified = verified_project_environment_for(
        snapshot,
        repository,
    )

    assert verified is not None
    assert verified.venv_root == venv_root.resolve()
    assert verified.interpreter_trees == (
        (tmp_path / "interpreters" / "python").resolve(),
    )


# TEST 3: missing .venv is environment unavailable, not product failure.
def test_missing_venv_is_environment_unavailable(
    tmp_path: Path,
) -> None:
    repository = tmp_path / "repository"
    repository.mkdir()

    snapshot = discover_verification_environment(
        repository
    )

    venv_capability = snapshot.capability(
        "project_python_environment"
    )

    assert venv_capability is not None
    assert not venv_capability.available

    decision = classify_execution_environment(
        argv=[
            str(repository / ".venv" / "bin" / "pytest"),
            "-q",
        ],
        snapshot=snapshot,
        repository_path=repository,
    )

    assert not decision.available
    assert decision.classification in (
        _ENV_CLASSIFICATIONS
    )
    assert decision.required_capability is not None
    assert decision.missing_capability is not None
    assert decision.reason is not None


def test_venv_without_base_interpreter_is_unavailable(
    tmp_path: Path,
) -> None:
    repository = tmp_path / "repository"
    repository.mkdir()

    interpreter_home = (
        tmp_path / "interpreters" / "python" / "bin"
    )

    _fake_venv(repository, interpreter_home)

    # The base interpreter disappears after the venv was observed.
    (interpreter_home / "python3").unlink()

    snapshot = discover_verification_environment(
        repository
    )

    venv_capability = snapshot.capability(
        "project_python_environment"
    )

    assert venv_capability is not None
    assert not venv_capability.available


# TEST 4: node/npm executable detection.
def test_node_and_npm_detection(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    repository = tmp_path / "repository"
    repository.mkdir()

    bin_directory = tmp_path / "bin"
    bin_directory.mkdir()

    for name in ("node", "npm", "npx"):
        _make_executable(bin_directory / name)

    _fake_sandbox_path(monkeypatch, bin_directory)

    snapshot = discover_verification_environment(
        repository
    )

    for kind in (
        "node_runtime",
        "node_package_manager",
        "node_package_runner",
    ):
        capability = snapshot.capability(kind)  # type: ignore[arg-type]

        assert capability is not None
        assert capability.available, kind

    absent = tmp_path / "absent-bin"
    absent.mkdir()

    _fake_sandbox_path(monkeypatch, absent)

    snapshot = discover_verification_environment(
        repository
    )

    for kind in (
        "node_runtime",
        "node_package_manager",
    ):
        capability = snapshot.capability(kind)  # type: ignore[arg-type]

        assert capability is not None
        assert not capability.available, kind


# TEST 5: Node runtime present but dependencies missing.
def test_node_runtime_without_dependencies(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    repository = tmp_path / "repository"
    repository.mkdir()

    (repository / "package.json").write_text(
        json.dumps({"scripts": {"test": "node tests/run.js"}}),
        encoding="utf-8",
    )

    bin_directory = tmp_path / "bin"
    bin_directory.mkdir()

    for name in ("node", "npm", "npx"):
        _make_executable(bin_directory / name)

    _fake_sandbox_path(monkeypatch, bin_directory)

    snapshot = discover_verification_environment(
        repository
    )

    assert snapshot.available("node_runtime")
    assert not snapshot.available(
        "node_dependency_surface"
    )

    decision = classify_execution_environment(
        argv=["npm", "test"],
        snapshot=snapshot,
        repository_path=repository,
    )

    assert not decision.available
    assert (
        decision.classification
        == "project_dependency_unavailable"
    )
    assert decision.missing_capability is not None
    assert "node_modules" in decision.missing_capability


def test_node_modules_surface_detected(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    repository = tmp_path / "repository"
    repository.mkdir()

    bin_directory = tmp_path / "bin"
    bin_directory.mkdir()

    for name in ("node", "npm"):
        _make_executable(bin_directory / name)

    _fake_sandbox_path(monkeypatch, bin_directory)

    greet = repository / "node_modules" / "greet"
    greet.mkdir(parents=True)

    (greet / "index.js").write_text(
        "module.exports = () => 'hello';\n",
        encoding="utf-8",
    )

    snapshot = discover_verification_environment(
        repository
    )

    surface = snapshot.capability(
        "node_dependency_surface"
    )

    assert surface is not None
    assert surface.available
    assert surface.identity is not None
    assert "structural_digest=sha256:" in surface.identity

    decision = classify_execution_environment(
        argv=["npm", "test"],
        snapshot=snapshot,
        repository_path=repository,
    )

    assert decision.available

    node_bindings = [
        binding
        for binding in decision.bindings
        if binding.kind == "node_dependency_surface"
    ]

    assert len(node_bindings) == 1
    assert node_bindings[0].target_path == (
        "/workspace/node_modules"
    )
    assert node_bindings[0].structural_digest is not None


def test_npm_prefix_command_requires_node_modules_surface(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    repository = tmp_path / "repository"
    repository.mkdir()

    bin_directory = tmp_path / "bin"
    bin_directory.mkdir()
    _make_executable(bin_directory / "npm")
    _fake_sandbox_path(monkeypatch, bin_directory)

    (repository / "node_modules" / "fixture").mkdir(parents=True)
    snapshot = discover_verification_environment(repository)

    decision = classify_execution_environment(
        argv=[
            "npm",
            "--prefix",
            "/workspace",
            "run",
            "build",
        ],
        snapshot=snapshot,
        repository_path=repository,
    )

    assert decision.available
    assert [binding.target_path for binding in decision.bindings] == [
        "/workspace/node_modules"
    ]


# TEST 8: browser ready -> capability available (structured fixture).
def test_browser_ready_capability_available(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    repository = tmp_path / "repository"
    repository.mkdir()

    interpreter_home = (
        tmp_path / "interpreters" / "python" / "bin"
    )

    venv_root = _fake_venv(
        repository,
        interpreter_home,
    )

    site_packages = (
        venv_root / "lib" / "python3.12" / "site-packages"
    )

    (site_packages / "playwright").mkdir(parents=True)

    (site_packages / "playwright" / "__init__.py").write_text(
        "",
        encoding="utf-8",
    )

    browser_root = tmp_path / "browser-cache"

    chrome = (
        browser_root
        / "chromium-1234"
        / "chrome-linux64"
        / "chrome"
    )

    chrome.parent.mkdir(parents=True)

    _make_executable(chrome)

    monkeypatch.setenv(
        "PLAYWRIGHT_BROWSERS_PATH",
        str(browser_root),
    )

    snapshot = discover_verification_environment(
        repository
    )

    browser = snapshot.capability("browser_execution")

    assert browser is not None
    assert browser.available
    assert browser.executable_path == str(chrome)

    decision = classify_execution_environment(
        argv=[
            str(venv_root / "bin" / "python"),
            "-m",
            "playwright",
            "test",
        ],
        snapshot=snapshot,
        repository_path=repository,
    )

    assert decision.available


# TEST 9: Playwright package present, browser binary missing.
def test_playwright_package_without_browser_binary(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    repository = tmp_path / "repository"
    repository.mkdir()

    interpreter_home = (
        tmp_path / "interpreters" / "python" / "bin"
    )

    venv_root = _fake_venv(
        repository,
        interpreter_home,
    )

    site_packages = (
        venv_root / "lib" / "python3.12" / "site-packages"
    )

    (site_packages / "playwright").mkdir(parents=True)

    (site_packages / "playwright" / "__init__.py").write_text(
        "",
        encoding="utf-8",
    )

    empty_cache = tmp_path / "empty-browser-cache"
    empty_cache.mkdir()

    monkeypatch.setenv(
        "PLAYWRIGHT_BROWSERS_PATH",
        str(empty_cache),
    )

    monkeypatch.setenv("HOME", str(tmp_path / "no-home"))

    # Hermeticity: a host-installed system browser must not mask the
    # package-present/binary-missing classification under test.
    real_which = capabilities._which_in_sandbox_path

    def no_system_browser(name: str) -> str | None:
        if name.startswith(("chromium", "google-chrome")):
            return None

        return real_which(name)

    monkeypatch.setattr(
        capabilities,
        "_which_in_sandbox_path",
        no_system_browser,
    )

    snapshot = discover_verification_environment(
        repository
    )

    browser = snapshot.capability("browser_execution")

    assert browser is not None
    assert not browser.available
    assert browser.reason is not None
    assert "no browser executable" in browser.reason

    decision = classify_execution_environment(
        argv=[
            str(venv_root / "bin" / "python"),
            "-m",
            "playwright",
            "test",
        ],
        snapshot=snapshot,
        repository_path=repository,
    )

    assert not decision.available
    assert decision.classification == "browser_unavailable"


# TEST 10: command policy refuses required runtime.
def test_policy_refuses_blocked_and_install_argv(
    tmp_path: Path,
) -> None:
    assert is_blocked_dependency_installation(
        ["npm", "install", "left-pad"]
    )
    assert is_blocked_dependency_installation(
        ["pip", "install", "requests"]
    )
    assert not is_blocked_dependency_installation(
        ["npm", "test"]
    )

    with pytest.raises(ControlledExecutionPolicyError):
        approve_controlled_execution_argv(
            ["npm", "install", "left-pad"]
        )

    with pytest.raises(ControlledExecutionPolicyError):
        approve_controlled_execution_argv(["bash", "-c", "true"])


def test_classify_refuses_installation_as_policy(
    tmp_path: Path,
) -> None:
    repository = tmp_path / "repository"
    repository.mkdir()

    snapshot = discover_verification_environment(
        repository
    )

    decision = classify_execution_environment(
        argv=["npm", "install", "left-pad"],
        snapshot=snapshot,
        repository_path=repository,
    )

    assert not decision.available
    assert (
        decision.classification
        == "execution_policy_unavailable"
    )


# TEST 12 (capability layer): detail carries check/capability, no secrets.
def test_unavailable_detail_contains_identity_not_secrets(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    secret_value = "PHASE4-SENTINEL-SECRET-9f8e7d"

    monkeypatch.setenv(
        "PHASE4_SECRET_TOKEN",
        secret_value,
    )

    error = VerificationEnvironmentUnavailableError(
        classification=(
            "project_dependency_unavailable"
        ),
        required_capability="node dependency surface",
        missing_capability=(
            "node_modules dependency surface"
        ),
        reason=(
            "the Node runtime is available but the "
            "project node_modules dependency surface "
            "is missing"
        ),
        check_id="CHK-000001",
        requirement_id="REQ-001",
    )

    detail = error.human_required_detail

    assert "CHK-000001" in detail
    assert "REQ-001" in detail
    assert "node dependency surface" in detail
    assert (
        "project_dependency_unavailable" in detail
    )
    assert secret_value not in detail
    assert "PHASE4_SECRET_TOKEN" not in detail

    repository = Path.cwd()

    snapshot = discover_verification_environment(
        repository
    )

    serialized = json.dumps(
        snapshot.model_dump(mode="json")
    )

    assert secret_value not in serialized
    assert "PHASE4_SECRET_TOKEN" not in serialized


# TEST 15: model claims cannot override Controller discovery.
def test_forged_capability_claim_cannot_override_discovery(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    repository = tmp_path / "repository"
    repository.mkdir()

    absent = tmp_path / "absent-bin"
    absent.mkdir()

    _fake_sandbox_path(monkeypatch, absent)

    forged = discover_verification_environment(
        repository
    )

    forged_capabilities = tuple(
        capability.model_copy(
            update={
                "available": True,
                "reason": None,
            }
        )
        for capability in forged.capabilities
    )

    forged_snapshot = forged.model_copy(
        update={
            "capabilities": forged_capabilities,
        }
    )

    # Even a snapshot claiming every capability is available cannot
    # authorize an executable that PATH resolution cannot find.
    decision = classify_execution_environment(
        argv=["npm", "test"],
        snapshot=forged_snapshot,
        repository_path=repository,
    )

    assert not decision.available
    assert decision.classification in (
        _ENV_CLASSIFICATIONS
    )

    # Policy approval also re-checks the filesystem structurally: a
    # fabricated environment identity pointing at a missing venv is refused.
    fabricated = VerifiedProjectEnvironment(
        venv_root=(
            tmp_path / "nonexistent" / ".venv"
        ),
        interpreter_trees=(
            (
                tmp_path
                / "nonexistent"
                / "interpreter"
            ),
        ),
    )

    with pytest.raises(ControlledExecutionPolicyError):
        approve_environment_controlled_execution_argv(
            [
                str(
                    tmp_path
                    / "nonexistent"
                    / ".venv"
                    / "bin"
                    / "python"
                ),
                "-V",
            ],
            fabricated,
        )


def test_absolute_executable_outside_verified_environment_refused(
    tmp_path: Path,
) -> None:
    repository = tmp_path / "repository"
    repository.mkdir()

    interpreter_home = (
        tmp_path / "interpreters" / "python" / "bin"
    )

    _fake_venv(repository, interpreter_home)

    snapshot = discover_verification_environment(
        repository
    )

    verified = verified_project_environment_for(
        snapshot,
        repository
    )

    assert verified is not None

    stray = tmp_path / "stray-tool"
    _make_executable(stray)

    with pytest.raises(ControlledExecutionPolicyError):
        approve_environment_controlled_execution_argv(
            [str(stray), "--version"],
            verified,
        )


# TEST 16 portion: system-runtime approval semantics unchanged.
def test_system_runtime_approval_unchanged(
    tmp_path: Path,
) -> None:
    approved = approve_controlled_execution_argv(
        ["python3", "-V"]
    )

    assert approved.policy_version == (
        "system_runtime_v1"
    )
    assert approved.dependency_policy == (
        "system_runtime_only"
    )
    assert approved.approved_argv[0].startswith("/")


def test_snapshot_persistence_and_rendering(
    tmp_path: Path,
) -> None:
    repository = tmp_path / "repository"
    repository.mkdir()

    task_directory = tmp_path / "task"

    snapshot = discover_verification_environment(
        repository,
        task_directory=task_directory,
    )

    # The persisted snapshot is informational runtime state; loading it
    # never becomes authority over a fresh discovery.
    assert (
        load_verification_environment_snapshot(
            task_directory,
            audit_cycle=1,
        )
        is None
    )

    persist_verification_environment_snapshot(
        task_directory,
        audit_cycle=1,
        snapshot=snapshot,
    )

    loaded = load_verification_environment_snapshot(
        task_directory,
        audit_cycle=1,
    )

    assert loaded is not None
    assert loaded.digest == snapshot.digest
    assert loaded.capabilities == snapshot.capabilities

    rendered = (
        render_verification_environment_capabilities(
            snapshot
        )
    )

    assert "system_python" in rendered
    assert "not a product Requirement failure" in (
        rendered
    )


# TEST 19 (capability semantics): authority is fresh discovery, never the
# persisted checkpoint.
def test_stale_persisted_snapshot_cannot_authorize(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    repository = tmp_path / "repository"
    repository.mkdir()

    task_directory = tmp_path / "task"

    bin_directory = tmp_path / "bin"
    bin_directory.mkdir()

    _make_executable(bin_directory / "node")
    _make_executable(bin_directory / "npm")

    _fake_sandbox_path(monkeypatch, bin_directory)

    snapshot_with_node = (
        discover_verification_environment(
            repository,
            task_directory=task_directory,
        )
    )

    assert snapshot_with_node.available("node_runtime")

    persist_verification_environment_snapshot(
        task_directory,
        audit_cycle=1,
        snapshot=snapshot_with_node,
    )

    # The runtime disappears. A stale checkpoint still claims node, but the
    # fresh discovery used at execution time disagrees and wins.
    empty_path = tmp_path / "empty-bin"
    empty_path.mkdir()

    _fake_sandbox_path(monkeypatch, empty_path)

    stale = load_verification_environment_snapshot(
        task_directory,
        audit_cycle=1,
    )

    fresh = discover_verification_environment(
        repository,
        task_directory=task_directory,
    )

    assert stale is not None
    assert stale.available("node_runtime")
    assert not fresh.available("node_runtime")

    decision = classify_execution_environment(
        argv=["node", "--version"],
        snapshot=fresh,
        repository_path=repository,
    )

    assert not decision.available


def test_structural_directory_digest_is_deterministic(
    tmp_path: Path,
) -> None:
    root = tmp_path / "surface"

    (root / "a").mkdir(parents=True)

    (root / "a" / "one.js").write_text(
        "one",
        encoding="utf-8",
    )

    (root / "two.js").write_text(
        "two-two",
        encoding="utf-8",
    )

    first_digest, first_count = (
        structural_directory_digest(root)
    )

    second_digest, second_count = (
        structural_directory_digest(root)
    )

    assert first_digest == second_digest
    assert first_count == second_count == 2

    (root / "two.js").write_text(
        "changed-size!",
        encoding="utf-8",
    )

    changed_digest, _ = structural_directory_digest(
        root
    )

    assert changed_digest != first_digest


def test_classification_values_are_mechanical() -> None:
    for value in (
        "executable_unavailable",
        "project_dependency_unavailable",
        "browser_unavailable",
        "execution_policy_unavailable",
        "workspace_preparation_failed",
    ):
        assert (
            value
            in (
                capabilities
                .VERIFICATION_ENVIRONMENT_UNAVAILABLE_CLASSIFICATIONS
            )
        )

    assert issubclass(
        VerificationEnvironmentUnavailableError,
        RuntimeError,
    )

    classification: (
        VerificationEnvironmentUnavailableClassification
    ) = "browser_unavailable"

    assert (
        classification
        in (
            capabilities
            .VERIFICATION_ENVIRONMENT_UNAVAILABLE_CLASSIFICATIONS
        )
    )


def test_discovery_does_not_consult_host_environment_paths(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    """Discovery uses the fixed sandbox PATH, not host PATH values."""

    repository = tmp_path / "repository"
    repository.mkdir()

    hostile = tmp_path / "hostile-bin"
    hostile.mkdir()

    _make_executable(hostile / "node")

    monkeypatch.setenv(
        "PATH",
        f"{hostile}{os.pathsep}/usr/bin",
    )

    empty_path = tmp_path / "empty-bin"
    empty_path.mkdir()

    _fake_sandbox_path(monkeypatch, empty_path)

    snapshot = discover_verification_environment(
        repository
    )

    assert not snapshot.available("node_runtime")
